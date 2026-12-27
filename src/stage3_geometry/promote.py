"""2D to 3D geometry promotion.

Maps Stage 2 2D proxy families to true 3D parametric geometry.
"""

import numpy as np
from typing import Tuple, Dict, Any, Optional
from . import channels3d, tpms3d, config as geom_config


def promote_candidate_to_3d(
    candidate: Dict[str, Any],
    height_mm: float = geom_config.DEFAULT_HEIGHT_MM,
    resolution: int = 100,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[Optional[np.ndarray], Optional[Dict[str, Any]], Optional[str]]:
    """Promote a Stage 2 candidate to 3D geometry with locked internal baseplate carving.
    
    Args:
        candidate: Candidate dict from Stage 2 with family and params
        height_mm: Height of 3D geometry in mm (default: 4.0 mm locked envelope)
        resolution: Grid resolution for 3D volume
        baseplate_voxels: Optional explicit baseplate voxel count along axis 0
        baseplate_thickness_mm: Optional physical baseplate thickness in mm (defaults to 1.0 mm
            when neither baseplate_voxels nor baseplate_thickness_mm is specified)
        top_cap_voxels: Optional explicit top-cap voxel count along axis 0
        top_cap_thickness_mm: Optional physical top-cap thickness in mm
        voxel_size_mm: Optional physical voxel size in mm (defaults to height_mm / resolution)
        
    Returns:
        Tuple of (volume, metadata, error_message)
        volume is None if promotion fails
    """
    family = candidate['family']
    stage2_params = candidate['params']
    gen_params = dict(stage2_params)

    # Apply default locked-envelope internal baseplate when caller/candidate did not specify one
    has_bp_in_params = (
        gen_params.get('baseplate_voxels') is not None
        or gen_params.get('baseplate_thickness_mm') is not None
    )
    eff_bp_thickness_mm = baseplate_thickness_mm
    if baseplate_voxels is None and eff_bp_thickness_mm is None and not has_bp_in_params:
        eff_bp_thickness_mm = geom_config.DEFAULT_BASEPLATE_THICKNESS_MM

    eff_voxel_size_mm = voxel_size_mm
    if eff_voxel_size_mm is None and gen_params.get('voxel_size_mm') is None:
        eff_voxel_size_mm = float(height_mm) / float(resolution)

    gen_kwargs = {
        'baseplate_voxels': baseplate_voxels,
        'baseplate_thickness_mm': eff_bp_thickness_mm,
        'top_cap_voxels': top_cap_voxels,
        'top_cap_thickness_mm': top_cap_thickness_mm,
        'voxel_size_mm': eff_voxel_size_mm,
    }
    
    try:
        if family == 'straight_channel':
            volume, metadata = channels3d.generate_straight_channel_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'manifold_straight_channel':
            volume, metadata = channels3d.generate_manifold_straight_channel_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'serpentine_channel':
            volume, metadata = channels3d.generate_serpentine_channel_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'pin_fin':
            volume, metadata = channels3d.generate_pin_fin_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'gyroid_2d':
            # Promote 2D proxy to true 3D gyroid TPMS
            volume, metadata = tpms3d.generate_gyroid_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'diamond_2d':
            # Promote 2D proxy to true 3D diamond TPMS
            volume, metadata = tpms3d.generate_diamond_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        elif family == 'primitive_2d':
            # Promote 2D proxy to true 3D primitive TPMS
            volume, metadata = tpms3d.generate_primitive_3d(
                gen_params, height_mm, resolution, **gen_kwargs
            )
        else:
            return None, None, f"Unsupported family: {family}"
        
        # Add candidate provenance to metadata
        metadata['candidate_rank'] = candidate['rank']
        metadata['candidate_seed'] = candidate['seed']
        metadata['candidate_family'] = candidate['family']
        metadata['candidate_score'] = candidate['total_score']
        metadata['stage2_params'] = stage2_params
        
        return volume, metadata, None
        
    except Exception as e:
        return None, None, f"Promotion failed: {str(e)}"


def get_family_promotion_status() -> Dict[str, Dict[str, Any]]:
    """Get status of 3D promotion capability for each family.
    
    Returns:
        Dictionary mapping family name to promotion status
    """
    return {
        'straight_channel': {
            'supported': True,
            'method': 'extruded_3d',
            'description': 'Straight channels extruded in Z direction'
        },
        'manifold_straight_channel': {
            'supported': True,
            'method': 'extruded_3d_manifold',
            'description': 'Manifold-fed straight microchannels with distribution plenums and headers'
        },
        'serpentine_channel': {
            'supported': True,
            'method': 'extruded_3d',
            'description': 'Serpentine channels extruded in Z direction'
        },
        'pin_fin': {
            'supported': True,
            'method': '3d_cylindrical_array',
            'description': 'Cylindrical pin-fin obstacles in regular array'
        },
        'gyroid_2d': {
            'supported': True,
            'method': '3d_implicit_tpms',
            'description': 'True 3D gyroid TPMS from implicit surface equation'
        },
        'diamond_2d': {
            'supported': True,
            'method': '3d_implicit_tpms',
            'description': 'True 3D diamond (Schwarz-D) TPMS from implicit surface equation'
        },
        'primitive_2d': {
            'supported': True,
            'method': '3d_implicit_tpms',
            'description': 'True 3D primitive (Schwarz-P) TPMS from implicit surface equation'
        },
    }
