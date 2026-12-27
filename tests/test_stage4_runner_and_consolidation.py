"""Unit tests for Stage 4/Stage 5 constant consolidation, shared helpers, and emitters."""

import importlib.util
import json
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from stage4_cfd import cht_gate
from stage4_sim import boundary_conditions as s4_bc
from stage4_sim import compare as stage4_compare
from stage4_sim import runner as stage4_runner
from stage5_thermal import boundary_conditions as s5_bc
from stage5_thermal import compare as stage5_compare
from stage5_thermal import coupling as stage5_coupling
from stage5_thermal import load_cases as stage5_load_cases

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_script_module(script_name: str):
    script_path = REPO_ROOT / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(script_path.stem, script_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestConsolidatedConstantsAndGuards:
    """Verify single-source benchmark constants and deduplicated validation guards."""

    def test_evidence_tiers_reexported_from_stage4_compare(self):
        for attr in (
            "EVIDENCE_TIER_DARCY",
            "EVIDENCE_TIER_HEURISTIC",
            "EVIDENCE_TIER_CHT",
            "EVIDENCE_TIER_SYNTHETIC_FIXTURE",
        ):
            assert getattr(stage5_compare, attr) == getattr(stage4_compare, attr)

    def test_locked_benchmark_conditions_derived_from_canonical_envelope(self):
        env = stage4_compare.LOCKED_PHYSICAL_ENVELOPE
        cond = stage5_load_cases.LOCKED_BENCHMARK_CONDITIONS

        assert "target_pumping_power_w" in env
        assert "pumping_power_w" in cond
        assert cond["size_mm"] == env["size_mm"]
        assert cond["k_solid_w_m_k"] == env["k_solid_w_m_k"]
        assert cond["fluid"] == env["fluid"]
        assert cond["inlet_temperature_c"] == env["inlet_temperature_c"]
        assert cond["total_heat_load_w"] == env["total_heat_load_w"]
        assert cond["pumping_power_w"] == env["target_pumping_power_w"]
        assert cond["max_pressure_drop_pa"] == env["max_pressure_drop_pa"]
        assert cond["pumping_power_tolerance"] == env["pumping_power_tolerance"]

    def test_cht_gate_constants_match_canonical_envelope(self):
        env = stage4_compare.LOCKED_PHYSICAL_ENVELOPE
        assert cht_gate.COPPER_K_W_M_K == env["k_solid_w_m_k"]
        assert cht_gate.INLET_TEMP_C == env["inlet_temperature_c"]
        assert cht_gate.DOMAIN_SIZE_MM == env["size_mm"]

    def test_no_duplicate_evidence_tier_literal_definitions_in_downstream_modules(self):
        tier_literals = (
            '"EXPLORATORY_DARCY"',
            '"EXPLORATORY_HEURISTIC"',
            '"CALIBRATED_NAVIER_STOKES_CHT"',
            '"SYNTHETIC_TEST_FIXTURE"',
        )
        for rel_path in (
            "src/stage5_thermal/compare.py",
            "src/stage5_thermal/load_cases.py",
            "src/stage4_cfd/cht_gate.py",
        ):
            text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
            for literal in tier_literals:
                assert literal not in text, (
                    f"Duplicate literal {literal} found in {rel_path}"
                )

    def test_generate_two_regime_decision_report_preserves_error_messages(self):
        with pytest.raises(
            ValueError,
            match="darcy_decision must have evidence_tier=EXPLORATORY_DARCY, got 'EXPLORATORY_HEURISTIC'",
        ):
            stage5_compare.generate_two_regime_decision_report(
                darcy_decision={"evidence_tier": stage4_compare.EVIDENCE_TIER_HEURISTIC}
            )

        with pytest.raises(
            ValueError,
            match="cht_decision must have evidence_tier=CALIBRATED_NAVIER_STOKES_CHT to populate Section B, got 'EXPLORATORY_DARCY'",
        ):
            stage5_compare.generate_two_regime_decision_report(
                cht_decision={"evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY}
            )


class TestStage5CouplingHelper:
    """Verify shared thermal field setup helper in stage5_thermal.coupling."""

    def test_prepare_coupled_thermal_fields_with_and_without_flow_h(self):
        vol = np.ones((6, 6, 6), dtype=np.uint8)
        vol[2:4, 2:4, 2:4] = 0
        vel = {
            "vx": np.zeros((6, 6, 6), dtype=np.float64),
            "vy": np.zeros((6, 6, 6), dtype=np.float64),
            "vz": np.where(vol == 1, 0.2, 0.0),
        }
        candidate = {
            "geometry": vol,
            "velocity": vel,
            "grid_info": {"voxel_size_mm": 0.2},
        }
        bc_with_h = s5_bc.get_matched_thermal_boundary_conditions()
        bc_with_h["use_flow_informed_h"] = True

        out_vol, out_vel, voxel_mm, k_field, h_field = (
            stage5_coupling._prepare_coupled_thermal_fields(candidate, bc_with_h)
        )
        assert out_vol is vol
        assert out_vel is vel
        assert voxel_mm == 0.2
        assert k_field.shape == vol.shape
        assert h_field is not None
        assert h_field.shape == vol.shape
        assert np.all(h_field[vol == 0] == 0.0)
        assert np.any(h_field[vol == 1] > 0.0)

        bc_no_h = dict(bc_with_h)
        bc_no_h["use_flow_informed_h"] = False
        _, _, _, k_field_2, h_field_2 = stage5_coupling._prepare_coupled_thermal_fields(
            candidate, bc_no_h
        )
        assert np.array_equal(k_field_2, k_field)
        assert h_field_2 is None


class TestStage4RunnerAndEmitters:
    """Verify shared Stage 4 runner, CLI finalization, and emitter scripts."""

    @staticmethod
    def _make_small_candidate_data(candidate_id: str):
        return {
            "provenance": {
                "stage": "stage3_geometry",
                "stage2_source": {"family": "test_family", "seed": 7},
            },
            "metadata": {"candidate_id": candidate_id, "type": "test_volume"},
        }

    def test_simulate_and_save_candidate_writes_complete_artifacts_and_provenance(
        self, tmp_path
    ):
        vol = np.ones((8, 8, 8), dtype=np.uint8)
        vol[3:5, 3:5, 2:6] = 0
        bc = s4_bc.get_matched_boundary_conditions()
        cid = "unit_test_candidate"

        res = stage4_runner.simulate_and_save_candidate(
            candidate_id=cid,
            volume=vol,
            candidate_data=self._make_small_candidate_data(cid),
            boundary_conditions=bc,
            output_dir=tmp_path,
            config={"mode": "unit_test"},
            voxel_size_mm=0.1,
        )

        assert res["saved"] is True
        assert res["simulation_result"]["converged"] is True
        cand_dir = tmp_path / cid
        for fname in (
            "metrics.json",
            "solver_info.json",
            "pressure_field.npy",
            "velocity_field.npz",
            "provenance.json",
        ):
            assert (cand_dir / fname).exists(), f"Missing {fname}"

        with open(cand_dir / "provenance.json") as f:
            prov = json.load(f)
        grid_meta = prov["simulation"]["grid"]
        assert grid_meta["shape"] == [8, 8, 8]
        assert (
            isinstance(grid_meta["hydraulic_diameter_m"], float)
            and grid_meta["hydraulic_diameter_m"] > 0.0
        )
        assert (
            isinstance(grid_meta["k_fluid_m2"], float) and grid_meta["k_fluid_m2"] > 0.0
        )

    def test_simulate_and_save_candidate_skip_non_converged(self, tmp_path):
        vol = np.ones((6, 6, 6), dtype=np.uint8)
        bc = s4_bc.get_matched_boundary_conditions()
        cid = "non_converged_cand"

        fake_sim = {
            "converged": False,
            "iterations": 10,
            "solve_time_s": 0.01,
            "tolerance": 1e-6,
            "pressure": np.zeros((6, 6, 6)),
            "velocity": {
                "vx": np.zeros((6, 6, 6)),
                "vy": np.zeros((6, 6, 6)),
                "vz": np.zeros((6, 6, 6)),
            },
        }
        with mock.patch("stage4_sim.solver.run_flow_simulation", return_value=fake_sim):
            res = stage4_runner.simulate_and_save_candidate(
                candidate_id=cid,
                volume=vol,
                candidate_data=self._make_small_candidate_data(cid),
                boundary_conditions=bc,
                output_dir=tmp_path,
                config={"mode": "full"},
                skip_non_converged=True,
            )

        assert res["saved"] is False
        assert res["skipped_reason"] == "non_converged"
        assert not (tmp_path / cid).exists()

    def test_simulate_and_save_candidate_pre_save_gate_blocks_writes(self, tmp_path):
        vol = np.ones((6, 6, 6), dtype=np.uint8)
        bc = s4_bc.get_matched_boundary_conditions()
        cid = "gated_out_cand"

        def failing_gate(grid, sim_result):
            return False, {"porosity_gate_pass": False, "transverse_gate_pass": False}

        res = stage4_runner.simulate_and_save_candidate(
            candidate_id=cid,
            volume=vol,
            candidate_data=self._make_small_candidate_data(cid),
            boundary_conditions=bc,
            output_dir=tmp_path,
            config={"mode": "pilot"},
            pre_save_gate=failing_gate,
            gate_provenance_key="inclusion_gates",
        )

        assert res["saved"] is False
        assert res["gate_passed"] is False
        assert res["gate_info"] == {
            "porosity_gate_pass": False,
            "transverse_gate_pass": False,
        }
        assert not (tmp_path / cid).exists()

    def test_finalize_stage4_run_writes_comparison_summary_and_manifest(self, tmp_path):
        bc = s4_bc.get_matched_boundary_conditions()
        results = []
        for idx in (1, 2):
            vol = np.ones((6, 6, 6), dtype=np.uint8)
            vol[2:4, 2:4, 2:4] = 0 if idx == 2 else 1
            cid = f"cand_{idx}"
            res = stage4_runner.simulate_and_save_candidate(
                candidate_id=cid,
                volume=vol,
                candidate_data=self._make_small_candidate_data(cid),
                boundary_conditions=bc,
                output_dir=tmp_path,
                config={"mode": "smoke"},
            )
            results.append(res)

        finalized = stage4_runner.finalize_stage4_run(
            results,
            tmp_path,
            {"mode": "smoke", "top_k": 2},
            git_sha="a" * 40,
        )
        assert finalized["matched_conditions"]["matched"] is True
        for fname in (
            "comparison.json",
            "comparison_summary.md",
            "stage4_summary.json",
            "run_manifest.json",
        ):
            assert (tmp_path / fname).exists(), f"Missing {fname}"

    def test_emit_stage4_controls_records_hydraulic_diameter_k_fluid_and_topobridge_keys(
        self, tmp_path
    ):
        controls_mod = _load_script_module("emit_stage4_controls.py")
        vol = controls_mod.make_single_obstruction(10, 10, 10)
        git_sha = "b" * 40

        summary = controls_mod.run_control(
            name="test_single_obstruction_ctrl",
            volume=vol,
            geometry_type="single_obstruction",
            description="Test single obstruction control",
            git_sha=git_sha,
            output_dir=tmp_path,
        )

        assert summary["converged"] is True
        assert summary["shape"] == (10, 10, 10)
        cand_dir = tmp_path / "test_single_obstruction_ctrl"
        for fname in (
            "metrics.json",
            "solver_info.json",
            "pressure_field.npy",
            "velocity_field.npz",
            "provenance.json",
        ):
            assert (cand_dir / fname).exists()

        with open(cand_dir / "provenance.json") as f:
            prov = json.load(f)

        # New required Stage 4 grid permeability metadata (fixes drift)
        grid_meta = prov["simulation"]["grid"]
        assert (
            isinstance(grid_meta["hydraulic_diameter_m"], float)
            and grid_meta["hydraulic_diameter_m"] > 0.0
        )
        assert (
            isinstance(grid_meta["k_fluid_m2"], float) and grid_meta["k_fluid_m2"] > 0.0
        )

        # Preserved TopoBridge provenance keys
        assert prov["git_sha"] == git_sha
        assert prov["stage"] == "stage4_sim"
        assert prov["control_type"] == "single_obstruction"
        assert "timestamp" in prov
        stage2_src = prov["stage3_source"]["provenance"]["stage2_source"]
        assert stage2_src["family"] == "single_obstruction"
        assert "seed" in stage2_src
        assert "porosity" in grid_meta
        assert grid_meta["shape"] == [10, 10, 10]
        assert "flow_direction" in prov["simulation"]["boundary_conditions"]
        assert prov["simulation"]["solver"]["converged"] is True

    def test_emit_stage4_gyroid_inclusion_gate_rejects_uniform_flow_without_writing(
        self, tmp_path
    ):
        gyroid_mod = _load_script_module("emit_stage4_gyroid.py")
        # Construct a 30-deep uniform-flow velocity field where solid_fraction@z=25 == 0 and transverse == 0
        zeros = np.zeros((4, 4, 26), dtype=np.float64)
        ones = np.ones((4, 4, 26), dtype=np.float64)
        passed, gate_info = gyroid_mod.check_gyroid_inclusion_gates(
            grid={"shape": (4, 4, 26)},
            sim_result={"velocity": {"vx": zeros, "vy": zeros, "vz": ones}},
        )
        assert passed is False
        assert gate_info["porosity_gate_pass"] is False
        assert gate_info["transverse_gate_pass"] is False
