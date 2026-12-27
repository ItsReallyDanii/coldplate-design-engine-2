"""
Grid setup for Stage 4 voxel-based flow simulation.
"""

import numpy as np
from typing import Dict, Any, Tuple, Optional, Union

RE_LAMINAR_MAX = 2300.0
RE_TURBULENT_MIN = 4000.0


def compute_darcy_friction_factor(
    reynolds: Union[float, np.ndarray],
) -> Union[float, np.ndarray]:
    """
    Compute Darcy friction factor f(Re) across laminar, transitional, and turbulent regimes.

    Matches the regime thresholds and Petukhov friction law used by Stage 5
    Gnielinski convection (``stage5_thermal.boundary_conditions``):
    - Laminar (``Re <= 2300``): ``f_lam = 64 / Re``
    - Turbulent (``Re >= 4000``): Petukhov ``f_turb = (0.79 * ln(Re) - 1.64)^(-2)``
    - Transitional (``2300 < Re < 4000``): smooth linear blend between
      ``f_lam(2300)`` and ``f_turb(4000)``

    Args:
        reynolds: Scalar or numpy array of Reynolds numbers (non-negative)

    Returns:
        Scalar float or numpy float64 array of Darcy friction factors
    """
    is_scalar = np.ndim(reynolds) == 0
    re_arr = np.asarray(reynolds, dtype=np.float64)
    re_pos = np.maximum(re_arr, 1e-12)

    f_lam = 64.0 / re_pos
    re_turb_safe = np.maximum(re_pos, 3000.0)
    f_turb = np.power(0.79 * np.log(re_turb_safe) - 1.64, -2.0)

    f_2300 = 64.0 / RE_LAMINAR_MAX
    f_4000 = float((0.79 * np.log(RE_TURBULENT_MIN) - 1.64) ** (-2.0))
    gamma = np.clip(
        (re_pos - RE_LAMINAR_MAX) / (RE_TURBULENT_MIN - RE_LAMINAR_MAX),
        0.0,
        1.0,
    )
    f_trans = (1.0 - gamma) * f_2300 + gamma * f_4000

    f_eff = np.where(
        re_arr <= RE_LAMINAR_MAX,
        f_lam,
        np.where(re_arr >= RE_TURBULENT_MIN, f_turb, f_trans),
    )

    if is_scalar:
        return float(f_eff)
    return f_eff


def compute_friction_factor_ratio(
    reynolds: Union[float, np.ndarray],
) -> Union[float, np.ndarray]:
    """
    Compute effective-to-laminar Darcy friction factor ratio ``f_eff / f_lam``.

    Returns exactly ``1.0`` for ``Re <= 2300`` (including ``Re == 0``) to
    preserve exact laminar Poiseuille behavior, and ``f_eff(Re) * Re / 64``
    for ``Re > 2300``.

    Args:
        reynolds: Scalar or numpy array of Reynolds numbers

    Returns:
        Scalar float or numpy float64 array of ``f_eff / f_lam`` (>= 1.0)
    """
    is_scalar = np.ndim(reynolds) == 0
    re_arr = np.asarray(reynolds, dtype=np.float64)
    f_eff = compute_darcy_friction_factor(re_arr)
    ratio = np.where(
        re_arr <= RE_LAMINAR_MAX,
        1.0,
        f_eff * np.maximum(re_arr, 0.0) / 64.0,
    )
    if is_scalar:
        return float(ratio)
    return ratio


def classify_flow_regime(reynolds: float) -> str:
    """Classify flow regime from Reynolds number matching Stage 4/5 thresholds."""
    re_val = float(reynolds)
    if re_val <= RE_LAMINAR_MAX:
        return "laminar"
    if re_val < RE_TURBULENT_MIN:
        return "transitional"
    return "turbulent"


def compute_effective_turbulent_permeability(
    k_lam: Union[float, np.ndarray],
    reynolds: Union[float, np.ndarray],
    d_h: float,
    channel_length_m: float,
    k_minor: float = 0.0,
) -> Union[float, np.ndarray]:
    """
    Compute effective turbulent Darcy permeability with optional minor losses:

        k_eff = k_lam / ((f_eff / f_lam) * (1 + K_minor * D_h / (f_eff * L)))

    Algebraically equivalent (and division-by-zero safe at Re = 0) to:

        k_eff = k_lam / ((f_eff / f_lam) + K_minor * D_h * Re / (64 * L))

    When ``Re <= 2300`` and ``k_minor == 0.0``, returns ``k_lam`` identically.

    Args:
        k_lam: Laminar Poiseuille permeability D_h^2 / 32 (m^2)
        reynolds: Local or bulk Reynolds number(s)
        d_h: Hydraulic diameter D_h (m)
        channel_length_m: Flow passage length L (m)
        k_minor: Sum of entrance/exit/bend minor loss coefficients K_minor (>= 0)

    Returns:
        Effective permeability k_eff (m^2)
    """
    if k_minor < 0.0:
        raise ValueError(f"k_minor must be non-negative, got {k_minor}")
    is_scalar = np.ndim(reynolds) == 0 and np.ndim(k_lam) == 0
    re_arr = np.maximum(np.asarray(reynolds, dtype=np.float64), 0.0)
    k_lam_arr = np.asarray(k_lam, dtype=np.float64)

    ratio = compute_friction_factor_ratio(re_arr)
    if k_minor > 0.0 and channel_length_m > 0.0 and d_h > 0.0:
        # (f_eff / f_lam) * (1 + K_minor * D_h / (f_eff * L))
        # = (f_eff / f_lam) + K_minor * D_h * Re / (64 * L)
        total_ratio = ratio + (float(k_minor) * float(d_h) * re_arr) / (64.0 * float(channel_length_m))
    else:
        total_ratio = ratio

    k_eff = k_lam_arr / np.maximum(total_ratio, 1.0)
    if is_scalar:
        return float(k_eff)
    return k_eff


def compute_hydraulic_diameter(
    fluid_mask: np.ndarray,
    voxel_size_mm: float = 0.1,
    include_outer_walls: bool = True,
) -> float:
    """
    Compute candidate hydraulic diameter D_h = 4 * V_fluid / A_wetted in meters.

    Wetted surface area is measured from interior 6-connected fluid-solid faces
    and, when ``include_outer_walls=True`` (default), exterior fluid faces on
    the four lateral duct walls (``x=0``, ``x=-1``, ``y=0``, ``y=-1`` for
    ``z``-axis flow). Inlet (``z=0``) and outlet (``z=-1``) faces are open and
    are never counted as wetted walls.

    If ``n_wetted_faces == 0`` (e.g., an all-fluid domain with
    ``include_outer_walls=False``), falls back to the cross-sectional hydraulic
    diameter ``2 * Lx * Ly / (Lx + Ly)``.

    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical size of each voxel in mm
        include_outer_walls: If True (default), include exterior fluid faces on
            the four lateral duct walls (x=0, x=-1, y=0, y=-1).

    Returns:
        Hydraulic diameter in meters
    """
    fluid_mask = np.asarray(fluid_mask, dtype=bool)
    dx = voxel_size_mm / 1000.0
    n_fluid = int(np.sum(fluid_mask))

    if n_fluid == 0:
        return dx

    # Count 6-connected interior fluid-solid interface faces
    faces_x = int(np.sum(fluid_mask[:-1, :, :] != fluid_mask[1:, :, :])) if fluid_mask.shape[0] > 1 else 0
    faces_y = int(np.sum(fluid_mask[:, :-1, :] != fluid_mask[:, 1:, :])) if fluid_mask.shape[1] > 1 else 0
    faces_z = int(np.sum(fluid_mask[:, :, :-1] != fluid_mask[:, :, 1:])) if fluid_mask.shape[2] > 1 else 0
    n_wetted_faces = faces_x + faces_y + faces_z

    if include_outer_walls:
        # Count exterior fluid faces on the four lateral duct walls (x=0, x=-1, y=0, y=-1).
        # Inlet (z=0) and outlet (z=-1) are open flow boundaries and are not counted.
        outer_x = int(np.sum(fluid_mask[0, :, :])) + int(np.sum(fluid_mask[-1, :, :]))
        outer_y = int(np.sum(fluid_mask[:, 0, :])) + int(np.sum(fluid_mask[:, -1, :]))
        n_wetted_faces += outer_x + outer_y

    if n_wetted_faces > 0:
        v_fluid = n_fluid * (dx ** 3)
        a_wetted = n_wetted_faces * (dx ** 2)
        return float(4.0 * v_fluid / a_wetted)

    # Fallback when n_wetted_faces == 0 (e.g., all-fluid duct with include_outer_walls=False)
    nx, ny, _ = fluid_mask.shape
    lx = nx * dx
    ly = ny * dx
    return float(2.0 * lx * ly / (lx + ly))


def compute_calibrated_fluid_permeability(
    fluid_mask: np.ndarray,
    voxel_size_mm: float = 0.1,
    include_outer_walls: bool = True,
) -> float:
    """
    Compute physically calibrated laminar microchannel Darcy permeability.

    Uses the Poiseuille laminar relation k_fluid = D_h^2 / 32, where D_h is the
    hydraulic diameter of the fluid passages (~1e-8 to 3e-8 m^2 for 0.5-1.0 mm
    microchannels).

    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical size of each voxel in mm
        include_outer_walls: Forwarded to ``compute_hydraulic_diameter``

    Returns:
        Effective fluid permeability in m^2
    """
    d_h = compute_hydraulic_diameter(
        fluid_mask,
        voxel_size_mm=voxel_size_mm,
        include_outer_walls=include_outer_walls,
    )
    return float((d_h ** 2) / 32.0)


def setup_simulation_grid(
    volume: np.ndarray,
    voxel_size_mm: float = 0.1
) -> Dict[str, Any]:
    """
    Setup simulation grid from Stage 3 volume data.
    
    Args:
        volume: 3D numpy array (uint8, 1=fluid, 0=solid) from Stage 3
        voxel_size_mm: Physical size of each voxel in mm
        
    Returns:
        Dictionary containing:
        - fluid_mask: Boolean array (True=fluid, False=solid)
        - shape: Grid dimensions (nx, ny, nz)
        - voxel_size_mm: Physical voxel size
        - domain_size_mm: Physical domain dimensions
        - porosity: Volume fraction of fluid
        - hydraulic_diameter_m: Candidate hydraulic diameter in meters
        - k_fluid_m2: Calibrated laminar Darcy permeability (D_h^2 / 32) in m^2
    """
    # Fluid mask (1=fluid in volume array)
    fluid_mask = (volume == 1).astype(bool)
    
    # Grid dimensions
    nx, ny, nz = volume.shape
    
    # Physical domain size
    domain_size_mm = (
        nx * voxel_size_mm,
        ny * voxel_size_mm,
        nz * voxel_size_mm
    )
    
    # Porosity
    porosity = np.sum(fluid_mask) / fluid_mask.size

    # Hydraulic diameter and calibrated Darcy permeability
    d_h = compute_hydraulic_diameter(fluid_mask, voxel_size_mm=voxel_size_mm)
    k_fluid = (d_h ** 2) / 32.0
    
    return {
        'fluid_mask': fluid_mask,
        'shape': (nx, ny, nz),
        'voxel_size_mm': voxel_size_mm,
        'domain_size_mm': domain_size_mm,
        'porosity': porosity,
        'hydraulic_diameter_m': d_h,
        'k_fluid_m2': k_fluid
    }


def get_inlet_outlet_faces(shape: Tuple[int, int, int]) -> Dict[str, np.ndarray]:
    """
    Define inlet and outlet faces for flow simulation.
    
    Uses z-direction flow convention:
    - Inlet: z=0 face (bottom)
    - Outlet: z=-1 face (top)
    
    Args:
        shape: Grid dimensions (nx, ny, nz)
        
    Returns:
        Dictionary with inlet_mask and outlet_mask (3D boolean arrays)
    """
    nx, ny, nz = shape
    
    # Initialize masks
    inlet_mask = np.zeros(shape, dtype=bool)
    outlet_mask = np.zeros(shape, dtype=bool)
    
    # Set inlet face (z=0)
    inlet_mask[:, :, 0] = True
    
    # Set outlet face (z=-1)
    outlet_mask[:, :, -1] = True
    
    return {
        'inlet_mask': inlet_mask,
        'outlet_mask': outlet_mask
    }


def compute_permeability_field(
    fluid_mask: np.ndarray,
    k_fluid: Optional[float] = None,
    k_solid: Optional[float] = None,
    voxel_size_mm: float = 0.1
) -> np.ndarray:
    """
    Compute permeability field for Darcy-like flow resistance.

    When k_fluid is None, calibrates k_fluid from the geometry's hydraulic
    diameter using the laminar Poiseuille relation k_fluid = D_h^2 / 32.
    
    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        k_fluid: Permeability in fluid regions (m^2). If None, computed as D_h^2 / 32.
        k_solid: Permeability in solid regions (m^2, very small). If None, set to
            min(1e-14, 1e-6 * k_fluid) to maintain >= 1e6 fluid/solid contrast.
        voxel_size_mm: Physical voxel size in mm (used when k_fluid is None)
        
    Returns:
        Permeability field (same shape as fluid_mask)
    """
    if k_fluid is None:
        k_fluid = compute_calibrated_fluid_permeability(
            fluid_mask, voxel_size_mm=voxel_size_mm
        )
    if k_solid is None:
        k_solid = min(1e-14, 1e-6 * k_fluid)

    permeability = np.where(fluid_mask, k_fluid, k_solid)
    return permeability
