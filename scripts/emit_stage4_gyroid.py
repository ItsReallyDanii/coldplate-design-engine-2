"""
Stage 4 Gyroid TPMS candidate artifact emitter.

Generates ONE Gyroid candidate for the TPMS family SNR pilot defined in
coldplate-topobridge TPMS_FAMILY_SNR_EXPERIMENT_SPEC.md v1.1.

Constraints enforced here:
  - Identical Stage 4 solver, BCs, grid shape, voxel size as Diamond candidates
  - Gyroid 3D implicit surface: sin(x)cos(y) + sin(y)cos(z) + sin(z)cos(x) = threshold
  - Porosity gate: solid_fraction at z=25 MUST be in [0.414, 0.453] (±0.015 of Diamond mean 0.434)
  - No changes to existing Stage 4 solver modules
  - Artifact written to results/stage4_sim_full/candidate_gyroid_3d_s0000/

Run from coldplate-design-engine root:
    python scripts/emit_stage4_gyroid.py
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

# Add src to import path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from stage3_geometry import tpms3d
from stage4_sim import (
    boundary_conditions,
    runner,
)
from stage4_sim import (
    provenance as prov_mod,
)

# === Constants — identical to Diamond full-run ===
GRID_SHAPE = (50, 50, 50)  # nx, ny, nz
VOXEL_SIZE = 0.1  # mm
RESOLUTION = 50
OUTPUT_ROOT = Path("results/stage4_sim_full")
CANDIDATE_ID = "candidate_gyroid_3d_s0000"
TIMESTAMP = datetime.now(timezone.utc).isoformat()

# === Gyroid parameters (tuned to hit porosity gate) ===
# threshold=0.0 on 50x50x50, wavelength_px=15.5 → solid fraction ≈ 0.44 at 3D level
# Validated below before running solver.
GYROID_PARAMS = {
    "threshold": -0.24,
    "wavelength_px": 15.513267309547823,  # identical to Diamond cand01 wavelength
}

# === Porosity inclusion gate (spec §3 criterion 2) ===
# Diamond z=25 solid_fraction: cand01=0.4376, cand02=0.4296 → mean≈0.4336
# Gate: [mean - 0.015, mean + 0.015] = [0.414, 0.453]
SOLID_FRAC_GATE = (0.414, 0.453)


def get_git_sha():
    return prov_mod.get_git_sha()


def compute_solid_fraction_z25(vx: np.ndarray, vy: np.ndarray) -> float:
    """Compute solid_fraction at z=25 slice using velocity-magnitude threshold."""
    mag = np.sqrt(vx[:, :, 25] ** 2 + vy[:, :, 25] ** 2)
    solid_mask = mag < 1e-3 * np.max(mag)
    return float(solid_mask.sum()) / solid_mask.size


def compute_transverse_max_ratio(
    vx: np.ndarray, vy: np.ndarray, vz: np.ndarray
) -> float:
    """transverse_max_ratio = max(|vx|, |vy|) / mean(|vz|) at z=25."""
    vx25 = vx[:, :, 25]
    vy25 = vy[:, :, 25]
    vz25 = vz[:, :, 25]
    transverse_max = max(float(np.max(np.abs(vx25))), float(np.max(np.abs(vy25))))
    vz_mean = float(np.mean(np.abs(vz25)))
    if vz_mean < 1e-30:
        return 0.0
    return transverse_max / vz_mean


def _build_gyroid_candidate_data(vol_porosity: float) -> dict:
    """Build Stage 3 source metadata for the Gyroid TPMS pilot candidate."""
    return {
        "provenance": {
            "timestamp": TIMESTAMP,
            "stage": "stage3_geometry",
            "schema_version": "1.0",
            "stage2_source": {
                "rank": None,
                "family": "gyroid_2d",
                "seed": 0,
                "mask_id": CANDIDATE_ID,
                "total_score": None,
                "is_valid": True,
                "params": GYROID_PARAMS,
            },
            "promotion": {
                "volume_metadata": {
                    "type": "3d_gyroid_tpms",
                    "threshold": GYROID_PARAMS["threshold"],
                    "wavelength_px": GYROID_PARAMS["wavelength_px"],
                    "porosity": vol_porosity,
                    "height_mm": RESOLUTION * VOXEL_SIZE,
                    "resolution": RESOLUTION,
                    "dimensions": {
                        "nx": RESOLUTION,
                        "ny": RESOLUTION,
                        "nz": RESOLUTION,
                    },
                    "candidate_rank": None,
                    "candidate_seed": 0,
                    "candidate_family": "gyroid_2d",
                    "stage2_params": GYROID_PARAMS,
                },
                "success": True,
                "errors": [],
            },
            "validation": {
                "porosity": round(vol_porosity, 6),
                "connectivity": {"note": "not validated for this pilot artifact"},
            },
        },
        "metadata": {
            "type": "3d_gyroid_tpms",
            "threshold": GYROID_PARAMS["threshold"],
            "wavelength_px": GYROID_PARAMS["wavelength_px"],
            "porosity": round(vol_porosity, 6),
            "height_mm": RESOLUTION * VOXEL_SIZE,
            "resolution": RESOLUTION,
            "dimensions": {"nx": RESOLUTION, "ny": RESOLUTION, "nz": RESOLUTION},
            "candidate_rank": None,
            "candidate_seed": 0,
            "candidate_family": "gyroid_2d",
            "stage2_params": GYROID_PARAMS,
        },
    }


def check_gyroid_inclusion_gates(grid: dict, sim_result: dict):
    """Evaluate spec section 3 inclusion gates before any artifact files are written."""
    vel = sim_result["velocity"]
    vx, vy, vz = vel["vx"], vel["vy"], vel["vz"]

    solid_frac_z25 = compute_solid_fraction_z25(vx, vy)
    transverse_ratio = compute_transverse_max_ratio(vx, vy, vz)

    sf_lo, sf_hi = SOLID_FRAC_GATE
    porosity_pass = sf_lo <= solid_frac_z25 <= sf_hi
    transverse_pass = transverse_ratio > 1e-4

    gate_info = {
        "solid_fraction_z25": solid_frac_z25,
        "solid_frac_gate": list(SOLID_FRAC_GATE),
        "porosity_gate_pass": porosity_pass,
        "transverse_max_ratio_z25": transverse_ratio,
        "transverse_gate_pass": transverse_pass,
    }
    return (porosity_pass and transverse_pass), gate_info


def main():
    print("=== Stage 4 Gyroid TPMS Candidate Emitter ===")
    print(f"Candidate ID : {CANDIDATE_ID}")
    print(f"Grid shape   : {GRID_SHAPE}")
    print(f"Gyroid params: {GYROID_PARAMS}")
    print(f"Timestamp    : {TIMESTAMP}")

    git_sha = get_git_sha()
    print(f"Git SHA      : {git_sha[:12]}...")

    # ------------------------------------------------------------------
    # Step 1 - Generate 3D Gyroid volume
    # ------------------------------------------------------------------
    print("\n[1] Generating 3D Gyroid volume...")
    grid_config = {"nx": RESOLUTION, "ny": RESOLUTION, "nz": RESOLUTION}
    volume, _ = tpms3d.generate_gyroid_3d(
        params=GYROID_PARAMS,
        grid_config=grid_config,
        resolution=RESOLUTION,
    )
    # volume is (nz, ny, nx), values: 1=fluid, 0=solid
    n_total = volume.size
    n_fluid = int(np.sum(volume == 1))
    vol_porosity = n_fluid / n_total
    print(f"  Volume shape: {volume.shape}")
    print(f"  3D porosity (fluid fraction): {vol_porosity:.4f}")
    print(f"  3D solid fraction           : {1 - vol_porosity:.4f}")

    # ------------------------------------------------------------------
    # Steps 2-6 - Grid, solver, pre-save inclusion gates, persistence, provenance
    # tpms3d returns (nz, ny, nx); mesh_or_grid expects (nx, ny, nz)
    # ------------------------------------------------------------------
    print("\n[2-3] Setting up simulation grid and running Darcy flow solver...")
    volume_for_grid = np.transpose(volume, (2, 1, 0))  # (nz,ny,nx) -> (nx,ny,nz)
    bc = boundary_conditions.get_matched_boundary_conditions()
    candidate_data = _build_gyroid_candidate_data(vol_porosity)

    result = runner.simulate_and_save_candidate(
        candidate_id=CANDIDATE_ID,
        volume=volume_for_grid,
        candidate_data=candidate_data,
        boundary_conditions=bc,
        output_dir=OUTPUT_ROOT,
        config={"mode": "full_gyroid_pilot", "family": "gyroid_2d"},
        voxel_size_mm=VOXEL_SIZE,
        verify_velocity=True,
        pre_save_gate=check_gyroid_inclusion_gates,
        gate_provenance_key="inclusion_gates",
        git_sha=git_sha,
        timestamp=TIMESTAMP,
    )

    grid = result["grid"]
    sim_result = result["simulation_result"]
    elapsed = result["elapsed_s"]
    print(f"  Grid shape   : {grid['shape']}")
    print(f"  Grid porosity: {grid['porosity']:.4f}")
    if sim_result["converged"]:
        print(f"  PASS: Converged in {elapsed:.1f}s ({sim_result['iterations']} iter)")
    else:
        print(f"  FAIL: Did NOT converge in {elapsed:.1f}s")

    vel = sim_result["velocity"]
    vx, vz = vel["vx"], vel["vz"]
    print(f"  vx shape: {vx.shape}")
    print(f"  vx range: [{vx.min():.3f}, {vx.max():.3f}]")
    print(f"  vz range: [{vz.min():.3f}, {vz.max():.3f}]")

    gate_info = result["gate_info"]
    solid_frac_z25 = gate_info["solid_fraction_z25"]
    transverse_ratio = gate_info["transverse_max_ratio_z25"]
    porosity_pass = gate_info["porosity_gate_pass"]
    transverse_pass = gate_info["transverse_gate_pass"]
    sf_lo, sf_hi = SOLID_FRAC_GATE

    print("\n[4] Checking inclusion gates (spec section 3)...")
    print(
        f"  solid_fraction@z=25   : {solid_frac_z25:.4f}  gate [{sf_lo},{sf_hi}]  -> {'PASS' if porosity_pass else 'FAIL'}"
    )
    print(
        f"  transverse_max_ratio  : {transverse_ratio:.6f}  gate >1e-4            -> {'PASS' if transverse_pass else 'FAIL'}"
    )

    if not porosity_pass:
        print("\n  FAIL: POROSITY GATE FAILED. Artifact NOT written.")
        print(f"    solid_fraction@z25={solid_frac_z25:.4f} outside [{sf_lo},{sf_hi}].")
        print("    Adjust GYROID_PARAMS threshold and re-run.")
        sys.exit(1)

    if not transverse_pass:
        print("\n  FAIL: TRANSVERSE FLOW GATE FAILED. Artifact NOT written.")
        sys.exit(1)

    print("  PASS: Both inclusion gates PASSED.")

    saved_paths = result["saved_paths"]
    vel_path = saved_paths["velocity_field"]
    prov_path = saved_paths["provenance"]
    print(f"\n[5-6] Saved candidate results to: {OUTPUT_ROOT / CANDIDATE_ID}")
    for key, path_str in saved_paths.items():
        print(f"  {key:15s}: {path_str}")

    print("\n=== Gyroid Stage 4 artifact COMPLETE ===")
    print(f"  velocity_field.npz : {vel_path}")
    print(f"  provenance.json    : {prov_path}")
    print(f"  solid_fraction@z25 : {solid_frac_z25:.4f}  PASS in gate")
    print(f"  transverse_ratio   : {transverse_ratio:.6f}  PASS above 1e-4")
    print("\nNow commit to coldplate-design-engine and run the SNR pilot.")


if __name__ == "__main__":
    main()
