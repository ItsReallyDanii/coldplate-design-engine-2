"""Geometry validation and mesh-readiness checks.

Performs sanity checks on 3D geometry to assess mesh readiness.
"""

import numpy as np
from typing import Dict, Any, List, Optional, Tuple
from scipy import ndimage

from common.volume_metrics import compute_connectivity_stats, compute_mask_edt_stats


def check_connectivity(
    volume: np.ndarray,
    labeled_fluid: Optional[Tuple[np.ndarray, int]] = None,
) -> Dict[str, Any]:
    """Check connectivity of fluid regions (1=fluid, 0=solid).

    Args:
        volume: 3D binary array (1=fluid, 0=solid)
        labeled_fluid: Optional pre-computed (labeled, num_components) tuple
            from scipy.ndimage.label(volume > 0)

    Returns:
        Dictionary with connectivity metrics
    """
    stats = compute_connectivity_stats(
        volume if labeled_fluid is not None else volume > 0,
        labeled_mask=labeled_fluid,
    )
    return {
        'num_fluid_components': stats['num_components'],
        'largest_component_size': stats['largest_component_size'],
        'largest_component_fraction': stats['largest_component_fraction'],
        'is_connected': stats['num_components'] == 1,
    }


def check_solid_connectivity(volume: np.ndarray) -> Dict[str, Any]:
    """Check connectivity of solid regions (1=fluid, 0=solid)."""
    stats = compute_connectivity_stats(volume == 0)
    return {
        'num_solid_components': stats['num_components'],
        'largest_solid_component_size': stats['largest_component_size'],
        'largest_solid_component_fraction': stats['largest_component_fraction'],
        'solid_is_connected': stats['num_components'] == 1,
    }


def estimate_minimum_feature_size(volume: np.ndarray, voxel_size: float = 0.25) -> Dict[str, Any]:
    """Estimate minimum feature size using distance transform.
    
    Args:
        volume: 3D binary array (1=fluid, 0=solid)
        voxel_size: Size of each voxel in mm (default: 0.25mm for remediation v1)
        
    Returns:
        Dictionary with feature size estimates
    """
    fluid_stats = compute_mask_edt_stats(volume > 0, voxel_size)
    solid_stats = compute_mask_edt_stats(volume == 0, voxel_size)

    return {
        'min_channel_diameter_mm': fluid_stats['min_diameter_mm'],
        'min_wall_thickness_mm': solid_stats['min_diameter_mm'],
        'min_channel_diameter_voxels': fluid_stats['min_diameter_voxels'],
        'min_wall_thickness_voxels': solid_stats['min_diameter_voxels'],
    }


def check_bounding_box(volume: np.ndarray, voxel_size: float = 0.25) -> Dict[str, Any]:
    """Check bounding box dimensions.
    
    Args:
        volume: 3D binary array
        voxel_size: Size of each voxel in mm (default: 0.25mm for remediation v1)
        
    Returns:
        Dictionary with bounding box info
    """
    nz, ny, nx = volume.shape
    
    return {
        'dimensions_voxels': {'nx': nx, 'ny': ny, 'nz': nz},
        'dimensions_mm': {
            'x': nx * voxel_size,
            'y': ny * voxel_size,
            'z': nz * voxel_size
        },
        'total_volume_mm3': nx * ny * nz * (voxel_size ** 3),
    }


def check_inlet_outlet_connectivity(
    volume: np.ndarray,
    labeled_fluid: Optional[Tuple[np.ndarray, int]] = None,
) -> Dict[str, Any]:
    """Verify that inlet (axis-2 index 0) and outlet (axis-2 index -1) faces
    are connected through a continuous fluid path.

    Args:
        volume: 3D binary array (1=fluid, 0=solid)
        labeled_fluid: Optional pre-computed (labeled, num_components) tuple
            from scipy.ndimage.label(volume > 0)

    Returns:
        Dictionary with inlet/outlet connectivity metrics
    """
    if labeled_fluid is None:
        labeled, num_components = ndimage.label(volume > 0)
    else:
        labeled, num_components = labeled_fluid

    inlet_slice = labeled[:, :, 0]
    outlet_slice = labeled[:, :, -1]
    inlet_fluid = int(np.count_nonzero(inlet_slice))
    outlet_fluid = int(np.count_nonzero(outlet_slice))

    inlet_labels = set(np.unique(inlet_slice)) - {0}
    outlet_labels = set(np.unique(outlet_slice)) - {0}
    shared_labels = inlet_labels & outlet_labels

    inlet_outlet_connected = len(shared_labels) > 0
    is_single_continuous_path = (
        inlet_fluid > 0
        and outlet_fluid > 0
        and inlet_outlet_connected
        and num_components == 1
    )

    return {
        'inlet_fluid_voxels': inlet_fluid,
        'outlet_fluid_voxels': outlet_fluid,
        'num_fluid_components': int(num_components),
        'inlet_outlet_connected': bool(inlet_outlet_connected),
        'is_single_continuous_path': bool(is_single_continuous_path),
    }


def validate_geometry(
    volume: np.ndarray,
    voxel_size: float = 0.25,  # REMEDIATION v1: was 0.1
    min_feature_size_mm: float = 0.5,  # REMEDIATION v1: was 0.1, now matches Stage 6 requirement
    require_connected: bool = True,
    require_inlet_outlet_connected: bool = False
) -> Tuple[bool, Dict[str, Any], List[str]]:
    """Validate 3D geometry for mesh readiness.
    
    Args:
        volume: 3D binary array (1=fluid, 0=solid)
        voxel_size: Size of each voxel in mm
        min_feature_size_mm: Minimum acceptable feature size in mm
        require_connected: Whether to require single connected fluid region
        require_inlet_outlet_connected: Whether to require single continuous
            fluid path connecting inlet and outlet faces
        
    Returns:
        Tuple of (is_valid, validation_results, errors)
    """
    errors = []
    results = {}
    
    # Check basic properties
    results['porosity'] = float(np.mean(volume))
    if results['porosity'] <= 0 or results['porosity'] >= 1:
        errors.append(f"Invalid porosity: {results['porosity']}")
    
    # Label fluid once and reuse across connectivity checks
    labeled_fluid = ndimage.label(volume > 0)

    # Check connectivity
    connectivity = check_connectivity(volume, labeled_fluid=labeled_fluid)
    results['connectivity'] = connectivity
    
    if require_connected and not connectivity['is_connected']:
        errors.append(f"Fluid region not connected ({connectivity['num_fluid_components']} components)")

    # Check inlet-to-outlet connectivity
    io_connectivity = check_inlet_outlet_connectivity(volume, labeled_fluid=labeled_fluid)
    results['inlet_outlet_connectivity'] = io_connectivity

    if require_inlet_outlet_connected and not io_connectivity['is_single_continuous_path']:
        errors.append(
            "Inlet and outlet faces are not connected through a single continuous fluid path "
            f"(inlet_voxels={io_connectivity['inlet_fluid_voxels']}, "
            f"outlet_voxels={io_connectivity['outlet_fluid_voxels']}, "
            f"components={io_connectivity['num_fluid_components']}, "
            f"connected={io_connectivity['inlet_outlet_connected']})"
        )
    
    # Check solid connectivity
    solid_connectivity = check_solid_connectivity(volume)
    results['solid_connectivity'] = solid_connectivity
    
    # Check feature sizes
    feature_sizes = estimate_minimum_feature_size(volume, voxel_size)
    results['feature_sizes'] = feature_sizes
    
    if feature_sizes['min_channel_diameter_mm'] < min_feature_size_mm:
        errors.append(
            f"Channel too narrow: {feature_sizes['min_channel_diameter_mm']:.3f}mm "
            f"< {min_feature_size_mm}mm"
        )
    
    if feature_sizes['min_wall_thickness_mm'] < min_feature_size_mm:
        errors.append(
            f"Wall too thin: {feature_sizes['min_wall_thickness_mm']:.3f}mm "
            f"< {min_feature_size_mm}mm"
        )
    
    # Check bounding box
    bbox = check_bounding_box(volume, voxel_size)
    results['bounding_box'] = bbox
    
    is_valid = len(errors) == 0
    
    return is_valid, results, errors


def check_stl_export_feasible(volume: np.ndarray, max_triangles: int = 1000000) -> Tuple[bool, str]:
    """Check if STL export is feasible given volume size.
    
    Args:
        volume: 3D binary array
        max_triangles: Maximum acceptable triangle count
        
    Returns:
        Tuple of (is_feasible, message)
    """
    # Estimate triangle count (rough heuristic: ~2 triangles per surface voxel)
    # Count voxels at interfaces
    from scipy.ndimage import convolve
    
    # Simple edge detection kernel
    kernel = np.ones((3, 3, 3))
    kernel[1, 1, 1] = -26
    
    edges = np.abs(convolve(volume.astype(float), kernel, mode='constant'))
    surface_voxels = np.sum(edges > 0)
    estimated_triangles = surface_voxels * 2
    
    if estimated_triangles > max_triangles:
        return False, f"Too many triangles: ~{estimated_triangles} > {max_triangles}"
    
    return True, f"Estimated ~{estimated_triangles} triangles"
