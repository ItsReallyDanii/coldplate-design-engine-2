"""
Shared Stage 4 candidate simulation, persistence, verification, and run-finalization helpers.

Used by:
- src/stage4_sim/cli.py (smoke and full runs)
- scripts/emit_stage4_controls.py (TopoBridge G5/G6 control artifacts)
- scripts/emit_stage4_gyroid.py (Gyroid TPMS SNR pilot artifact)
"""

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from common.path_safety import safe_child_dir

from . import compare, io, mesh_or_grid, metrics, provenance, solver


def verify_velocity_npz(
    velocity_path: Path,
    expected_shape: Optional[Tuple[int, int, int]] = None,
) -> Tuple[int, int, int]:
    """
    Verify that a saved ``velocity_field.npz`` exists, contains ``vx``, ``vy``,
    and ``vz`` arrays (plus optional staggered Darcy face velocity arrays
    ``vx_f``, ``vy_f``, ``vz_f``, ``vz_in``, ``vz_out``) with the expected
    shapes, and has no NaN values.

    Returns:
        Shape tuple of the verified cell-centered velocity components.
    """
    velocity_path = Path(velocity_path)
    assert velocity_path.exists(), f"MISSING: {velocity_path}"

    cell_keys = {"vx", "vy", "vz"}
    face_keys = {"vx_f", "vy_f", "vz_f", "vz_in", "vz_out"}

    with np.load(str(velocity_path), allow_pickle=False) as vf:
        actual_keys = set(vf.keys())
        assert actual_keys in (cell_keys, cell_keys | face_keys), (
            f"velocity_field.npz missing or unexpected keys: {list(vf.keys())}"
        )
        shape = tuple(vf["vx"].shape)
        for comp in ("vx", "vy", "vz"):
            arr = vf[comp]
            if expected_shape is not None:
                assert arr.shape == tuple(expected_shape), (
                    f"Shape mismatch for {comp}: {arr.shape} != {tuple(expected_shape)}"
                )
            assert not np.any(np.isnan(arr)), f"NaN in {comp}"

        if face_keys.issubset(actual_keys):
            nx, ny, nz = shape
            expected_face_shapes = {
                "vx_f": (max(nx - 1, 0), ny, nz),
                "vy_f": (nx, max(ny - 1, 0), nz),
                "vz_f": (nx, ny, max(nz - 1, 0)),
                "vz_in": (nx, ny),
                "vz_out": (nx, ny),
            }
            for comp, exp_face_shape in expected_face_shapes.items():
                arr = vf[comp]
                assert arr.shape == exp_face_shape, (
                    f"Shape mismatch for {comp}: {arr.shape} != {exp_face_shape}"
                )
                assert not np.any(np.isnan(arr)), f"NaN in {comp}"

    return shape


def simulate_and_save_candidate(
    candidate_id: str,
    volume: np.ndarray,
    candidate_data: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    output_dir: Path,
    config: Dict[str, Any],
    voxel_size_mm: float = 0.1,
    skip_non_converged: bool = False,
    verify_velocity: bool = True,
    pre_save_gate: Optional[
        Callable[[Dict[str, Any], Dict[str, Any]], Tuple[bool, Dict[str, Any]]]
    ] = None,
    gate_provenance_key: Optional[str] = None,
    extra_provenance_fields: Optional[Dict[str, Any]] = None,
    git_sha: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run Stage 4 grid setup, Darcy flow solver, optional pre-save inclusion gate,
    metrics computation, artifact persistence, velocity ``.npz`` verification,
    and provenance emission for a single candidate.

    If ``skip_non_converged`` is True and the solver does not converge, or if
    ``pre_save_gate`` returns ``(False, gate_info)``, no candidate artifacts are
    written and ``result['saved']`` is False.
    """
    output_dir = Path(output_dir)

    geometry_metadata: Optional[Dict[str, Any]] = None
    if isinstance(candidate_data, dict):
        geometry_metadata = candidate_data.get("metadata") or (
            candidate_data.get("provenance", {}).get("stage2_source")
        )
    grid = mesh_or_grid.setup_simulation_grid(
        volume,
        voxel_size_mm=voxel_size_mm,
        geometry_metadata=geometry_metadata,
    )

    start_time = time.time()
    sim_result = solver.run_flow_simulation(grid, boundary_conditions)
    elapsed_s = time.time() - start_time

    if skip_non_converged and not sim_result["converged"]:
        return {
            "candidate_id": candidate_id,
            "candidate_data": candidate_data,
            "grid": grid,
            "boundary_conditions": boundary_conditions,
            "simulation_result": sim_result,
            "metrics": None,
            "saved": False,
            "skipped_reason": "non_converged",
            "gate_passed": None,
            "gate_info": None,
            "elapsed_s": elapsed_s,
            "provenance": None,
            "saved_paths": {},
        }

    gate_info: Optional[Dict[str, Any]] = None
    if pre_save_gate is not None:
        gate_passed, gate_info = pre_save_gate(grid, sim_result)
        if not gate_passed:
            return {
                "candidate_id": candidate_id,
                "candidate_data": candidate_data,
                "grid": grid,
                "boundary_conditions": boundary_conditions,
                "simulation_result": sim_result,
                "metrics": None,
                "saved": False,
                "skipped_reason": "pre_save_gate_failed",
                "gate_passed": False,
                "gate_info": gate_info,
                "elapsed_s": elapsed_s,
                "provenance": None,
                "saved_paths": {},
            }

    metric_results = metrics.compute_all_metrics(sim_result, grid, boundary_conditions)

    result: Dict[str, Any] = {
        "candidate_id": candidate_id,
        "candidate_data": candidate_data,
        "grid": grid,
        "boundary_conditions": boundary_conditions,
        "simulation_result": sim_result,
        "metrics": metric_results,
    }

    saved_paths = io.save_candidate_results(result, output_dir, candidate_id)

    if verify_velocity:
        verify_velocity_npz(
            Path(saved_paths["velocity_field"]),
            expected_shape=tuple(grid["shape"]),
        )

    prov = provenance.create_provenance_record(
        candidate_id,
        candidate_data,
        sim_result,
        metric_results,
        boundary_conditions,
        grid,
        config,
    )
    if git_sha is not None:
        prov["git_sha"] = git_sha
    if timestamp is not None:
        prov["timestamp"] = timestamp
    if gate_provenance_key and gate_info is not None:
        prov[gate_provenance_key] = gate_info
    if extra_provenance_fields:
        prov.update(extra_provenance_fields)

    prov_path = safe_child_dir(output_dir, candidate_id) / "provenance.json"
    provenance.save_provenance(prov, prov_path)
    assert prov_path.exists(), f"MISSING: {prov_path}"

    result.update(
        {
            "saved": True,
            "skipped_reason": None,
            "gate_passed": True,
            "gate_info": gate_info,
            "elapsed_s": elapsed_s,
            "provenance": prov,
            "saved_paths": {**saved_paths, "provenance": str(prov_path)},
        }
    )
    return result


def finalize_stage4_run(
    results: List[Dict[str, Any]],
    output_dir: Path,
    manifest_config: Dict[str, Any],
    git_sha: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run post-loop matched-condition verification, comparison metrics, markdown
    summary, Stage 4 summary JSON, and run manifest persistence.
    """
    output_dir = Path(output_dir)
    matched = compare.verify_matched_conditions(results)
    comp_metrics = compare.compute_comparison_metrics(results)
    summary_text = compare.generate_comparison_summary(comp_metrics, matched)

    comparison_paths = io.save_comparison_results(
        output_dir, comp_metrics, matched, summary_text
    )
    summary_path = io.save_stage4_summary(output_dir, results)

    candidate_ids = [r["candidate_id"] for r in results]
    manifest_path = io.save_run_manifest(
        output_dir,
        manifest_config,
        candidate_ids,
        git_sha=git_sha or provenance.get_git_sha(),
    )

    return {
        "matched_conditions": matched,
        "comparison_metrics": comp_metrics,
        "summary_text": summary_text,
        "comparison_paths": comparison_paths,
        "summary_path": summary_path,
        "manifest_path": manifest_path,
    }
