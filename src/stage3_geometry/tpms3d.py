"""3D TPMS geometry generators.

Generates true 3D triply periodic minimal surface volumes
using implicit field equations.
"""

import numpy as np
from typing import Tuple, Dict, Any, Callable, Optional

from .config import resolve_stage3_envelope_voxels, build_stage3_envelope_metadata


def _generate_tpms_3d(
    params: Dict[str, Any],
    height_mm: float,
    resolution: int,
    field_fn: Callable[
        [np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray],
        np.ndarray,
    ],
    geometry_type: str,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate a 3D TPMS binary volume (nz, ny, nx) and metadata from an implicit field."""
    nx = ny = nz = resolution
    threshold = params.get('threshold', 0.0)
    wavelength_px = params.get('wavelength_px', 20.0)

    bp_voxels, cap_voxels, eff_dx_mm, has_env_spec = resolve_stage3_envelope_voxels(
        params=params,
        nz=nz,
        height_mm=height_mm,
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        top_cap_voxels=top_cap_voxels,
        top_cap_thickness_mm=top_cap_thickness_mm,
        voxel_size_mm=voxel_size_mm,
    )

    x = np.linspace(0, 2 * np.pi * nx / wavelength_px, nx)
    y = np.linspace(0, 2 * np.pi * ny / wavelength_px, ny)
    z = np.linspace(0, 2 * np.pi * nz / wavelength_px, nz)

    sx = np.sin(x)[None, None, :]
    cx = np.cos(x)[None, None, :]
    sy = np.sin(y)[None, :, None]
    cy = np.cos(y)[None, :, None]
    sz = np.sin(z)[:, None, None]
    cz = np.cos(z)[:, None, None]

    field = field_fn(sx, cx, sy, cy, sz, cz)
    volume = (field > threshold).astype(np.uint8)

    if bp_voxels > 0:
        volume[:bp_voxels, :, :] = 0
    if cap_voxels > 0:
        volume[nz - cap_voxels:, :, :] = 0

    metadata = {
        'type': geometry_type,
        'threshold': threshold,
        'wavelength_px': wavelength_px,
        'porosity': float(np.mean(volume)),
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz},
    }
    if has_env_spec or bp_voxels > 0 or cap_voxels > 0:
        metadata.update(build_stage3_envelope_metadata(nz, bp_voxels, cap_voxels, eff_dx_mm))
    return volume, metadata


def generate_gyroid_3d(
    params: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D gyroid TPMS geometry: sin(x)cos(y) + sin(y)cos(z) + sin(z)cos(x) = threshold."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda sx, cx, sy, cy, sz, cz: sx * cy + sy * cz + sz * cx,
        '3d_gyroid_tpms',
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        top_cap_voxels=top_cap_voxels,
        top_cap_thickness_mm=top_cap_thickness_mm,
        voxel_size_mm=voxel_size_mm,
    )


def generate_diamond_3d(
    params: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D diamond (Schwarz-D) TPMS geometry."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda sx, cx, sy, cy, sz, cz: (
            sx * sy * sz
            + sx * cy * cz
            + cx * sy * cz
            + cx * cy * sz
        ),
        '3d_diamond_tpms',
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        top_cap_voxels=top_cap_voxels,
        top_cap_thickness_mm=top_cap_thickness_mm,
        voxel_size_mm=voxel_size_mm,
    )


def generate_primitive_3d(
    params: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D primitive (Schwarz-P) TPMS geometry: cos(x) + cos(y) + cos(z) = threshold."""
    return _generate_tpms_3d(
        params,
        height_mm,
        resolution,
        lambda sx, cx, sy, cy, sz, cz: cx + cy + cz,
        '3d_primitive_tpms',
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        top_cap_voxels=top_cap_voxels,
        top_cap_thickness_mm=top_cap_thickness_mm,
        voxel_size_mm=voxel_size_mm,
    )
