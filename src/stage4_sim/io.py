"""
I/O utilities for Stage 4 simulation results.
"""

import numpy as np
from pathlib import Path
from typing import Dict, Any, List
from datetime import datetime, timezone

from common.io import save_json, save_text
from common.path_safety import safe_child_dir


def save_candidate_results(
    result: Dict[str, Any],
    output_dir: Path,
    candidate_id: str
) -> Dict[str, str]:
    """
    Save simulation results for a single candidate.
    
    Args:
        result: Simulation result dictionary
        output_dir: Output directory
        candidate_id: Candidate identifier
        
    Returns:
        Dictionary with paths to saved files
    """
    # Create candidate directory
    candidate_dir = safe_child_dir(output_dir, candidate_id)
    candidate_dir.mkdir(parents=True, exist_ok=True)
    
    # Save metrics as JSON
    metrics_path = candidate_dir / "metrics.json"
    save_json(result['metrics'], metrics_path, log_label=None, create_parent=False)
    
    # Save solver info
    solver_info = {
        'converged': result['simulation_result']['converged'],
        'iterations': result['simulation_result']['iterations'],
        'solve_time_s': result['simulation_result']['solve_time_s'],
        'tolerance': result['simulation_result']['tolerance'],
        'friction_model': result['simulation_result'].get('friction_model'),
        'k_minor': result['simulation_result'].get('k_minor'),
        'outer_iterations': result['simulation_result'].get('outer_iterations'),
        'outer_residual': result['simulation_result'].get('outer_residual'),
        'convergence_status': result['simulation_result'].get('convergence_status'),
        'pumping_power_scaling': result['simulation_result'].get('pumping_power_scaling'),
    }
    solver_path = candidate_dir / "solver_info.json"
    save_json(solver_info, solver_path, log_label=None, create_parent=False)
    
    # Save pressure field (optional, can be large)
    pressure = result['simulation_result']['pressure']
    pressure_path = candidate_dir / "pressure_field.npy"
    np.save(pressure_path, pressure)
    
    # Save velocity field (cell-centered plus optional staggered Darcy face velocities)
    velocity = result['simulation_result']['velocity']
    velocity_path = candidate_dir / "velocity_field.npz"
    velocity_arrays = {
        'vx': velocity['vx'],
        'vy': velocity['vy'],
        'vz': velocity['vz'],
    }
    for face_key in ('vx_f', 'vy_f', 'vz_f', 'vz_in', 'vz_out'):
        if face_key in velocity and velocity[face_key] is not None:
            velocity_arrays[face_key] = velocity[face_key]
    np.savez_compressed(velocity_path, **velocity_arrays)
    
    return {
        'metrics': str(metrics_path),
        'solver_info': str(solver_path),
        'pressure_field': str(pressure_path),
        'velocity_field': str(velocity_path)
    }


def save_run_manifest(
    output_dir: Path,
    config: Dict[str, Any],
    candidate_ids: List[str],
    git_sha: str = "unknown"
) -> Path:
    """
    Save run manifest for reproducibility.
    
    Args:
        output_dir: Output directory
        config: Configuration dictionary
        candidate_ids: List of candidate identifiers
        git_sha: Git commit SHA
        
    Returns:
        Path to manifest file
    """
    manifest = {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'stage': 'stage4_sim',
        'git_sha': git_sha,
        'config': config,
        'n_candidates': len(candidate_ids),
        'candidate_ids': candidate_ids
    }
    
    manifest_path = output_dir / "run_manifest.json"
    save_json(manifest, manifest_path, log_label=None, create_parent=False)
    
    return manifest_path


def save_comparison_results(
    output_dir: Path,
    comparison_metrics: Dict[str, Any],
    matched_conditions: Dict[str, Any],
    summary_text: str
) -> Dict[str, str]:
    """
    Save comparison results.
    
    Args:
        output_dir: Output directory
        comparison_metrics: Comparison metrics dictionary
        matched_conditions: Matched conditions verification
        summary_text: Markdown summary text
        
    Returns:
        Dictionary with paths to saved files
    """
    # Save comparison JSON
    comparison_data = {
        'comparison_metrics': comparison_metrics,
        'matched_conditions': matched_conditions
    }
    comparison_path = output_dir / "comparison.json"
    save_json(comparison_data, comparison_path, log_label=None, create_parent=False)
    
    # Save summary markdown
    summary_path = output_dir / "comparison_summary.md"
    save_text(summary_text, summary_path, log_label=None, create_parent=False)
    
    return {
        'comparison_json': str(comparison_path),
        'summary_md': str(summary_path)
    }


def save_stage4_summary(
    output_dir: Path,
    results: List[Dict[str, Any]]
) -> Path:
    """
    Save overall Stage 4 summary.
    
    Args:
        output_dir: Output directory
        results: List of all candidate results
        
    Returns:
        Path to summary file
    """
    summary = {
        'n_candidates': len(results),
        'candidates': []
    }
    
    for r in results:
        sim_q = r['metrics']['simulated_quantities']
        dp_val = sim_q['pressure_drop']['pressure_drop_pa']
        q_val = sim_q['flow_rate']['flow_rate_m3_s']
        pp_val = sim_q.get('pumping_power', {}).get('pumping_power_w', dp_val * q_val)
        scaling = r['simulation_result'].get('pumping_power_scaling') or {}
        max_dp_pa = scaling.get('max_pressure_drop_pa')
        exceeds_max_dp = bool(
            scaling.get(
                'exceeds_max_pressure_drop',
                max_dp_pa is not None and dp_val > float(max_dp_pa),
            )
        )
        pressure_cap_feasible = bool(
            scaling.get('pressure_cap_feasible', not exceeds_max_dp)
        )
        candidate_summary = {
            'candidate_id': r['candidate_id'],
            'converged': r['simulation_result']['converged'],
            'solve_time_s': r['simulation_result']['solve_time_s'],
            'pressure_drop_pa': dp_val,
            'flow_rate_m3_s': q_val,
            'pumping_power_w': pp_val,
            'hydraulic_resistance': sim_q['hydraulic_resistance']['hydraulic_resistance_pa_s_m3'],
            'porosity': r['metrics']['geometric_quantities']['porosity'],
            'max_pressure_drop_pa': max_dp_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }
        summary['candidates'].append(candidate_summary)
    
    summary_path = output_dir / "stage4_summary.json"
    save_json(summary, summary_path, log_label=None, create_parent=False)
    
    return summary_path
