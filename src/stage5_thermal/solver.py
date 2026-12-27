"""
Steady-state coupled 3D advection-conduction thermal solver for Stage 5.

Implements finite-volume steady-state heat transfer on a 3D voxel grid:
- Solid voxels: heat conduction -∇·(k_s ∇T) = q'''
- Fluid voxels: coupled energy transport -∇·(k_f ∇T) + ρ c_p ∇·(v T) = 0
  using first-order upwind advection on discretely mass-conserving face velocities
- Solid-fluid interfaces: series wall conduction + flow-informed convective film
- Inlet (z=0 fluid): Dirichlet inlet temperature T = T_inlet
- Outlet (z=-1 fluid): zero-gradient convective outflow
- Heated wall (default x=0, parallel to flow): uniform or spatially varying heat flux
- Direct sparse solve for small grids (n <= 2,000); Jacobi-preconditioned
  BiCGSTAB / GMRES with lazy ILU and direct fallbacks for larger 3D grids
"""

import concurrent.futures
import contextlib
import ctypes
import logging
import math
import os
import threading
import time
from typing import Any, Dict, Iterator, Optional, Tuple

import numpy as np
from scipy import ndimage, sparse
from scipy.sparse import linalg as splinalg

logger = logging.getLogger(__name__)

STAGGERED_FACE_VELOCITY_KEYS = ("vx_f", "vy_f", "vz_f", "vz_in", "vz_out")
DEFAULT_PROJECTION_TOL = 1e-10
DEFAULT_STAGGERED_REL_TOL = 1e-4


@contextlib.contextmanager
def _single_thread_blas() -> Iterator[None]:
    """Limit BLAS threadpools to 1 thread during parallel ThreadPoolExecutor solves."""
    try:
        from threadpoolctl import threadpool_limits  # type: ignore[import-not-found]
    except ImportError:
        threadpool_limits = None

    if threadpool_limits is not None:
        with threadpool_limits(limits=1):
            yield
        return

    restorers = []
    try:
        if os.path.exists("/proc/self/maps"):
            seen_paths = set()
            with open("/proc/self/maps", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "openblas" in line.lower() and ".so" in line:
                        path = line.strip().split()[-1]
                        if os.path.isfile(path):
                            seen_paths.add(path)
            for path in seen_paths:
                try:
                    lib = ctypes.CDLL(path)
                    for prefix in ("scipy_openblas_", "openblas_"):
                        for suffix in ("64_", ""):
                            get_n = getattr(
                                lib, f"{prefix}get_num_threads{suffix}", None
                            )
                            set_n = getattr(
                                lib, f"{prefix}set_num_threads{suffix}", None
                            )
                            if get_n is not None and set_n is not None:
                                get_n.restype = ctypes.c_int
                                set_n.argtypes = [ctypes.c_int]
                                prev = int(get_n())
                                if prev > 1:
                                    set_n(1)
                                    restorers.append((set_n, prev))
                except (
                    OSError,
                    AttributeError,
                    ValueError,
                    TypeError,
                    ctypes.ArgumentError,
                ):
                    continue
        yield
    finally:
        for set_n, prev in restorers:
            try:
                set_n(prev)
            except (OSError, ValueError, TypeError, ctypes.ArgumentError):
                pass


def _extract_active_fluid_masks(
    fluid: np.ndarray,
    require_through_flow: bool,
) -> Tuple[
    np.ndarray,
    np.ndarray,
    set,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Extract 6-connected active fluid components and interior/boundary face masks.

    When ``require_through_flow`` is True, selects only components connecting
    both inlet (z=0) and outlet (z=-1) (intersection). When False, selects
    components connected to either inlet or outlet (union).
    """
    nx, ny, nz = fluid.shape
    structure = ndimage.generate_binary_structure(3, 1)  # 6-connected
    labeled, n_comp = ndimage.label(fluid, structure=structure)
    if n_comp > 0:
        inlet_labels = set(np.unique(labeled[:, :, 0])) - {0}
        outlet_labels = set(np.unique(labeled[:, :, -1])) - {0}
        selected_labels = (
            inlet_labels & outlet_labels
            if require_through_flow
            else inlet_labels | outlet_labels
        )
        if selected_labels:
            active = np.isin(labeled, list(selected_labels))
        else:
            active = np.zeros_like(fluid, dtype=bool)
    else:
        selected_labels = set()
        active = np.zeros_like(fluid, dtype=bool)

    fx_mask = (
        active[:-1, :, :] & active[1:, :, :]
        if nx > 1
        else np.zeros((0, ny, nz), dtype=bool)
    )
    fy_mask = (
        active[:, :-1, :] & active[:, 1:, :]
        if ny > 1
        else np.zeros((nx, 0, nz), dtype=bool)
    )
    fz_mask = (
        active[:, :, :-1] & active[:, :, 1:]
        if nz > 1
        else np.zeros((nx, ny, 0), dtype=bool)
    )
    in_mask = active[:, :, 0]
    out_mask = active[:, :, -1]

    return (
        active,
        labeled,
        selected_labels,
        fx_mask,
        fy_mask,
        fz_mask,
        in_mask,
        out_mask,
    )


def _compute_face_divergence(
    vx_f: np.ndarray,
    vy_f: np.ndarray,
    vz_f: np.ndarray,
    vz_in: np.ndarray,
    vz_out: np.ndarray,
    shape: Tuple[int, int, int],
) -> np.ndarray:
    """Compute discrete finite-volume flux divergence on a 3D staggered grid."""
    nx, ny, nz = shape
    div = np.zeros(shape, dtype=np.float64)
    if nx > 1:
        div[:-1, :, :] += vx_f
        div[1:, :, :] -= vx_f
    if ny > 1:
        div[:, :-1, :] += vy_f
        div[:, 1:, :] -= vy_f
    if nz > 1:
        div[:, :, :-1] += vz_f
        div[:, :, 1:] -= vz_f
    div[:, :, 0] -= vz_in
    div[:, :, -1] += vz_out
    return div


def _compute_face_velocity_scale(
    vx_f: np.ndarray,
    vy_f: np.ndarray,
    vz_f: np.ndarray,
    vz_in: np.ndarray,
    vz_out: np.ndarray,
) -> float:
    """Compute characteristic velocity scale across active staggered face arrays."""
    max_vals = [
        float(np.max(np.abs(arr)))
        for arr in (vx_f, vy_f, vz_f, vz_in, vz_out)
        if arr.size > 0
    ]
    return max(max_vals) if max_vals else 0.0


def _build_interior_graph_laplacian_triplets(
    active: np.ndarray,
    fx_mask: np.ndarray,
    fy_mask: np.ndarray,
    fz_mask: np.ndarray,
) -> Tuple[np.ndarray, list, list, list, np.ndarray]:
    """Build compact active-cell indexing and interior graph Laplacian off-diagonal triplets."""
    nx, ny, nz = active.shape
    n_active = int(np.sum(active))
    active_id = np.full((nx, ny, nz), -1, dtype=np.int64)
    active_id[active] = np.arange(n_active, dtype=np.int64)

    row_parts: list = []
    col_parts: list = []
    val_parts: list = []
    diag = np.zeros(n_active, dtype=np.float64)

    face_pairs = []
    if nx > 1:
        face_pairs.append((fx_mask, active_id[:-1, :, :], active_id[1:, :, :]))
    if ny > 1:
        face_pairs.append((fy_mask, active_id[:, :-1, :], active_id[:, 1:, :]))
    if nz > 1:
        face_pairs.append((fz_mask, active_id[:, :, :-1], active_id[:, :, 1:]))

    for mask_f, id_lo, id_hi in face_pairs:
        if not np.any(mask_f):
            continue
        u = id_lo[mask_f]
        v = id_hi[mask_f]
        ones = np.ones_like(u, dtype=np.float64)
        row_parts.extend([u, v])
        col_parts.extend([v, u])
        val_parts.extend([-ones, -ones])
        np.add.at(diag, u, 1.0)
        np.add.at(diag, v, 1.0)

    return active_id, row_parts, col_parts, val_parts, diag


def _solve_projection_poisson(
    L: sparse.csr_matrix,
    rhs_phi: np.ndarray,
    active: np.ndarray,
    direct_threshold: int,
    cg_rtol: float,
) -> np.ndarray:
    """Solve an SPD fluid-only projection Poisson system and scatter onto the 3D grid."""
    n_active = L.shape[0]
    if n_active <= direct_threshold:
        phi_active = splinalg.spsolve(L, rhs_phi)
    else:
        diag_l = L.diagonal()
        inv_diag = np.where(diag_l > 1e-30, 1.0 / diag_l, 1.0)
        M = splinalg.LinearOperator(L.shape, matvec=lambda x: inv_diag * x)
        phi_active, info = splinalg.cg(
            L, rhs_phi, rtol=cg_rtol, atol=0.0, maxiter=5000, M=M
        )
        if info != 0 or not np.all(np.isfinite(phi_active)):
            phi_active = splinalg.spsolve(L, rhs_phi)

    phi = np.zeros(active.shape, dtype=np.float64)
    phi[active] = phi_active
    return phi


def _subtract_interior_face_gradient(
    vx_f: np.ndarray,
    vy_f: np.ndarray,
    vz_f: np.ndarray,
    phi: np.ndarray,
    fx_mask: np.ndarray,
    fy_mask: np.ndarray,
    fz_mask: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Project interior fluid-fluid face velocities by subtracting grad(phi)."""
    nx, ny, nz = phi.shape
    if nx > 1:
        vx_f = np.where(fx_mask, vx_f - (phi[1:, :, :] - phi[:-1, :, :]), 0.0)
    if ny > 1:
        vy_f = np.where(fy_mask, vy_f - (phi[:, 1:, :] - phi[:, :-1, :]), 0.0)
    if nz > 1:
        vz_f = np.where(fz_mask, vz_f - (phi[:, :, 1:] - phi[:, :, :-1]), 0.0)
    return vx_f, vy_f, vz_f


def compute_conservative_face_velocities(
    volume: np.ndarray,
    velocity: Dict[str, np.ndarray],
    tol: float = 1e-10,
    direct_threshold: int = 2000,
) -> Dict[str, Any]:
    """
    Construct discretely mass-conserving face velocities on fluid voxels.

    Interpolates cell-centered (vx, vy, vz) onto interior fluid-fluid faces,
    enforces zero normal velocity across all fluid-solid interfaces and side
    walls, zeros out fluid pockets disconnected from inlet/outlet, and applies
    a fluid-only Poisson projection so discrete divergence vanishes at every
    fluid voxel.

    Args:
        volume: 3D boolean array (True=fluid, False=solid), shape (nx, ny, nz)
        velocity: Dictionary with 'vx', 'vy', 'vz' arrays of shape (nx, ny, nz)
        tol: Projection solver tolerance
        direct_threshold: Maximum active fluid voxel count routed to direct SuperLU solve

    Returns:
        Dictionary containing:
        - vx_f: (nx-1, ny, nz) face velocities in +x
        - vy_f: (nx, ny-1, nz) face velocities in +y
        - vz_f: (nx, ny, nz-1) face velocities in +z
        - vz_in: (nx, ny) inlet face velocities at z=0 (+z entering domain)
        - vz_out: (nx, ny) outlet face velocities at z=-1 (+z leaving domain)
        - max_divergence: Maximum discrete divergence norm after projection
    """
    fluid = np.asarray(volume, dtype=bool)
    nx, ny, nz = fluid.shape

    vx = np.asarray(velocity["vx"], dtype=np.float64)
    vy = np.asarray(velocity["vy"], dtype=np.float64)
    vz = np.asarray(velocity["vz"], dtype=np.float64)

    # Keep only fluid components connected to inlet (z=0) or outlet (z=-1)
    active, _, _, fx_mask, fy_mask, fz_mask, in_mask, out_mask = (
        _extract_active_fluid_masks(fluid, require_through_flow=False)
    )

    # Interior fluid-fluid face interpolated velocities
    vx_f = (
        np.where(fx_mask, 0.5 * (vx[:-1, :, :] + vx[1:, :, :]), 0.0)
        if nx > 1
        else np.zeros((0, ny, nz))
    )
    vy_f = (
        np.where(fy_mask, 0.5 * (vy[:, :-1, :] + vy[:, 1:, :]), 0.0)
        if ny > 1
        else np.zeros((nx, 0, nz))
    )
    vz_f = (
        np.where(fz_mask, 0.5 * (vz[:, :, :-1] + vz[:, :, 1:]), 0.0)
        if nz > 1
        else np.zeros((nx, ny, 0))
    )

    vz_in = np.where(in_mask, vz[:, :, 0], 0.0)
    vz_out = np.where(out_mask, vz[:, :, -1], 0.0)

    div0 = _compute_face_divergence(vx_f, vy_f, vz_f, vz_in, vz_out, (nx, ny, nz))
    n_active = int(np.sum(active))

    if n_active > 0 and float(np.max(np.abs(div0[active]))) > 1e-12:
        active_id, row_parts, col_parts, val_parts, diag = (
            _build_interior_graph_laplacian_triplets(active, fx_mask, fy_mask, fz_mask)
        )

        # Inlet and outlet ghost Dirichlet phi=0 contributions
        if np.any(in_mask):
            np.add.at(diag, active_id[:, :, 0][in_mask], 1.0)
        if np.any(out_mask):
            np.add.at(diag, active_id[:, :, -1][out_mask], 1.0)

        all_u = np.arange(n_active, dtype=np.int64)
        row_parts.append(all_u)
        col_parts.append(all_u)
        val_parts.append(diag)

        L = sparse.coo_matrix(
            (
                np.concatenate(val_parts),
                (np.concatenate(row_parts), np.concatenate(col_parts)),
            ),
            shape=(n_active, n_active),
        ).tocsr()
        rhs_phi = -div0[active]

        phi = _solve_projection_poisson(
            L, rhs_phi, active, direct_threshold=direct_threshold, cg_rtol=tol
        )

        # Project face velocities: v' = v - grad(phi)
        vx_f, vy_f, vz_f = _subtract_interior_face_gradient(
            vx_f, vy_f, vz_f, phi, fx_mask, fy_mask, fz_mask
        )
        vz_in = np.where(in_mask, vz_in - phi[:, :, 0], 0.0)
        vz_out = np.where(out_mask, vz_out + phi[:, :, -1], 0.0)

    div_after = _compute_face_divergence(vx_f, vy_f, vz_f, vz_in, vz_out, (nx, ny, nz))
    max_div = float(np.max(np.abs(div_after[active]))) if n_active > 0 else 0.0
    v_scale = _compute_face_velocity_scale(vx_f, vy_f, vz_f, vz_in, vz_out)
    rel_div = max_div / v_scale if v_scale > 0.0 else 0.0

    return {
        "vx_f": vx_f,
        "vy_f": vy_f,
        "vz_f": vz_f,
        "vz_in": vz_in,
        "vz_out": vz_out,
        "active_fluid": active,
        "max_divergence": max_div,
        "relative_divergence": rel_div,
    }


def _solve_neumann_interior_cleanup(
    div0: np.ndarray,
    active: np.ndarray,
    labeled: np.ndarray,
    through_labels: set,
    fx_mask: np.ndarray,
    fy_mask: np.ndarray,
    fz_mask: np.ndarray,
    tol: float = DEFAULT_PROJECTION_TOL,
    direct_threshold: int = 2000,
    cg_rtol: Optional[float] = None,
) -> np.ndarray:
    """Solve a pure-Neumann fluid-only Poisson system to clean interior divergence residuals.

    Preserves inlet (vz_in) and outlet (vz_out) boundary fluxes identically by
    updating only interior fluid-fluid faces. One node per through-flow component
    is symmetrically pinned to zero so the graph Laplacian is strictly SPD.

    When ``cg_rtol`` is not explicitly provided, adapts the CG relative residual
    tolerance to the required reduction ratio ``tol / (sqrt(n_active) * ||rhs||_2)``
    (clamped to ``[1e-12, 1e-2]``) so both non-pinned cells and the pinned
    reference cell satisfy ``max_div <= tol`` without over-solving to ``1e-12``.
    """
    n_active = int(np.sum(active))
    active_id, row_parts, col_parts, val_parts, diag = (
        _build_interior_graph_laplacian_triplets(active, fx_mask, fy_mask, fz_mask)
    )

    pin_ids = np.array(
        [int(active_id[labeled == lbl][0]) for lbl in sorted(through_labels)],
        dtype=np.int64,
    )

    all_u = np.arange(n_active, dtype=np.int64)
    row_parts.append(all_u)
    col_parts.append(all_u)
    val_parts.append(diag)

    rows = np.concatenate(row_parts)
    cols = np.concatenate(col_parts)
    vals = np.concatenate(val_parts)

    # Symmetrically pin one reference voxel per connected component to phi = 0
    is_pin = np.isin(rows, pin_ids) | np.isin(cols, pin_ids)
    rows = np.concatenate([rows[~is_pin], pin_ids])
    cols = np.concatenate([cols[~is_pin], pin_ids])
    vals = np.concatenate([vals[~is_pin], np.ones(len(pin_ids), dtype=np.float64)])

    L = sparse.coo_matrix((vals, (rows, cols)), shape=(n_active, n_active)).tocsr()
    rhs_phi = -div0[active]
    rhs_phi[pin_ids] = 0.0

    if cg_rtol is None:
        rhs_norm = float(np.linalg.norm(rhs_phi))
        if rhs_norm > 0.0 and tol > 0.0:
            # By Cauchy-Schwarz, |div_pin| = |sum r_i| <= sqrt(n_active) * ||r||_2
            # <= sqrt(n_active) * cg_rtol * rhs_norm <= tol.
            cg_rtol = float(
                np.clip(tol / (math.sqrt(n_active) * rhs_norm), 1e-12, 1e-2)
            )
        else:
            cg_rtol = 1e-12

    return _solve_projection_poisson(
        L, rhs_phi, active, direct_threshold=direct_threshold, cg_rtol=cg_rtol
    )


def resolve_face_velocities(
    volume: np.ndarray,
    velocity: Dict[str, np.ndarray],
    tol: Optional[float] = None,
    direct_threshold: int = 2000,
    rel_tol: Optional[float] = DEFAULT_STAGGERED_REL_TOL,
) -> Dict[str, Any]:
    """
    Resolve discretely mass-conserving face velocities for Stage 5 advection.

    When exact Stage 4 staggered Darcy face arrays (``vx_f``, ``vy_f``,
    ``vz_f``, ``vz_in``, ``vz_out``) are supplied in ``velocity``, consumes
    them directly: masks solid-fluid faces and disconnected fluid pockets,
    balances per-component inlet/outlet fluxes, validates scale-normalized
    discrete divergence, and applies a flux-preserving pure-Neumann interior
    residual cleanup only when ``max_divergence`` exceeds ``rel_tol * v_scale``
    or an explicit strict absolute ``tol`` (never altering inlet/outlet flux
    signs or total flow rate).

    When staggered face arrays are absent (legacy cell-centered
    ``{'vx', 'vy', 'vz'}`` dictionaries), logs a warning and falls back
    cleanly to ``compute_conservative_face_velocities``.
    """
    if tol is not None and (not math.isfinite(tol) or tol < 0.0):
        raise ValueError(f"tol must be finite and non-negative, got {tol!r}.")
    if rel_tol is not None and (not math.isfinite(rel_tol) or rel_tol < 0.0):
        raise ValueError(f"rel_tol must be finite and non-negative, got {rel_tol!r}.")

    fallback_tol = float(tol) if tol is not None else DEFAULT_PROJECTION_TOL
    fluid = np.asarray(volume, dtype=bool)
    nx, ny, nz = fluid.shape

    has_staggered = all(
        (key in velocity and velocity[key] is not None)
        for key in STAGGERED_FACE_VELOCITY_KEYS
    )
    if not has_staggered:
        present = [
            k
            for k in STAGGERED_FACE_VELOCITY_KEYS
            if k in velocity and velocity[k] is not None
        ]
        if present:
            logger.warning(
                "Incomplete staggered face velocity arrays (present=%s, expected=%s); "
                "falling back to compute_conservative_face_velocities.",
                present,
                list(STAGGERED_FACE_VELOCITY_KEYS),
            )
        else:
            logger.warning(
                "Staggered Darcy face velocity arrays (%s) not provided in velocity dict; "
                "falling back to compute_conservative_face_velocities.",
                ", ".join(STAGGERED_FACE_VELOCITY_KEYS),
            )
        return compute_conservative_face_velocities(
            fluid, velocity, tol=fallback_tol, direct_threshold=direct_threshold
        )

    expected_shapes = {
        "vx_f": (max(nx - 1, 0), ny, nz),
        "vy_f": (nx, max(ny - 1, 0), nz),
        "vz_f": (nx, ny, max(nz - 1, 0)),
        "vz_in": (nx, ny),
        "vz_out": (nx, ny),
    }
    copied: Dict[str, np.ndarray] = {}
    for key, exp_shape in expected_shapes.items():
        arr = np.array(velocity[key], dtype=np.float64, copy=True)
        if arr.shape != exp_shape:
            raise ValueError(
                f"Staggered face velocity '{key}' has shape {arr.shape}, "
                f"expected {exp_shape} for volume shape {(nx, ny, nz)}."
            )
        if not np.all(np.isfinite(arr)):
            raise ValueError(
                f"Staggered face velocity '{key}' contains non-finite values."
            )
        copied[key] = arr

    # Keep only 6-connected fluid components connecting inlet (z=0) to outlet (z=-1)
    active, labeled, through_labels, fx_mask, fy_mask, fz_mask, in_mask, out_mask = (
        _extract_active_fluid_masks(fluid, require_through_flow=True)
    )

    # Enforce zero normal velocity on all solid-fluid faces and disconnected pockets
    vx_f = np.where(fx_mask, copied["vx_f"], 0.0) if nx > 1 else copied["vx_f"]
    vy_f = np.where(fy_mask, copied["vy_f"], 0.0) if ny > 1 else copied["vy_f"]
    vz_f = np.where(fz_mask, copied["vz_f"], 0.0) if nz > 1 else copied["vz_f"]
    vz_in = np.where(in_mask, copied["vz_in"], 0.0)
    vz_out = np.where(out_mask, copied["vz_out"], 0.0)

    n_active = int(np.sum(active))
    div_pre = _compute_face_divergence(vx_f, vy_f, vz_f, vz_in, vz_out, (nx, ny, nz))
    pre_max_div = float(np.max(np.abs(div_pre[active]))) if n_active > 0 else 0.0
    v_scale = _compute_face_velocity_scale(vx_f, vy_f, vz_f, vz_in, vz_out)

    # Determine effective divergence trigger threshold:
    # trigger cleanup if max_div exceeds rel_tol * v_scale OR explicit strict tol.
    if tol is not None and rel_tol is not None:
        target_div = (
            min(float(tol), float(rel_tol) * v_scale) if v_scale > 0.0 else float(tol)
        )
    elif tol is not None:
        target_div = float(tol)
    elif rel_tol is not None:
        target_div = float(rel_tol) * v_scale if v_scale > 0.0 else 0.0
    else:
        target_div = DEFAULT_PROJECTION_TOL

    # Keep per-component inlet/outlet flux balancing active whenever component fluxes
    # differ, preserving Q5 / Q4 == 1.0 and non-negative inlet velocities even when
    # Neumann interior cleanup is bypassed.
    balanced = False
    if n_active > 0:
        compatible = True
        for lbl in through_labels:
            c_in = labeled[:, :, 0] == lbl
            c_out = labeled[:, :, -1] == lbl
            q_in_c = float(np.sum(vz_in[c_in]))
            q_out_c = float(np.sum(vz_out[c_out]))
            if abs(q_in_c - q_out_c) <= 1e-15 * max(1.0, abs(q_out_c)):
                continue
            if (q_in_c > 0.0 and q_out_c > 0.0) or (q_in_c < 0.0 and q_out_c < 0.0):
                vz_in[c_in] *= q_out_c / q_in_c
                balanced = True
            else:
                compatible = False
                break

        if not compatible:
            logger.warning(
                "Supplied staggered face velocities have incompatible inlet/outlet "
                "component fluxes (max_div=%.3e); falling back to "
                "compute_conservative_face_velocities.",
                pre_max_div,
            )
            return compute_conservative_face_velocities(
                fluid, velocity, tol=fallback_tol, direct_threshold=direct_threshold
            )

    if balanced:
        div0 = _compute_face_divergence(vx_f, vy_f, vz_f, vz_in, vz_out, (nx, ny, nz))
        max_div = float(np.max(np.abs(div0[active])))
        v_scale = _compute_face_velocity_scale(vx_f, vy_f, vz_f, vz_in, vz_out)
    else:
        div0 = div_pre
        max_div = pre_max_div

    rel_div = max_div / v_scale if v_scale > 0.0 else 0.0

    # In default relative-threshold mode (tol is None), trigger cleanup from the
    # pre-balance Stage 4 staggered divergence so tiny global inlet-plane rescaling
    # (~1e-4) does not spuriously trigger a full 3D Neumann CG solve.
    # When an explicit strict absolute tol is supplied, also enforce post-balance max_div <= target_div.
    needs_cleanup = n_active > 0 and (
        pre_max_div > target_div or (tol is not None and max_div > target_div)
    )

    if needs_cleanup:
        phi = _solve_neumann_interior_cleanup(
            div0=div0,
            active=active,
            labeled=labeled,
            through_labels=through_labels,
            fx_mask=fx_mask,
            fy_mask=fy_mask,
            fz_mask=fz_mask,
            tol=target_div,
            direct_threshold=direct_threshold,
        )
        vx_f, vy_f, vz_f = _subtract_interior_face_gradient(
            vx_f, vy_f, vz_f, phi, fx_mask, fy_mask, fz_mask
        )

        div_after = _compute_face_divergence(
            vx_f, vy_f, vz_f, vz_in, vz_out, (nx, ny, nz)
        )
        max_div = float(np.max(np.abs(div_after[active])))
        v_scale = _compute_face_velocity_scale(vx_f, vy_f, vz_f, vz_in, vz_out)
        rel_div = max_div / v_scale if v_scale > 0.0 else 0.0

    return {
        "vx_f": vx_f,
        "vy_f": vy_f,
        "vz_f": vz_f,
        "vz_in": vz_in,
        "vz_out": vz_out,
        "active_fluid": active,
        "max_divergence": max_div,
        "relative_divergence": rel_div,
    }


def _get_heated_face_slice(
    shape: Tuple[int, int, int], heated_face: str
) -> Tuple[Tuple[Any, Any, Any], Tuple[int, int]]:
    """Return 3D numpy slice and 2D face shape for the heated wall."""
    nx, ny, nz = shape
    if heated_face == "x_min":
        return (0, slice(None), slice(None)), (ny, nz)
    if heated_face == "x_max":
        return (nx - 1, slice(None), slice(None)), (ny, nz)
    if heated_face == "y_min":
        return (slice(None), 0, slice(None)), (nx, nz)
    if heated_face == "y_max":
        return (slice(None), ny - 1, slice(None)), (nx, nz)
    raise ValueError(
        f"Unsupported heated_face: {heated_face}. Expected x_min, x_max, y_min, or y_max."
    )


def _get_heated_face_normal_axis(heated_face: str) -> int:
    """Return the array axis normal to heated_face."""
    if heated_face in ("x_min", "x_max"):
        return 0
    if heated_face in ("y_min", "y_max"):
        return 1
    raise ValueError(
        f"Unsupported heated_face: {heated_face}. Expected x_min, x_max, y_min, or y_max."
    )


def count_existing_solid_baseplate_voxels(
    volume: np.ndarray,
    heated_face: str = "x_min",
) -> int:
    """Count consecutive fully-solid voxel layers starting from heated_face."""
    fluid = np.asarray(volume, dtype=bool)
    nx, ny, _ = fluid.shape
    count = 0
    if heated_face == "x_min":
        for i in range(nx):
            if np.any(fluid[i, :, :]):
                break
            count += 1
        return count
    if heated_face == "x_max":
        for i in range(nx - 1, -1, -1):
            if np.any(fluid[i, :, :]):
                break
            count += 1
        return count
    if heated_face == "y_min":
        for j in range(ny):
            if np.any(fluid[:, j, :]):
                break
            count += 1
        return count
    if heated_face == "y_max":
        for j in range(ny - 1, -1, -1):
            if np.any(fluid[:, j, :]):
                break
            count += 1
        return count
    raise ValueError(
        f"Unsupported heated_face: {heated_face}. Expected x_min, x_max, y_min, or y_max."
    )


def compute_baseplate_envelope_metadata(
    volume_shape: Tuple[int, int, int],
    voxel_size_mm: float,
    heated_face: str,
    existing_baseplate_voxels: int,
    baseplate_voxels_prepended: int,
) -> Dict[str, Any]:
    """Compute standardized Stage 5 baseplate and package-height envelope metadata."""
    normal_axis = _get_heated_face_normal_axis(heated_face)
    dx_mm = float(voxel_size_mm)
    total_bp_voxels = int(existing_baseplate_voxels) + int(baseplate_voxels_prepended)
    total_bp_mm = float(total_bp_voxels * dx_mm)
    total_height_mm = float(volume_shape[normal_axis] * dx_mm)
    if baseplate_voxels_prepended > 0:
        envelope_mode = "external_prepended"
    elif existing_baseplate_voxels > 0:
        envelope_mode = "internal_carved"
    else:
        envelope_mode = "uncarved_no_baseplate"
    return {
        "existing_baseplate_voxels": int(existing_baseplate_voxels),
        "baseplate_voxels_prepended": int(baseplate_voxels_prepended),
        "baseplate_thickness_mm": float(int(baseplate_voxels_prepended) * dx_mm),
        "total_baseplate_thickness_mm": total_bp_mm,
        "total_package_height_mm": total_height_mm,
        "envelope_mode": envelope_mode,
    }


def compute_heated_face_fluid_fraction(
    volume: np.ndarray,
    heated_face: str = "x_min",
) -> float:
    """Compute the fraction of fluid voxels exposed on the configured heated_face."""
    fluid = np.asarray(volume, dtype=bool)
    face_slice, _ = _get_heated_face_slice(fluid.shape, heated_face)
    return float(np.mean(fluid[face_slice]))


def _format_non_physical_boundary_warning(
    heated_face: str,
    heated_face_fluid_frac: float,
) -> str:
    """Format a standardized warning tag for legacy fluid-on-heated-face runs."""
    return (
        f"NON_PHYSICAL_HEATED_FACE_FLUID_EXPOSURE: allow_fluid_on_heated_face=True "
        f"with heated_face='{heated_face}' and heated_face_fluid_frac={heated_face_fluid_frac:.4f}"
    )


def validate_heated_face_solid(
    volume: np.ndarray,
    boundary_conditions: Optional[Dict[str, Any]] = None,
) -> Tuple[float, bool]:
    """Validate that heated_face contains no fluid voxels unless explicitly opted in.

    Args:
        volume: 3D array (True/nonzero=fluid, False/0=solid)
        boundary_conditions: Optional BC dictionary

    Returns:
        (heated_face_fluid_frac, allow_fluid_on_heated_face)

    Raises:
        ValueError: If heated_face_fluid_frac > 0 and allow_fluid_on_heated_face is False.
    """
    bc = boundary_conditions or {}
    heated_face = bc.get("heated_face", "x_min")
    allow_fluid = bool(bc.get("allow_fluid_on_heated_face", False))
    fluid_frac = compute_heated_face_fluid_fraction(volume, heated_face)

    if fluid_frac > 0.0 and not allow_fluid:
        raise ValueError(
            f"Fluid voxels detected on heated_face='{heated_face}' "
            f"(heated_face_fluid_frac={fluid_frac:.4f}). "
            f"Injecting heat flux directly into fluid voxels bypasses solid-fluid convective "
            f"resistance and produces non-physical temperatures. "
            f"Remediation: prepend a solid baseplate by setting 'baseplate_voxels' "
            f"(e.g., baseplate_voxels=2) or 'baseplate_thickness_mm' (e.g., 1.0) in "
            f"boundary_conditions, provide a volume with a solid layer on '{heated_face}', "
            f"or explicitly opt in to legacy zero-baseplate behavior with "
            f"boundary_conditions['allow_fluid_on_heated_face'] = True."
        )
    return fluid_frac, allow_fluid


def resolve_baseplate_voxels(
    boundary_conditions: Optional[Dict[str, Any]],
    voxel_size_mm: float,
) -> int:
    """Resolve the number of solid baseplate voxel layers to prepend from BCs.

    Supports ``baseplate_voxels`` (integer >= 0) and/or ``baseplate_thickness_mm``
    (finite float >= 0). Raises ``ValueError`` on invalid or conflicting values.
    """
    bc = boundary_conditions or {}
    bp_voxels_raw = bc.get("baseplate_voxels")
    bp_mm_raw = bc.get("baseplate_thickness_mm")

    if voxel_size_mm is None or isinstance(voxel_size_mm, (bool, np.bool_)):
        raise ValueError(
            f"voxel_size_mm must be a positive finite number, got {voxel_size_mm!r}"
        )
    dx_mm = float(voxel_size_mm)
    if not math.isfinite(dx_mm) or dx_mm <= 0.0:
        raise ValueError(
            f"voxel_size_mm must be a positive finite number, got {voxel_size_mm!r}"
        )

    resolved_from_voxels: Optional[int] = None
    if bp_voxels_raw is not None:
        if isinstance(bp_voxels_raw, (bool, np.bool_)):
            raise ValueError(
                f"baseplate_voxels must be a non-negative integer, got {bp_voxels_raw!r}"
            )
        if isinstance(bp_voxels_raw, (int, np.integer)):
            resolved_from_voxels = int(bp_voxels_raw)
        elif (
            isinstance(bp_voxels_raw, (float, np.floating))
            and math.isfinite(float(bp_voxels_raw))
            and float(bp_voxels_raw).is_integer()
        ):
            resolved_from_voxels = int(bp_voxels_raw)
        else:
            raise ValueError(
                f"baseplate_voxels must be a non-negative integer, got {bp_voxels_raw!r}"
            )
        if resolved_from_voxels < 0:
            raise ValueError(
                f"baseplate_voxels must be >= 0, got {resolved_from_voxels}"
            )

    resolved_from_mm: Optional[int] = None
    if bp_mm_raw is not None:
        if isinstance(bp_mm_raw, (bool, np.bool_)):
            raise ValueError(
                f"baseplate_thickness_mm must be a non-negative finite number, got {bp_mm_raw!r}"
            )
        try:
            thickness_mm = float(bp_mm_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"baseplate_thickness_mm must be a non-negative finite number, got {bp_mm_raw!r}"
            ) from exc
        if not math.isfinite(thickness_mm) or thickness_mm < 0.0:
            raise ValueError(
                f"baseplate_thickness_mm must be finite and >= 0, got {bp_mm_raw!r}"
            )
        if thickness_mm == 0.0:
            resolved_from_mm = 0
        else:
            resolved_from_mm = max(1, int(round(thickness_mm / dx_mm)))

    if resolved_from_voxels is not None and resolved_from_mm is not None:
        if resolved_from_voxels != resolved_from_mm:
            raise ValueError(
                f"Conflicting baseplate specification: baseplate_voxels={resolved_from_voxels} "
                f"vs baseplate_thickness_mm={bp_mm_raw} (resolves to {resolved_from_mm} voxels "
                f"at voxel_size_mm={dx_mm})."
            )
        return resolved_from_voxels
    if resolved_from_voxels is not None:
        return resolved_from_voxels
    if resolved_from_mm is not None:
        return resolved_from_mm
    return 0


def _get_baseplate_pad_width(
    heated_face: str,
    baseplate_voxels: int,
) -> Tuple[Tuple[int, int], Tuple[int, int], Tuple[int, int]]:
    """Return 3D numpy pad_width tuple for prepending solid layers on heated_face."""
    if heated_face == "x_min":
        return ((baseplate_voxels, 0), (0, 0), (0, 0))
    if heated_face == "x_max":
        return ((0, baseplate_voxels), (0, 0), (0, 0))
    if heated_face == "y_min":
        return ((0, 0), (baseplate_voxels, 0), (0, 0))
    if heated_face == "y_max":
        return ((0, 0), (0, baseplate_voxels), (0, 0))
    raise ValueError(
        f"Unsupported heated_face: {heated_face}. Expected x_min, x_max, y_min, or y_max."
    )


def prepend_solid_baseplate(
    volume: np.ndarray,
    voxel_size_mm: float,
    thermal_conductivity: np.ndarray,
    convective_coefficient: Optional[np.ndarray] = None,
    velocity: Optional[Dict[str, np.ndarray]] = None,
    boundary_conditions: Optional[Dict[str, Any]] = None,
    baseplate_voxels: Optional[int] = None,
) -> Tuple[
    np.ndarray,
    np.ndarray,
    Optional[np.ndarray],
    Optional[Dict[str, np.ndarray]],
    int,
    float,
]:
    """Prepend uniform solid baseplate voxel layers on the configured heated_face side.

    Does not mutate caller-owned numpy arrays or velocity dictionaries.

    Args:
        volume: 3D geometry array (True/nonzero=fluid, False/0=solid)
        voxel_size_mm: Physical voxel size in mm
        thermal_conductivity: 3D thermal conductivity field (W/m·K)
        convective_coefficient: Optional 3D convective coefficient field (W/m²·K)
        velocity: Optional Stage 4 velocity dict {'vx', 'vy', 'vz'}
        boundary_conditions: Optional BC dictionary
        baseplate_voxels: Optional explicit voxel count override

    Returns:
        Tuple of:
        (volume_out, k_out, h_out, velocity_out, baseplate_voxels_prepended, baseplate_thickness_mm)
    """
    bc = boundary_conditions or {}
    heated_face = bc.get("heated_face", "x_min")
    if baseplate_voxels is None:
        n_bp = resolve_baseplate_voxels(bc, voxel_size_mm)
    else:
        n_bp = resolve_baseplate_voxels(
            {"baseplate_voxels": baseplate_voxels}, voxel_size_mm
        )

    if n_bp == 0:
        return volume, thermal_conductivity, convective_coefficient, velocity, 0, 0.0

    existing_bp = count_existing_solid_baseplate_voxels(volume, heated_face)
    if existing_bp > 0:
        existing_mm = float(existing_bp * float(voxel_size_mm))
        requested_mm = float(n_bp * float(voxel_size_mm))
        raise ValueError(
            f"Duplicate baseplate padding rejected on heated_face='{heated_face}': "
            f"volume already has {existing_bp} consecutive solid baseplate layer(s) "
            f"({existing_mm:.3f} mm at voxel_size_mm={float(voxel_size_mm):.4f} mm), "
            f"but caller requested {n_bp} additional prepended layer(s) ({requested_mm:.3f} mm). "
            f"Remove 'baseplate_voxels' / 'baseplate_thickness_mm' from boundary_conditions "
            f"to preserve the locked package height."
        )

    pad_width = _get_baseplate_pad_width(heated_face, n_bp)

    # Pad geometry with solid (False / 0), preserving caller dtype without mutation
    vol_arr = np.asarray(volume)
    solid_fill = False if vol_arr.dtype == np.bool_ else 0
    volume_padded = np.pad(
        vol_arr, pad_width, mode="constant", constant_values=solid_fill
    )

    # Pad thermal conductivity with k_solid_w_m_k
    k_arr = np.asarray(thermal_conductivity, dtype=np.float64)
    if "k_solid_w_m_k" in bc and bc["k_solid_w_m_k"] is not None:
        k_solid = float(bc["k_solid_w_m_k"])
    else:
        solid_mask = ~np.asarray(vol_arr, dtype=bool)
        k_solid = float(np.median(k_arr[solid_mask])) if np.any(solid_mask) else 200.0
    k_padded = np.pad(k_arr, pad_width, mode="constant", constant_values=k_solid)

    # Pad convective coefficient with 0.0
    h_padded: Optional[np.ndarray] = None
    if convective_coefficient is not None:
        h_arr = np.asarray(convective_coefficient, dtype=np.float64)
        h_padded = np.pad(h_arr, pad_width, mode="constant", constant_values=0.0)

    # Pad velocity components (cell-centered and optional staggered face arrays) with 0.0 into a new dictionary
    velocity_padded: Optional[Dict[str, np.ndarray]] = None
    if velocity is not None:
        velocity_padded = dict(velocity)
        for comp in ("vx", "vy", "vz", "vx_f", "vy_f", "vz_f"):
            if comp in velocity and velocity[comp] is not None:
                velocity_padded[comp] = np.pad(
                    np.asarray(velocity[comp], dtype=np.float64),
                    pad_width,
                    mode="constant",
                    constant_values=0.0,
                )
        pad_width_2d = (pad_width[0], pad_width[1])
        for comp in ("vz_in", "vz_out"):
            if comp in velocity and velocity[comp] is not None:
                velocity_padded[comp] = np.pad(
                    np.asarray(velocity[comp], dtype=np.float64),
                    pad_width_2d,
                    mode="constant",
                    constant_values=0.0,
                )

    thickness_mm = float(n_bp * float(voxel_size_mm))
    return volume_padded, k_padded, h_padded, velocity_padded, n_bp, thickness_mm


def _has_nonzero_flow(face_velocities: Optional[Dict[str, Any]]) -> bool:
    """Return True if conservative face velocities carry nonzero inlet/outlet flow."""
    if face_velocities is None:
        return False
    return bool(
        np.any(np.abs(face_velocities["vz_in"]) > 1e-15)
        or np.any(np.abs(face_velocities["vz_out"]) > 1e-15)
    )


def _should_use_direct_solver(solver_method: str, n: int) -> bool:
    """Return True if a linear system of size n should use a direct sparse solve."""
    return (solver_method == "direct") or (solver_method == "auto" and n <= 2000)


def _resolve_interfacial_area_scale(interfacial_area_scale: Optional[float]) -> float:
    """Validate and clamp interfacial_area_scale to (0.0, 1.0]."""
    if interfacial_area_scale is None:
        return 1.0
    if isinstance(interfacial_area_scale, (bool, np.bool_)):
        raise ValueError(
            f"interfacial_area_scale must be finite and in (0.0, 1.0], got {interfacial_area_scale!r}"
        )
    try:
        scale = float(interfacial_area_scale)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"interfacial_area_scale must be finite and in (0.0, 1.0], got {interfacial_area_scale!r}"
        ) from exc
    if not math.isfinite(scale) or scale <= 0.0:
        raise ValueError(
            f"interfacial_area_scale must be finite and in (0.0, 1.0], got {interfacial_area_scale!r}"
        )
    return float(min(scale, 1.0))


def build_thermal_operator(
    volume: np.ndarray,
    voxel_size_mm: float,
    thermal_conductivity: np.ndarray,
    convective_coefficient: Optional[np.ndarray] = None,
    boundary_conditions: Optional[Dict[str, Any]] = None,
    velocity: Optional[Dict[str, np.ndarray]] = None,
    face_velocities: Optional[Dict[str, Any]] = None,
    interfacial_area_scale: float = 1.0,
) -> Tuple[sparse.csr_matrix, np.ndarray]:
    """
    Build sparse linear operator for coupled 3D steady-state advection-conduction.

    Solves in conservative finite-volume form:
        -∇·(k ∇T) + ρ c_p ∇·(v T) = q'''

    where:
    - Solid-solid interfaces use harmonic-mean conduction k_s / dx^2
    - Fluid-fluid interfaces use fluid conduction k_f / dx^2 plus first-order
      upwind advection ρ c_p div(v T) on mass-conserving face velocities
    - Solid-fluid interfaces use series wall conduction + convective film
      U_sf = 1 / (dx / (2 k_s) + 1 / h_f), scaled by interfacial_area_scale in (0, 1]
    - Fluid inlet (z=0) enforces T = T_inlet via convective inflow (or Dirichlet
      anchor when velocity is absent/zero)
    - Fluid outlet (z=-1) enforces zero-gradient convective outflow
    - Heated face (default x=0, parallel to flow) applies Neumann heat flux

    Args:
        volume: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical voxel size in mm
        thermal_conductivity: Thermal conductivity field (W/m·K)
        convective_coefficient: Convective coefficient field (W/m²·K) or None
        boundary_conditions: BC dictionary
        velocity: Optional Stage 4 velocity vector field dict {'vx', 'vy', 'vz'}
        face_velocities: Optional precomputed conservative face velocities
        interfacial_area_scale: Global smooth-to-voxel area scaling factor in (0.0, 1.0]
            applied exclusively to solid-fluid convective face conductance

    Returns:
        (A, rhs) where A @ T_flat = rhs
        A: Sparse CSR matrix operator (C-order flat indexing)
        rhs: Right-hand side vector
    """
    area_scale = _resolve_interfacial_area_scale(interfacial_area_scale)
    fluid = np.asarray(volume, dtype=bool)
    nx, ny, nz = fluid.shape
    n = nx * ny * nz

    dx = voxel_size_mm / 1000.0
    inv_dx2 = 1.0 / (dx * dx)

    k_arr = np.asarray(thermal_conductivity, dtype=np.float64)
    h_arr = (
        np.asarray(convective_coefficient, dtype=np.float64)
        if convective_coefficient is not None
        else None
    )

    if boundary_conditions is None:
        boundary_conditions = {}

    from .boundary_conditions import resolve_bottom_heat_flux

    T_inlet = float(boundary_conditions.get("inlet_temperature_c", 25.0))
    heated_face = boundary_conditions.get("heated_face", "x_min")
    rho = float(boundary_conditions.get("rho_fluid_kg_m3", 1000.0))
    cp = float(boundary_conditions.get("cp_fluid_j_kg_k", 4180.0))

    # Validate heated face phase before operator assembly
    validate_heated_face_solid(fluid, boundary_conditions)

    # Resolve mass-conserving face velocities if velocity field is provided
    if face_velocities is None and velocity is not None:
        face_velocities = resolve_face_velocities(fluid, velocity)

    has_flow = _has_nonzero_flow(face_velocities)

    # C-order flat index grid
    indices = np.arange(n, dtype=np.int64).reshape((nx, ny, nz))

    row_parts = []
    col_parts = []
    val_parts = []
    diag = np.zeros(n, dtype=np.float64)
    rhs = np.zeros(n, dtype=np.float64)

    c_adv = (rho * cp) / dx

    def _add_axis_couplings(axis: int, v_face: Optional[np.ndarray]) -> None:
        if fluid.shape[axis] < 2:
            return
        sl_lo = [slice(None)] * 3
        sl_hi = [slice(None)] * 3
        sl_lo[axis] = slice(0, -1)
        sl_hi[axis] = slice(1, None)
        sl_lo_t = tuple(sl_lo)
        sl_hi_t = tuple(sl_hi)

        f_lo = fluid[sl_lo_t]
        f_hi = fluid[sl_hi_t]
        k_lo = k_arr[sl_lo_t]
        k_hi = k_arr[sl_hi_t]

        # Base harmonic-mean conduction conductance (W / (m^3 K))
        k_harm = (2.0 * k_lo * k_hi) / (k_lo + k_hi + 1e-30)
        G = k_harm * inv_dx2

        # Solid-fluid interface: series wall half-cell conduction + convective film
        if h_arr is not None:
            sf_lo_solid = (~f_lo) & f_hi
            sf_hi_solid = f_lo & (~f_hi)
            sf_mask = sf_lo_solid | sf_hi_solid
            if np.any(sf_mask):
                h_lo = h_arr[sl_lo_t]
                h_hi = h_arr[sl_hi_t]
                k_solid_face = np.where(sf_lo_solid, k_lo, k_hi)
                h_fluid_face = np.where(sf_lo_solid, h_hi, h_lo)
                valid_h = sf_mask & (h_fluid_face > 1e-12)
                if np.any(valid_h):
                    u_sf = 1.0 / (
                        dx / (2.0 * np.maximum(k_solid_face, 1e-12))
                        + 1.0 / np.maximum(h_fluid_face, 1e-12)
                    )
                    G = np.where(valid_h, (u_sf / dx) * area_scale, G)

        idx_lo = indices[sl_lo_t].ravel()
        idx_hi = indices[sl_hi_t].ravel()
        g_flat = G.ravel()

        # Symmetric conduction terms: diag += G, off-diag -= G
        coeff_lo_to_hi = -g_flat  # A[lo, hi]
        coeff_hi_to_lo = -g_flat  # A[hi, lo]
        diag_lo_add = g_flat.copy()
        diag_hi_add = g_flat.copy()

        # First-order upwind advection on fluid-fluid faces
        if has_flow and v_face is not None:
            vf_flat = v_face.ravel()
            v_pos = np.maximum(vf_flat, 0.0) * c_adv  # lo -> hi
            v_neg = np.maximum(-vf_flat, 0.0) * c_adv  # hi -> lo

            # Flow lo -> hi leaves lo (diag_lo += v_pos) and enters hi (A[hi, lo] -= v_pos)
            diag_lo_add += v_pos
            coeff_hi_to_lo = coeff_hi_to_lo - v_pos

            # Flow hi -> lo leaves hi (diag_hi += v_neg) and enters lo (A[lo, hi] -= v_neg)
            diag_hi_add += v_neg
            coeff_lo_to_hi = coeff_lo_to_hi - v_neg

        row_parts.extend([idx_lo, idx_hi])
        col_parts.extend([idx_hi, idx_lo])
        val_parts.extend([coeff_lo_to_hi, coeff_hi_to_lo])
        np.add.at(diag, idx_lo, diag_lo_add)
        np.add.at(diag, idx_hi, diag_hi_add)

    _add_axis_couplings(0, face_velocities["vx_f"] if has_flow else None)
    _add_axis_couplings(1, face_velocities["vy_f"] if has_flow else None)
    _add_axis_couplings(2, face_velocities["vz_f"] if has_flow else None)

    # Heated wall Neumann heat flux BC: q''' = q'' / dx added to RHS
    face_slice, face_shape = _get_heated_face_slice((nx, ny, nz), heated_face)
    q_map = resolve_bottom_heat_flux(boundary_conditions, face_shape)

    heated_idx = indices[face_slice].ravel()
    rhs[heated_idx] += (q_map / dx).ravel()

    # Inlet (z=0) and outlet (z=-1) fluid boundary conditions
    inlet_idx = indices[:, :, 0].ravel()
    outlet_idx = indices[:, :, -1].ravel()

    if has_flow:
        vz_in_flat = face_velocities["vz_in"].ravel()
        vz_out_flat = face_velocities["vz_out"].ravel()

        # Inlet face (z=0): convective inflow at T = T_inlet
        v_in_pos = np.maximum(vz_in_flat, 0.0) * c_adv
        v_in_neg = np.maximum(-vz_in_flat, 0.0) * c_adv
        rhs[inlet_idx] += v_in_pos * T_inlet
        diag[inlet_idx] += v_in_neg

        # Outlet face (z=-1): zero-gradient convective outflow
        v_out_pos = np.maximum(vz_out_flat, 0.0) * c_adv
        v_out_neg = np.maximum(-vz_out_flat, 0.0) * c_adv
        diag[outlet_idx] += v_out_pos
        rhs[outlet_idx] += v_out_neg * T_inlet

        # Assemble matrix
        all_idx = np.arange(n, dtype=np.int64)
        row_parts.append(all_idx)
        col_parts.append(all_idx)
        val_parts.append(diag)

        A = sparse.coo_matrix(
            (
                np.concatenate(val_parts),
                (np.concatenate(row_parts), np.concatenate(col_parts)),
            ),
            shape=(n, n),
        ).tocsr()
    else:
        # Pure conduction fallback (velocity=None or zero flow):
        # Enforce Dirichlet T = T_inlet on fluid inlet voxels so system is nonsingular
        inlet_fluid = fluid[:, :, 0].ravel()
        dirichlet_mask = np.zeros(n, dtype=bool)
        if np.any(inlet_fluid):
            dirichlet_mask[inlet_idx[inlet_fluid]] = True
        else:
            dirichlet_mask[inlet_idx] = True

        all_idx = np.arange(n, dtype=np.int64)
        row_parts.append(all_idx)
        col_parts.append(all_idx)
        val_parts.append(diag)

        rows = np.concatenate(row_parts)
        cols = np.concatenate(col_parts)
        vals = np.concatenate(val_parts)

        # Zero out Dirichlet rows and replace with identity
        keep = ~dirichlet_mask[rows]
        d_idx = np.where(dirichlet_mask)[0]
        rows = np.concatenate([rows[keep], d_idx])
        cols = np.concatenate([cols[keep], d_idx])
        vals = np.concatenate([vals[keep], np.ones(len(d_idx), dtype=np.float64)])
        rhs[d_idx] = T_inlet

        A = sparse.coo_matrix((vals, (rows, cols)), shape=(n, n)).tocsr()
    return A, rhs


def _build_preconditioner(
    A: sparse.csr_matrix,
) -> Tuple[Tuple[np.ndarray, sparse.csr_matrix], str]:
    """Build a left-scaled CSR diagonal Jacobi representation for A."""
    diag = np.asarray(A.diagonal(), dtype=np.float64)
    inv_diag = np.divide(
        1.0, diag, out=np.ones_like(diag, dtype=np.float64), where=np.abs(diag) > 1e-30
    )
    A_scaled = sparse.diags(inv_diag, format="csr") @ A
    return (inv_diag, A_scaled), "jacobi"


def _build_spilu_preconditioner(
    A: sparse.csr_matrix,
    thread_safe: bool = False,
) -> Optional[splinalg.LinearOperator]:
    """Build a lazy incomplete LU (spilu) preconditioner, returning None on failure."""
    try:
        ilu = splinalg.spilu(A.tocsc(), drop_tol=1e-3, fill_factor=10)
        if thread_safe:
            solve_lock = threading.Lock()

            def _locked_solve(v: np.ndarray) -> np.ndarray:
                with solve_lock:
                    return ilu.solve(v)

            matvec = _locked_solve
        else:
            matvec = ilu.solve
        return splinalg.LinearOperator(A.shape, matvec=matvec, dtype=A.dtype)
    except (RuntimeError, ValueError, MemoryError, np.linalg.LinAlgError):
        return None


def _solve_linear_system(
    A: sparse.csr_matrix,
    rhs: np.ndarray,
    x0: np.ndarray,
    solver_method: str = "auto",
    tol: float = 1e-6,
    max_iter: int = 2000,
    preconditioner: Optional[Tuple[Any, str]] = None,
    ilu_cache: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, bool, str, int]:
    """
    Solve A @ x = rhs using direct spsolve for small grids (n <= 2000) or
    explicit 'direct' mode, and left-scaled CSR Jacobi BiCGSTAB/GMRES with
    lazy incomplete LU (spilu) and direct spsolve fallbacks for larger grids.
    """
    n = A.shape[0]
    use_direct = _should_use_direct_solver(solver_method, n)

    if use_direct:
        x = splinalg.spsolve(A, rhs)
        ok = bool(np.all(np.isfinite(x)))
        return x, ok, "direct_sparse", 1

    def _try_krylov(
        mat: sparse.csr_matrix,
        b: np.ndarray,
        M: Optional[splinalg.LinearOperator],
        precond_name: str,
    ) -> Optional[Tuple[np.ndarray, bool, str, int]]:
        iter_count = [0]

        def _cb(_arg):
            iter_count[0] += 1

        if solver_method in ("auto", "iterative", "bicgstab"):
            x, info = splinalg.bicgstab(
                mat, b, x0=x0, rtol=tol, atol=0.0, maxiter=max_iter, M=M, callback=_cb
            )
            if info == 0 and np.all(np.isfinite(x)):
                return x, True, f"bicgstab_{precond_name}", max(iter_count[0], 1)

        # Try GMRES (either explicitly requested or as fallback from BiCGSTAB)
        iter_count[0] = 0
        x, info = splinalg.gmres(
            mat,
            b,
            x0=x0,
            rtol=tol,
            atol=0.0,
            restart=50,
            maxiter=max_iter,
            M=M,
            callback=_cb,
            callback_type="pr_norm",
        )
        if info == 0 and np.all(np.isfinite(x)):
            return x, True, f"gmres_{precond_name}", max(iter_count[0], 1)

        return None

    ilu_lock = ilu_cache.get("lock") if ilu_cache is not None else None
    lock_ctx = ilu_lock if ilu_lock is not None else contextlib.nullcontext()
    primary_name_hint = preconditioner[1] if preconditioner is not None else "jacobi"

    # Fast path: reuse an already-populated cached spilu preconditioner before Tier 1 Jacobi
    if ilu_cache is not None and primary_name_hint != "spilu":
        with lock_ctx:
            cached_M_ilu = ilu_cache.get("M_ilu")
        if cached_M_ilu is not None:
            result = _try_krylov(A, rhs, cached_M_ilu, "spilu")
            if result is not None:
                return result
            x = splinalg.spsolve(A, rhs)
            ok = bool(np.all(np.isfinite(x)))
            return x, ok, "direct_sparse_fallback", 1

    # Tier 1: Primary preconditioner (reused if provided, else left-scaled CSR Jacobi)
    if preconditioner is not None:
        M_primary, primary_name = preconditioner
    else:
        M_primary, primary_name = _build_preconditioner(A)

    if isinstance(M_primary, tuple) and len(M_primary) == 2:
        inv_diag, A_scaled = M_primary
        result = _try_krylov(A_scaled, inv_diag * rhs, None, primary_name)
    else:
        result = _try_krylov(A, rhs, M_primary, primary_name)
    if result is not None:
        return result

    # Tier 2: Lazy incomplete LU (spilu) preconditioner fallback
    if primary_name != "spilu":
        if ilu_cache is not None:
            with lock_ctx:
                if "M_ilu" not in ilu_cache:
                    ilu_cache["M_ilu"] = _build_spilu_preconditioner(
                        A, thread_safe=ilu_lock is not None
                    )
                M_ilu = ilu_cache["M_ilu"]
        else:
            M_ilu = _build_spilu_preconditioner(A)

        if M_ilu is not None:
            result = _try_krylov(A, rhs, M_ilu, "spilu")
            if result is not None:
                return result

    # Tier 3: Final fallback to direct solve
    x = splinalg.spsolve(A, rhs)
    ok = bool(np.all(np.isfinite(x)))
    return x, ok, "direct_sparse_fallback", 1


def _prepare_thermal_solve_context(
    volume: np.ndarray,
    thermal_conductivity: np.ndarray,
    voxel_size_mm: float,
    boundary_conditions: Optional[Dict[str, Any]],
    convective_coefficient: Optional[np.ndarray] = None,
    solver_params: Optional[Dict[str, Any]] = None,
    velocity: Optional[Dict[str, np.ndarray]] = None,
    zero_flux_base: bool = False,
    interfacial_area_scale: float = 1.0,
) -> Dict[str, Any]:
    """Parse solver/BC defaults, apply baseplate prepending and validation, and assemble A, rhs."""
    area_scale = _resolve_interfacial_area_scale(interfacial_area_scale)
    params = solver_params if solver_params is not None else {}
    tol = float(params.get("tol", 1e-6))
    max_iter = int(params.get("max_iter", 2000))
    solver_method = params.get("method", "auto")

    if zero_flux_base:
        bc = dict(boundary_conditions or {})
        bc.pop("heat_flux_map_w_m2", None)
        bc.pop("heat_flux_map", None)
        bc["heat_flux_w_m2"] = 0.0
    else:
        bc = boundary_conditions if boundary_conditions is not None else {}

    T_inlet = float(bc.get("inlet_temperature_c", 25.0))
    heated_face = bc.get("heated_face", "x_min")

    existing_bp_voxels = count_existing_solid_baseplate_voxels(volume, heated_face)

    # Optionally prepend solid baseplate layers without mutating caller arrays
    volume_eff, k_eff, h_eff, velocity_eff, bp_voxels, bp_thickness_mm = (
        prepend_solid_baseplate(
            volume=volume,
            voxel_size_mm=voxel_size_mm,
            thermal_conductivity=thermal_conductivity,
            convective_coefficient=convective_coefficient,
            velocity=velocity,
            boundary_conditions=bc,
        )
    )
    envelope_meta = compute_baseplate_envelope_metadata(
        volume_shape=volume_eff.shape,
        voxel_size_mm=voxel_size_mm,
        heated_face=heated_face,
        existing_baseplate_voxels=existing_bp_voxels,
        baseplate_voxels_prepended=bp_voxels,
    )

    fluid = np.asarray(volume_eff, dtype=bool)
    heated_face_fluid_frac, allow_fluid = validate_heated_face_solid(fluid, bc)
    boundary_warning = (
        _format_non_physical_boundary_warning(heated_face, heated_face_fluid_frac)
        if (allow_fluid and heated_face_fluid_frac > 0.0)
        else None
    )

    operator_start_time = time.time()

    face_velocities = None
    if velocity_eff is not None:
        face_velocities = resolve_face_velocities(fluid, velocity_eff)

    A, rhs = build_thermal_operator(
        fluid,
        voxel_size_mm,
        k_eff,
        h_eff,
        bc,
        velocity=velocity_eff,
        face_velocities=face_velocities,
        interfacial_area_scale=area_scale,
    )

    return {
        "fluid": fluid,
        "tol": tol,
        "max_iter": max_iter,
        "solver_method": solver_method,
        "T_inlet": T_inlet,
        "heated_face": heated_face,
        "face_velocities": face_velocities,
        "A": A,
        "rhs": rhs,
        "heated_face_fluid_frac": heated_face_fluid_frac,
        "existing_baseplate_voxels": envelope_meta["existing_baseplate_voxels"],
        "baseplate_voxels_prepended": bp_voxels,
        "baseplate_thickness_mm": bp_thickness_mm,
        "total_baseplate_thickness_mm": envelope_meta["total_baseplate_thickness_mm"],
        "total_package_height_mm": envelope_meta["total_package_height_mm"],
        "envelope_mode": envelope_meta["envelope_mode"],
        "allow_fluid_on_heated_face": allow_fluid,
        "boundary_warning": boundary_warning,
        "interfacial_area_scale": area_scale,
        "operator_start_time": operator_start_time,
    }


def _build_thermal_result(
    ctx: Dict[str, Any],
    temperature: np.ndarray,
    converged: bool,
    solve_time_s: float,
    residual: float,
    solver: str,
    iterations: Optional[int] = None,
) -> Dict[str, Any]:
    """Assemble the standardized Stage 5 thermal solve result dictionary."""
    A = ctx["A"]
    result: Dict[str, Any] = {
        "temperature": temperature,
        "converged": converged,
        "solve_time_s": solve_time_s,
        "residual": residual,
        "solver": solver,
    }
    if iterations is not None:
        result["iterations"] = iterations
    result.update(
        {
            "face_velocities": ctx["face_velocities"],
            "matrix_shape": A.shape,
            "matrix_nnz": A.nnz,
            "heated_face_fluid_frac": ctx["heated_face_fluid_frac"],
            "existing_baseplate_voxels": ctx["existing_baseplate_voxels"],
            "baseplate_voxels_prepended": ctx["baseplate_voxels_prepended"],
            "baseplate_thickness_mm": ctx["baseplate_thickness_mm"],
            "total_baseplate_thickness_mm": ctx["total_baseplate_thickness_mm"],
            "total_package_height_mm": ctx["total_package_height_mm"],
            "envelope_mode": ctx["envelope_mode"],
            "allow_fluid_on_heated_face": ctx["allow_fluid_on_heated_face"],
            "boundary_warning": ctx["boundary_warning"],
            "interfacial_area_scale": ctx["interfacial_area_scale"],
        }
    )
    return result


def solve_thermal_field(
    volume: np.ndarray,
    thermal_conductivity: np.ndarray,
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any],
    convective_coefficient: Optional[np.ndarray] = None,
    solver_params: Optional[Dict[str, Any]] = None,
    velocity: Optional[Dict[str, np.ndarray]] = None,
    interfacial_area_scale: float = 1.0,
) -> Dict[str, Any]:
    """
    Solve steady-state coupled 3D advection-conduction thermal field.

    Args:
        volume: Boolean array (True=fluid, False=solid)
        thermal_conductivity: Thermal conductivity field (W/m·K)
        voxel_size_mm: Physical voxel size in mm
        boundary_conditions: BC dictionary
        convective_coefficient: Convective coefficient field (W/m²·K) or None
        solver_params: Solver parameters (tol, max_iter, method: 'auto'|'direct'|'bicgstab'|'gmres')
        velocity: Optional Stage 4 velocity vector field dict {'vx', 'vy', 'vz'}
        interfacial_area_scale: Global smooth-to-voxel area scaling factor in (0.0, 1.0]

    Returns:
        Dictionary with:
        - temperature: Temperature field (°C)
        - converged: Boolean convergence flag
        - solve_time_s: Solution time
        - residual: Final residual norm
        - solver: Solver method used
        - iterations: Iteration count
        - face_velocities: Conservative face velocity dict (or None)
        - interfacial_area_scale: Applied smooth-to-voxel area scaling factor
    """
    ctx = _prepare_thermal_solve_context(
        volume=volume,
        thermal_conductivity=thermal_conductivity,
        voxel_size_mm=voxel_size_mm,
        boundary_conditions=boundary_conditions,
        convective_coefficient=convective_coefficient,
        solver_params=solver_params,
        velocity=velocity,
        zero_flux_base=False,
        interfacial_area_scale=interfacial_area_scale,
    )
    fluid = ctx["fluid"]
    A = ctx["A"]
    rhs = ctx["rhs"]

    # Solve linear system
    x0 = np.full(fluid.size, ctx["T_inlet"], dtype=np.float64)
    try:
        T_flat, converged, used_solver, iterations = _solve_linear_system(
            A,
            rhs,
            x0,
            solver_method=ctx["solver_method"],
            tol=ctx["tol"],
            max_iter=ctx["max_iter"],
        )
        residual = (
            float(np.linalg.norm(A @ T_flat - rhs)) if converged else float("inf")
        )
    except (
        RuntimeError,
        ValueError,
        MemoryError,
        np.linalg.LinAlgError,
        ArithmeticError,
    ) as e:
        print(f"Warning: Thermal solver failed: {e}")
        T_flat = np.zeros(fluid.size, dtype=np.float64)
        converged = False
        used_solver = "failed"
        iterations = 0
        residual = float("inf")

    solve_time = time.time() - ctx["operator_start_time"]

    # Reshape temperature field (C-order)
    temperature = T_flat.reshape(fluid.shape)

    return _build_thermal_result(
        ctx=ctx,
        temperature=temperature,
        converged=converged,
        solve_time_s=solve_time,
        residual=residual,
        solver=used_solver,
        iterations=iterations,
    )


def solve_thermal_fields_batch(
    volume: np.ndarray,
    thermal_conductivity: np.ndarray,
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any],
    heat_flux_maps: Dict[str, np.ndarray],
    convective_coefficient: Optional[np.ndarray] = None,
    solver_params: Optional[Dict[str, Any]] = None,
    velocity: Optional[Dict[str, np.ndarray]] = None,
    interfacial_area_scale: float = 1.0,
) -> Dict[str, Dict[str, Any]]:
    """Solve steady-state thermal fields for multiple 2D heated-face heat flux maps.

    Builds and factorizes the linear advection-conduction operator ``A`` once
    (since ``A`` is independent of the Neumann heat flux map) and solves for each
    map's RHS, yielding results mathematically identical to calling
    ``solve_thermal_field`` per map.
    """
    from .boundary_conditions import resolve_bottom_heat_flux

    ctx = _prepare_thermal_solve_context(
        volume=volume,
        thermal_conductivity=thermal_conductivity,
        voxel_size_mm=voxel_size_mm,
        boundary_conditions=boundary_conditions,
        convective_coefficient=convective_coefficient,
        solver_params=solver_params,
        velocity=velocity,
        zero_flux_base=True,
        interfacial_area_scale=interfacial_area_scale,
    )
    fluid = ctx["fluid"]
    nx, ny, nz = fluid.shape
    dx = voxel_size_mm / 1000.0
    T_inlet = ctx["T_inlet"]
    heated_face = ctx["heated_face"]
    tol = ctx["tol"]
    max_iter = ctx["max_iter"]
    solver_method = ctx["solver_method"]
    A = ctx["A"]
    rhs_base = ctx["rhs"]

    has_flow = _has_nonzero_flow(ctx["face_velocities"])
    use_direct = _should_use_direct_solver(solver_method, A.shape[0])

    lu = None
    if use_direct and A.shape[0] <= 25000:
        try:
            lu = splinalg.splu(A.tocsc())
        except (RuntimeError, ValueError, MemoryError, np.linalg.LinAlgError):
            lu = None

    preconditioner = None
    ilu_cache: Optional[Dict[str, Any]] = None
    if lu is None and heat_flux_maps and not use_direct:
        preconditioner = _build_preconditioner(A)
        ilu_cache = {"lock": threading.Lock()}

    indices = np.arange(fluid.size, dtype=np.int64).reshape((nx, ny, nz))
    face_slice, face_shape = _get_heated_face_slice((nx, ny, nz), heated_face)
    heated_indices = indices[face_slice].ravel()

    # In pure-conduction fallback (no flow), inlet Dirichlet rows must stay at T_inlet
    dirichlet_idx = None
    if not has_flow:
        inlet_idx = indices[:, :, 0].ravel()
        inlet_fluid = fluid[:, :, 0].ravel()
        dirichlet_idx = inlet_idx[inlet_fluid] if np.any(inlet_fluid) else inlet_idx

    x0 = np.full(fluid.size, T_inlet, dtype=np.float64)
    x0.setflags(write=False)

    map_rhs: Dict[str, np.ndarray] = {}
    for map_id, flux_map in heat_flux_maps.items():
        q_2d = resolve_bottom_heat_flux({"heat_flux_map_w_m2": flux_map}, face_shape)
        rhs_map = rhs_base.copy()
        rhs_map[heated_indices] += q_2d.ravel() / dx
        if dirichlet_idx is not None:
            rhs_map[dirichlet_idx] = T_inlet
        map_rhs[map_id] = rhs_map

    def _solve_single_map(map_id: str, rhs_map: np.ndarray) -> Dict[str, Any]:
        start_time = time.time()
        try:
            if lu is not None:
                T_flat = lu.solve(rhs_map)
                converged = bool(np.all(np.isfinite(T_flat)))
                used_solver = "direct_sparse_lu"
                iterations = 1
            else:
                T_flat, converged, used_solver, iterations = _solve_linear_system(
                    A,
                    rhs_map,
                    x0,
                    solver_method=solver_method,
                    tol=tol,
                    max_iter=max_iter,
                    preconditioner=preconditioner,
                    ilu_cache=ilu_cache,
                )
            residual = (
                float(np.linalg.norm(A @ T_flat - rhs_map))
                if converged
                else float("inf")
            )
        except (
            RuntimeError,
            ValueError,
            MemoryError,
            np.linalg.LinAlgError,
            ArithmeticError,
        ) as e:
            print(f"Warning: Thermal solver failed for map {map_id}: {e}")
            T_flat = np.zeros(fluid.size, dtype=np.float64)
            converged = False
            used_solver = "failed"
            iterations = 0
            residual = float("inf")

        solve_time = time.time() - start_time
        return _build_thermal_result(
            ctx=ctx,
            temperature=T_flat.reshape(fluid.shape),
            converged=converged,
            solve_time_s=solve_time,
            residual=residual,
            solver=used_solver,
            iterations=iterations,
        )

    params = solver_params if solver_params is not None else {}
    raw_max_workers = params.get("max_workers")
    if raw_max_workers is None:
        max_workers = min(len(map_rhs), os.cpu_count() or 1)
    else:
        max_workers = min(len(map_rhs), max(1, int(raw_max_workers))) if map_rhs else 0

    use_parallel = (
        lu is None and not use_direct and len(map_rhs) > 1 and max_workers > 1
    )

    results: Dict[str, Dict[str, Any]] = {}
    if use_parallel:
        with _single_thread_blas():
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max_workers
            ) as executor:
                futures = {
                    map_id: executor.submit(_solve_single_map, map_id, rhs_map)
                    for map_id, rhs_map in map_rhs.items()
                }
                for map_id, future in futures.items():
                    results[map_id] = future.result()
    else:
        for map_id, rhs_map in map_rhs.items():
            results[map_id] = _solve_single_map(map_id, rhs_map)

    return results
