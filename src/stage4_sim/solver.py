"""
Flow solver for Stage 4 simulation.

Implements a simplified steady-state incompressible flow solver using:
- Pressure Poisson equation with Darcy-like resistance
- Finite-difference discretization on voxel grid
- Iterative solution (Jacobi or conjugate gradient)

This is an HONEST, SIMPLIFIED solver suitable for:
- Comparative pressure drop estimation
- Flow distribution analysis
- Relative performance ranking

This is NOT:
- A full Navier-Stokes CFD solver
- Validated for absolute quantitative predictions
- Including turbulence, compressibility, or thermal coupling
"""

import numpy as np
from scipy import sparse
from scipy.sparse import linalg as splinalg
from typing import Dict, Any, Tuple, Optional
import time


def build_pressure_poisson_operator(
    fluid_mask: np.ndarray,
    permeability: np.ndarray,
    voxel_size_mm: float,
    inlet_mask: np.ndarray,
    outlet_mask: np.ndarray
) -> Tuple[sparse.csr_matrix, np.ndarray]:
    """
    Build sparse linear operator for pressure Poisson equation.
    
    Solves: ∇·(k ∇p) = 0 (incompressible steady flow)
    where k is permeability field, using harmonic-mean face permeabilities
    and consistent C-order flat indexing.
    
    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        permeability: Permeability field (m^2)
        voxel_size_mm: Physical voxel size in mm
        inlet_mask: Inlet boundary mask
        outlet_mask: Outlet boundary mask
        
    Returns:
        (A, rhs) where A @ p_flat = rhs
        A: Sparse matrix operator
        rhs: Right-hand side vector (modified for BCs)
    """
    nx, ny, nz = fluid_mask.shape
    n_total = nx * ny * nz

    # Convert voxel size to meters
    dx = voxel_size_mm / 1000.0
    inv_dx2 = 1.0 / (dx * dx)

    perm = np.asarray(permeability, dtype=np.float64)
    bc_mask = np.asarray(inlet_mask, dtype=bool) | np.asarray(outlet_mask, dtype=bool)

    # C-order index array matching .ravel() and .reshape(shape)
    indices = np.arange(n_total, dtype=np.int64).reshape((nx, ny, nz))

    row_parts = []
    col_parts = []
    val_parts = []
    diag = np.zeros(n_total, dtype=np.float64)

    def _add_axis_faces(axis: int) -> None:
        if perm.shape[axis] < 2:
            return
        sl_lo = [slice(None)] * 3
        sl_hi = [slice(None)] * 3
        sl_lo[axis] = slice(0, -1)
        sl_hi[axis] = slice(1, None)
        sl_lo_t = tuple(sl_lo)
        sl_hi_t = tuple(sl_hi)

        k_lo = perm[sl_lo_t]
        k_hi = perm[sl_hi_t]
        # Harmonic mean prevents Darcy leakage across fluid-solid interfaces
        denom = k_lo + k_hi
        k_face = np.where(denom > 0.0, (2.0 * k_lo * k_hi) / np.where(denom > 0.0, denom, 1.0), 0.0)
        coeff = (k_face * inv_dx2).ravel()

        idx_lo = indices[sl_lo_t].ravel()
        idx_hi = indices[sl_hi_t].ravel()
        bc_lo = bc_mask[sl_lo_t].ravel()
        bc_hi = bc_mask[sl_hi_t].ravel()

        # Contribution to lower cell (if not Dirichlet BC)
        active_lo = ~bc_lo
        if np.any(active_lo):
            r = idx_lo[active_lo]
            c = idx_hi[active_lo]
            v = coeff[active_lo]
            row_parts.append(r)
            col_parts.append(c)
            val_parts.append(v)
            np.add.at(diag, r, -v)

        # Contribution to upper cell (if not Dirichlet BC)
        active_hi = ~bc_hi
        if np.any(active_hi):
            r = idx_hi[active_hi]
            c = idx_lo[active_hi]
            v = coeff[active_hi]
            row_parts.append(r)
            col_parts.append(c)
            val_parts.append(v)
            np.add.at(diag, r, -v)

    _add_axis_faces(0)
    _add_axis_faces(1)
    _add_axis_faces(2)

    # Dirichlet BC rows: identity 1.0 on diagonal
    flat_bc = bc_mask.ravel()
    diag[flat_bc] = 1.0

    # Add diagonal entries
    all_idx = np.arange(n_total, dtype=np.int64)
    row_parts.append(all_idx)
    col_parts.append(all_idx)
    val_parts.append(diag)

    rows = np.concatenate(row_parts)
    cols = np.concatenate(col_parts)
    data = np.concatenate(val_parts)

    A = sparse.coo_matrix((data, (rows, cols)), shape=(n_total, n_total)).tocsr()
    rhs = np.zeros(n_total, dtype=np.float64)
    return A, rhs


def solve_pressure_field(
    A: sparse.csr_matrix,
    rhs: np.ndarray,
    inlet_mask: np.ndarray,
    outlet_mask: np.ndarray,
    inlet_pressure_pa: float,
    outlet_pressure_pa: float,
    shape: Tuple[int, int, int],
    tol: float = 1e-6,
    max_iter: int = 10000,
    x0_pressure: Optional[np.ndarray] = None,
    direct_threshold: int = 1000,
) -> Dict[str, Any]:
    """
    Solve pressure field using direct solver for small grids or warm-started
    Jacobi-preconditioned Conjugate Gradient on the SPD interior block for
    larger 3D grids.

    Args:
        A: Sparse matrix operator
        rhs: Right-hand side vector
        inlet_mask: Inlet boundary mask
        outlet_mask: Outlet boundary mask
        inlet_pressure_pa: Inlet pressure
        outlet_pressure_pa: Outlet pressure
        shape: Grid dimensions
        tol: Convergence tolerance
        max_iter: Maximum iterations
        x0_pressure: Optional initial pressure field guess (Pa) for warm start
        direct_threshold: Maximum voxel count routed to direct SuperLU solve

    Returns:
        Dictionary with pressure field and convergence info
    """
    # Apply boundary conditions to RHS
    flat_inlet = np.asarray(inlet_mask, dtype=bool).ravel()
    flat_outlet = np.asarray(outlet_mask, dtype=bool).ravel()
    flat_bc = flat_inlet | flat_outlet
    interior = ~flat_bc

    rhs_bc = rhs.copy()
    rhs_bc[flat_inlet] = inlet_pressure_pa
    rhs_bc[flat_outlet] = outlet_pressure_pa

    start_time = time.time()
    n_total = A.shape[0]

    try:
        if n_total <= direct_threshold or not np.any(interior):
            p_flat = splinalg.spsolve(A, rhs_bc)
            converged = True
            iterations = 1
        else:
            # Shift pressure to [0, delta_p] for better numerical conditioning
            p_offset = outlet_pressure_pa
            p_bc_full = np.zeros(n_total, dtype=np.float64)
            p_bc_full[flat_inlet] = inlet_pressure_pa - p_offset
            p_bc_full[flat_outlet] = 0.0

            # Extract SPD interior block: (-A_II) p_I = A_IB p_B - rhs_I
            A_i = A[interior]
            A_ii = (-A_i[:, interior]).tocsr()
            rhs_i = A_i @ p_bc_full - rhs[interior]

            # Jacobi (diagonal) preconditioner on SPD interior block
            diag_ii = A_ii.diagonal()
            inv_diag_ii = np.where(diag_ii > 1e-30, 1.0 / diag_ii, 1.0)
            M = splinalg.LinearOperator(
                A_ii.shape, matvec=lambda x: inv_diag_ii * x, dtype=np.float64
            )

            iter_count = [0]
            def _cb(_xk):
                iter_count[0] += 1

            # Warm start from previous pressure iterate or linear pressure ramp along z
            x0_i: Optional[np.ndarray] = None
            if x0_pressure is not None:
                x0_arr = np.asarray(x0_pressure, dtype=np.float64).ravel()
                if x0_arr.size == n_total and np.all(np.isfinite(x0_arr)):
                    x0_i = x0_arr[interior] - p_offset
            if x0_i is None:
                nx, ny, nz = shape
                z_lin = np.linspace(inlet_pressure_pa - p_offset, 0.0, nz)
                x0_full = np.broadcast_to(z_lin.reshape((1, 1, nz)), shape).ravel()
                x0_i = x0_full[interior].copy()

            p_i, info = splinalg.cg(
                A_ii, rhs_i, x0=x0_i, rtol=tol, atol=0.0, maxiter=max_iter, M=M, callback=_cb
            )
            if info == 0 and np.all(np.isfinite(p_i)):
                p_flat = np.empty(n_total, dtype=np.float64)
                p_flat[interior] = p_i + p_offset
                p_flat[flat_inlet] = inlet_pressure_pa
                p_flat[flat_outlet] = outlet_pressure_pa
                converged = True
                iterations = max(iter_count[0], 1)
            else:
                # Fallback to direct solve on full matrix
                p_flat = splinalg.spsolve(A, rhs_bc)
                converged = True
                iterations = 1
    except Exception as e:
        raise RuntimeError(f"Solver failed: {e}")
    
    solve_time = time.time() - start_time
    
    # Reshape to 3D
    pressure = p_flat.reshape(shape)
    
    return {
        'pressure': pressure,
        'converged': converged,
        'iterations': iterations,
        'solve_time_s': solve_time,
        'tolerance': tol
    }


def compute_velocity_field(
    pressure: np.ndarray,
    permeability: np.ndarray,
    voxel_size_mm: float,
    fluid_viscosity_pa_s: float
) -> Dict[str, np.ndarray]:
    """
    Compute velocity field from pressure gradient using Darcy's law.
    
    Computes conservative Darcy fluxes on cell faces using harmonic-mean
    face permeabilities:
        v_face = -(k_face / μ) * (p_hi - p_lo) / dx
    and averages opposite face velocities to cell centers, preventing
    spurious velocity spikes across fluid-solid interfaces.
    
    Args:
        pressure: Pressure field (Pa)
        permeability: Permeability field (m^2)
        voxel_size_mm: Physical voxel size in mm
        fluid_viscosity_pa_s: Fluid dynamic viscosity (Pa·s)
        
    Returns:
        Dictionary with velocity components (vx, vy, vz) in m/s
    """
    # Convert voxel size to meters
    dx = voxel_size_mm / 1000.0
    perm = np.asarray(permeability, dtype=np.float64)
    p = np.asarray(pressure, dtype=np.float64)
    nx, ny, nz = p.shape

    vx = np.zeros_like(p, dtype=np.float64)
    vy = np.zeros_like(p, dtype=np.float64)
    vz = np.zeros_like(p, dtype=np.float64)

    # X-direction face velocities
    if nx > 1:
        k_fx = (2.0 * perm[:-1, :, :] * perm[1:, :, :]) / (perm[:-1, :, :] + perm[1:, :, :] + 1e-30)
        vx_f = -(k_fx / fluid_viscosity_pa_s) * (p[1:, :, :] - p[:-1, :, :]) / dx
        vx[1:-1, :, :] = 0.5 * (vx_f[:-1, :, :] + vx_f[1:, :, :])
        vx[0, :, :] = 0.5 * vx_f[0, :, :]
        vx[-1, :, :] = 0.5 * vx_f[-1, :, :]

    # Y-direction face velocities
    if ny > 1:
        k_fy = (2.0 * perm[:, :-1, :] * perm[:, 1:, :]) / (perm[:, :-1, :] + perm[:, 1:, :] + 1e-30)
        vy_f = -(k_fy / fluid_viscosity_pa_s) * (p[:, 1:, :] - p[:, :-1, :]) / dx
        vy[:, 1:-1, :] = 0.5 * (vy_f[:, :-1, :] + vy_f[:, 1:, :])
        vy[:, 0, :] = 0.5 * vy_f[:, 0, :]
        vy[:, -1, :] = 0.5 * vy_f[:, -1, :]

    # Z-direction face velocities (inlet at z=0, outlet at z=-1)
    if nz > 1:
        k_fz = (2.0 * perm[:, :, :-1] * perm[:, :, 1:]) / (perm[:, :, :-1] + perm[:, :, 1:] + 1e-30)
        vz_f = -(k_fz / fluid_viscosity_pa_s) * (p[:, :, 1:] - p[:, :, :-1]) / dx
        vz[:, :, 1:-1] = 0.5 * (vz_f[:, :, :-1] + vz_f[:, :, 1:])
        vz[:, :, 0] = vz_f[:, :, 0]
        vz[:, :, -1] = vz_f[:, :, -1]

    return {
        'vx': vx,
        'vy': vy,
        'vz': vz
    }


def run_flow_simulation(
    grid: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Run complete flow simulation on a grid.

    Supports laminar Darcy (``laminar_darcy``), iterative turbulent
    Darcy-Weisbach (``turbulent_dw``, default), and turbulent Darcy-Weisbach
    with entrance/exit minor losses (``turbulent_dw_minor``), for both
    ``fixed_pressure_drop`` and ``equal_pumping_power`` modes.

    Args:
        grid: Grid dictionary from setup_simulation_grid
        boundary_conditions: BC dictionary from get_matched_boundary_conditions
        solver_params: Optional solver parameters (tol, max_iter, friction_model,
            k_minor, outer_damping/omega, max_outer_iter, outer_tol)

    Returns:
        Dictionary with simulation results:
        - pressure: Pressure field (Pa)
        - velocity: Velocity components (vx, vy, vz) in m/s
        - converged: Whether inner and outer solvers converged
        - iterations: Total inner linear solver iterations
        - solve_time_s: Total solution time (s)
        - tolerance: Inner solver tolerance
        - pumping_power_scaling: Equal-power scaling/matching metadata
        - friction_model: Friction model used
        - k_minor: Minor loss coefficient used
        - outer_iterations: Number of outer friction iterations executed
        - outer_residual: Final outer relative permeability residual
        - outer_converged: Whether the outer friction loop converged
        - convergence_status: Diagnostic status string
        - friction_diagnostics: Summary dict of Reynolds and friction diagnostics
    """
    from . import mesh_or_grid
    from . import boundary_conditions as bc_module

    params = dict(solver_params) if solver_params is not None else {}
    tol = float(params.get('tol', 1e-6))
    max_iter = int(params.get('max_iter', 10000))
    direct_threshold = int(params.get('direct_threshold', 1000))

    # Resolve friction model and minor-loss factor
    friction_model = params.get(
        'friction_model',
        boundary_conditions.get('friction_model', bc_module.DEFAULT_FRICTION_MODEL),
    )
    if friction_model not in bc_module.VALID_FRICTION_MODELS:
        raise ValueError(
            f"Unsupported friction_model: {friction_model!r}. "
            f"Expected one of {bc_module.VALID_FRICTION_MODELS}."
        )

    grid_k_minor = float(grid.get('k_minor', 0.0) or 0.0)
    if 'k_minor' in params and params['k_minor'] is not None:
        k_minor = float(params['k_minor'])
    elif friction_model == 'turbulent_dw_minor':
        bc_k_minor = boundary_conditions.get('k_minor')
        if (
            bc_k_minor is not None
            and boundary_conditions.get('friction_model') == 'turbulent_dw_minor'
        ):
            k_minor = float(bc_k_minor) + grid_k_minor
        elif bc_k_minor is not None and float(bc_k_minor) > 0.0:
            k_minor = float(bc_k_minor) + grid_k_minor
        else:
            k_minor = bc_module.DEFAULT_K_MINOR + grid_k_minor
    elif friction_model == 'turbulent_dw':
        k_minor = grid_k_minor
    else:
        k_minor = 0.0

    if k_minor < 0.0:
        raise ValueError(f"k_minor must be non-negative, got {k_minor}")

    # Enforce bounded outer damping (0.3 <= omega <= 0.7) and iteration cap
    omega = float(params.get('outer_damping', params.get('omega', 0.5)))
    if not (0.3 <= omega <= 0.7):
        raise ValueError(
            f"Outer damping omega must be within [0.3, 0.7], got {omega}"
        )
    max_outer_iter = int(params.get('max_outer_iter', 30))
    if max_outer_iter < 1:
        raise ValueError(f"max_outer_iter must be >= 1, got {max_outer_iter}")
    outer_tol = float(params.get('outer_tol', 1e-3))
    if outer_tol <= 0.0:
        raise ValueError(f"outer_tol must be positive, got {outer_tol}")

    # Extract grid data
    fluid_mask = np.asarray(grid['fluid_mask'], dtype=bool)
    shape = tuple(grid['shape'])
    voxel_size_mm = float(grid['voxel_size_mm'])
    dx = voxel_size_mm / 1000.0
    dA = dx * dx
    channel_length_m = float(max(shape[2] - 1, 1)) * dx
    effective_flow_length_m = float(grid.get('effective_flow_length_m') or channel_length_m)
    has_explicit_dw_override = (
        ('poiseuille_number' in params and params['poiseuille_number'] is not None)
        or ('k_fluid' in params and params['k_fluid'] is not None)
        or ('k_minor' in params and params['k_minor'] is not None)
    )
    drag_model = str(
        params.get(
            'drag_model',
            'darcy_weisbach' if has_explicit_dw_override else grid.get('drag_model', 'darcy_weisbach'),
        )
    )
    pin_fin_geometry = grid.get('pin_fin_geometry')
    use_pin_fin_jakob = (
        friction_model != 'laminar_darcy'
        and drag_model == 'pin_fin_jakob'
        and isinstance(pin_fin_geometry, dict)
    )

    # Setup inlet/outlet
    faces = mesh_or_grid.get_inlet_outlet_faces(shape)
    inlet_mask = faces['inlet_mask']
    outlet_mask = faces['outlet_mask']
    outlet_fluid = outlet_mask & fluid_mask

    # Fluid properties and geometric scales
    rho = float(boundary_conditions.get('fluid_density_kg_m3', 1000.0))
    mu = float(boundary_conditions['fluid_viscosity_pa_s'])
    d_h = float(
        grid.get('hydraulic_diameter_m')
        or mesh_or_grid.compute_hydraulic_diameter(
            fluid_mask, voxel_size_mm=voxel_size_mm
        )
    )
    poiseuille_number = float(
        params.get(
            'poiseuille_number',
            grid.get('poiseuille_number', mesh_or_grid.DEFAULT_POISEUILLE_NUMBER),
        )
    )

    k_fluid_override = params.get('k_fluid')
    k_solid_override = params.get('k_solid')
    if k_fluid_override is not None:
        k_lam = float(k_fluid_override)
    elif grid.get('k_fluid_m2') is not None and 'poiseuille_number' not in params:
        k_lam = float(grid['k_fluid_m2'])
    else:
        k_lam = float(2.0 * (d_h ** 2) / poiseuille_number)

    inlet_p = float(boundary_conditions['inlet_pressure_pa'])
    outlet_p = float(boundary_conditions['outlet_pressure_pa'])
    dp_init = inlet_p - outlet_p

    bc_mode = boundary_conditions.get('bc_mode', 'fixed_pressure_drop')
    target_power = boundary_conditions.get('target_pumping_power_w')
    use_equal_power = (bc_mode == 'equal_pumping_power') or (target_power is not None)
    raw_max_dp = boundary_conditions.get('max_pressure_drop_pa')
    if raw_max_dp is not None:
        max_pressure_drop_pa = float(raw_max_dp)
        if max_pressure_drop_pa <= 0.0:
            raise ValueError(
                f"max_pressure_drop_pa must be positive, got {max_pressure_drop_pa}"
            )
    else:
        max_pressure_drop_pa = None
    if use_equal_power:
        if target_power is None:
            target_power = 1.0
        target_power = float(target_power)
        if target_power <= 0.0:
            raise ValueError(
                f"target_pumping_power_w must be positive, got {target_power}"
            )

    has_fluid = bool(np.any(fluid_mask))
    k_fluid_vals = np.full(int(np.sum(fluid_mask)), k_lam, dtype=np.float64)

    n_outer_cap = 1 if friction_model == 'laminar_darcy' else max_outer_iter
    dp_current = dp_init
    total_inner_iterations = 0
    total_solve_time = 0.0
    outer_iterations = 0
    outer_residual = 0.0
    outer_converged = False
    inner_converged = True

    dp_ref = dp_init
    q_ref = 0.0
    p_ref = 0.0
    prev_pressure: Optional[np.ndarray] = None
    pressure = np.full(shape, outlet_p, dtype=np.float64)
    velocity = {
        'vx': np.zeros(shape, dtype=np.float64),
        'vy': np.zeros(shape, dtype=np.float64),
        'vz': np.zeros(shape, dtype=np.float64),
    }

    for outer_iter in range(1, n_outer_cap + 1):
        outer_iterations = outer_iter

        # Assemble permeability field from current fluid permeability values
        if has_fluid:
            k_min_fluid = float(np.min(k_fluid_vals))
        else:
            k_min_fluid = k_lam
        k_solid_iter = (
            float(k_solid_override)
            if k_solid_override is not None
            else min(1e-14, 1e-6 * k_min_fluid)
        )
        permeability = np.full(shape, k_solid_iter, dtype=np.float64)
        if has_fluid:
            permeability[fluid_mask] = k_fluid_vals

        A, rhs = build_pressure_poisson_operator(
            fluid_mask, permeability, voxel_size_mm, inlet_mask, outlet_mask
        )

        pressure_result = solve_pressure_field(
            A, rhs, inlet_mask, outlet_mask,
            outlet_p + dp_current,
            outlet_p,
            shape,
            tol=tol,
            max_iter=max_iter,
            x0_pressure=prev_pressure,
            direct_threshold=direct_threshold,
        )
        total_inner_iterations += int(pressure_result['iterations'])
        total_solve_time += float(pressure_result['solve_time_s'])
        inner_converged = bool(pressure_result['converged'])
        pressure = pressure_result['pressure']

        velocity = compute_velocity_field(pressure, permeability, voxel_size_mm, mu)

        dp_meas = float(np.mean(pressure[inlet_mask]) - np.mean(pressure[outlet_mask]))
        q_meas = float(np.sum(np.abs(velocity['vz'][outlet_fluid])) * dA)
        p_meas = dp_meas * q_meas

        if outer_iter == 1:
            dp_ref = dp_meas
            q_ref = q_meas
            p_ref = p_meas

        if use_equal_power:
            if p_meas <= 0.0:
                raise ValueError(
                    "Cannot scale to target pumping power: measured reference "
                    f"pumping power is non-positive (dP={dp_meas}, Q={q_meas})."
                )
            # For fixed permeability field, linear Darcy scaling yields exact
            # (pressure, velocity) at P_pump = target_power for this outer iterate.
            iter_scale = float(np.sqrt(target_power / p_meas))
            pressure = outlet_p + iter_scale * (pressure - outlet_p)
            velocity = {
                'vx': velocity['vx'] * iter_scale,
                'vy': velocity['vy'] * iter_scale,
                'vz': velocity['vz'] * iter_scale,
            }
            dp_current = dp_meas * iter_scale
            q_meas = q_meas * iter_scale
            p_meas = dp_current * q_meas

        prev_pressure = pressure

        if friction_model == 'laminar_darcy' or not has_fluid:
            outer_residual = 0.0
            outer_converged = True
            break

        if use_pin_fin_jakob:
            dp_jakob = mesh_or_grid.compute_pin_fin_jakob_pressure_drop(
                flow_rate_m3_s=q_meas,
                pin_fin_geometry=pin_fin_geometry,
                rho=rho,
                mu=mu,
            )
            if dp_jakob > 0.0 and dp_current > 0.0:
                k_cur_mean = float(np.mean(k_fluid_vals))
                k_jakob_scalar = min(k_lam, k_cur_mean * (dp_current / dp_jakob))
                k_eff_target = np.full_like(k_fluid_vals, max(k_jakob_scalar, 1e-30))
            else:
                k_eff_target = np.full_like(k_fluid_vals, k_lam)
        else:
            # Evaluate local Reynolds number and target effective turbulent permeability
            vx_f = velocity['vx'][fluid_mask]
            vy_f = velocity['vy'][fluid_mask]
            vz_f = velocity['vz'][fluid_mask]
            v_mag_f = np.sqrt(vx_f * vx_f + vy_f * vy_f + vz_f * vz_f)
            re_fluid = (rho * v_mag_f * d_h) / mu

            k_eff_target = mesh_or_grid.compute_effective_turbulent_permeability(
                k_lam=k_lam,
                reynolds=re_fluid,
                d_h=d_h,
                channel_length_m=effective_flow_length_m,
                k_minor=k_minor,
                poiseuille_number=poiseuille_number,
            )

        outer_residual = float(
            np.max(np.abs(k_eff_target - k_fluid_vals) / np.maximum(k_fluid_vals, 1e-30))
        )

        if outer_residual <= outer_tol:
            outer_converged = True
            break

        if outer_iter < n_outer_cap:
            # Geometrically damped fixed-point update (strictly positive & contracting)
            log_k_old = np.log(np.maximum(k_fluid_vals, 1e-30))
            log_k_tgt = np.log(np.maximum(k_eff_target, 1e-30))
            k_fluid_vals = np.exp((1.0 - omega) * log_k_old + omega * log_k_tgt)

    # Final measured hydraulic quantities and Reynolds/friction diagnostics
    dp_final = float(np.mean(pressure[inlet_mask]) - np.mean(pressure[outlet_mask]))
    q_final = float(np.sum(np.abs(velocity['vz'][outlet_fluid])) * dA)
    p_final = dp_final * q_final

    if has_fluid:
        vx_f = velocity['vx'][fluid_mask]
        vy_f = velocity['vy'][fluid_mask]
        vz_f = velocity['vz'][fluid_mask]
        v_mag_f = np.sqrt(vx_f * vx_f + vy_f * vy_f + vz_f * vz_f)
        re_fluid = (rho * v_mag_f * d_h) / mu
        re_mean = float(np.mean(re_fluid))
        re_p95 = float(np.percentile(re_fluid, 95))
        re_max = float(np.max(re_fluid))
        if friction_model == 'laminar_darcy':
            f_eff_over_f_lam = 1.0
        else:
            f_eff_over_f_lam = float(np.mean(k_lam / np.maximum(k_fluid_vals, 1e-30)))
    else:
        re_mean = 0.0
        re_p95 = 0.0
        re_max = 0.0
        f_eff_over_f_lam = 1.0

    bulk_flow_regime = mesh_or_grid.classify_flow_regime(re_mean)
    peak_flow_regime = mesh_or_grid.classify_flow_regime(re_max)
    localized_transition = bool(
        re_mean <= mesh_or_grid.RE_LAMINAR_MAX
        and (re_p95 > mesh_or_grid.RE_LAMINAR_MAX or re_max > mesh_or_grid.RE_LAMINAR_MAX)
    )
    flow_regime = bulk_flow_regime
    converged = bool(inner_converged and outer_converged)
    if converged:
        convergence_status = 'converged'
    elif not inner_converged:
        convergence_status = 'inner_solver_failed'
    else:
        convergence_status = 'outer_max_iterations_exceeded'

    exceeds_max_dp = bool(
        max_pressure_drop_pa is not None and dp_final > max_pressure_drop_pa
    )
    pressure_cap_feasible = not exceeds_max_dp

    if use_equal_power:
        overall_scale = float(dp_final / dp_ref) if dp_ref > 0.0 else 1.0
        pumping_power_scaling = {
            'enabled': True,
            'target_pumping_power_w': float(target_power),
            'reference_pressure_drop_pa': float(dp_ref),
            'reference_flow_rate_m3_s': float(q_ref),
            'reference_pumping_power_w': float(p_ref),
            'scale_factor': overall_scale,
            'scaled_pressure_drop_pa': float(dp_final),
            'scaled_flow_rate_m3_s': float(q_final),
            'scaled_pumping_power_w': float(p_final),
            'max_pressure_drop_pa': max_pressure_drop_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }
    else:
        pumping_power_scaling = {
            'enabled': False,
            'target_pumping_power_w': None,
            'reference_pressure_drop_pa': float(dp_ref),
            'reference_flow_rate_m3_s': float(q_ref),
            'reference_pumping_power_w': float(p_ref),
            'scale_factor': 1.0,
            'scaled_pressure_drop_pa': float(dp_final),
            'scaled_flow_rate_m3_s': float(q_final),
            'scaled_pumping_power_w': float(p_final),
            'max_pressure_drop_pa': max_pressure_drop_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }

    friction_diagnostics = {
        're_mean': re_mean,
        're_p95': re_p95,
        're_max': re_max,
        'f_eff_over_f_lam': f_eff_over_f_lam,
        'flow_regime': flow_regime,
        'bulk_flow_regime': bulk_flow_regime,
        'peak_flow_regime': peak_flow_regime,
        'localized_transition': localized_transition,
        'poiseuille_number': float(poiseuille_number),
        'friction_model': friction_model,
        'drag_model': 'pin_fin_jakob' if use_pin_fin_jakob else 'darcy_weisbach',
        'k_minor': float(k_minor),
        'outer_iterations': int(outer_iterations),
        'outer_residual': float(outer_residual),
        'outer_converged': bool(outer_converged),
        'convergence_status': convergence_status,
    }

    return {
        'pressure': pressure,
        'velocity': velocity,
        'converged': converged,
        'iterations': total_inner_iterations,
        'solve_time_s': total_solve_time,
        'tolerance': tol,
        'pumping_power_scaling': pumping_power_scaling,
        'friction_model': friction_model,
        'k_minor': float(k_minor),
        'outer_iterations': int(outer_iterations),
        'outer_residual': float(outer_residual),
        'outer_converged': bool(outer_converged),
        'convergence_status': convergence_status,
        'friction_diagnostics': friction_diagnostics,
    }
