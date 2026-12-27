"""3D TPMS geometry generators.

Generates true 3D triply periodic minimal surface volumes
using implicit field equations.
"""

import numpy as np
from collections.abc import Callable
from typing import Any


def _generate_tpms_3d(
    params: dict[str, Any],
    height_mm: float,
    resolution: int,
    field_fn: Callable[[np.ndarray, np.ndarray, np.ndarray], np.ndarray],
    geometry_type: str,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Generate a 3D TPMS binary volume (nz, ny, nx) and metadata from an implicit field."""
    nx = ny = nz = resolution
    threshold = params.get('threshold', 0.0)
    wavelength_px = params.get('wavelength_px', 20.0)

    x = np.linspace(0, 2 * np.pi * nx / wavelength_px, nx)
    y = np.linspace(0, 2 * np.pi * ny / wavelength_px, ny)
    z = np.linspace(0, 2 * np.pi * nz / wavelength_px, nz)
    X, Y, Z = np.meshgrid(x, y, z, indexing='ij')

    field = field_fn(X, Y, Z)
    volume = (field > threshold).astype(np.uint8)
    volume = np.transpose(volume, (2, 1, 0))

    metadata = {
        'type': geometry_type,
        'threshold': threshold,
        'wavelength_px': wavelength_px,
        'porosity': float(np.mean(volume)),
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz},
    }
    return volume, metadata


def generate_gyroid_3d(
    params: dict[str, Any],
    grid_config: dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> tuple[np.ndarray, dict[str, Any]]:
    """Generate 3D gyroid TPMS geometry: sin(x)cos(y) + sin(y)cos(z) + sin(z)cos(x) = threshold."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda X, Y, Z: np.sin(X) * np.cos(Y) + np.sin(Y) * np.cos(Z) + np.sin(Z) * np.cos(X),
        '3d_gyroid_tpms',
    )


def generate_diamond_3d(
    params: dict[str, Any],
    grid_config: dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> tuple[np.ndarray, dict[str, Any]]:
    """Generate 3D diamond (Schwarz-D) TPMS geometry."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda X, Y, Z: (
            np.sin(X) * np.sin(Y) * np.sin(Z)
            + np.sin(X) * np.cos(Y) * np.cos(Z)
            + np.cos(X) * np.sin(Y) * np.cos(Z)
            + np.cos(X) * np.cos(Y) * np.sin(Z)
        ),
        '3d_diamond_tpms',
    )


def generate_primitive_3d(
    params: dict[str, Any],
    grid_config: dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> tuple[np.ndarray, dict[str, Any]]:
    """Generate 3D primitive (Schwarz-P) TPMS geometry: cos(x) + cos(y) + cos(z) = threshold."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda X, Y, Z: np.cos(X) + np.cos(Y) + np.cos(Z),
        '3d_primitive_tpms',
    )
