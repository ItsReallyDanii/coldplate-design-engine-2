"""Shared 3D volumetric Euclidean distance transform and connectivity metrics."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import numpy as np
from scipy import ndimage


def compute_mask_edt_stats(
    mask: np.ndarray,
    voxel_size_mm: float,
) -> Dict[str, float]:
    """Compute 3D Euclidean distance transform diameter statistics for a binary mask.

    Runs a single ``scipy.ndimage.distance_transform_edt`` pass over ``mask``
    (normalized to ``bool`` so both ``uint8`` 0/1 volumes and ``bool`` volumes
    are handled identically) and returns feature diameter estimates as
    ``2 * distance`` in voxels and millimeters. Empty masks return ``0.0`` for
    all metrics.

    Args:
        mask: 3D binary mask (``bool`` or ``uint8`` 0/1 array).
        voxel_size_mm: Physical size of each isotropic voxel in millimeters.

    Returns:
        Dictionary containing:
            - ``min_diameter_voxels``: Minimum feature diameter in voxels (``float``).
            - ``min_diameter_mm``: Minimum feature diameter in mm (``float``).
            - ``mean_diameter_mm``: Mean feature diameter in mm (``float``).
    """
    bool_mask = np.asarray(mask, dtype=bool)
    if not np.any(bool_mask):
        return {
            "min_diameter_voxels": 0.0,
            "min_diameter_mm": 0.0,
            "mean_diameter_mm": 0.0,
        }

    dist_voxels = ndimage.distance_transform_edt(bool_mask)
    mask_distances = dist_voxels[bool_mask]

    min_diameter_voxels = float(2.0 * np.min(mask_distances))
    min_diameter_mm = float(min_diameter_voxels * voxel_size_mm)
    mean_diameter_mm = float(2.0 * np.mean(mask_distances) * voxel_size_mm)

    return {
        "min_diameter_voxels": min_diameter_voxels,
        "min_diameter_mm": min_diameter_mm,
        "mean_diameter_mm": mean_diameter_mm,
    }


def compute_connectivity_stats(
    mask: np.ndarray,
    labeled_mask: Optional[Tuple[np.ndarray, int]] = None,
) -> Dict[str, Any]:
    """Compute connected-component count and largest-component statistics in O(N).

    Labels ``mask`` via ``scipy.ndimage.label`` unless a precomputed
    ``(labeled, num_components)`` tuple is provided, then computes component
    sizes in a single O(N) ``np.bincount(labeled.ravel())[1:]`` pass.

    Args:
        mask: 3D binary mask (``bool`` or ``uint8`` 0/1 array).
        labeled_mask: Optional precomputed ``(labeled, num_components)`` tuple
            returned by ``scipy.ndimage.label``.

    Returns:
        Dictionary containing:
            - ``num_components``: Number of connected components (``int``).
            - ``largest_component_size``: Voxel count of the largest component (``int``).
            - ``largest_component_fraction``: Fraction of foreground voxels in
              the largest component (``float``, ``0.0`` when empty).
    """
    if labeled_mask is None:
        labeled, num_components = ndimage.label(np.asarray(mask, dtype=bool))
    else:
        labeled, num_components = labeled_mask

    num_components = int(num_components)
    if num_components <= 0:
        return {
            "num_components": 0,
            "largest_component_size": 0,
            "largest_component_fraction": 0.0,
        }

    counts = np.bincount(labeled.ravel())[1:]
    if counts.size == 0:
        return {
            "num_components": num_components,
            "largest_component_size": 0,
            "largest_component_fraction": 0.0,
        }

    total_voxels = int(counts.sum())
    if total_voxels <= 0:
        return {
            "num_components": num_components,
            "largest_component_size": 0,
            "largest_component_fraction": 0.0,
        }

    largest_component_size = int(counts.max())
    largest_component_fraction = float(largest_component_size / total_voxels)

    return {
        "num_components": num_components,
        "largest_component_size": largest_component_size,
        "largest_component_fraction": largest_component_fraction,
    }
