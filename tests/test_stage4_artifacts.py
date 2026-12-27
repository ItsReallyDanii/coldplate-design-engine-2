"""Regression tests for committed Stage 4 simulation artifacts.

Verifies artifact completeness, valid solver provenance (git_sha and calibrated
permeability metadata), Stage 5 loadability via ``load_stage4_candidate``, and
unclamped convective heat transfer coefficients under calibrated Darcy flow.
"""

import json
import re
from pathlib import Path

import numpy as np
import pytest

from stage4_sim import mesh_or_grid as s4_grid
from stage5_thermal import boundary_conditions as s5_bc
from stage5_thermal import load_cases as s5_load

REPO_ROOT = Path(__file__).resolve().parent.parent
STAGE4_FULL_DIR = REPO_ROOT / "results" / "stage4_sim_full"
STAGE4_SMOKE_DIR = REPO_ROOT / "results" / "stage4_sim_smoke"

REQUIRED_CANDIDATE_FILES = (
    "pressure_field.npy",
    "velocity_field.npz",
    "metrics.json",
    "solver_info.json",
    "provenance.json",
)

# Pre-PR #45 uncalibrated commit SHA that produced ~162 m/s velocities
STALE_PRE_PR45_SHAS = {
    "617eb6ab06191e624373f98dea65542e0e460bb7",
    "764d85854961ae982f5690009b4e2a302fe2f6d5",
}

GIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _is_valid_git_sha(sha: object) -> bool:
    return (
        isinstance(sha, str)
        and bool(GIT_SHA_RE.fullmatch(sha))
        and sha not in STALE_PRE_PR45_SHAS
    )


def _is_control_dir(cand_dir: Path) -> bool:
    if cand_dir.name.endswith("_ctrl"):
        return True
    prov_path = cand_dir / "provenance.json"
    if prov_path.exists():
        with open(prov_path, "r") as f:
            prov = json.load(f)
        if prov.get("stage3_source", {}).get("metadata", {}).get("control") is True:
            return True
    return False


def _discover_candidate_dirs(root: Path):
    return sorted(p for p in root.iterdir() if p.is_dir())


def _compute_unclamped_fluid_fraction(candidate: dict) -> float:
    geometry = candidate["geometry"]
    fluid_mask = geometry == 1
    assert np.any(fluid_mask), f"{candidate['candidate_id']} has no fluid voxels"

    vel = candidate["velocity"]
    v_mag = np.sqrt(
        vel["vx"][fluid_mask] ** 2
        + vel["vy"][fluid_mask] ** 2
        + vel["vz"][fluid_mask] ** 2
    )

    voxel_size_mm = float(candidate["grid_info"]["voxel_size_mm"])
    d_h = s4_grid.compute_hydraulic_diameter(fluid_mask, voxel_size_mm=voxel_size_mm)
    channel_length_m = geometry.shape[2] * (voxel_size_mm / 1000.0)

    bc5 = s5_bc.get_matched_thermal_boundary_conditions()
    h_vals = s5_bc.estimate_convective_coefficient_array(
        v_mag,
        bc5,
        length_scale_m=d_h,
        channel_length_m=channel_length_m,
    )
    h_max = bc5.get("h_max_w_m2_k", s5_bc.H_MAX_W_M2_K)
    return float(np.mean(h_vals < h_max))


class TestStage4FullArtifacts:
    """Integrity checks for committed artifacts in results/stage4_sim_full/."""

    def test_non_control_candidates_complete_loadable_and_unclamped(self):
        assert STAGE4_FULL_DIR.exists(), f"Missing directory: {STAGE4_FULL_DIR}"

        non_control_dirs = [
            d for d in _discover_candidate_dirs(STAGE4_FULL_DIR)
            if not _is_control_dir(d)
        ]
        non_control_ids = {d.name for d in non_control_dirs}
        assert {
            "candidate_01_diamond_2d_s1127",
            "candidate_02_diamond_2d_s1045",
            "candidate_gyroid_3d_s0000",
        }.issubset(non_control_ids)

        for cand_dir in non_control_dirs:
            cid = cand_dir.name
            for fname in REQUIRED_CANDIDATE_FILES:
                assert (cand_dir / fname).exists(), f"{cid} missing required file: {fname}"

            cand = s5_load.load_stage4_candidate(str(STAGE4_FULL_DIR), cid)

            assert cand["geometry"].shape == (50, 50, 50), f"{cid} geometry shape mismatch"
            assert cand["pressure"].shape == (50, 50, 50), f"{cid} pressure shape mismatch"
            for comp in ("vx", "vy", "vz", "vx_f", "vy_f", "vz_f"):
                assert comp in cand["velocity"], f"{cid} missing velocity key: {comp}"
                arr = cand["velocity"][comp]
                assert np.all(np.isfinite(arr)), f"{cid} velocity {comp} has non-finite values"
            for comp in ("vx", "vy", "vz"):
                assert cand["velocity"][comp].shape == (50, 50, 50), f"{cid} velocity {comp} shape mismatch"

            prov = cand["provenance"]
            assert _is_valid_git_sha(prov.get("git_sha")), (
                f"{cid} has invalid or stale git_sha: {prov.get('git_sha')!r}"
            )

            grid_meta = prov.get("simulation", {}).get("grid", {})
            assert isinstance(grid_meta.get("hydraulic_diameter_m"), (int, float))
            assert grid_meta["hydraulic_diameter_m"] > 0.0
            assert isinstance(grid_meta.get("k_fluid_m2"), (int, float))
            assert grid_meta["k_fluid_m2"] > 0.0
            assert isinstance(grid_meta.get("interfacial_area_scale"), (int, float))
            assert 0.0 < grid_meta["interfacial_area_scale"] <= 1.0

            assert cand["solver_info"].get("converged") is True, f"{cid} did not converge"

            unclamped_frac = _compute_unclamped_fluid_fraction(cand)
            assert unclamped_frac >= 0.95, (
                f"{cid} has only {unclamped_frac * 100:.2f}% unclamped fluid voxels "
                f"(expected >= 95%)"
            )

    def test_control_candidates_fresh_and_topobridge_compatible(self):
        assert STAGE4_FULL_DIR.exists(), f"Missing directory: {STAGE4_FULL_DIR}"

        control_dirs = [
            d for d in _discover_candidate_dirs(STAGE4_FULL_DIR)
            if _is_control_dir(d)
        ]
        control_ids = {d.name for d in control_dirs}
        assert {
            "baseline_uniform_channel_ctrl",
            "baseline_single_obstruction_ctrl",
        }.issubset(control_ids)

        for cand_dir in control_dirs:
            cid = cand_dir.name
            vel_path = cand_dir / "velocity_field.npz"
            prov_path = cand_dir / "provenance.json"
            assert vel_path.exists(), f"{cid} missing velocity_field.npz"
            assert prov_path.exists(), f"{cid} missing provenance.json"

            vf = np.load(vel_path, allow_pickle=False)
            assert {"vx", "vy", "vz", "vx_f", "vy_f", "vz_f"}.issubset(set(vf.keys())), (
                f"{cid} missing required cell/face velocity keys: {sorted(vf.keys())}"
            )
            for comp in ("vx", "vy", "vz"):
                assert vf[comp].shape == (50, 50, 50), f"{cid} {comp} shape mismatch"
                assert np.all(np.isfinite(vf[comp])), f"{cid} {comp} has non-finite values"
            for comp in ("vx_f", "vy_f", "vz_f"):
                assert np.all(np.isfinite(vf[comp])), f"{cid} {comp} has non-finite values"

            with open(prov_path, "r") as f:
                prov = json.load(f)

            assert _is_valid_git_sha(prov.get("git_sha")), (
                f"{cid} has invalid or stale git_sha: {prov.get('git_sha')!r}"
            )
            # TopoBridge provenance keys must remain intact
            assert "timestamp" in prov
            assert prov.get("stage") == "stage4_sim"
            stage2_src = prov["stage3_source"]["provenance"]["stage2_source"]
            assert "family" in stage2_src
            assert "seed" in stage2_src
            sim_meta = prov["simulation"]
            assert "porosity" in sim_meta["grid"]
            assert sim_meta["grid"]["shape"] == [50, 50, 50]
            assert "flow_direction" in sim_meta["boundary_conditions"]
            assert sim_meta["solver"]["converged"] is True

            # Complete Stage 4 artifact files and permeability/type metadata
            for fname in REQUIRED_CANDIDATE_FILES:
                assert (cand_dir / fname).exists(), f"{cid} missing required file: {fname}"
            meta = prov["stage3_source"]["metadata"]
            assert meta.get("type"), f"{cid} missing stage3_source.metadata.type"
            assert isinstance(sim_meta["grid"].get("hydraulic_diameter_m"), (int, float))
            assert sim_meta["grid"]["hydraulic_diameter_m"] > 0.0
            assert isinstance(sim_meta["grid"].get("k_fluid_m2"), (int, float))
            assert sim_meta["grid"]["k_fluid_m2"] > 0.0
            assert isinstance(sim_meta["grid"].get("interfacial_area_scale"), (int, float))
            assert 0.0 < sim_meta["grid"]["interfacial_area_scale"] <= 1.0

    def test_control_candidates_loadable_in_stage5_with_physical_velocity_ordering(self):
        uniform = s5_load.load_stage4_candidate(
            str(STAGE4_FULL_DIR), "baseline_uniform_channel_ctrl"
        )
        obstruction = s5_load.load_stage4_candidate(
            str(STAGE4_FULL_DIR), "baseline_single_obstruction_ctrl"
        )

        assert uniform["geometry"].shape == (50, 50, 50)
        assert obstruction["geometry"].shape == (50, 50, 50)
        assert np.all(uniform["geometry"] == 1)
        assert np.isclose(np.mean(obstruction["geometry"] == 1), 0.976, atol=1e-6)
        assert uniform["solver_info"].get("converged") is True
        assert obstruction["solver_info"].get("converged") is True

        dh_uniform = uniform["provenance"]["simulation"]["grid"]["hydraulic_diameter_m"]
        dh_obs = obstruction["provenance"]["simulation"]["grid"]["hydraulic_diameter_m"]
        k_uniform = uniform["provenance"]["simulation"]["grid"]["k_fluid_m2"]
        k_obs = obstruction["provenance"]["simulation"]["grid"]["k_fluid_m2"]
        assert dh_obs < dh_uniform
        assert k_obs < k_uniform

        v_uniform = uniform["metrics"]["simulated_quantities"]["velocity_statistics"]["v_mean_m_s"]
        v_obs = obstruction["metrics"]["simulated_quantities"]["velocity_statistics"]["v_mean_m_s"]
        q_uniform = uniform["metrics"]["simulated_quantities"]["flow_rate"]["flow_rate_lpm"]
        q_obs = obstruction["metrics"]["simulated_quantities"]["flow_rate"]["flow_rate_lpm"]

        # Obstruction must be slower than unobstructed uniform duct at identical pressure drop
        assert v_obs < v_uniform
        assert q_obs < q_uniform
        assert v_obs < 500.0, f"Unphysical supersonic velocity artifact persisted: {v_obs} m/s"

        # Under turbulent Darcy-Weisbach friction at 1000 Pa, both open-duct controls
        # must achieve 0.0% Stage 5 convection clamping and record friction diagnostics.
        for label, cand in (("uniform", uniform), ("obstruction", obstruction)):
            unclamped_frac = _compute_unclamped_fluid_fraction(cand)
            assert unclamped_frac == 1.0, (
                f"{label} control has {(1.0 - unclamped_frac) * 100:.2f}% Stage 5 convection clamping "
                "(expected 0.0%)"
            )
            fd = cand["metrics"]["simulated_quantities"].get("friction_diagnostics", {})
            assert fd.get("friction_model") in ("turbulent_dw", "turbulent_dw_minor")
            assert fd.get("flow_regime") == "turbulent"
            assert fd.get("f_eff_over_f_lam", 0.0) > 1.0
            assert fd.get("outer_iterations", 0) >= 2


class TestStage4SmokeAndManifests:
    """Integrity checks for Stage 4 smoke artifacts and run manifests."""

    @pytest.mark.parametrize("stage4_dir", [STAGE4_FULL_DIR, STAGE4_SMOKE_DIR])
    def test_run_manifest_has_valid_git_sha(self, stage4_dir: Path):
        manifest_path = stage4_dir / "run_manifest.json"
        assert manifest_path.exists(), f"Missing manifest: {manifest_path}"
        with open(manifest_path, "r") as f:
            manifest = json.load(f)
        assert _is_valid_git_sha(manifest.get("git_sha")), (
            f"{manifest_path} has invalid or stale git_sha: {manifest.get('git_sha')!r}"
        )

    def test_smoke_candidates_complete_loadable_and_unclamped(self):
        assert STAGE4_SMOKE_DIR.exists(), f"Missing directory: {STAGE4_SMOKE_DIR}"

        smoke_dirs = _discover_candidate_dirs(STAGE4_SMOKE_DIR)
        assert len(smoke_dirs) >= 2

        for cand_dir in smoke_dirs:
            cid = cand_dir.name
            for fname in REQUIRED_CANDIDATE_FILES:
                assert (cand_dir / fname).exists(), f"{cid} missing required file: {fname}"

            cand = s5_load.load_stage4_candidate(str(STAGE4_SMOKE_DIR), cid)
            assert cand["geometry"].shape == cand["pressure"].shape
            assert cand["solver_info"].get("converged") is True

            prov = cand["provenance"]
            assert _is_valid_git_sha(prov.get("git_sha")), (
                f"smoke/{cid} has invalid or stale git_sha: {prov.get('git_sha')!r}"
            )
            grid_meta = prov.get("simulation", {}).get("grid", {})
            assert isinstance(grid_meta.get("hydraulic_diameter_m"), (int, float))
            assert grid_meta["hydraulic_diameter_m"] > 0.0
            assert isinstance(grid_meta.get("k_fluid_m2"), (int, float))
            assert grid_meta["k_fluid_m2"] > 0.0
            assert isinstance(grid_meta.get("interfacial_area_scale"), (int, float))
            assert 0.0 < grid_meta["interfacial_area_scale"] <= 1.0
            for comp in ("vx_f", "vy_f", "vz_f"):
                assert comp in cand["velocity"], f"smoke/{cid} missing staggered velocity key: {comp}"

            unclamped_frac = _compute_unclamped_fluid_fraction(cand)
            assert unclamped_frac >= 0.95, (
                f"smoke/{cid} has only {unclamped_frac * 100:.2f}% unclamped fluid voxels "
                f"(expected >= 95%)"
            )

    def test_stage5_thermal_smoke_artifacts_record_interfacial_area_scale(self):
        stage5_smoke_dir = REPO_ROOT / "results" / "stage5_thermal_smoke"
        assert stage5_smoke_dir.exists(), f"Missing directory: {stage5_smoke_dir}"
        cand_dirs = _discover_candidate_dirs(stage5_smoke_dir)
        assert len(cand_dirs) == 2
        for cand_dir in cand_dirs:
            with open(cand_dir / "provenance.json", "r") as f:
                prov = json.load(f)
            ts_scale = prov.get("thermal_simulation", {}).get("interfacial_area_scale")
            s4_scale = (
                prov.get("stage4_source", {})
                .get("provenance", {})
                .get("simulation", {})
                .get("grid", {})
                .get("interfacial_area_scale")
            )
            assert isinstance(ts_scale, (int, float)) and 0.0 < ts_scale <= 1.0
            assert isinstance(s4_scale, (int, float)) and 0.0 < s4_scale <= 1.0
            assert ts_scale == pytest.approx(s4_scale, rel=1e-12)
