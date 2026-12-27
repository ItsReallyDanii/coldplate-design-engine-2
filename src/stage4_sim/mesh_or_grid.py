"""
Grid setup for Stage 4 voxel-based flow simulation.
"""

import numpy as np
from typing import Dict, Any, Tuple, Optional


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
