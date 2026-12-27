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
        k_face = (2.0 * k_lo * k_hi) / (k_lo + k_hi + 1e-30)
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
    max_iter: int = 10000
) -> Dict[str, Any]:
    """
    Solve pressure field using direct solver for small grids or preconditioned
    BiCGSTAB/CG for larger 3D grids.
    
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
        
    Returns:
        Dictionary with pressure field and convergence info
    """
    # Apply boundary conditions to RHS
    flat_inlet = inlet_mask.ravel()
    flat_outlet = outlet_mask.ravel()
    
    rhs_bc = rhs.copy()
    rhs_bc[flat_inlet] = inlet_pressure_pa
    rhs_bc[flat_outlet] = outlet_pressure_pa
    
    start_time = time.time()
    n_total = A.shape[0]
    
    try:
        if n_total <= 25000:
            p_flat = splinalg.spsolve(A, rhs_bc)
            converged = True
            iterations = 1
        else:
            # Shift pressure to [0, delta_p] for better numerical conditioning
            p_offset = outlet_pressure_pa
            rhs_shifted = rhs.copy()
            rhs_shifted[flat_inlet] = inlet_pressure_pa - p_offset
            rhs_shifted[flat_outlet] = 0.0

            # Jacobi (diagonal) scaling + BiCGSTAB (handles asymmetric Dirichlet rows)
            diag = A.diagonal()
            inv_diag = np.where(np.abs(diag) > 1e-30, 1.0 / diag, 1.0)
            M = splinalg.LinearOperator(A.shape, matvec=lambda x: inv_diag * x)

            iter_count = [0]
            def _cb(_xk):
                iter_count[0] += 1

            # Initial linear pressure guess along z
            nx, ny, nz = shape
            z_lin = np.linspace(inlet_pressure_pa - p_offset, 0.0, nz)
            x0 = np.broadcast_to(z_lin.reshape((1, 1, nz)), shape).ravel().copy()

            p_shifted, info = splinalg.bicgstab(
                A, rhs_shifted, x0=x0, rtol=tol, atol=0.0, maxiter=max_iter, M=M, callback=_cb
            )
            if info == 0 and np.all(np.isfinite(p_shifted)):
                p_flat = p_shifted + p_offset
                converged = True
                iterations = max(iter_count[0], 1)
            else:
                # Fallback to ILU-preconditioned BiCGSTAB or direct solve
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
    
    Args:
        grid: Grid dictionary from setup_simulation_grid
        boundary_conditions: BC dictionary from apply_pressure_boundary_conditions
        solver_params: Optional solver parameters (tol, max_iter)
        
    Returns:
        Dictionary with simulation results:
        - pressure: Pressure field (Pa)
        - velocity: Velocity components (vx, vy, vz) in m/s
        - converged: Whether solver converged
        - solve_time_s: Solution time
    """
    if solver_params is None:
        solver_params = {'tol': 1e-6, 'max_iter': 10000}
    
    # Extract grid data
    fluid_mask = grid['fluid_mask']
    shape = grid['shape']
    voxel_size_mm = grid['voxel_size_mm']
    
    # Setup inlet/outlet
    from . import mesh_or_grid
    faces = mesh_or_grid.get_inlet_outlet_faces(shape)
    inlet_mask = faces['inlet_mask']
    outlet_mask = faces['outlet_mask']
    
    # Compute calibrated permeability field (D_h^2 / 32 unless overridden)
    k_fluid_override = solver_params.get('k_fluid')
    k_solid_override = solver_params.get('k_solid')
    permeability = mesh_or_grid.compute_permeability_field(
        fluid_mask,
        k_fluid=k_fluid_override,
        k_solid=k_solid_override,
        voxel_size_mm=voxel_size_mm
    )
    
    # Build operator
    A, rhs = build_pressure_poisson_operator(
        fluid_mask, permeability, voxel_size_mm,
        inlet_mask, outlet_mask
    )
    
    # Solve pressure field at reference pressure drop
    inlet_p = float(boundary_conditions['inlet_pressure_pa'])
    outlet_p = float(boundary_conditions['outlet_pressure_pa'])
    pressure_result = solve_pressure_field(
        A, rhs, inlet_mask, outlet_mask,
        inlet_p,
        outlet_p,
        shape,
        tol=solver_params['tol'],
        max_iter=solver_params['max_iter']
    )

    pressure = pressure_result['pressure']

    # Compute velocity field
    velocity = compute_velocity_field(
        pressure,
        permeability,
        voxel_size_mm,
        boundary_conditions['fluid_viscosity_pa_s']
    )

    # Measure reference dP, Q, and hydraulic pumping power P_pump = dP * Q
    dp_ref = float(np.mean(pressure[inlet_mask]) - np.mean(pressure[outlet_mask]))
    dx = voxel_size_mm / 1000.0
    dA = dx * dx
    outlet_fluid = outlet_mask & fluid_mask
    q_ref = float(np.sum(np.abs(velocity['vz'][outlet_fluid])) * dA)
    p_measured = dp_ref * q_ref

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
        if p_measured <= 0.0:
            raise ValueError(
                "Cannot scale to target pumping power: measured reference "
                f"pumping power is non-positive (dP={dp_ref}, Q={q_ref})."
            )

        # For linear Darcy flow, scaling (p - p_out) and v by alpha scales
        # dP -> alpha * dP and Q -> alpha * Q, so P_pump -> alpha^2 * P_pump.
        scale = float(np.sqrt(target_power / p_measured))
        pressure = outlet_p + scale * (pressure - outlet_p)
        velocity = {
            'vx': velocity['vx'] * scale,
            'vy': velocity['vy'] * scale,
            'vz': velocity['vz'] * scale,
        }
        dp_scaled = dp_ref * scale
        q_scaled = q_ref * scale
        p_scaled = dp_scaled * q_scaled
        exceeds_max_dp = bool(
            max_pressure_drop_pa is not None and dp_scaled > max_pressure_drop_pa
        )
        pressure_cap_feasible = not exceeds_max_dp

        pumping_power_scaling = {
            'enabled': True,
            'target_pumping_power_w': target_power,
            'reference_pressure_drop_pa': dp_ref,
            'reference_flow_rate_m3_s': q_ref,
            'reference_pumping_power_w': float(p_measured),
            'scale_factor': scale,
            'scaled_pressure_drop_pa': float(dp_scaled),
            'scaled_flow_rate_m3_s': float(q_scaled),
            'scaled_pumping_power_w': float(p_scaled),
            'max_pressure_drop_pa': max_pressure_drop_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }
    else:
        exceeds_max_dp = bool(
            max_pressure_drop_pa is not None and dp_ref > max_pressure_drop_pa
        )
        pressure_cap_feasible = not exceeds_max_dp

        pumping_power_scaling = {
            'enabled': False,
            'target_pumping_power_w': None,
            'reference_pressure_drop_pa': dp_ref,
            'reference_flow_rate_m3_s': q_ref,
            'reference_pumping_power_w': float(p_measured),
            'scale_factor': 1.0,
            'scaled_pressure_drop_pa': dp_ref,
            'scaled_flow_rate_m3_s': q_ref,
            'scaled_pumping_power_w': float(p_measured),
            'max_pressure_drop_pa': max_pressure_drop_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }

    return {
        'pressure': pressure,
        'velocity': velocity,
        'converged': pressure_result['converged'],
        'iterations': pressure_result['iterations'],
        'solve_time_s': pressure_result['solve_time_s'],
        'tolerance': pressure_result['tolerance'],
        'pumping_power_scaling': pumping_power_scaling,
    }
