"""
Provenance tracking for Stage 4 simulation.
"""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict


def get_git_sha() -> str:
    """
    Get current git commit SHA.

    Returns:
        Git SHA string or 'unknown' if not available
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return result.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return "unknown"


def create_provenance_record(
    candidate_id: str,
    candidate_data: Dict[str, Any],
    simulation_result: Dict[str, Any],
    metrics: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    grid: Dict[str, Any],
    config: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Create comprehensive provenance record for Stage 4 simulation.

    Args:
        candidate_id: Candidate identifier
        candidate_data: Loaded candidate data from Stage 3
        simulation_result: Simulation result from solver
        metrics: Computed metrics
        boundary_conditions: Boundary conditions used
        grid: Grid setup used
        config: Configuration parameters

    Returns:
        Provenance record dictionary
    """
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": "stage4_sim",
        "schema_version": "1.0",
        "candidate_id": candidate_id,
        "git_sha": get_git_sha(),
        "stage3_source": {
            "provenance": candidate_data["provenance"],
            "metadata": candidate_data["metadata"],
        },
        "simulation": {
            "grid": {
                "shape": grid["shape"],
                "voxel_size_mm": grid["voxel_size_mm"],
                "domain_size_mm": grid["domain_size_mm"],
                "porosity": grid["porosity"],
                "hydraulic_diameter_m": grid.get("hydraulic_diameter_m"),
                "k_fluid_m2": grid.get("k_fluid_m2"),
            },
            "boundary_conditions": boundary_conditions,
            "pumping_power_scaling": simulation_result.get(
                "pumping_power_scaling",
                {
                    "enabled": False,
                    "reference_pressure_drop_pa": boundary_conditions.get(
                        "pressure_drop_pa"
                    ),
                    "scaled_pressure_drop_pa": boundary_conditions.get(
                        "pressure_drop_pa"
                    ),
                    "scale_factor": 1.0,
                },
            ),
            "solver": {
                "type": "pressure_poisson",
                "method": "finite_difference",
                "converged": simulation_result["converged"],
                "iterations": simulation_result["iterations"],
                "solve_time_s": simulation_result["solve_time_s"],
                "tolerance": simulation_result["tolerance"],
                "friction_model": simulation_result.get("friction_model"),
                "k_minor": simulation_result.get("k_minor"),
                "outer_iterations": simulation_result.get("outer_iterations"),
                "outer_residual": simulation_result.get("outer_residual"),
                "convergence_status": simulation_result.get("convergence_status"),
            },
            "config": config,
        },
        "metrics": metrics,
    }


def save_provenance(provenance_record: Dict[str, Any], output_path: Path) -> None:
    """
    Save provenance record to JSON file.

    Args:
        provenance_record: Provenance dictionary
        output_path: Path to output file
    """
    with open(output_path, "w") as f:
        json.dump(provenance_record, f, indent=2)
