"""
Command-line interface for Stage 5 thermal validation.
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, Optional

from common.io import save_json, save_text
from stage5_thermal import boundary_conditions as bc_module
from stage5_thermal import compare as compare_module
from stage5_thermal import coupling, load_cases
from stage5_thermal import hotspot_suite as hotspot_suite_module
from stage5_thermal import io as io_module
from stage5_thermal import metrics as metrics_module
from stage5_thermal import provenance as prov_module


def run_thermal_validation(
    stage4_dir: str,
    output_dir: str,
    top_k: Optional[int] = None,
    family_filter: Optional[str] = None,
    mode: str = "full",
    heat_flux_mode: str = "uniform",
    heat_flux_w_m2: float = 1e6,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    allow_fluid_on_heated_face: bool = False,
) -> Dict[str, Any]:
    """
    Run thermal validation on Stage 4 candidates.

    Args:
        stage4_dir: Path to Stage 4 results directory
        output_dir: Path to output directory
        top_k: Number of top candidates to evaluate
        family_filter: Filter by family name
        mode: Execution mode
        heat_flux_mode: 'uniform' (legacy scalar flux) or 'hotspot_suite' (locked dev + held_out splits)
        heat_flux_w_m2: Base heat flux in W/m^2

    Returns:
        Summary dictionary
    """
    print("=== Stage 5 Thermal Validation ===")
    print(f"Stage 4 directory: {stage4_dir}")
    print(f"Output directory: {output_dir}")
    print(f"Mode: {mode}")
    print(f"Heat flux mode: {heat_flux_mode} (base={heat_flux_w_m2:.2e} W/m²)")
    print()

    # Create output directory
    os.makedirs(output_dir, exist_ok=True)

    # Load feasible candidates and record pressure-cap infeasible exclusions
    print("Loading Stage 4 candidates...")
    infeasible_candidates = load_cases.load_infeasible_candidates_summary(
        stage4_dir, family_filter=family_filter
    )
    candidates = load_cases.load_candidates_for_thermal(
        stage4_dir, top_k, family_filter, include_infeasible=False
    )
    print(f"Loaded {len(candidates)} feasible candidates")
    if infeasible_candidates:
        print(
            f"Excluded {len(infeasible_candidates)} pressure-cap infeasible candidate(s): "
            + ", ".join(ic["candidate_id"] for ic in infeasible_candidates)
        )
    print()

    if not candidates:
        if infeasible_candidates:
            print(
                "ERROR: Zero feasible candidates remain (all exceeded max_pressure_drop_pa cap)!"
            )
            return {
                "status": "failed",
                "reason": "no_feasible_candidates",
                "infeasible_candidates": infeasible_candidates,
            }
        print("ERROR: No candidates loaded!")
        return {"status": "failed", "reason": "no_candidates"}

    # Get matched boundary conditions
    suite_meta = (
        hotspot_suite_module.get_suite_metadata(base_heat_flux_w_m2=heat_flux_w_m2)
        if heat_flux_mode == "hotspot_suite"
        else None
    )
    bc = bc_module.get_matched_thermal_boundary_conditions(
        heat_flux_w_m2=heat_flux_w_m2,
        heatmap_suite_id=suite_meta["suite_id"] if suite_meta else None,
        heatmap_suite_hash=suite_meta["suite_hash"] if suite_meta else None,
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        allow_fluid_on_heated_face=allow_fluid_on_heated_face,
    )

    # Solver parameters
    solver_params = {"tol": 1e-6}

    # Process each candidate
    results = []

    for i, candidate in enumerate(candidates, 1):
        cand_id = candidate["candidate_id"]
        print(f"[{i}/{len(candidates)}] Processing {cand_id}...")

        try:
            # Run coupled thermal simulation (unified batch in hotspot_suite mode)
            if heat_flux_mode == "hotspot_suite":
                thermal_result, hotspot_eval = (
                    coupling.run_coupled_thermal_with_hotspot_suite(
                        candidate,
                        bc,
                        solver_params,
                        splits=("dev", "held_out"),
                        base_heat_flux_w_m2=heat_flux_w_m2,
                    )
                )
            else:
                thermal_result = coupling.run_coupled_thermal_simulation(
                    candidate, bc, solver_params
                )
                hotspot_eval = None

            print(
                f"  Thermal solver: {'CONVERGED' if thermal_result['converged'] else 'FAILED'}"
            )
            print(f"  Solve time: {thermal_result['solve_time_s']:.2f}s")

            if not thermal_result["converged"]:
                print("  WARNING: Solver did not converge!")

            # Compute metrics
            cand_metrics = metrics_module.compute_all_thermal_metrics(
                thermal_result, candidate, bc
            )

            # Extract key metrics for display
            thermal_sim = cand_metrics["thermal_simulated_quantities"]
            T_max = thermal_sim["temperature_statistics"]["T_max_c"]
            R_th = thermal_sim["thermal_resistance"]["thermal_resistance_k_w"]

            print(f"  Peak temperature: {T_max:.2f} °C")
            print(f"  Thermal resistance: {R_th:.6f} K/W")

            if hotspot_eval is not None:
                for split_name, split_data in hotspot_eval["splits"].items():
                    print(
                        f"  Hotspot split [{split_name}]: W = {split_data['W_c']:.2f} °C "
                        f"(worst map: {split_data['worst_map_id']})"
                    )

            # Create provenance
            prov = prov_module.create_stage5_provenance(
                candidate,
                bc,
                solver_params,
                thermal_result,
                hotspot_evaluation=hotspot_eval,
            )

            # Save results
            io_module.save_candidate_results(
                output_dir,
                cand_id,
                thermal_result,
                cand_metrics,
                prov,
                bc,
                hotspot_evaluation=hotspot_eval,
            )

            # Store for comparison
            entry = {
                "candidate_id": cand_id,
                "thermal_result": thermal_result,
                "metrics": cand_metrics,
                "provenance": prov,
                "boundary_conditions": bc,
                "max_pressure_drop_pa": candidate.get("max_pressure_drop_pa"),
                "exceeds_max_pressure_drop": candidate.get(
                    "exceeds_max_pressure_drop", False
                ),
                "pressure_cap_feasible": candidate.get("pressure_cap_feasible", True),
            }
            if hotspot_eval is not None:
                entry["hotspot_evaluation"] = hotspot_eval
            results.append(entry)

            print()

        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as e:
            import traceback

            print(f"  ERROR: {e}")
            print("  Traceback:")
            traceback.print_exc()
            print()
            continue

    if not results:
        print("ERROR: No successful results!")
        return {"status": "failed", "reason": "no_successful_results"}

    # Compare candidates
    print("Comparing candidates...")
    comparison = compare_module.compute_comparison_metrics(
        results, infeasible_candidates=infeasible_candidates
    )
    summary_text = compare_module.generate_comparison_summary(results, comparison)

    # Save comparison
    io_module.save_comparison_results(output_dir, comparison, summary_text)

    # Save Stage 5 summary
    io_module.save_stage5_summary(output_dir, results)

    # Save run manifest
    manifest = prov_module.create_run_manifest(
        mode,
        len(results),
        [r["candidate_id"] for r in results],
        {
            "top_k": top_k,
            "family_filter": family_filter,
            "n_infeasible_excluded": len(comparison.get("infeasible_candidates", [])),
        },
    )

    manifest_path = os.path.join(output_dir, "run_manifest.json")
    save_json(manifest, manifest_path, log_label=None, create_parent=False)

    print(f"Results saved to: {output_dir}")
    print()
    print("=== Summary ===")
    print(f"Candidates processed: {len(results)}")
    if comparison.get("infeasible_candidates"):
        print(
            f"Infeasible candidates excluded: {len(comparison['infeasible_candidates'])}"
        )
    print(
        f"Best thermal resistance: {comparison['thermal_resistance']['best_k_w']:.6f} K/W"
    )
    print(f"Best candidate: {comparison['thermal_resistance']['best_candidate']}")
    print()

    return {
        "status": "success",
        "n_candidates": len(results),
        "n_infeasible_candidates": len(comparison.get("infeasible_candidates", [])),
        "infeasible_candidates": comparison.get("infeasible_candidates", []),
        "comparison": comparison,
    }


def smoke_test():
    """Run smoke test on Stage 4 smoke outputs."""
    print("Running Stage 5 smoke test...")
    print()

    # Use Stage 4 smoke outputs
    stage4_dir = "results/stage4_sim_smoke"
    output_dir = "results/stage5_thermal_smoke"

    if not os.path.exists(stage4_dir):
        print(f"ERROR: Stage 4 smoke outputs not found: {stage4_dir}")
        print("Please run Stage 4 smoke test first:")
        print("  python src/stage4_sim/cli.py smoke")
        sys.exit(1)

    result = run_thermal_validation(
        stage4_dir, output_dir, top_k=2, mode="smoke", baseplate_voxels=2
    )

    if result["status"] == "success":
        print("Smoke test PASSED!")
        sys.exit(0)
    else:
        print("Smoke test FAILED!")
        sys.exit(1)


def run_two_regime_cli(
    benchmark_path: Optional[str] = None,
    output_dir: str = "results/stage5_two_regime",
    run_cht_gate: bool = False,
    target_pumping_power_w: Optional[float] = None,
    external_cht_json: Optional[str] = None,
    allow_high_power_override: bool = False,
) -> Dict[str, Any]:
    """
    Run the two-regime fixed cold plate selection rule on a solver-generated
    shifting-hotspot benchmark, optionally run the built-in exploratory
    heuristic check (`--run-cht-gate`), and optionally ingest strictly validated
    external Navier-Stokes CHT results (`--external-cht-json`) for Section B.
    """
    from stage4_cfd import cht_gate

    os.makedirs(output_dir, exist_ok=True)
    cmd_str = (
        " ".join(sys.argv)
        if sys.argv
        else "python src/stage5_thermal/cli.py two-regime"
    )

    resolved_power = (
        float(target_pumping_power_w) if target_pumping_power_w is not None else 0.15
    )
    if benchmark_path:
        benchmark = load_cases.load_shifting_hotspot_benchmark(benchmark_path)
    elif target_pumping_power_w is not None:
        benchmark = load_cases.get_calibrated_power_regime_benchmark(resolved_power)
    else:
        benchmark = load_cases.get_reference_18_candidate_benchmark()

    darcy_decision = compare_module.evaluate_two_regime_selection(
        benchmark["candidates"],
        target_pumping_power_w=resolved_power,
        command=cmd_str,
    )

    heuristic_bundle = None
    if run_cht_gate:
        heuristic_bundle = cht_gate.run_matched_power_cht_gate_benchmark(
            target_pumping_power_w=resolved_power,
            allow_high_power_override=allow_high_power_override,
            command=cmd_str,
        )

    cht_decision = None
    if external_cht_json:
        with open(external_cht_json) as f:
            external_payload = json.load(
                f, parse_constant=load_cases._reject_non_finite_json_constant
            )
        if isinstance(external_payload, dict):
            external_candidates = external_payload.get("candidates", [])
        elif isinstance(external_payload, list):
            external_candidates = external_payload
        else:
            raise ValueError(
                "External CHT JSON must contain a list of candidates or a dict with a 'candidates' key"
            )
        cht_decision = cht_gate.evaluate_external_cht_results(
            external_candidates,
            target_pumping_power_w=target_pumping_power_w,
            allow_high_power_override=allow_high_power_override,
            command=cmd_str,
        )

    # Exploratory heuristic or blocked results NEVER populate Section B (Section B remains
    # NOT_EXECUTED unless strictly validated CALIBRATED_NAVIER_STOKES_CHT results are supplied)
    report_cht_decision = (
        cht_decision
        if (
            cht_decision is not None
            and cht_decision.get("evidence_tier") == compare_module.EVIDENCE_TIER_CHT
        )
        else None
    )
    report_md = compare_module.generate_two_regime_decision_report(
        darcy_decision=darcy_decision,
        cht_decision=report_cht_decision,
        command=cmd_str,
    )

    report_path = os.path.join(output_dir, "two_regime_decision_report.md")
    save_text(report_md, report_path, log_label=None, create_parent=False)

    darcy_json_path = os.path.join(output_dir, "darcy_two_regime_decision.json")
    save_json(darcy_decision, darcy_json_path, log_label=None, create_parent=False)

    if heuristic_bundle is not None:
        heuristic_json_path = os.path.join(
            output_dir, "exploratory_heuristic_check.json"
        )
        save_json(
            heuristic_bundle, heuristic_json_path, log_label=None, create_parent=False
        )

    if cht_decision is not None:
        cht_json_path = os.path.join(output_dir, "cht_gate_verification.json")
        save_json(cht_decision, cht_json_path, log_label=None, create_parent=False)

    print("=== Two-Regime Selection Complete ===")
    print(f"Darcy Verdict: {darcy_decision['two_regime_verdict']}")
    print(
        f"Surviving Finalists: {[c['candidate_id'] for c in darcy_decision['surviving_finalists']]}"
    )
    print(f"Rejected Candidates: {darcy_decision['n_rejected']}")
    if heuristic_bundle is not None:
        h_verdict = (
            heuristic_bundle["decision"]["two_regime_verdict"]
            if heuristic_bundle.get("decision") is not None
            else heuristic_bundle.get("status", "BLOCKED")
        )
        print(
            f"Exploratory Heuristic Check ({heuristic_bundle['evidence_tier']}, non-approving): "
            f"{h_verdict}"
        )
    if cht_decision is not None:
        print(
            f"Calibrated External CHT Gate Verdict ({cht_decision['evidence_tier']}): "
            f"{cht_decision['two_regime_verdict']}"
        )
    print(f"Report saved to: {report_path}")

    return {
        "status": "success",
        "darcy_decision": darcy_decision,
        "heuristic_bundle": heuristic_bundle,
        "cht_decision": cht_decision,
        "report_path": report_path,
    }


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(description="Stage 5: Thermal Validation")

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # Smoke test
    subparsers.add_parser("smoke", help="Run smoke test")

    # Full run
    run_parser = subparsers.add_parser("run", help="Run thermal validation")
    run_parser.add_argument("stage4_dir", help="Stage 4 results directory")
    run_parser.add_argument(
        "--output", "-o", default="results/stage5_thermal", help="Output directory"
    )
    run_parser.add_argument(
        "--top-k", type=int, default=None, help="Number of top candidates to evaluate"
    )
    run_parser.add_argument("--family", default=None, help="Filter by family name")
    run_parser.add_argument(
        "--heat-flux-mode",
        choices=["uniform", "hotspot_suite"],
        default="uniform",
        help="Heat flux mode: uniform (legacy scalar) or hotspot_suite (locked dev + held_out splits)",
    )
    run_parser.add_argument(
        "--heat-flux",
        type=float,
        default=1e6,
        help="Base bottom heat flux in W/m^2 (default: 1e6)",
    )
    run_parser.add_argument(
        "--baseplate-voxels",
        type=int,
        default=None,
        help="Number of uniform solid baseplate voxel layers to prepend on heated_face",
    )
    run_parser.add_argument(
        "--baseplate-thickness-mm",
        type=float,
        default=None,
        help="Target uniform solid baseplate thickness in mm to prepend on heated_face",
    )
    run_parser.add_argument(
        "--allow-fluid-on-heated-face",
        action="store_true",
        help="Explicitly opt in to legacy non-physical zero-baseplate runs with fluid on heated_face",
    )

    # Two-regime shifting-hotspot comparison + optional heuristic check / external CHT ingestion
    tr_parser = subparsers.add_parser(
        "two-regime",
        help="Run two-regime matched-power selection rule with optional exploratory heuristic check or external CHT ingestion",
    )
    tr_parser.add_argument(
        "--benchmark",
        default=None,
        help="Path to solver-generated benchmark_shifting_hotspots.json or .csv",
    )
    tr_parser.add_argument(
        "--output",
        "-o",
        default="results/stage5_two_regime",
        help="Output directory for decision JSON and Markdown report",
    )
    tr_parser.add_argument(
        "--run-cht-gate",
        action="store_true",
        help="Run the built-in exploratory heuristic check (EXPLORATORY_HEURISTIC; does not grant manufacturing approval or populate Section B)",
    )
    tr_parser.add_argument(
        "--external-cht-json",
        default=None,
        help="Path to external Navier-Stokes CHT results JSON (e.g. OpenFOAM chtMultiRegionFoam) with full provenance for strict Section B verification",
    )
    tr_parser.add_argument(
        "--target-pumping-power",
        "--pumping-power",
        dest="target_pumping_power",
        type=float,
        default=None,
        help="Target pumping power in Watts (default: 0.15 W; calibrated turbulent_dw crossover regimes at 0.03 W, 0.15 W, and >= 0.50 W)",
    )
    tr_parser.add_argument(
        "--allow-high-power-override",
        action="store_true",
        help="Backward-compatible override flag for >= 0.50 W TPMS CHT escalation (now allowed with calibrated turbulent_dw crossover checks)",
    )

    args = parser.parse_args()

    if args.command == "smoke":
        smoke_test()
    elif args.command == "run":
        result = run_thermal_validation(
            args.stage4_dir,
            args.output,
            args.top_k,
            args.family,
            "full",
            heat_flux_mode=args.heat_flux_mode,
            heat_flux_w_m2=args.heat_flux,
            baseplate_voxels=args.baseplate_voxels,
            baseplate_thickness_mm=args.baseplate_thickness_mm,
            allow_fluid_on_heated_face=args.allow_fluid_on_heated_face,
        )
        sys.exit(0 if result["status"] == "success" else 1)
    elif args.command == "two-regime":
        result = run_two_regime_cli(
            benchmark_path=args.benchmark,
            output_dir=args.output,
            run_cht_gate=args.run_cht_gate,
            target_pumping_power_w=args.target_pumping_power,
            external_cht_json=args.external_cht_json,
            allow_high_power_override=args.allow_high_power_override,
        )
        sys.exit(0 if result["status"] == "success" else 1)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
