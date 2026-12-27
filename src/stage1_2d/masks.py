"""Mask validation and processing utilities.

Validates binary masks for:
- Binary enforcement
- Shape consistency
- Connectivity
- Inlet/outlet conventions
"""

import numpy as np
from scipy import ndimage
from typing import Tuple, List, Optional
from .schemas import GridConfig


def validate_mask_shape(mask: np.ndarray, grid: GridConfig) -> None:
    """Validate mask has correct shape.
    
    Args:
        mask: Binary mask
        grid: Expected grid configuration
        
    Raises:
        ValueError: If shape is incorrect
    """
    expected_shape = (grid.ny, grid.nx)
    if mask.shape != expected_shape:
        raise ValueError(
            f"Mask shape {mask.shape} does not match grid {expected_shape}"
        )


def enforce_binary(mask: np.ndarray, threshold: float = 0.5) -> np.ndarray:
    """Enforce binary values in mask.
    
    Args:
        mask: Input mask (may have non-binary values)
        threshold: Threshold for binarization
        
    Returns:
        Binary mask with values 0 or 1
    """
    return (mask > threshold).astype(np.uint8)


def check_connectivity(
    mask: np.ndarray,
    connectivity: int = 2
) -> Tuple[bool, int, np.ndarray]:
    """Check if fluid region is connected.
    
    Args:
        mask: Binary mask (1 = fluid)
        connectivity: Connectivity type (1=4-neighbor, 2=8-neighbor)
        
    Returns:
        Tuple of (is_fully_connected, num_components, labeled_array)
    """
    # Label connected components in fluid region
    labeled, num_components = ndimage.label(mask, structure=ndimage.generate_binary_structure(2, connectivity))
    
    is_fully_connected = (num_components == 1) if mask.sum() > 0 else False
    
    return is_fully_connected, num_components, labeled


def compute_porosity(mask: np.ndarray) -> float:
    """Compute porosity (open-area fraction).
    
    Args:
        mask: Binary mask (1 = fluid)
        
    Returns:
        Porosity (0 to 1)
    """
    return mask.mean()


def _get_boundary_slice(array: np.ndarray, side: str) -> Optional[np.ndarray]:
    """Return 1D view of the requested boundary edge, or None if side is unknown."""
    if side == "left":
        return array[:, 0]
    if side == "right":
        return array[:, -1]
    if side == "top":
        return array[0, :]
    if side == "bottom":
        return array[-1, :]
    return None


def compute_dead_zone_fraction(
    mask: np.ndarray,
    inlet_side: str = "left",
    outlet_side: str = "right",
    labeled: Optional[np.ndarray] = None,
    num_components: Optional[int] = None,
) -> float:
    """Compute dead zone fraction (disconnected from inlet-outlet path).
    
    Args:
        mask: Binary mask (1 = fluid)
        inlet_side: Inlet side ("left", "right", "top", "bottom")
        outlet_side: Outlet side
        labeled: Optional precomputed 8-connected component labels from check_connectivity
        num_components: Optional precomputed number of fluid components
        
    Returns:
        Dead zone fraction (0 to 1)
    """
    if labeled is None:
        _, num_components, labeled = check_connectivity(mask)
    elif num_components is None:
        num_components = int(labeled.max()) if labeled.size > 0 else 0

    if num_components == 0:
        return 1.0

    inlet_edge = _get_boundary_slice(labeled, inlet_side)
    outlet_edge = _get_boundary_slice(labeled, outlet_side)
    if inlet_edge is None or outlet_edge is None:
        return 1.0

    if num_components == 1:
        return 0.0 if (inlet_edge.any() and outlet_edge.any()) else 1.0

    inlet_labels = np.unique(inlet_edge)
    inlet_labels = inlet_labels[inlet_labels > 0]
    if inlet_labels.size == 0:
        return 1.0

    outlet_labels = np.unique(outlet_edge)
    outlet_labels = outlet_labels[outlet_labels > 0]
    if outlet_labels.size == 0:
        return 1.0

    in_inlet = np.zeros(num_components + 1, dtype=bool)
    in_inlet[inlet_labels] = True
    if not in_inlet[outlet_labels].any():
        # No connection from inlet to outlet
        return 1.0

    counts = np.bincount(labeled.ravel(), minlength=num_components + 1)
    total_fluid = int(counts[1:].sum())
    if total_fluid == 0:
        return 1.0

    flooded_fluid = int(counts[inlet_labels].sum())
    return float((total_fluid - flooded_fluid) / total_fluid)


def find_minimum_feature_size(
    mask: np.ndarray,
    is_fluid: bool = True,
    dist: Optional[np.ndarray] = None,
) -> int:
    """Find minimum feature size (approximate).
    
    Uses distance transform to estimate minimum feature width.
    
    Args:
        mask: Binary mask
        is_fluid: If True, measure fluid features; if False, measure solid features
        dist: Optional precomputed Euclidean distance transform of the target mask
        
    Returns:
        Minimum feature size in pixels (approximate)
    """
    target_mask = mask if is_fluid else (1 - mask)
    
    if target_mask.sum() == 0:
        return 0
    
    # Distance transform gives distance to nearest boundary
    if dist is None:
        dist = ndimage.distance_transform_edt(target_mask)
    
    # Minimum feature size is approximately 2 * min(distance_to_boundary)
    # where min is taken over all non-zero regions
    min_feature = 2 * dist[target_mask > 0].min()
    
    return int(np.ceil(min_feature))


def compute_wetted_perimeter_proxy(mask: np.ndarray) -> float:
    """Compute wetted perimeter proxy (interface length).
    
    This is a 2D proxy based on the length of the fluid-solid interface.
    
    Args:
        mask: Binary mask (1 = fluid)
        
    Returns:
        Interface length in pixels (dimensionless proxy)
    """
    # Compute gradient magnitude at interfaces
    grad_y, grad_x = np.gradient(mask.astype(float))
    interface = np.sqrt(grad_x**2 + grad_y**2)
    
    # Sum interface length
    return interface.sum()


def check_solid_continuity(mask: np.ndarray) -> Tuple[bool, int]:
    """Check if solid region is continuous.
    
    Args:
        mask: Binary mask (1 = fluid, 0 = solid)
        
    Returns:
        Tuple of (is_continuous, num_disconnected_islands)
    """
    solid_mask = 1 - mask
    
    if solid_mask.sum() == 0:
        return True, 0
    
    # Label connected components in solid region
    labeled, num_components = ndimage.label(solid_mask)
    
    # Continuous if only one component
    is_continuous = (num_components == 1)
    
    return is_continuous, num_components


def validate_inlet_outlet_convention(
    mask: np.ndarray,
    inlet_side: str = "left",
    outlet_side: str = "right",
    min_open_fraction: float = 0.1
) -> Tuple[bool, List[str]]:
    """Validate inlet/outlet convention.
    
    Args:
        mask: Binary mask (1 = fluid)
        inlet_side: Expected inlet side
        outlet_side: Expected outlet side
        min_open_fraction: Minimum open fraction required at inlet/outlet
        
    Returns:
        Tuple of (is_valid, list_of_warnings)
    """
    warnings = []
    
    # Check inlet
    if inlet_side == "left":
        inlet_open = mask[:, 0].mean()
    elif inlet_side == "right":
        inlet_open = mask[:, -1].mean()
    elif inlet_side == "top":
        inlet_open = mask[0, :].mean()
    elif inlet_side == "bottom":
        inlet_open = mask[-1, :].mean()
    else:
        warnings.append(f"Unknown inlet side: {inlet_side}")
        return False, warnings
    
    if inlet_open < min_open_fraction:
        warnings.append(
            f"Inlet open fraction {inlet_open:.3f} < minimum {min_open_fraction}"
        )
    
    # Check outlet
    if outlet_side == "left":
        outlet_open = mask[:, 0].mean()
    elif outlet_side == "right":
        outlet_open = mask[:, -1].mean()
    elif outlet_side == "top":
        outlet_open = mask[0, :].mean()
    elif outlet_side == "bottom":
        outlet_open = mask[-1, :].mean()
    else:
        warnings.append(f"Unknown outlet side: {outlet_side}")
        return False, warnings
    
    if outlet_open < min_open_fraction:
        warnings.append(
            f"Outlet open fraction {outlet_open:.3f} < minimum {min_open_fraction}"
        )
    
    is_valid = len(warnings) == 0
    
    return is_valid, warnings


def load_and_validate_mask(
    mask: np.ndarray,
    grid: GridConfig,
    enforce_binary_threshold: float = 0.5,
    check_connectivity_flag: bool = True,
    inlet_side: str = "left",
    outlet_side: str = "right"
) -> Tuple[np.ndarray, List[str]]:
    """Load and validate a mask with all checks.
    
    Args:
        mask: Input mask
        grid: Grid configuration
        enforce_binary_threshold: Threshold for binary enforcement
        check_connectivity_flag: Whether to check connectivity
        inlet_side: Inlet side
        outlet_side: Outlet side
        
    Returns:
        Tuple of (validated_mask, list_of_warnings)
        
    Raises:
        ValueError: If critical validation fails
    """
    warnings = []
    
    # Validate shape
    validate_mask_shape(mask, grid)
    
    # Enforce binary
    validated_mask = enforce_binary(mask, enforce_binary_threshold)
    
    # Check connectivity
    labeled = None
    num_components = None
    if check_connectivity_flag:
        is_connected, num_components, labeled = check_connectivity(validated_mask)
        if not is_connected:
            warnings.append(
                f"Fluid region has {num_components} disconnected components"
            )
    
    # Check inlet/outlet convention
    io_valid, io_warnings = validate_inlet_outlet_convention(
        validated_mask, inlet_side, outlet_side
    )
    warnings.extend(io_warnings)
    
    # Check for dead zones
    dead_zone_frac = compute_dead_zone_fraction(
        validated_mask,
        inlet_side,
        outlet_side,
        labeled=labeled,
        num_components=num_components,
    )
    if dead_zone_frac > 0.1:
        warnings.append(f"High dead zone fraction: {dead_zone_frac:.3f}")
    
    return validated_mask, warnings
