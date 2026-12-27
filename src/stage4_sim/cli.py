"""
Command-line interface for Stage 4 simulation.

Usage:
    python src/stage4_sim/cli.py smoke
    python src/stage4_sim/cli.py run <stage3_dir> <output_dir> [--top-k K]
"""

import argparse
import sys
from pathlib import Path

from stage4_sim import (
    boundary_conditions,
    compare,
    load_geometry,
    runner,
)


def _resolve_candidate_voxel_size_mm(candidate: dict, default: float = 0.1) -> float:
    """Resolve physical voxel size (mm) from Stage 3 candidate metadata."""
    meta = candidate.get("metadata") or {}
    if meta.get("voxel_size_mm") is not None:
        return float(meta["voxel_size_mm"])
    height_mm = meta.get("total_package_height_mm") or meta.get("height_mm")
    vol = candidate.get("volume")
    if height_mm is not None and vol is not None and vol.shape[0] > 0:
        # Only infer from height_mm when envelope metadata is explicitly present
        if (
            meta.get("envelope_mode") is not None
            or meta.get("total_package_height_mm") is not None
        ):
            return float(height_mm) / float(vol.shape[0])
    return float(default)


def run_smoke_test():
    """
    Run smoke test using Stage 3 smoke outputs.
    """
    print("=== Stage 4 Smoke Test ===\n")

    # Find Stage 3 smoke results
    stage3_dir = Path("results/stage3_geometry_smoke")
    if not stage3_dir.exists():
        print("ERROR: Stage 3 smoke results not found. Run Stage 3 smoke test first:")
        print("  python src/stage3_geometry/cli.py smoke")
        return False

    # Output directory
    output_dir = Path("results/stage4_sim_smoke")
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load top 2 candidates
    print(f"Loading candidates from {stage3_dir}...")
    candidates = load_geometry.load_candidates_for_simulation(stage3_dir, top_k=2)
    print(f"Loaded {len(candidates)} candidates\n")

    # Get matched boundary conditions
    bc = boundary_conditions.get_matched_boundary_conditions()

    # Run simulation for each candidate
    results = []
    for candidate in candidates:
        candidate_id = load_geometry.get_candidate_identifier(candidate)
        print(f"--- {candidate_id} ---")
        print("Running flow simulation...")

        result = runner.simulate_and_save_candidate(
            candidate_id=candidate_id,
            volume=candidate["volume"],
            candidate_data=candidate,
            boundary_conditions=bc,
            output_dir=output_dir,
            config={"mode": "smoke"},
            voxel_size_mm=_resolve_candidate_voxel_size_mm(candidate),
            skip_non_converged=False,
        )

        grid = result["grid"]
        sim_result = result["simulation_result"]
        metric_results = result["metrics"]
        elapsed = result["elapsed_s"]
        print(f"Grid: {grid['shape']}, porosity: {grid['porosity']:.3f}")

        if sim_result["converged"]:
            print(
                f"✓ Converged in {sim_result['iterations']} iterations ({elapsed:.2f}s)"
            )
        else:
            print(f"✗ Did not converge ({elapsed:.2f}s)")

        dp = metric_results["simulated_quantities"]["pressure_drop"]["pressure_drop_pa"]
        Q = metric_results["simulated_quantities"]["flow_rate"]["flow_rate_lpm"]
        print(f"Pressure drop: {dp:.2f} Pa (SIMULATED)")
        print(f"Flow rate: {Q:.4f} L/min (SIMULATED)")

        results.append(result)
        print()

    # Comparison and manifest
    print("=== Comparison ===")
    finalized = runner.finalize_stage4_run(
        results,
        output_dir,
        {"mode": "smoke", "top_k": 2},
    )
    matched = finalized["matched_conditions"]
    if matched["matched"]:
        print("✓ All candidates simulated under matched conditions")
    else:
        print(f"✗ Mismatches: {matched['mismatches']}")

    print("\n=== Smoke Test Complete ===")
    print(f"Results saved to {output_dir}")
    print(f"Summary: {output_dir / 'comparison_summary.md'}")

    return True


def run_full_simulation(
    stage3_dir: Path,
    output_dir: Path,
    top_k: int = None,
    bc_mode: str = "fixed_pressure_drop",
    target_pumping_power_w: float = None,
    max_pressure_drop_pa: float = compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    friction_model: str = boundary_conditions.DEFAULT_FRICTION_MODEL,
    k_minor: float = None,
):
    """
    Run full Stage 4 simulation on Stage 3 outputs.

    Args:
        stage3_dir: Path to Stage 3 results directory
        output_dir: Path to output directory
        top_k: Number of top candidates to simulate (None = all)
        bc_mode: Boundary condition mode ('fixed_pressure_drop' or 'equal_pumping_power')
        target_pumping_power_w: Target hydraulic pumping power in Watts (for equal_pumping_power mode)
        max_pressure_drop_pa: Maximum allowable pressure drop ceiling in Pa (for equal_pumping_power mode; None = uncapped)
        friction_model: Friction model ('laminar_darcy', 'turbulent_dw', 'turbulent_dw_minor')
        k_minor: Optional minor-loss coefficient K_minor
    """
    print("=== Stage 4 Simulation ===\n")

    if not stage3_dir.exists():
        print(f"ERROR: Stage 3 directory not found: {stage3_dir}")
        return False

    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)

    # Load candidates
    print(f"Loading candidates from {stage3_dir}...")
    candidates = load_geometry.load_candidates_for_simulation(stage3_dir, top_k=top_k)
    print(f"Loaded {len(candidates)} candidates\n")

    if len(candidates) == 0:
        print("ERROR: No candidates found")
        return False

    # Get matched boundary conditions
    if target_pumping_power_w is not None and bc_mode == "fixed_pressure_drop":
        bc_mode = "equal_pumping_power"
    bc = boundary_conditions.get_matched_boundary_conditions(
        mode=bc_mode,
        target_pumping_power_w=target_pumping_power_w,
        max_pressure_drop_pa=max_pressure_drop_pa,
        friction_model=friction_model,
        k_minor=k_minor,
    )
    print("Boundary conditions:")
    print(f"  Mode: {bc['bc_mode']}")
    if bc["bc_mode"] == "equal_pumping_power":
        print(
            f"  Target pumping power: {bc['target_pumping_power_w']} W (reference ΔP: {bc['reference_pressure_drop_pa']} Pa)"
        )
        if bc.get("max_pressure_drop_pa") is not None:
            print(f"  Max pressure drop cap: {bc['max_pressure_drop_pa']} Pa")
        else:
            print("  Max pressure drop cap: uncapped")
    else:
        print(f"  Pressure drop: {bc['pressure_drop_pa']} Pa")
    print(
        f"  Fluid: water (ρ={bc['fluid_density_kg_m3']} kg/m³, μ={bc['fluid_viscosity_pa_s']} Pa·s)"
    )
    print()

    # Run simulation for each candidate
    results = []
    candidate_config = {
        "mode": "full",
        "top_k": top_k,
        "bc_mode": bc["bc_mode"],
        "target_pumping_power_w": bc.get("target_pumping_power_w"),
        "max_pressure_drop_pa": bc.get("max_pressure_drop_pa"),
    }
    for i, candidate in enumerate(candidates):
        candidate_id = load_geometry.get_candidate_identifier(candidate)
        print(f"[{i + 1}/{len(candidates)}] {candidate_id}")
        print("  Running flow simulation...")

        result = runner.simulate_and_save_candidate(
            candidate_id=candidate_id,
            volume=candidate["volume"],
            candidate_data=candidate,
            boundary_conditions=bc,
            output_dir=output_dir,
            config=candidate_config,
            voxel_size_mm=_resolve_candidate_voxel_size_mm(candidate),
            skip_non_converged=True,
        )

        grid = result["grid"]
        sim_result = result["simulation_result"]
        elapsed = result["elapsed_s"]
        print(f"  Grid: {grid['shape']}, porosity: {grid['porosity']:.3f}")

        if sim_result["converged"]:
            print(f"  ✓ Converged ({elapsed:.2f}s)")
        else:
            print(f"  ✗ Did not converge ({elapsed:.2f}s)")
            continue  # Skip if not converged

        metric_results = result["metrics"]
        dp = metric_results["simulated_quantities"]["pressure_drop"]["pressure_drop_pa"]
        Q = metric_results["simulated_quantities"]["flow_rate"]["flow_rate_lpm"]
        R = metric_results["simulated_quantities"]["hydraulic_resistance"][
            "hydraulic_resistance_pa_s_m3"
        ]
        P_pump = metric_results["simulated_quantities"]["pumping_power"][
            "pumping_power_w"
        ]
        print(
            f"  ΔP: {dp:.2f} Pa, Q: {Q:.4f} L/min, P_pump: {P_pump:.4f} W, R: {R:.2e} Pa·s/m³"
        )

        scaling = sim_result.get("pumping_power_scaling", {})
        if scaling.get("exceeds_max_pressure_drop"):
            cap_pa = scaling.get("max_pressure_drop_pa")
            print(
                f"  WARNING: Candidate {candidate_id} exceeds max pressure drop cap "
                f"({dp:.2f} Pa > {cap_pa:.2f} Pa) [INFEASIBLE]"
            )

        results.append(result)
        print()

    if len(results) == 0:
        print("ERROR: No candidates successfully simulated")
        return False

    # Comparison and manifest
    print("=== Generating Comparison ===")
    finalized = runner.finalize_stage4_run(
        results,
        output_dir,
        {
            "mode": "full",
            "top_k": top_k,
            "stage3_dir": str(stage3_dir),
            "bc_mode": bc["bc_mode"],
            "target_pumping_power_w": bc.get("target_pumping_power_w"),
            "max_pressure_drop_pa": bc.get("max_pressure_drop_pa"),
        },
    )
    matched = finalized["matched_conditions"]
    if matched["matched"]:
        print("✓ All candidates simulated under matched conditions")
    else:
        print(f"✗ Mismatches: {matched['mismatches']}")

    print("\n=== Stage 4 Simulation Complete ===")
    print(f"Results saved to {output_dir}")
    print(f"Summary: {output_dir / 'comparison_summary.md'}")
    print(f"Manifest: {output_dir / 'run_manifest.json'}")

    return True


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Stage 4: Flow simulation validation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run smoke test
  python src/stage4_sim/cli.py smoke

  # Run on Stage 3 smoke outputs
  python src/stage4_sim/cli.py run results/stage3_geometry_smoke results/stage4_sim

  # Run on top 5 candidates
  python src/stage4_sim/cli.py run results/stage3_geometry results/stage4_sim --top-k 5
""",
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # Smoke test command
    subparsers.add_parser("smoke", help="Run smoke test")

    # Run command
    run_parser = subparsers.add_parser("run", help="Run full simulation")
    run_parser.add_argument("stage3_dir", type=Path, help="Stage 3 results directory")
    run_parser.add_argument("output_dir", type=Path, help="Output directory")
    run_parser.add_argument(
        "--top-k", type=int, default=None, help="Number of top candidates to simulate"
    )
    run_parser.add_argument(
        "--bc-mode",
        choices=["fixed_pressure_drop", "equal_pumping_power"],
        default="fixed_pressure_drop",
        help="Boundary condition matching mode (default: fixed_pressure_drop)",
    )
    run_parser.add_argument(
        "--target-pumping-power",
        type=float,
        default=None,
        help="Target hydraulic pumping power in Watts (implies equal_pumping_power mode)",
    )
    run_parser.add_argument(
        "--max-pressure-drop",
        type=float,
        default=compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        help=(
            "Maximum allowable pressure drop ceiling in Pa for equal_pumping_power mode "
            f"(default: {compare.DEFAULT_MAX_PRESSURE_DROP_PA})"
        ),
    )
    run_parser.add_argument(
        "--friction-model",
        choices=list(boundary_conditions.VALID_FRICTION_MODELS),
        default=boundary_conditions.DEFAULT_FRICTION_MODEL,
        help=f"Hydraulic friction model (default: {boundary_conditions.DEFAULT_FRICTION_MODEL})",
    )
    run_parser.add_argument(
        "--k-minor",
        type=float,
        default=None,
        help="Optional minor-loss coefficient K_minor (default: 1.5 for turbulent_dw_minor, 0.0 otherwise)",
    )

    args = parser.parse_args()

    if args.command == "smoke":
        success = run_smoke_test()
    elif args.command == "run":
        success = run_full_simulation(
            args.stage3_dir,
            args.output_dir,
            args.top_k,
            bc_mode=args.bc_mode,
            target_pumping_power_w=args.target_pumping_power,
            max_pressure_drop_pa=args.max_pressure_drop,
            friction_model=args.friction_model,
            k_minor=args.k_minor,
        )
    else:
        parser.print_help()
        return 1

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
