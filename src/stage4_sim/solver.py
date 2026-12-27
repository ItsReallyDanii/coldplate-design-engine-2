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
from scipy import ndimage, sparse
from scipy.sparse import linalg as splinalg
from typing import Dict, Any, Tuple, Optional, Callable
import time


def _connected_fluid_mask(fluid_mask: np.ndarray, bc_mask: np.ndarray) -> np.ndarray:
    """Return 6-connected fluid voxels reachable from ``bc_mask`` (inlet | outlet)."""
    fluid = np.asarray(fluid_mask, dtype=bool)
    bc = np.asarray(bc_mask, dtype=bool)
    if not np.any(fluid):
        return np.zeros_like(fluid, dtype=bool)
    structure = ndimage.generate_binary_structure(3, 1)
    labeled, n_comp = ndimage.label(fluid, structure=structure)
    if n_comp == 0:
        return np.zeros_like(fluid, dtype=bool)
    bc_labels = np.unique(labeled[bc])
    bc_labels = bc_labels[bc_labels > 0]
    if bc_labels.size == 0:
        return np.zeros_like(fluid, dtype=bool)
    keep = np.zeros(n_comp + 1, dtype=bool)
    keep[bc_labels] = True
    return keep[labeled]


def _compute_harmonic_face_coeffs(
    perm: np.ndarray, sl_lo: Tuple[slice, ...], sl_hi: Tuple[slice, ...], inv_dx2: float
) -> np.ndarray:
    """Compute flattened harmonic-mean face conductance coefficients ``k_face / dx^2``."""
    k_lo, k_hi = perm[sl_lo], perm[sl_hi]
    # Harmonic mean prevents Darcy leakage across fluid-solid interfaces
    denom = k_lo + k_hi
    k_face = np.where(denom > 0.0, (2.0 * k_lo * k_hi) / np.where(denom > 0.0, denom, 1.0), 0.0)
    return (k_face * inv_dx2).ravel()


def _solve_spd_interior_cg(
    A_ii: sparse.csr_matrix, rhs_i: np.ndarray, M: splinalg.LinearOperator,
    shape: Tuple[int, int, int], n_total: int, interior: np.ndarray,
    flat_inlet: np.ndarray, flat_outlet: np.ndarray,
    inlet_pressure_pa: float, outlet_pressure_pa: float,
    tol: float, max_iter: int, x0_pressure: Optional[np.ndarray],
    direct_fallback: Callable[[], np.ndarray],
) -> Tuple[np.ndarray, bool, int]:
    """Solve SPD interior system via warm-started Jacobi CG with direct fallback."""
    p_offset = outlet_pressure_pa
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
        nz = shape[2]
        z_lin = np.linspace(inlet_pressure_pa - p_offset, 0.0, nz)
        x0_i = np.broadcast_to(z_lin.reshape((1, 1, nz)), shape).ravel()[interior].copy()

    p_i, info = splinalg.cg(
        A_ii, rhs_i, x0=x0_i, rtol=tol, atol=0.0, maxiter=max_iter, M=M, callback=_cb
    )
    if info == 0 and np.all(np.isfinite(p_i)):
        p_flat = np.full(n_total, outlet_pressure_pa, dtype=np.float64)
        p_flat[interior] = p_i + p_offset
        p_flat[flat_inlet] = inlet_pressure_pa
        p_flat[flat_outlet] = outlet_pressure_pa
        return p_flat, True, max(iter_count[0], 1)
    return direct_fallback(), True, 1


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

        coeff = _compute_harmonic_face_coeffs(perm, sl_lo_t, sl_hi_t, inv_dx2)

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

            p_flat, converged, iterations = _solve_spd_interior_cg(
                A_ii, rhs_i, M, shape, n_total, interior, flat_inlet, flat_outlet,
                inlet_pressure_pa, outlet_pressure_pa, tol, max_iter, x0_pressure,
                direct_fallback=lambda: splinalg.spsolve(A, rhs_bc),
            )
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


_DEFAULT_SOLVE_PRESSURE_FIELD = solve_pressure_field


class _InteriorPoissonCSR:
    """
    Reusable SPD interior CSR operator for multi-iteration turbulent solves.

    Precomputes the invariant sparsity pattern and face-to-CSR index mappings
    for the interior block ``A_ii = -A[interior, interior]`` and unit-dP
    Dirichlet boundary coupling ``rhs_unit`` so each outer iteration updates
    ``A_ii.data``, ``diag``, and ``rhs_unit`` in place without rebuilding COO
    arrays or slicing CSR matrices.
    """

    def __init__(
        self,
        shape: Tuple[int, int, int],
        voxel_size_mm: float,
        inlet_mask: np.ndarray,
        outlet_mask: np.ndarray,
        fluid_mask: Optional[np.ndarray] = None,
    ) -> None:
        self.shape = tuple(int(s) for s in shape)
        nx, ny, nz = self.shape
        self.n_total = nx * ny * nz
        dx = float(voxel_size_mm) / 1000.0
        self.inv_dx2 = 1.0 / (dx * dx)

        self.inlet_mask = np.asarray(inlet_mask, dtype=bool)
        self.outlet_mask = np.asarray(outlet_mask, dtype=bool)
        self.flat_inlet = self.inlet_mask.ravel()
        self.flat_outlet = self.outlet_mask.ravel()
        self.flat_bc = self.flat_inlet | self.flat_outlet
        bc_3d = self.inlet_mask | self.outlet_mask

        if fluid_mask is not None:
            fluid_3d = np.asarray(fluid_mask, dtype=bool)
            if fluid_3d.shape != self.shape:
                raise ValueError(
                    f"fluid_mask shape {fluid_3d.shape} does not match grid shape {self.shape}"
                )
            connected_fluid = _connected_fluid_mask(fluid_3d, bc_3d)
            self.interior = (connected_fluid & ~bc_3d).ravel()
            bc_active_3d = bc_3d & fluid_3d
            inlet_only_3d = (self.flat_inlet & ~self.flat_outlet).reshape(self.shape) & fluid_3d
        else:
            self.interior = ~self.flat_bc
            bc_active_3d = bc_3d
            inlet_only_3d = (self.flat_inlet & ~self.flat_outlet).reshape(self.shape)

        self.n_int = int(np.sum(self.interior))

        int_map = np.full(self.n_total, -1, dtype=np.int32)
        int_map[self.interior] = np.arange(self.n_int, dtype=np.int32)
        int_map_3d = int_map.reshape(self.shape)

        # Assign unique 1-based slot IDs to every non-zero entry of A_ii
        row_parts = [np.arange(self.n_int, dtype=np.int32)]
        col_parts = [np.arange(self.n_int, dtype=np.int32)]
        slot_parts = [np.arange(1, self.n_int + 1, dtype=np.int64)]
        slot_cursor = self.n_int + 1

        raw_axis_ops = []
        for axis in (0, 1, 2):
            if self.shape[axis] < 2:
                continue
            sl_lo = [slice(None)] * 3
            sl_hi = [slice(None)] * 3
            sl_lo[axis] = slice(0, -1)
            sl_hi[axis] = slice(1, None)
            sl_lo_t = tuple(sl_lo)
            sl_hi_t = tuple(sl_hi)

            u_map = int_map_3d[sl_lo_t].ravel()
            v_map = int_map_3d[sl_hi_t].ravel()
            bc_lo = bc_active_3d[sl_lo_t].ravel()
            bc_hi = bc_active_3d[sl_hi_t].ravel()
            inlet_lo = inlet_only_3d[sl_lo_t].ravel()
            inlet_hi = inlet_only_3d[sl_hi_t].ravel()

            ii_mask = (u_map >= 0) & (v_map >= 0)
            ii_all = bool(np.all(ii_mask))
            if ii_all:
                ii_idx = None
                ii_u = u_map
                ii_v = v_map
            else:
                ii_idx = np.flatnonzero(ii_mask)
                ii_u = u_map[ii_idx]
                ii_v = v_map[ii_idx]

            n_ii = int(ii_u.size)
            if n_ii > 0:
                lo_slot_start = slot_cursor
                hi_slot_start = slot_cursor + n_ii
                slot_cursor += 2 * n_ii
                row_parts.append(ii_u)
                col_parts.append(ii_v)
                slot_parts.append(np.arange(lo_slot_start, hi_slot_start, dtype=np.int64))
                row_parts.append(ii_v)
                col_parts.append(ii_u)
                slot_parts.append(np.arange(hi_slot_start, slot_cursor, dtype=np.int64))
            else:
                lo_slot_start = 0
                hi_slot_start = 0

            lo_bc_mask = (u_map >= 0) & bc_hi
            lo_bc_idx = np.flatnonzero(lo_bc_mask)
            lo_bc_u = u_map[lo_bc_idx]
            lo_inlet_idx = np.flatnonzero(lo_bc_mask & inlet_hi)
            lo_inlet_u = u_map[lo_inlet_idx]

            hi_bc_mask = (v_map >= 0) & bc_lo
            hi_bc_idx = np.flatnonzero(hi_bc_mask)
            hi_bc_v = v_map[hi_bc_idx]
            hi_inlet_idx = np.flatnonzero(hi_bc_mask & inlet_lo)
            hi_inlet_v = v_map[hi_inlet_idx]

            raw_axis_ops.append({
                'sl_lo': sl_lo_t,
                'sl_hi': sl_hi_t,
                'ii_all': ii_all,
                'ii_idx': ii_idx,
                'ii_u': ii_u,
                'ii_v': ii_v,
                'n_ii': n_ii,
                'lo_slot_start': lo_slot_start,
                'hi_slot_start': hi_slot_start,
                'lo_bc_idx': lo_bc_idx,
                'lo_bc_u': lo_bc_u,
                'lo_inlet_idx': lo_inlet_idx,
                'lo_inlet_u': lo_inlet_u,
                'hi_bc_idx': hi_bc_idx,
                'hi_bc_v': hi_bc_v,
                'hi_inlet_idx': hi_inlet_idx,
                'hi_inlet_v': hi_inlet_v,
            })

        total_slots = slot_cursor - 1
        rows = np.concatenate(row_parts)
        cols = np.concatenate(col_parts)
        slots = np.concatenate(slot_parts)

        csr_template = sparse.coo_matrix(
            (slots, (rows, cols)), shape=(self.n_int, self.n_int)
        ).tocsr()

        slot_to_pos = np.empty(total_slots, dtype=np.int32)
        slot_to_pos[csr_template.data - 1] = np.arange(total_slots, dtype=np.int32)

        self.diag_pos = slot_to_pos[:self.n_int]
        self._axis_ops = []
        for op in raw_axis_ops:
            n_ii = op['n_ii']
            if n_ii > 0:
                s0 = op['lo_slot_start'] - 1
                s1 = op['hi_slot_start'] - 1
                op['ii_lo_pos'] = slot_to_pos[s0:s0 + n_ii]
                op['ii_hi_pos'] = slot_to_pos[s1:s1 + n_ii]
            else:
                op['ii_lo_pos'] = np.empty(0, dtype=np.int32)
                op['ii_hi_pos'] = np.empty(0, dtype=np.int32)
            self._axis_ops.append(op)

        self.A_ii = sparse.csr_matrix(
            (
                np.zeros(total_slots, dtype=np.float64),
                csr_template.indices.copy(),
                csr_template.indptr.copy(),
            ),
            shape=(self.n_int, self.n_int),
        )
        self.diag = np.zeros(self.n_int, dtype=np.float64)
        self.rhs_unit = np.zeros(self.n_int, dtype=np.float64)
        self._inv_diag = np.ones(self.n_int, dtype=np.float64)
        self._M = splinalg.LinearOperator(
            self.A_ii.shape, matvec=lambda x: self._inv_diag * x, dtype=np.float64
        )

    def update(self, permeability: np.ndarray) -> None:
        """Update A_ii.data, diagonal, Jacobi preconditioner, and rhs_unit in place."""
        perm = np.asarray(permeability, dtype=np.float64)
        data = self.A_ii.data
        diag = self.diag
        rhs_unit = self.rhs_unit
        diag.fill(0.0)
        rhs_unit.fill(0.0)

        inv_dx2 = self.inv_dx2
        for op in self._axis_ops:
            coeff = _compute_harmonic_face_coeffs(perm, op['sl_lo'], op['sl_hi'], inv_dx2)

            if op['n_ii'] > 0:
                c_ii = coeff if op['ii_all'] else coeff[op['ii_idx']]
                neg_c = -c_ii
                data[op['ii_lo_pos']] = neg_c
                data[op['ii_hi_pos']] = neg_c
                diag[op['ii_u']] += c_ii
                diag[op['ii_v']] += c_ii

            if op['lo_bc_idx'].size > 0:
                diag[op['lo_bc_u']] += coeff[op['lo_bc_idx']]
            if op['lo_inlet_idx'].size > 0:
                rhs_unit[op['lo_inlet_u']] += coeff[op['lo_inlet_idx']]
            if op['hi_bc_idx'].size > 0:
                diag[op['hi_bc_v']] += coeff[op['hi_bc_idx']]
            if op['hi_inlet_idx'].size > 0:
                rhs_unit[op['hi_inlet_v']] += coeff[op['hi_inlet_idx']]

        data[self.diag_pos] = diag
        np.divide(1.0, diag, out=self._inv_diag, where=diag > 1e-30)
        self._inv_diag[diag <= 1e-30] = 1.0

    def solve(
        self,
        inlet_pressure_pa: float,
        outlet_pressure_pa: float,
        tol: float,
        max_iter: int,
        x0_pressure: Optional[np.ndarray],
        fluid_mask: Optional[np.ndarray] = None,
        permeability: Optional[np.ndarray] = None,
        voxel_size_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Solve interior SPD system with warm-started Jacobi CG and spsolve fallback."""
        start_time = time.time()
        if self.n_int == 0:
            p_flat = np.full(self.n_total, outlet_pressure_pa, dtype=np.float64)
            p_flat[self.flat_inlet] = inlet_pressure_pa
            p_flat[self.flat_outlet] = outlet_pressure_pa
            return {
                'pressure': p_flat.reshape(self.shape),
                'converged': True,
                'iterations': 1,
                'solve_time_s': time.time() - start_time,
                'tolerance': tol,
            }

        dp = inlet_pressure_pa - outlet_pressure_pa
        rhs_i = dp * self.rhs_unit

        def _direct_fallback() -> np.ndarray:
            p_i = np.asarray(splinalg.spsolve(self.A_ii, rhs_i), dtype=np.float64).ravel()
            p_flat = np.full(self.n_total, outlet_pressure_pa, dtype=np.float64)
            p_flat[self.interior] = p_i + outlet_pressure_pa
            p_flat[self.flat_inlet] = inlet_pressure_pa
            p_flat[self.flat_outlet] = outlet_pressure_pa
            return p_flat

        try:
            p_flat, converged, iterations = _solve_spd_interior_cg(
                self.A_ii, rhs_i, self._M, self.shape, self.n_total,
                self.interior, self.flat_inlet, self.flat_outlet,
                inlet_pressure_pa, outlet_pressure_pa, tol, max_iter, x0_pressure,
                direct_fallback=_direct_fallback,
            )
        except Exception as e:
            raise RuntimeError(f"Solver failed: {e}")

        solve_time = time.time() - start_time
        return {
            'pressure': p_flat.reshape(self.shape),
            'converged': converged,
            'iterations': iterations,
            'solve_time_s': solve_time,
            'tolerance': tol,
        }


class _AndersonAccelerator:
    """
    Safeguarded Type-II Anderson(m=2) accelerator in log-permeability space.

    Falls back to the geometrically damped Picard step ``x + omega * (g - x)``
    whenever the history is ill-conditioned, the extrapolated step is non-finite,
    or the extrapolated step exceeds absolute or relative step-size bounds.
    """

    def __init__(
        self,
        m: int = 2,
        max_step: float = 5.0,
        rel_bound: float = 5.0,
    ) -> None:
        self.m = int(m)
        self.max_step = float(max_step)
        self.rel_bound = float(rel_bound)
        self._x_prev: Optional[np.ndarray] = None
        self._f_prev: Optional[np.ndarray] = None
        self._dx_hist = []
        self._df_hist = []

    def reset(self) -> None:
        """Clear stored iterate and residual difference history."""
        self._x_prev = None
        self._f_prev = None
        self._dx_hist.clear()
        self._df_hist.clear()

    def step(
        self,
        x: np.ndarray,
        g: np.ndarray,
        omega: float,
    ) -> Tuple[np.ndarray, bool]:
        """Compute next iterate and return ``(x_next, used_anderson)``."""
        f = g - x
        x_picard = x + omega * f

        if not (np.all(np.isfinite(x)) and np.all(np.isfinite(g))):
            return x_picard, False

        if self._x_prev is not None and self._f_prev is not None:
            dx = x - self._x_prev
            df = f - self._f_prev
            if np.all(np.isfinite(dx)) and np.all(np.isfinite(df)):
                self._dx_hist.append(dx)
                self._df_hist.append(df)
                if len(self._dx_hist) > self.m:
                    self._dx_hist.pop(0)
                    self._df_hist.pop(0)

        self._x_prev = x.copy()
        self._f_prev = f.copy()

        mk = len(self._df_hist)
        if mk == 0:
            return x_picard, False

        x_aa: Optional[np.ndarray] = None
        if mk == 2:
            df0, df1 = self._df_hist[0], self._df_hist[1]
            dx0, dx1 = self._dx_hist[0], self._dx_hist[1]
            g00 = float(np.dot(df0, df0))
            g01 = float(np.dot(df0, df1))
            g11 = float(np.dot(df1, df1))
            det = g00 * g11 - g01 * g01
            if (
                np.isfinite(det)
                and g00 > 1e-30
                and g11 > 1e-30
                and abs(det) > 1e-12 * g00 * g11
            ):
                b0 = float(np.dot(df0, f))
                b1 = float(np.dot(df1, f))
                gamma0 = (g11 * b0 - g01 * b1) / det
                gamma1 = (g00 * b1 - g01 * b0) / det
                if np.isfinite(gamma0) and np.isfinite(gamma1):
                    x_aa = (
                        x_picard
                        - gamma0 * (dx0 + omega * df0)
                        - gamma1 * (dx1 + omega * df1)
                    )

        if x_aa is None:
            df_last = self._df_hist[-1]
            dx_last = self._dx_hist[-1]
            g_last = float(np.dot(df_last, df_last))
            if g_last > 1e-30 and np.isfinite(g_last):
                gamma = float(np.dot(df_last, f)) / g_last
                if np.isfinite(gamma):
                    x_aa = x_picard - gamma * (dx_last + omega * df_last)

        if x_aa is None or not np.all(np.isfinite(x_aa)):
            return x_picard, False

        step_aa = x_aa - x
        if float(np.max(np.abs(step_aa))) > self.max_step:
            return x_picard, False

        step_picard = omega * f
        norm_picard = float(np.linalg.norm(step_picard))
        norm_aa = float(np.linalg.norm(step_aa))
        if norm_picard > 0.0 and norm_aa > self.rel_bound * norm_picard:
            return x_picard, False

        with np.errstate(over='ignore', under='ignore', invalid='ignore'):
            k_test = np.exp(x_aa)
        if not (np.all(np.isfinite(k_test)) and np.all(k_test > 0.0)):
            return x_picard, False

        return x_aa, True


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
        Dictionary with cell-centered velocity components (vx, vy, vz) and
        exact staggered Darcy face velocities (vx_f, vy_f, vz_f, vz_in, vz_out)
        in m/s
    """
    # Convert voxel size to meters
    dx = voxel_size_mm / 1000.0
    perm = np.asarray(permeability, dtype=np.float64)
    p = np.asarray(pressure, dtype=np.float64)
    nx, ny, nz = p.shape

    vx = np.zeros_like(p, dtype=np.float64)
    vy = np.zeros_like(p, dtype=np.float64)
    vz = np.zeros_like(p, dtype=np.float64)

    vx_f = np.zeros((max(nx - 1, 0), ny, nz), dtype=np.float64)
    vy_f = np.zeros((nx, max(ny - 1, 0), nz), dtype=np.float64)
    vz_f = np.zeros((nx, ny, max(nz - 1, 0)), dtype=np.float64)
    vz_in = np.zeros((nx, ny), dtype=np.float64)
    vz_out = np.zeros((nx, ny), dtype=np.float64)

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
        vz_in = vz_f[:, :, 0].copy()
        vz_out = vz_f[:, :, -1].copy()

    return {
        'vx': vx,
        'vy': vy,
        'vz': vz,
        'vx_f': vx_f,
        'vy_f': vy_f,
        'vz_f': vz_f,
        'vz_in': vz_in,
        'vz_out': vz_out,
    }


def _measure_hydraulics(
    pressure: np.ndarray, velocity: Dict[str, np.ndarray],
    inlet_mask: np.ndarray, outlet_mask: np.ndarray, outlet_fluid: np.ndarray, dA: float,
) -> Tuple[float, float, float]:
    """Measure ``(pressure_drop_pa, flow_rate_m3_s, pumping_power_w)``."""
    dp_meas = float(np.mean(pressure[inlet_mask]) - np.mean(pressure[outlet_mask]))
    q_meas = float(np.sum(np.abs(velocity['vz'][outlet_fluid])) * dA)
    return dp_meas, q_meas, dp_meas * q_meas


def _scale_fields_to_target_power(
    pressure: np.ndarray, velocity: Dict[str, np.ndarray],
    outlet_p: float, dp_meas: float, q_meas: float, p_meas: float, target_power: float,
    *, raise_on_nonpositive: bool = True,
) -> Tuple[np.ndarray, Dict[str, np.ndarray], float, float, float]:
    """Scale linear Darcy fields to match ``target_power``."""
    if p_meas <= 0.0:
        if raise_on_nonpositive:
            raise ValueError(
                "Cannot scale to target pumping power: measured reference "
                f"pumping power is non-positive (dP={dp_meas}, Q={q_meas})."
            )
        return pressure, velocity, dp_meas, q_meas, p_meas
    scale = float(np.sqrt(target_power / p_meas))
    scaled_pressure = outlet_p + scale * (pressure - outlet_p)
    scaled_velocity = {k: v * scale for k, v in velocity.items()}
    dp_scaled, q_scaled = dp_meas * scale, q_meas * scale
    return scaled_pressure, scaled_velocity, dp_scaled, q_scaled, dp_scaled * q_scaled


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
    nx, ny, nz = shape
    velocity = {
        'vx': np.zeros(shape, dtype=np.float64),
        'vy': np.zeros(shape, dtype=np.float64),
        'vz': np.zeros(shape, dtype=np.float64),
        'vx_f': np.zeros((max(nx - 1, 0), ny, nz), dtype=np.float64),
        'vy_f': np.zeros((nx, max(ny - 1, 0), nz), dtype=np.float64),
        'vz_f': np.zeros((nx, ny, max(nz - 1, 0)), dtype=np.float64),
        'vz_in': np.zeros((nx, ny), dtype=np.float64),
        'vz_out': np.zeros((nx, ny), dtype=np.float64),
    }

    # Precompute reusable interior SPD CSR pattern only for multi-iteration turbulent CG solves
    n_total = int(np.prod(shape))
    interior_op: Optional[_InteriorPoissonCSR] = None
    use_inexact_cg = False
    if (
        friction_model != 'laminar_darcy'
        and n_outer_cap > 1
        and has_fluid
        and n_total > direct_threshold
    ):
        bc_3d = np.asarray(inlet_mask, dtype=bool) | np.asarray(outlet_mask, dtype=bool)
        if k_solid_override is None:
            connected_fluid = _connected_fluid_mask(fluid_mask, bc_3d)
            has_interior = bool(np.any(connected_fluid & ~bc_3d))
        else:
            has_interior = bool(np.any(~bc_3d))
        if has_interior:
            use_inexact_cg = True
            if solve_pressure_field is _DEFAULT_SOLVE_PRESSURE_FIELD:
                interior_op = _InteriorPoissonCSR(
                    shape,
                    voxel_size_mm,
                    inlet_mask,
                    outlet_mask,
                    fluid_mask=fluid_mask if k_solid_override is None else None,
                )

    anderson: Optional[_AndersonAccelerator] = (
        _AndersonAccelerator(m=2)
        if (friction_model != 'laminar_darcy' and n_outer_cap > 1 and has_fluid)
        else None
    )
    inexact_cg_ceiling = 1e-6 if anderson is not None else 1e-4
    inexact_cg_scale = 1e-2 if anderson is not None else 3e-4
    prev_outer_residual: Optional[float] = None
    prev_inner_tol = max(tol, inexact_cg_ceiling)
    best_outer_residual = float('inf')
    stall_count = 0
    current_A: Optional[sparse.csr_matrix] = None
    current_rhs: Optional[np.ndarray] = None

    def _solve_inner_step(
        permeability_field: np.ndarray, dp_step: float, step_tol: float,
        x0_field: Optional[np.ndarray], *, rebuild_operator: bool,
    ) -> Tuple[np.ndarray, Dict[str, np.ndarray]]:
        nonlocal current_A, current_rhs, total_inner_iterations, total_solve_time, inner_converged
        if interior_op is not None:
            if rebuild_operator:
                interior_op.update(permeability_field)
            step_result = interior_op.solve(
                outlet_p + dp_step, outlet_p, tol=step_tol, max_iter=max_iter,
                x0_pressure=x0_field, fluid_mask=fluid_mask,
                permeability=permeability_field, voxel_size_mm=voxel_size_mm,
            )
        else:
            if rebuild_operator or current_A is None or current_rhs is None:
                current_A, current_rhs = build_pressure_poisson_operator(
                    fluid_mask, permeability_field, voxel_size_mm, inlet_mask, outlet_mask
                )
            step_result = solve_pressure_field(
                current_A, current_rhs, inlet_mask, outlet_mask,
                outlet_p + dp_step, outlet_p, shape, tol=step_tol, max_iter=max_iter,
                x0_pressure=x0_field, direct_threshold=direct_threshold,
            )
        total_inner_iterations += int(step_result['iterations'])
        total_solve_time += float(step_result['solve_time_s'])
        inner_converged = bool(step_result['converged'])
        step_pressure = step_result['pressure']
        return step_pressure, compute_velocity_field(step_pressure, permeability_field, voxel_size_mm, mu)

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

        # Adaptive inexact CG tolerance bounded above by 1e-6 when Anderson is active
        # (1e-4 otherwise), floored at tol, and monotonically non-increasing.
        if use_inexact_cg:
            if prev_outer_residual is None:
                inner_tol = prev_inner_tol
            else:
                inner_tol = min(
                    prev_inner_tol,
                    max(
                        tol,
                        min(inexact_cg_ceiling, inexact_cg_scale * prev_outer_residual),
                    ),
                )
            prev_inner_tol = inner_tol
        else:
            inner_tol = tol

        pressure, velocity = _solve_inner_step(
            permeability, dp_current, inner_tol, prev_pressure, rebuild_operator=True
        )
        dp_meas, q_meas, p_meas = _measure_hydraulics(
            pressure, velocity, inlet_mask, outlet_mask, outlet_fluid, dA
        )

        if outer_iter == 1:
            dp_ref = dp_meas
            q_ref = q_meas
            p_ref = p_meas

        if use_equal_power:
            # For fixed permeability field, linear Darcy scaling yields exact
            # (pressure, velocity) at P_pump = target_power for this outer iterate.
            pressure, velocity, dp_current, q_meas, p_meas = _scale_fields_to_target_power(
                pressure, velocity, outlet_p, dp_meas, q_meas, p_meas, target_power,
                raise_on_nonpositive=True,
            )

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
        if prev_outer_residual is not None and outer_residual >= prev_outer_residual:
            stall_count += 1
        elif np.isfinite(outer_residual) and outer_residual < best_outer_residual:
            stall_count = 0
        rose_above_best = np.isfinite(best_outer_residual) and (
            not np.isfinite(outer_residual) or outer_residual > best_outer_residual
        )
        if np.isfinite(outer_residual) and outer_residual < best_outer_residual:
            best_outer_residual = outer_residual
        stalled = rose_above_best or stall_count >= 2
        prev_outer_residual = outer_residual

        if outer_residual <= outer_tol:
            # Final warm-started CG polish at full tol if converged step was inexact
            if inner_tol > tol:
                pressure, velocity = _solve_inner_step(
                    permeability, dp_current, tol, pressure, rebuild_operator=False
                )
                if use_equal_power:
                    dp_polish, q_polish, p_polish = _measure_hydraulics(
                        pressure, velocity, inlet_mask, outlet_mask, outlet_fluid, dA
                    )
                    if p_polish > 0.0:
                        pressure, velocity, dp_current, _, _ = _scale_fields_to_target_power(
                            pressure, velocity, outlet_p, dp_polish, q_polish, p_polish,
                            target_power, raise_on_nonpositive=False,
                        )
            outer_converged = True
            break

        if outer_iter < n_outer_cap:
            # Safeguarded Anderson(m=2) in log-permeability space with stall reset and Picard fallback
            log_k_old = np.log(np.maximum(k_fluid_vals, 1e-30))
            log_k_tgt = np.log(np.maximum(k_eff_target, 1e-30))
            if anderson is not None and stalled:
                anderson.reset()
                prev_inner_tol = tol
                stall_count = 0
                log_k_next = (1.0 - omega) * log_k_old + omega * log_k_tgt
            elif anderson is not None:
                log_k_next, _ = anderson.step(log_k_old, log_k_tgt, omega)
            else:
                log_k_next = (1.0 - omega) * log_k_old + omega * log_k_tgt
            k_fluid_vals = np.exp(log_k_next)

    # Final measured hydraulic quantities and Reynolds/friction diagnostics
    dp_final, q_final, p_final = _measure_hydraulics(
        pressure, velocity, inlet_mask, outlet_mask, outlet_fluid, dA
    )

    re_diag = mesh_or_grid.compute_reynolds_diagnostics(
        velocity=velocity,
        fluid_mask=fluid_mask,
        d_h=d_h,
        rho=rho,
        mu=mu,
    )
    re_mean = re_diag['re_mean']
    re_p95 = re_diag['re_p95']
    re_max = re_diag['re_max']
    bulk_flow_regime = re_diag['bulk_flow_regime']
    peak_flow_regime = re_diag['peak_flow_regime']
    localized_transition = re_diag['localized_transition']
    flow_regime = re_diag['flow_regime']
    if has_fluid and friction_model != 'laminar_darcy':
        f_eff_over_f_lam = float(np.mean(k_lam / np.maximum(k_fluid_vals, 1e-30)))
    else:
        f_eff_over_f_lam = 1.0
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

    overall_scale = (float(dp_final / dp_ref) if dp_ref > 0.0 else 1.0) if use_equal_power else 1.0
    pumping_power_scaling = {
        'enabled': bool(use_equal_power),
        'target_pumping_power_w': float(target_power) if use_equal_power else None,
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
