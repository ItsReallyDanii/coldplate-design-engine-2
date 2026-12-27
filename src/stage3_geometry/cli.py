"""Command-line interface for Stage 3 geometry promotion."""

import argparse
import sys
from pathlib import Path

import yaml

from common.provenance import get_git_sha

# Handle both direct execution and package import
if __name__ == "__main__" and __package__ is None:
    from stage3_geometry import config as geom_config
    from stage3_geometry import export, io, promote, provenance, validate
else:
    from . import config as geom_config
    from . import export, io, promote, provenance, validate


def load_config(config_path: str) -> dict:
    """Load configuration from YAML file."""
    with open(config_path) as f:
        return yaml.safe_load(f)


def _run_promotion_pipeline(
    selected,
    config,
    output_dir,
    height_mm,
    resolution,
    voxel_size_mm,
    *,
    log_porosity: bool,
    log_validation_errors: bool,
    write_validation_report: bool,
    completion_label: str,
    log_summary_path: bool,
    baseplate_voxels=None,
    baseplate_thickness_mm=None,
    top_cap_voxels=None,
):
    """Execute the shared Stage 3 promotion, validation, export, and provenance pipeline."""
    io.ensure_output_dir(output_dir)

    git_sha = get_git_sha()
    manifest = provenance.create_promotion_manifest(selected, config, git_sha)
    io.save_json(manifest, f"{output_dir}/run_manifest.json")

    provenance_records = []

    for candidate in selected:
        print(f"\n--- Candidate {candidate['rank']}: {candidate['family']} ---")

        # Thread envelope parameters via a shallow copy of candidate['params'] so
        # callers (and tests monkeypatching promote_candidate_to_3d(candidate, height_mm, resolution))
        # remain fully compatible without mutating the input candidate.
        cand_for_promote = dict(candidate)
        cand_params = dict(candidate.get("params", {}))
        if voxel_size_mm is not None and cand_params.get("voxel_size_mm") is None:
            cand_params["voxel_size_mm"] = voxel_size_mm
        if baseplate_voxels is not None and cand_params.get("baseplate_voxels") is None:
            cand_params["baseplate_voxels"] = baseplate_voxels
        elif (
            baseplate_thickness_mm is not None
            and cand_params.get("baseplate_thickness_mm") is None
        ):
            cand_params["baseplate_thickness_mm"] = baseplate_thickness_mm
        if top_cap_voxels is not None and cand_params.get("top_cap_voxels") is None:
            cand_params["top_cap_voxels"] = top_cap_voxels
        cand_for_promote["params"] = cand_params

        volume, metadata, error = promote.promote_candidate_to_3d(
            cand_for_promote,
            height_mm=height_mm,
            resolution=resolution,
        )

        if volume is None:
            print(f"FAILED: {error}")
            prov = provenance.create_candidate_provenance(
                candidate, {}, {}, {}, [error]
            )
            provenance_records.append(prov)
            continue

        print(f"Generated 3D volume: {volume.shape}")
        if log_porosity:
            print(f"Porosity: {metadata.get('porosity', 'N/A')}")

        cand_dir = io.create_candidate_output_dir(
            output_dir, candidate["rank"], candidate["family"], candidate["seed"]
        )

        is_serpentine = metadata.get("type") == "3d_serpentine_channel"
        is_valid, val_results, errors = validate.validate_geometry(
            volume,
            voxel_size=voxel_size_mm,
            require_connected=is_serpentine,
            require_inlet_outlet_connected=is_serpentine,
        )

        print(f"Validation: {'PASS' if is_valid else 'FAIL'}")
        if log_validation_errors and errors:
            for err in errors:
                print(f"  - {err}")

        if (
            is_serpentine
            and not val_results["inlet_outlet_connectivity"][
                "is_single_continuous_path"
            ]
        ):
            print(
                "FAILED: Serpentine volume failed single continuous inlet-to-outlet path check; skipping artifact export"
            )
            prov = provenance.create_candidate_provenance(
                candidate, metadata, val_results, {}, errors
            )
            provenance_records.append(prov)
            continue

        export_paths = {}

        stl_path = f"{cand_dir}/geometry/geometry.stl"
        if export.export_stl_from_volume(
            volume,
            stl_path,
            voxel_size=voxel_size_mm,
            binary=bool(config.get("stl_binary", True)),
        ):
            export_paths["stl"] = stl_path

        raw_path = f"{cand_dir}/geometry/volume.npy"
        if export.export_raw_volume(volume, raw_path, metadata):
            export_paths["raw"] = raw_path

        if write_validation_report:
            val_report_path = f"{cand_dir}/validation/validation_report.json"
            io.save_json({"results": val_results, "errors": errors}, val_report_path)

        prov = provenance.create_candidate_provenance(
            candidate,
            metadata,
            val_results,
            export_paths,
            errors if not is_valid else None,
        )
        provenance_records.append(prov)

        prov_path = f"{cand_dir}/provenance.json"
        provenance.save_provenance(prov, prov_path)

    summary_text = provenance.create_summary_report(manifest, provenance_records)
    io.save_text(summary_text, f"{output_dir}/summary.md")
    io.save_json(
        {"provenance_records": provenance_records}, f"{output_dir}/summary.json"
    )

    print(f"\n=== {completion_label} ===")
    print(f"Results saved to {output_dir}")
    if log_summary_path:
        print(f"Summary: {output_dir}/summary.md")

    return 0


def run_smoke(args):
    """Run smoke test with minimal candidates."""
    print("=== Stage 3 Smoke Test ===")

    stage2_results = "results/stage2_inverse/best_candidates.csv"
    if not Path(stage2_results).exists():
        print(f"ERROR: Stage 2 results not found at {stage2_results}")
        print("Run Stage 2 first: python src/stage2_inverse/cli.py smoke")
        return 1

    print(f"Loading candidates from {stage2_results}...")
    candidates = io.load_stage2_candidates(stage2_results)

    selected = io.select_top_k_candidates(candidates, k=2)
    print(f"Selected {len(selected)} candidates")

    output_dir = "results/stage3_geometry_smoke"
    smoke_cfg = geom_config.get_smoke_config()
    config = {
        "resolution": smoke_cfg["resolution"],  # Remediation: 20 (was 50)
        "height_mm": smoke_cfg["height_mm"],
        "voxel_size_mm": smoke_cfg["voxel_size_mm"],
        "baseplate_voxels": smoke_cfg["baseplate_voxels"],
        "baseplate_thickness_mm": smoke_cfg["baseplate_thickness_mm"],
        "top_cap_voxels": smoke_cfg["top_cap_voxels"],
        "envelope_size_mm": smoke_cfg["envelope_size_mm"],
        "top_k": 2,
        "source_file": stage2_results,
        "remediation": geom_config.get_remediation_info(),  # Provenance tracking
    }

    return _run_promotion_pipeline(
        selected=selected,
        config=config,
        output_dir=output_dir,
        height_mm=config["height_mm"],
        resolution=config["resolution"],
        voxel_size_mm=config["voxel_size_mm"],
        baseplate_voxels=config["baseplate_voxels"],
        baseplate_thickness_mm=config["baseplate_thickness_mm"],
        top_cap_voxels=config["top_cap_voxels"],
        log_porosity=True,
        log_validation_errors=True,
        write_validation_report=False,
        completion_label="Smoke Test Complete",
        log_summary_path=True,
    )


def run_promote(args):
    """Run full promotion from config file."""
    print("=== Stage 3 Full Promotion ===")

    config = load_config(args.config)
    stage2_results = config.get(
        "stage2_results", "results/stage2_inverse/best_candidates.csv"
    )
    if not Path(stage2_results).exists():
        print(f"ERROR: Stage 2 results not found at {stage2_results}")
        return 1

    print(f"Loading candidates from {stage2_results}...")
    candidates = io.load_stage2_candidates(stage2_results)

    top_k = config.get("top_k", 5)
    family_filter = config.get("family_filter", None)
    selected = io.select_top_k_candidates(
        candidates, k=top_k, family_filter=family_filter
    )
    print(f"Selected {len(selected)} candidates")

    output_dir = config.get("output_dir", "results/stage3_geometry")
    full_cfg = geom_config.get_full_config()
    resolution = config.get("resolution", full_cfg["resolution"])
    height_mm = config.get("height_mm", full_cfg["height_mm"])
    voxel_size_mm = config.get("voxel_size_mm", full_cfg["voxel_size_mm"])
    baseplate_voxels = config.get("baseplate_voxels", None)
    baseplate_thickness_mm = config.get(
        "baseplate_thickness_mm",
        None if baseplate_voxels is not None else full_cfg["baseplate_thickness_mm"],
    )
    top_cap_voxels = config.get("top_cap_voxels", full_cfg["top_cap_voxels"])

    if "remediation" not in config:
        config["remediation"] = geom_config.get_remediation_info()
        config["voxel_size_mm"] = voxel_size_mm

    return _run_promotion_pipeline(
        selected=selected,
        config=config,
        output_dir=output_dir,
        height_mm=height_mm,
        resolution=resolution,
        voxel_size_mm=voxel_size_mm,
        baseplate_voxels=baseplate_voxels,
        baseplate_thickness_mm=baseplate_thickness_mm,
        top_cap_voxels=top_cap_voxels,
        log_porosity=False,
        log_validation_errors=False,
        write_validation_report=True,
        completion_label="Promotion Complete",
        log_summary_path=False,
    )


def run_validate(args):
    """Validate existing Stage 3 outputs."""
    print("=== Stage 3 Validation ===")

    config = load_config(args.config)
    output_dir = config.get("output_dir", "results/stage3_geometry")

    # Load summary
    summary_path = f"{output_dir}/summary.json"
    if not Path(summary_path).exists():
        print(f"ERROR: No summary found at {summary_path}")
        return 1

    import json

    with open(summary_path) as f:
        summary = json.load(f)

    provenance_records = summary["provenance_records"]

    print(f"Found {len(provenance_records)} candidates")

    passed = 0
    failed = 0

    for prov in provenance_records:
        if prov["promotion"]["success"]:
            passed += 1
        else:
            failed += 1

    print(f"Passed: {passed}")
    print(f"Failed: {failed}")

    return 0


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(description="Stage 3 Geometry Promotion")
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # Smoke test
    subparsers.add_parser("smoke", help="Run smoke test")

    # Full promotion
    promote_parser = subparsers.add_parser("promote", help="Run full promotion")
    promote_parser.add_argument("config", help="Configuration YAML file")

    # Validation
    validate_parser = subparsers.add_parser(
        "validate", help="Validate existing outputs"
    )
    validate_parser.add_argument("config", help="Configuration YAML file")

    args = parser.parse_args()

    if args.command == "smoke":
        return run_smoke(args)
    elif args.command == "promote":
        return run_promote(args)
    elif args.command == "validate":
        return run_validate(args)
    else:
        parser.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())
