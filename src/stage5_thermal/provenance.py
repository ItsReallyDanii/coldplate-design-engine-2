"""
Provenance tracking for Stage 5 thermal validation.
"""

from datetime import datetime, timezone
from typing import Dict, Any, Optional

from common.provenance import get_git_sha


def create_stage5_provenance(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Dict[str, Any],
    thermal_result: Dict[str, Any],
    hotspot_evaluation: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Create provenance record for Stage 5 thermal validation.
    
    Args:
        candidate: Candidate dictionary from load_cases
        boundary_conditions: BC dictionary
        solver_params: Solver parameters
        thermal_result: Thermal simulation result
        hotspot_evaluation: Optional shifting-hotspot benchmark evaluation summary
        
    Returns:
        Provenance dictionary
    """
    solver_info = candidate.get('solver_info', {})
    scaling = (
        solver_info.get('pumping_power_scaling', {})
        if isinstance(solver_info, dict)
        else {}
    )
    if not isinstance(scaling, dict):
        scaling = {}

    max_dp_pa = candidate.get('max_pressure_drop_pa')
    if max_dp_pa is None:
        max_dp_pa = scaling.get('max_pressure_drop_pa')
    if max_dp_pa is None:
        max_dp_pa = (
            candidate.get('metrics', {})
            .get('simulated_quantities', {})
            .get('pressure_drop', {})
            .get('max_pressure_drop_pa')
        )
    if max_dp_pa is not None:
        max_dp_pa = float(max_dp_pa)

    raw_exceeds = candidate.get('exceeds_max_pressure_drop')
    if raw_exceeds is None:
        raw_exceeds = scaling.get('exceeds_max_pressure_drop')
    if raw_exceeds is None:
        raw_exceeds = (
            candidate.get('metrics', {})
            .get('simulated_quantities', {})
            .get('pressure_drop', {})
            .get('exceeds_max_pressure_drop')
        )

    raw_feasible = candidate.get('pressure_cap_feasible')
    if raw_feasible is None:
        raw_feasible = scaling.get('pressure_cap_feasible')
    if raw_feasible is None:
        raw_feasible = (
            candidate.get('metrics', {})
            .get('simulated_quantities', {})
            .get('pressure_drop', {})
            .get('pressure_cap_feasible')
        )

    exceeds_max_dp = bool((raw_exceeds is True) or (raw_feasible is False))
    pressure_cap_feasible = not exceeds_max_dp

    record = {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'stage': 'stage5_thermal',
        'schema_version': '1.0',
        'candidate_id': candidate['candidate_id'],
        'git_sha': get_git_sha(),
        'stage4_source': {
            'candidate_id': candidate['candidate_id'],
            'provenance': candidate.get('provenance', {}),
            'flow_converged': solver_info.get('converged', False) if isinstance(solver_info, dict) else False,
            'max_pressure_drop_pa': max_dp_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
            'stage4_metrics': candidate.get('metrics', {})
        },
        'thermal_simulation': {
            'converged': thermal_result.get('converged', False),
            'solve_time_s': thermal_result.get('solve_time_s', 0.0),
            'residual': float(thermal_result.get('residual', float('inf'))),
            'solver': thermal_result.get('solver', 'unknown'),
            'heated_face_fluid_frac': thermal_result.get('heated_face_fluid_frac'),
            'existing_baseplate_voxels': thermal_result.get('existing_baseplate_voxels', 0),
            'baseplate_voxels_prepended': thermal_result.get('baseplate_voxels_prepended', 0),
            'baseplate_thickness_mm': thermal_result.get('baseplate_thickness_mm', 0.0),
            'total_baseplate_thickness_mm': thermal_result.get('total_baseplate_thickness_mm', 0.0),
            'total_package_height_mm': thermal_result.get('total_package_height_mm'),
            'envelope_mode': thermal_result.get('envelope_mode'),
            'allow_fluid_on_heated_face': thermal_result.get('allow_fluid_on_heated_face', False),
            'boundary_warning': thermal_result.get('boundary_warning'),
        },
        'boundary_conditions': boundary_conditions,
        'solver_params': solver_params,
        'grid_info': candidate.get('grid_info', {})
    }
    if hotspot_evaluation is not None:
        record['hotspot_suite'] = {
            'suite_id': hotspot_evaluation.get('suite_id'),
            'suite_hash': hotspot_evaluation.get('suite_hash'),
            'locked': hotspot_evaluation.get('locked', True),
            'heated_face_fluid_frac': hotspot_evaluation.get('heated_face_fluid_frac'),
            'existing_baseplate_voxels': hotspot_evaluation.get('existing_baseplate_voxels', 0),
            'baseplate_voxels_prepended': hotspot_evaluation.get('baseplate_voxels_prepended', 0),
            'baseplate_thickness_mm': hotspot_evaluation.get('baseplate_thickness_mm', 0.0),
            'total_baseplate_thickness_mm': hotspot_evaluation.get('total_baseplate_thickness_mm', 0.0),
            'total_package_height_mm': hotspot_evaluation.get('total_package_height_mm'),
            'envelope_mode': hotspot_evaluation.get('envelope_mode'),
            'allow_fluid_on_heated_face': hotspot_evaluation.get('allow_fluid_on_heated_face', False),
            'boundary_warning': hotspot_evaluation.get('boundary_warning'),
            'splits': {
                split_name: {
                    'W_c': split_data.get('W_c'),
                    'worst_map_id': split_data.get('worst_map_id'),
                    'n_maps': split_data.get('n_maps'),
                }
                for split_name, split_data in hotspot_evaluation.get('splits', {}).items()
            },
        }
    return record


def create_run_manifest(
    mode: str,
    n_candidates: int,
    candidate_ids: list,
    config: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Create run manifest for Stage 5 execution.
    
    Args:
        mode: Execution mode ('smoke', 'full', etc.)
        n_candidates: Number of candidates
        candidate_ids: List of candidate IDs
        config: Optional configuration dict
        
    Returns:
        Run manifest dictionary
    """
    return {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'stage': 'stage5_thermal',
        'git_sha': get_git_sha(),
        'config': config or {'mode': mode},
        'n_candidates': n_candidates,
        'candidate_ids': candidate_ids
    }
