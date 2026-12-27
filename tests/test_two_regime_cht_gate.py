"""
Tests for the two-regime wetted-area & flow-capacity selection rule,
six locked unseen shifting heat maps, matched pumping-power enforcement,
exploratory heuristic tier isolation, and strict external Navier-Stokes CHT adapter.
"""

import csv
import json
import numpy as np
import pytest

from stage4_sim import compare as stage4_compare
from stage5_thermal import cli as stage5_cli, load_cases, compare as stage5_compare
from stage4_cfd import cht_gate


def _build_explicit_per_map(w_unseen_k: float) -> dict:
    """Explicit synthetic per-map values for unit-test-only fixture candidates."""
    return {
        "unseen_downstream_strip": round(w_unseen_k, 2),
        "unseen_edge_mid_bot": round(w_unseen_k - 1.4, 2),
        "unseen_edge_mid_top": round(w_unseen_k - 1.2, 2),
        "unseen_corner_inlet_bot": round(w_unseen_k - 2.1, 2),
        "unseen_corner_outlet_top": round(w_unseen_k - 0.8, 2),
        "unseen_dual_diagonal": round(w_unseen_k - 1.7, 2),
    }


def make_synthetic_18_candidate_fixture(
    evidence_tier: str = stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE,
) -> dict:
    """
    Synthetic 18-candidate unit-test fixture tagged explicitly as
    SYNTHETIC_TEST_FIXTURE by default so it can never enter production
    engineering reports.
    """
    candidates = [
        load_cases._make_benchmark_candidate(
            candidate_id="diamond_p3_t00",
            family="tpms_diamond",
            w_unseen_k=89.48,
            dp_pa=2814.12,
            q_lpm=3.20,
            wetted_area_cm2=13.94,
            per_map_temperatures_k={
                "unseen_downstream_strip": 89.48,
                "unseen_edge_mid_bot": 78.31,
                "unseen_edge_mid_top": 79.60,
                "unseen_corner_inlet_bot": 81.20,
                "unseen_corner_outlet_top": 86.90,
                "unseen_dual_diagonal": 83.50,
            },
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            candidate_id="straight_ch_12_d50",
            family="straight_channel",
            w_unseen_k=90.58,
            dp_pa=2065.09,
            q_lpm=4.36,
            wetted_area_cm2=13.80,
            per_map_temperatures_k={
                "unseen_downstream_strip": 87.32,
                "unseen_edge_mid_bot": 90.58,
                "unseen_edge_mid_top": 89.90,
                "unseen_corner_inlet_bot": 88.40,
                "unseen_corner_outlet_top": 89.10,
                "unseen_dual_diagonal": 88.75,
            },
            evidence_tier=evidence_tier,
        ),
        # High-resistance serpentines (Q < 2.0 LPM)
        load_cases._make_benchmark_candidate(
            "serpentine_3p", "serpentine", 144.86, 5389.22, 1.67, 11.40,
            per_map_temperatures_k=_build_explicit_per_map(144.86),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "serpentine_4p", "serpentine", 158.81, 7031.25, 1.28, 12.10,
            per_map_temperatures_k=_build_explicit_per_map(158.81),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "serpentine_2p", "serpentine", 118.40, 4736.84, 1.90, 9.60,
            per_map_temperatures_k=_build_explicit_per_map(118.40),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "serpentine_5p", "serpentine", 167.20, 8823.53, 1.02, 12.60,
            per_map_temperatures_k=_build_explicit_per_map(167.20),
            evidence_tier=evidence_tier,
        ),
        # Sparse pin-fins (wetted_area_cm2 <= 8.75 cm^2)
        load_cases._make_benchmark_candidate(
            "pin_fin_sparse_4x4", "pin_fin", 143.97, 1578.95, 5.70, 6.10,
            per_map_temperatures_k=_build_explicit_per_map(143.97),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "pin_fin_sparse_5x5", "pin_fin", 136.42, 1730.77, 5.20, 7.25,
            per_map_temperatures_k=_build_explicit_per_map(136.42),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "pin_fin_sparse_6x6", "pin_fin", 124.78, 1914.89, 4.70, 8.75,
            per_map_temperatures_k=_build_explicit_per_map(124.78),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "pin_fin_staggered_5x5", "pin_fin", 131.55, 1836.73, 4.90, 8.10,
            per_map_temperatures_k=_build_explicit_per_map(131.55),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "pin_fin_staggered_4x4", "pin_fin", 139.84, 1666.67, 5.40, 6.80,
            per_map_temperatures_k=_build_explicit_per_map(139.84),
            evidence_tier=evidence_tier,
        ),
        # Coarse straight channels
        load_cases._make_benchmark_candidate(
            "straight_ch_4_d50", "straight_channel", 121.30, 1384.62, 6.50, 6.90,
            per_map_temperatures_k=_build_explicit_per_map(121.30),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "straight_ch_6_d50", "straight_channel", 110.45, 1551.72, 5.80, 8.40,
            per_map_temperatures_k=_build_explicit_per_map(110.45),
            evidence_tier=evidence_tier,
        ),
        # High-resistance / low-area TPMS variants
        load_cases._make_benchmark_candidate(
            "diamond_p2_t00", "tpms_diamond", 109.60, 1956.52, 4.60, 8.60,
            per_map_temperatures_k=_build_explicit_per_map(109.60),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "diamond_p4_t00", "tpms_diamond", 114.25, 4864.86, 1.85, 16.20,
            per_map_temperatures_k=_build_explicit_per_map(114.25),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "gyroid_p2_t00", "tpms_gyroid", 112.80, 1875.00, 4.80, 8.50,
            per_map_temperatures_k=_build_explicit_per_map(112.80),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "gyroid_p4_t00", "tpms_gyroid", 119.10, 5000.00, 1.80, 15.40,
            per_map_temperatures_k=_build_explicit_per_map(119.10),
            evidence_tier=evidence_tier,
        ),
        load_cases._make_benchmark_candidate(
            "primitive_p2_t00", "tpms_primitive", 126.90, 1698.11, 5.30, 7.65,
            per_map_temperatures_k=_build_explicit_per_map(126.90),
            evidence_tier=evidence_tier,
        ),
    ]
    return {
        "benchmark_name": "synthetic_18_candidate_test_fixture",
        "evidence_tier": evidence_tier,
        "conditions": dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
        "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
        "n_candidates": len(candidates),
        "candidates": candidates,
    }


def make_valid_openfoam_cht_payload() -> list:
    """Complete, valid external OpenFOAM chtMultiRegionFoam payload with full provenance."""
    return [
        {
            "candidate_id": "straight_ch_12_d50",
            "family": "straight_channel",
            "pressure_drop_pa": 2065.09,
            "flow_rate_lpm": 4.36,
            "wetted_area_cm2": 13.80,
            "per_map_temperatures_k": {
                "unseen_downstream_strip": 52.10,
                "unseen_edge_mid_bot": 55.40,
                "unseen_edge_mid_top": 55.10,
                "unseen_corner_inlet_bot": 53.80,
                "unseen_corner_outlet_top": 54.60,
                "unseen_dual_diagonal": 54.00,
            },
            "conditions": dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
            "provenance": {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1200000,
                "fine_cell_count": 3600000,
                "continuity_residual": 1.2e-5,
                "energy_residual": 4.5e-7,
                "energy_balance_error_pct": 0.42,
                "pumping_power_error_pct": 0.04,
                "grid_independence_error_pct": 1.45,
                "E_Nu": 1.0,
                "E_f": 1.0,
                "turbulence_model": "kOmegaSST",
                "reynolds_number": 3800.0,
                "max_wall_y_plus": 0.72,
                "paired_closure_results": {
                    "laminar": {"W_unseen_k": 55.40},
                    "kOmegaSST": {"W_unseen_k": 55.40, "max_wall_y_plus": 0.72},
                },
            },
        },
        {
            "candidate_id": "diamond_p3_t00",
            "family": "tpms_diamond",
            "pressure_drop_pa": 2814.12,
            "flow_rate_lpm": 3.20,
            "wetted_area_cm2": 13.94,
            "per_map_temperatures_k": {
                "unseen_downstream_strip": 50.80,
                "unseen_edge_mid_bot": 47.90,
                "unseen_edge_mid_top": 48.20,
                "unseen_corner_inlet_bot": 49.10,
                "unseen_corner_outlet_top": 50.20,
                "unseen_dual_diagonal": 49.50,
            },
            "conditions": dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
            "provenance": {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1800000,
                "fine_cell_count": 5200000,
                "continuity_residual": 2.4e-5,
                "energy_residual": 3.1e-7,
                "energy_balance_error_pct": 0.65,
                "pumping_power_error_pct": 0.06,
                "grid_independence_error_pct": 1.85,
                "E_Nu": 3.5,
                "E_f": 1.0,
                "turbulence_model": "laminar",
                "reynolds_number": 1047.0,
            },
        },
    ]


class TestUnseenShiftingHeatMaps:
    """Verify all six locked unseen shifting heat maps and strict benchmark loading."""

    def test_evidence_tier_constants_defined_in_stage4_and_stage5(self):
        assert stage4_compare.EVIDENCE_TIER_HEURISTIC == "EXPLORATORY_HEURISTIC"
        assert stage5_compare.EVIDENCE_TIER_HEURISTIC == "EXPLORATORY_HEURISTIC"
        assert stage4_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE == "SYNTHETIC_TEST_FIXTURE"
        assert stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE == "SYNTHETIC_TEST_FIXTURE"

    def test_six_locked_unseen_maps_defined(self):
        maps = load_cases.get_unseen_shifting_heat_maps()
        assert len(maps) == 6
        assert "unseen_downstream_strip" in maps
        assert "unseen_edge_mid_bot" in maps
        assert tuple(maps.keys()) == load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES

    def test_heat_map_flux_conserves_100w_total_load(self):
        lx_m, ly_m = 0.020, 0.020
        nx, ny = 32, 32
        cell_area = (lx_m / nx) * (ly_m / ny)
        fluxes = {}
        for name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES:
            q = load_cases.generate_unseen_heat_map_flux(name, nx=nx, ny=ny)
            assert q.shape == (nx, ny)
            assert np.all(q > 0.0)
            total_w = float(np.sum(q) * cell_area)
            assert abs(total_w - 100.0) < 1e-6
            fluxes[name] = q

        q_down = fluxes["unseen_downstream_strip"]
        assert float(np.sum(q_down[nx // 2 :, :])) > float(np.sum(q_down[: nx // 2, :]))

        q_bot = fluxes["unseen_edge_mid_bot"]
        assert float(np.sum(q_bot[:, : ny // 2])) > float(np.sum(q_bot[:, ny // 2 :]))

    def test_make_benchmark_candidate_rejects_missing_per_map_temperatures(self):
        with pytest.raises(ValueError, match="per_map_temperatures_k"):
            load_cases._make_benchmark_candidate(
                candidate_id="serpentine_3p",
                family="serpentine",
                w_unseen_k=144.86,
                dp_pa=5389.22,
                q_lpm=1.67,
                wetted_area_cm2=11.40,
            )

        incomplete_maps = {
            m: 80.0 for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES[:-1]
        }
        with pytest.raises(ValueError, match="unseen_dual_diagonal"):
            load_cases._make_benchmark_candidate(
                candidate_id="serpentine_3p",
                family="serpentine",
                w_unseen_k=80.0,
                dp_pa=5389.22,
                q_lpm=1.67,
                wetted_area_cm2=11.40,
                per_map_temperatures_k=incomplete_maps,
            )

    def test_reference_benchmark_loader_requires_solver_file(self, tmp_path):
        missing_path = tmp_path / "does_not_exist.json"
        with pytest.raises(FileNotFoundError, match="Solver-generated benchmark dataset not found"):
            load_cases.get_reference_18_candidate_benchmark(str(missing_path))

        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        json_path = tmp_path / "solver_benchmark.json"
        json_path.write_text(json.dumps(bench, indent=2))
        loaded = load_cases.get_reference_18_candidate_benchmark(str(json_path))
        assert loaded["n_candidates"] == 18
        assert loaded["evidence_tier"] == stage5_compare.EVIDENCE_TIER_DARCY

    def test_load_shifting_hotspot_benchmark_from_json_and_csv(self, tmp_path):
        bench = make_synthetic_18_candidate_fixture()
        assert bench["n_candidates"] == 18
        assert bench["evidence_tier"] == stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE

        json_path = tmp_path / "benchmark_shifting_hotspots.json"
        json_path.write_text(json.dumps(bench, indent=2))
        loaded = load_cases.load_shifting_hotspot_benchmark(str(json_path))
        assert loaded["n_candidates"] == 18
        assert len(loaded["unseen_heat_maps"]) == 6
        assert loaded["evidence_tier"] == stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE

        # Missing a map in JSON must fail loudly
        broken = json.loads(json_path.read_text())
        del broken["candidates"][0]["per_map_temperatures_k"]["unseen_downstream_strip"]
        broken_path = tmp_path / "broken.json"
        broken_path.write_text(json.dumps(broken))
        with pytest.raises(ValueError, match="unseen_downstream_strip"):
            load_cases.load_shifting_hotspot_benchmark(str(broken_path))

        # CSV with all 6 maps loads cleanly; CSV missing a map fails loudly
        csv_path = tmp_path / "benchmark.csv"
        fieldnames = [
            "candidate_id", "family", "W_unseen_k", "pressure_drop_pa",
            "flow_rate_lpm", "wetted_area_cm2", "evidence_tier",
            *load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES,
        ]
        with open(csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            c0 = bench["candidates"][0]
            row = {
                "candidate_id": c0["candidate_id"],
                "family": c0["family"],
                "W_unseen_k": c0["W_unseen_k"],
                "pressure_drop_pa": c0["pressure_drop_pa"],
                "flow_rate_lpm": c0["flow_rate_lpm"],
                "wetted_area_cm2": c0["wetted_area_cm2"],
                "evidence_tier": c0["evidence_tier"],
                **c0["per_map_temperatures_k"],
            }
            writer.writerow(row)
        loaded_csv = load_cases.load_shifting_hotspot_benchmark(str(csv_path))
        assert loaded_csv["n_candidates"] == 1
        assert loaded_csv["evidence_tier"] == stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE

        broken_csv_path = tmp_path / "broken.csv"
        with open(broken_csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            row["unseen_downstream_strip"] = ""
            writer.writerow(row)
        with pytest.raises(ValueError, match="unseen_downstream_strip"):
            load_cases.load_shifting_hotspot_benchmark(str(broken_csv_path))


class TestStage4MatchedPowerAndHydraulicGuards:
    """Verify matched pumping power (0.15 W +/- 2%) and two-regime hydraulic guards."""

    def test_matched_pumping_power_passes_18_candidate_benchmark(self):
        bench = make_synthetic_18_candidate_fixture()
        check = stage4_compare.verify_matched_pumping_power(
            bench["candidates"],
            target_pumping_power_w=0.15,
            tolerance=0.02,
            max_pressure_drop_pa=30000.0,
        )
        assert check["matched"] is True
        assert check["verification"] == "PASS"
        assert check["max_observed_power_rel_error"] <= 0.02

    def test_pumping_power_mismatch_and_dp_ceiling_rejected(self):
        bad_candidates = [
            {
                "candidate_id": "over_power",
                "pressure_drop_pa": 3000.0,
                "flow_rate_lpm": 4.0,
                "wetted_area_cm2": 14.0,
            },
            {
                "candidate_id": "over_dp_max",
                "pressure_drop_pa": 35000.0,
                "flow_rate_lpm": 0.2571,
                "wetted_area_cm2": 14.0,
            },
        ]
        check = stage4_compare.verify_matched_pumping_power(bad_candidates)
        assert check["matched"] is False
        assert check["verification"] == "FAIL"
        assert len(check["violations"]) == 2

    def test_stage4_two_regime_hydraulic_screen_18_candidates(self):
        bench = make_synthetic_18_candidate_fixture()
        screen = stage4_compare.evaluate_two_regime_hydraulic_screen(bench["candidates"])

        surviving_ids = {c["candidate_id"] for c in screen["surviving_candidates"]}
        rejected_map = {c["candidate_id"]: c["rejection_reasons"] for c in screen["rejected_candidates"]}

        assert surviving_ids == {"diamond_p3_t00", "straight_ch_12_d50"}
        assert "flow_starvation" in rejected_map["serpentine_3p"]
        assert "flow_starvation" in rejected_map["serpentine_4p"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_4x4"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_5x5"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_6x6"]


class TestStage5TwoRegimeSelectionAndTierIsolation:
    """Verify two-regime decision rule, per-map deltas, and strict tier isolation."""

    def test_18_candidate_benchmark_two_surviving_finalists_and_downstream_regression(self):
        bench = make_synthetic_18_candidate_fixture()
        decision = stage5_compare.evaluate_two_regime_selection(
            bench["candidates"],
            command="pytest tests/test_two_regime_cht_gate.py",
        )

        rejected_ids = {r["candidate_id"]: r for r in decision["rejected_candidates"]}
        assert "serpentine_3p" in rejected_ids
        assert "flow_starvation" in rejected_ids["serpentine_3p"]["rejection_reasons"]
        assert "serpentine_4p" in rejected_ids
        assert "flow_starvation" in rejected_ids["serpentine_4p"]["rejection_reasons"]
        for pin_id in ("pin_fin_sparse_4x4", "pin_fin_sparse_5x5", "pin_fin_sparse_6x6"):
            assert pin_id in rejected_ids
            assert "low_wetted_area" in rejected_ids[pin_id]["rejection_reasons"]
            assert 124.78 <= rejected_ids[pin_id]["W_unseen_k"] <= 143.97

        finalists = {f["candidate_id"]: f for f in decision["surviving_finalists"]}
        assert set(finalists.keys()) == {"diamond_p3_t00", "straight_ch_12_d50"}

        diamond = finalists["diamond_p3_t00"]
        straight = finalists["straight_ch_12_d50"]
        assert diamond["W_unseen_k"] == pytest.approx(89.48, abs=1e-2)
        assert straight["W_unseen_k"] == pytest.approx(90.58, abs=1e-2)
        assert diamond["W_reference_minus_candidate_k"] == pytest.approx(1.10, abs=1e-2)
        assert diamond["per_map_deltas_k"]["unseen_downstream_strip"] == pytest.approx(-2.16, abs=1e-2)
        assert diamond["per_map_deltas_k"]["unseen_edge_mid_bot"] == pytest.approx(12.27, abs=1e-2)
        assert diamond["worst_counterexample_map"] == "unseen_downstream_strip"
        assert diamond["worst_map_regression_k"] == pytest.approx(-2.16, abs=1e-2)

        assert diamond["requires_cht_gate"] is True
        assert diamond["manufacturing_approved"] is False
        assert diamond["gate_status"] == "ROUTED_TO_MANDATORY_CHT_GATE"
        assert straight["manufacturing_approved"] is True

        assert decision["worst_counterexample"]["candidate_id"] == "diamond_p3_t00"
        assert decision["worst_counterexample"]["map_name"] == "unseen_downstream_strip"
        assert decision["worst_counterexample"]["delta_k"] == pytest.approx(-2.16, abs=1e-2)

    def test_synthetic_fixture_cannot_enter_engineering_decision_report(self):
        bench = make_synthetic_18_candidate_fixture()
        synthetic_decision = stage5_compare.evaluate_two_regime_selection(bench["candidates"])
        assert synthetic_decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE
        with pytest.raises(ValueError, match="EXPLORATORY_DARCY"):
            stage5_compare.generate_two_regime_decision_report(darcy_decision=synthetic_decision)

    def test_tpms_with_large_darcy_margin_still_blocked_if_downstream_regresses(self):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        subset = [c for c in bench["candidates"] if c["candidate_id"] in ("straight_ch_12_d50", "diamond_p3_t00")]
        for c in subset:
            if c["candidate_id"] == "straight_ch_12_d50":
                c["per_map_temperatures_k"]["unseen_edge_mid_bot"] = 96.50
                c["W_unseen_k"] = 96.50
        decision = stage5_compare.evaluate_two_regime_selection(subset)
        diamond = next(f for f in decision["surviving_finalists"] if f["candidate_id"] == "diamond_p3_t00")
        assert diamond["W_reference_minus_candidate_k"] >= 5.0
        assert diamond["requires_cht_gate"] is True
        assert diamond["manufacturing_approved"] is False

    @pytest.mark.parametrize(
        "tier_a,tier_b",
        [
            (stage5_compare.EVIDENCE_TIER_DARCY, stage5_compare.EVIDENCE_TIER_CHT),
            (stage5_compare.EVIDENCE_TIER_DARCY, stage5_compare.EVIDENCE_TIER_HEURISTIC),
            (stage5_compare.EVIDENCE_TIER_HEURISTIC, stage5_compare.EVIDENCE_TIER_CHT),
        ],
    )
    def test_strict_separation_of_all_evidence_tiers(self, tier_a, tier_b):
        bench = make_synthetic_18_candidate_fixture()
        mixed = [dict(c) for c in bench["candidates"][:2]]
        mixed[0]["evidence_tier"] = tier_a
        mixed[1]["evidence_tier"] = tier_b
        with pytest.raises(ValueError, match="Cannot mix evidence tiers"):
            stage5_compare.evaluate_two_regime_selection(mixed)

    def test_decision_report_contains_required_provenance_and_not_executed_section_b(self):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        darcy_decision = stage5_compare.evaluate_two_regime_selection(
            bench["candidates"],
            command="python src/stage5_thermal/cli.py two-regime",
        )
        report = stage5_compare.generate_two_regime_decision_report(
            darcy_decision=darcy_decision,
            command="python src/stage5_thermal/cli.py two-regime",
        )
        assert "Commit:" in report
        assert "Command:" in report
        assert "EXPLORATORY_DARCY" in report
        assert "unseen_downstream_strip" in report
        assert "-2.16" in report
        assert "+12.27" in report
        assert "Two-Regime Rule Verdict:" in report
        assert "Section A: Exploratory Darcy Screening Results" in report
        assert "Section B: Calibrated Navier-Stokes CHT CFD Verification" in report
        assert "`NOT_EXECUTED`" in report


class TestExploratoryHeuristicIsolationAndTemperatureRise:
    """Verify built-in heuristic emits EXPLORATORY_HEURISTIC, true delta_T_max_k, and never approves."""

    def test_dead_u_mix_removed_from_matched_power_flow(self):
        geom = cht_gate.build_matched_power_geometry("diamond_p3_t00", nx=12, ny=24, nz=4)
        flow = cht_gate._solve_matched_power_flow(geom)
        assert "u_mix" not in flow

    def test_heuristic_benchmark_emits_exploratory_heuristic_and_true_delta_t(self):
        heuristic_run = cht_gate.run_matched_power_cht_gate_benchmark(
            coarse_grid=(12, 24, 4),
            fine_grid=(16, 24, 8),
            command="pytest tests/test_two_regime_cht_gate.py -k heuristic",
        )

        assert heuristic_run["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
        assert heuristic_run["pumping_power_check"]["matched"] is True
        assert heuristic_run["pumping_power_check"]["max_observed_power_rel_error"] <= 0.02

        decision = heuristic_run["decision"]
        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
        assert decision["two_regime_verdict"] == "EXPLORATORY_HEURISTIC_ONLY"
        assert len(decision["unseen_heat_maps"]) == 6

        for cand in heuristic_run["candidates"]:
            assert cand["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
            peak_c_by_map = cand["per_map_peak_temperatures_c"]
            for m, dt_k in cand["per_map_temperatures_k"].items():
                assert dt_k == pytest.approx(peak_c_by_map[m] - cht_gate.INLET_TEMP_C, abs=1e-3)
            max_peak_c = max(peak_c_by_map.values())
            assert cand["W_unseen_k"] == pytest.approx(max_peak_c - 25.0, abs=1e-3)

        # Heuristic tier NEVER grants manufacturing_approved = True (even for reference)
        for finalist in decision["surviving_finalists"]:
            assert finalist["manufacturing_approved"] is False
            assert finalist["gate_status"] == "EXPLORATORY_HEURISTIC_ONLY"

        # Passing EXPLORATORY_HEURISTIC as cht_decision into decision report MUST raise ValueError
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        darcy_decision = stage5_compare.evaluate_two_regime_selection(bench["candidates"])
        with pytest.raises(ValueError, match="CALIBRATED_NAVIER_STOKES_CHT"):
            stage5_compare.generate_two_regime_decision_report(
                darcy_decision=darcy_decision,
                cht_decision=decision,
            )

    def test_reused_lu_operator_matches_single_case_solver_across_all_maps(self):
        grid = (12, 24, 4)
        for cid in ("straight_ch_12_d50", "diamond_p3_t00"):
            geom = cht_gate.build_matched_power_geometry(cid, *grid)
            flow = cht_gate._solve_matched_power_flow(geom)
            operator = cht_gate._build_cht_linear_operator(geom, flow)

            for map_name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES:
                q = load_cases.generate_unseen_heat_map_flux(
                    map_name, nx=grid[0], ny=grid[1], total_heat_load_w=100.0
                )
                reused = cht_gate._solve_cht_with_operator(operator, q)
                direct = cht_gate.solve_matched_power_cht_case(geom, flow, q)

                assert abs(reused["T_peak_c"] - direct["T_peak_c"]) < 1e-10
                assert abs(reused["T_mean_base_c"] - direct["T_mean_base_c"]) < 1e-10
                assert abs(reused["delta_T_max_k"] - direct["delta_T_max_k"]) < 1e-10
                assert reused["converged"] is True
                assert direct["converged"] is True

            # Verify custom inlet temperature and zero-flux edge case
            custom_inlet = 35.0
            q_zero = np.zeros((grid[0], grid[1]), dtype=np.float64)
            op_custom = cht_gate._build_cht_linear_operator(geom, flow, inlet_temp_c=custom_inlet)
            reused_zero = cht_gate._solve_cht_with_operator(op_custom, q_zero)
            direct_zero = cht_gate.solve_matched_power_cht_case(
                geom, flow, q_zero, inlet_temp_c=custom_inlet
            )
            assert abs(reused_zero["T_peak_c"] - custom_inlet) < 1e-6
            assert abs(reused_zero["T_peak_c"] - direct_zero["T_peak_c"]) < 1e-10
            assert reused_zero["converged"] is True

    def test_benchmark_factors_operator_once_per_candidate_and_grid(self, monkeypatch):
        splu_calls = []
        orig_splu = cht_gate.splinalg.splu

        def counting_splu(*args, **kwargs):
            splu_calls.append((args, kwargs))
            return orig_splu(*args, **kwargs)

        monkeypatch.setattr(cht_gate.splinalg, "splu", counting_splu)

        candidates = ("straight_ch_12_d50", "diamond_p3_t00")
        cht_gate.run_matched_power_cht_gate_benchmark(
            candidates=candidates,
            coarse_grid=(12, 24, 4),
            fine_grid=(16, 24, 8),
            allow_high_drag_tpms_override=True,
        )

        # 2 candidates x 2 grids (fine + coarse) = 4 factorizations (not 24)
        assert len(splu_calls) == len(candidates) * 2

    def test_iterative_bicgstab_matches_direct_splu_across_all_maps(self, monkeypatch):
        grid = (12, 24, 4)
        for cid in ("straight_ch_12_d50", "diamond_p3_t00"):
            geom = cht_gate.build_matched_power_geometry(cid, *grid)
            flow = cht_gate._solve_matched_power_flow(geom)

            op_direct = cht_gate._build_cht_linear_operator(geom, flow)
            assert op_direct["solver_mode"] == "direct_lu"

            # Force iterative mode by lowering threshold below n = 1,152
            monkeypatch.setattr(cht_gate, "DIRECT_LU_MAX_CELLS", 0)
            op_iter = cht_gate._build_cht_linear_operator(geom, flow)
            assert op_iter["solver_mode"] == "iterative_bicgstab"
            assert op_iter["lu"] is None
            assert op_iter["A"].format == "csr"
            assert op_iter["A_scaled"].format == "csr"

            for map_name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES:
                q = load_cases.generate_unseen_heat_map_flux(
                    map_name, nx=grid[0], ny=grid[1], total_heat_load_w=100.0
                )
                res_direct = cht_gate._solve_cht_with_operator(op_direct, q)
                res_iter = cht_gate._solve_cht_with_operator(op_iter, q)

                assert res_iter["converged"] is True
                assert res_iter["relative_residual"] < 1e-6
                assert abs(res_iter["T_peak_c"] - res_direct["T_peak_c"]) < 1e-3
                assert abs(res_iter["T_mean_base_c"] - res_direct["T_mean_base_c"]) < 1e-3
                assert abs(res_iter["delta_T_max_k"] - res_direct["delta_T_max_k"]) < 1e-3

            monkeypatch.undo()

    def test_iterative_bicgstab_zero_flux_converges_immediately(self, monkeypatch):
        grid = (12, 24, 4)
        custom_inlet = 37.5
        q_zero = np.zeros((grid[0], grid[1]), dtype=np.float64)

        splu_calls = []
        monkeypatch.setattr(
            cht_gate.splinalg,
            "splu",
            lambda *args, **kwargs: splu_calls.append(args),
        )
        monkeypatch.setattr(cht_gate, "DIRECT_LU_MAX_CELLS", 0)

        for cid in ("straight_ch_12_d50", "diamond_p3_t00"):
            geom = cht_gate.build_matched_power_geometry(cid, *grid)
            flow = cht_gate._solve_matched_power_flow(geom)
            op = cht_gate._build_cht_linear_operator(geom, flow, inlet_temp_c=custom_inlet)
            res = cht_gate._solve_cht_with_operator(op, q_zero)

            assert res["converged"] is True
            assert res["relative_residual"] < 1e-12
            assert abs(res["T_peak_c"] - custom_inlet) < 1e-9
            assert abs(res["T_mean_base_c"] - custom_inlet) < 1e-9
            assert abs(res["delta_T_max_k"]) < 1e-9

        assert len(splu_calls) == 0

    @pytest.mark.parametrize("failure_mode", ["nonzero_info", "nonfinite", "high_residual"])
    def test_iterative_bicgstab_falls_back_to_cached_splu_on_failure(
        self, monkeypatch, failure_mode
    ):
        grid = (12, 24, 4)
        geom = cht_gate.build_matched_power_geometry("diamond_p3_t00", *grid)
        flow = cht_gate._solve_matched_power_flow(geom)
        op_direct = cht_gate._build_cht_linear_operator(geom, flow)

        splu_calls = []
        orig_splu = cht_gate.splinalg.splu

        def counting_splu(*args, **kwargs):
            splu_calls.append((args, kwargs))
            return orig_splu(*args, **kwargs)

        monkeypatch.setattr(cht_gate.splinalg, "splu", counting_splu)
        monkeypatch.setattr(cht_gate, "DIRECT_LU_MAX_CELLS", 0)

        op_iter = cht_gate._build_cht_linear_operator(geom, flow)
        assert op_iter["solver_mode"] == "iterative_bicgstab"
        assert op_iter["lu"] is None
        assert len(splu_calls) == 0

        def failing_bicgstab(A_scaled, b_scaled, x0=None, **kwargs):
            if failure_mode == "nonzero_info":
                return np.asarray(x0, dtype=np.float64).copy(), 1
            if failure_mode == "nonfinite":
                out = np.full(b_scaled.shape, np.nan, dtype=np.float64)
                return out, 0
            # high_residual: return uniform inlet guess with info=0 on non-zero heat flux
            return np.asarray(x0, dtype=np.float64).copy(), 0

        monkeypatch.setattr(cht_gate.splinalg, "bicgstab", failing_bicgstab)

        q1 = load_cases.generate_unseen_heat_map_flux(
            load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES[0],
            nx=grid[0],
            ny=grid[1],
            total_heat_load_w=100.0,
        )
        q2 = load_cases.generate_unseen_heat_map_flux(
            load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES[1],
            nx=grid[0],
            ny=grid[1],
            total_heat_load_w=100.0,
        )

        res1 = cht_gate._solve_cht_with_operator(op_iter, q1)
        direct1 = cht_gate._solve_cht_with_operator(op_direct, q1)
        assert res1["converged"] is True
        assert abs(res1["T_peak_c"] - direct1["T_peak_c"]) < 1e-10
        assert op_iter["lu"] is not None
        assert len(splu_calls) == 1

        # Second failing solve must reuse the cached LU factorization without re-factorizing
        res2 = cht_gate._solve_cht_with_operator(op_iter, q2)
        direct2 = cht_gate._solve_cht_with_operator(op_direct, q2)
        assert res2["converged"] is True
        assert abs(res2["T_peak_c"] - direct2["T_peak_c"]) < 1e-10
        assert len(splu_calls) == 1

    def test_large_grid_above_threshold_skips_splu(self, monkeypatch):
        # 24 * 48 * 12 = 13,824 > DIRECT_LU_MAX_CELLS (12,000)
        large_grid = (24, 48, 12)
        assert large_grid[0] * large_grid[1] * large_grid[2] > cht_gate.DIRECT_LU_MAX_CELLS

        splu_calls = []
        orig_splu = cht_gate.splinalg.splu

        def counting_splu(*args, **kwargs):
            splu_calls.append((args, kwargs))
            return orig_splu(*args, **kwargs)

        monkeypatch.setattr(cht_gate.splinalg, "splu", counting_splu)

        geom = cht_gate.build_matched_power_geometry("straight_ch_12_d50", *large_grid)
        flow = cht_gate._solve_matched_power_flow(geom)
        op = cht_gate._build_cht_linear_operator(geom, flow)

        assert op["solver_mode"] == "iterative_bicgstab"
        assert op["lu"] is None
        assert op["A"].format == "csr"
        assert len(splu_calls) == 0

        q = load_cases.generate_unseen_heat_map_flux(
            load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES[0],
            nx=large_grid[0],
            ny=large_grid[1],
            total_heat_load_w=100.0,
        )
        res = cht_gate._solve_cht_with_operator(op, q)
        assert res["converged"] is True
        assert res["relative_residual"] < 1e-6
        assert len(splu_calls) == 0


class TestStrictExternalCHTAdapter:
    """Verify strict external CHT provenance schema and Section B rendering."""

    def test_valid_openfoam_payload_produces_calibrated_cht_and_renders_section_b(self):
        payload = make_valid_openfoam_cht_payload()
        cht_decision = cht_gate.evaluate_external_cht_results(
            payload,
            command="pytest tests/test_two_regime_cht_gate.py -k openfoam",
        )

        assert cht_decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert cht_decision["two_regime_verdict"] == "PASS"
        finalists = {f["candidate_id"]: f for f in cht_decision["surviving_finalists"]}
        assert finalists["diamond_p3_t00"]["gate_status"] == "CHT_GATE_PASSED"
        assert finalists["diamond_p3_t00"]["manufacturing_approved"] is True

        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        darcy_decision = stage5_compare.evaluate_two_regime_selection(bench["candidates"])
        report = stage5_compare.generate_two_regime_decision_report(
            darcy_decision=darcy_decision,
            cht_decision=cht_decision,
            command="python src/stage5_thermal/cli.py two-regime --external-cht-json openfoam.json",
        )
        assert "Section A: Exploratory Darcy Screening Results (EXPLORATORY_DARCY)" in report
        assert "Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)" in report
        assert "`NOT_EXECUTED`" not in report
        assert "grid-independence error = 1.85%" in report
        assert "pumping-power error" in report

    @pytest.mark.parametrize(
        "mutator,expected_msg",
        [
            (lambda c: c["provenance"].pop("solver_name"), "solver_name"),
            (lambda c: c["provenance"].__setitem__("solver_name", "1d_plug_flow_heuristic"), "disallowed"),
            (lambda c: c["provenance"].pop("solver_version"), "solver_version"),
            (lambda c: c["provenance"].__setitem__("coarse_cell_count", 0), "coarse_cell_count"),
            (lambda c: c["provenance"].__setitem__("fine_cell_count", 1000000), "strictly greater"),
            (lambda c: c["provenance"].__setitem__("continuity_residual", 5e-4), "continuity_residual"),
            (lambda c: c["provenance"].__setitem__("energy_residual", 5e-5), "energy_residual"),
            (lambda c: c["provenance"].__setitem__("energy_balance_error_pct", 3.5), "energy_balance_error_pct"),
            (lambda c: c["provenance"].__setitem__("grid_independence_error_pct", 3.5), "grid_independence_error_pct"),
            (lambda c: c.__setitem__("flow_rate_lpm", 5.0), "pumping_power_error_pct"),
            (lambda c: (c.__setitem__("pressure_drop_pa", 35000.0), c.__setitem__("flow_rate_lpm", 0.2571)), "dP_max"),
            (lambda c: c["per_map_temperatures_k"].pop("unseen_downstream_strip"), "unseen_downstream_strip"),
            (lambda c: c["provenance"].pop("E_Nu"), "E_Nu"),
            (lambda c: c["provenance"].__setitem__("E_Nu", 0.0), "E_Nu"),
            (lambda c: c["provenance"].pop("E_f"), "E_f"),
            (lambda c: c["provenance"].__setitem__("E_f", -1.2), "E_f"),
        ],
    )
    def test_incomplete_or_invalid_external_cht_payload_rejected_loudly(self, mutator, expected_msg):
        payload = make_valid_openfoam_cht_payload()
        mutator(payload[1])
        with pytest.raises(ValueError, match=expected_msg):
            cht_gate.evaluate_external_cht_results(payload)


class TestStage5TwoRegimeCLI:
    """Verify CLI --run-cht-gate heuristic separation and --external-cht-json ingestion."""

    def test_cli_heuristic_flag_keeps_section_b_not_executed(self, tmp_path):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        bench_path = tmp_path / "solver_benchmark.json"
        bench_path.write_text(json.dumps(bench, indent=2))
        out_dir = tmp_path / "out_heuristic"

        result = stage5_cli.run_two_regime_cli(
            benchmark_path=str(bench_path),
            output_dir=str(out_dir),
            run_cht_gate=True,
        )
        assert result["status"] == "success"
        assert result["cht_decision"] is None
        assert result["heuristic_bundle"]["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
        assert (out_dir / "exploratory_heuristic_check.json").exists()
        assert not (out_dir / "cht_gate_verification.json").exists()

        report_text = (out_dir / "two_regime_decision_report.md").read_text()
        assert "`NOT_EXECUTED`" in report_text

    def test_cli_external_cht_json_populates_section_b(self, tmp_path):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        bench_path = tmp_path / "solver_benchmark.json"
        bench_path.write_text(json.dumps(bench, indent=2))

        ext_cht_path = tmp_path / "openfoam_cht.json"
        ext_cht_path.write_text(json.dumps({"candidates": make_valid_openfoam_cht_payload()}, indent=2))
        out_dir = tmp_path / "out_external_cht"

        result = stage5_cli.run_two_regime_cli(
            benchmark_path=str(bench_path),
            output_dir=str(out_dir),
            external_cht_json=str(ext_cht_path),
        )
        assert result["status"] == "success"
        assert result["cht_decision"]["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert (out_dir / "cht_gate_verification.json").exists()

        report_text = (out_dir / "two_regime_decision_report.md").read_text()
        assert "`NOT_EXECUTED`" not in report_text
        assert "Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)" in report_text


class TestStraightChannelPowerRegimeRule:
    """Codified straight-channel-first equal-power screening rule under dP <= 30 kPa."""

    @pytest.mark.parametrize(
        "p_pump_w,expected_baseline,expected_regime",
        [
            (0.03, "straight_ch_20_d50", "low_power_0p03w"),
            (0.15, "straight_ch_20_d50", "nominal_0p15w"),
            (0.50, "straight_ch_20_d50", "high_power_0p50w"),
        ],
    )
    def test_stage5_screening_selects_power_regime_straight_channel(
        self, p_pump_w, expected_baseline, expected_regime
    ):
        bench = load_cases.get_calibrated_power_regime_benchmark(p_pump_w)
        decision = stage5_compare.evaluate_two_regime_selection(
            bench["candidates"],
            target_pumping_power_w=p_pump_w,
        )

        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_DARCY
        assert decision["power_regime"] == expected_regime
        assert decision["reference_candidate_id"] == expected_baseline
        assert decision["selected_candidate_id"] == expected_baseline
        assert decision["topobridge_secondary_ranking_enabled"] is False
        assert decision["topobridge_gate_status"] == "PROMOTION_BLOCKED"
        assert decision["envelope_verification"]["matched"] is True
        assert decision["hydraulic_screen"]["matched_pumping_power"]["matched"] is True

        # Straight-channel baseline is lowest W_unseen_k across all surviving finalists
        assert decision["surviving_finalists"][0]["candidate_id"] == expected_baseline
        # Serpentine is rejected by flow-starvation guard
        rejected_ids = {r["candidate_id"] for r in decision["rejected_candidates"]}
        assert "serpentine_3p_true" in rejected_ids


class TestTwoRegimeExternalCHTFalsification:
    """Verify 5-geometry builder, 2-regime external CHT ingestion, and OpenFOAM protocol."""

    def test_build_matched_power_geometry_supports_all_five_falsification_candidates(self):
        expected_families = {
            "straight_ch_20_d50": "straight_channel",
            "straight_ch_10_d50": "straight_channel",
            "primitive_p4_t00": "tpms_primitive",
            "gyroid_p3_t00": "tpms_gyroid",
            "diamond_p3_t00": "tpms_diamond",
        }
        for cid, fam in expected_families.items():
            geom = cht_gate.build_matched_power_geometry(cid, nx=20, ny=40, nz=8)
            assert geom["candidate_id"] == cid
            assert geom["family"] == fam
            assert geom["shape"] == (20, 40, 8)
            assert 0.05 < geom["porosity"] < 0.95
            assert geom["wetted_area_cm2"] > 0.0

    @staticmethod
    def _make_external_cht_regime_records(
        p_pump_w: float,
        tpms_overturns: bool = False,
        grid_err_pct: float = 1.8,
        power_scale_err: float = 1.005,
    ):
        scale = float(np.sqrt(p_pump_w / 0.15))
        cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
        cond["pumping_power_w"] = p_pump_w

        # Base peak temperature rise (K) at matched pumping power
        if p_pump_w <= 0.075:
            base_temps = {
                "straight_ch_20_d50": 30.5,
                "straight_ch_10_d50": 32.1,
                "primitive_p4_t00": 27.2 if tpms_overturns else 36.8,
                "gyroid_p3_t00": 26.4 if tpms_overturns else 37.5,
                "diamond_p3_t00": 28.0 if tpms_overturns else 38.2,
            }
        else:
            base_temps = {
                "straight_ch_20_d50": 26.17,
                "straight_ch_10_d50": 30.77,
                "primitive_p4_t00": 24.5 if tpms_overturns else 32.5,
                "gyroid_p3_t00": 23.9 if tpms_overturns else 33.1,
                "diamond_p3_t00": 24.2 if tpms_overturns else 33.8,
            }

        hydraulics_015 = {
            "straight_ch_20_d50": ("straight_channel", 1341.64, 6.7082, 20.80),
            "straight_ch_10_d50": ("straight_channel", 930.39, 9.6734, 12.80),
            "primitive_p4_t00": ("tpms_primitive", 1732.05, 5.1962, 14.50),
            "gyroid_p3_t00": ("tpms_gyroid", 2121.32, 4.2426, 13.60),
            "diamond_p3_t00": ("tpms_diamond", 2500.00, 3.6000, 13.94),
        }

        legacy_tpms_comparison_candidates = (
            "straight_ch_20_d50",
            "straight_ch_10_d50",
            "primitive_p4_t00",
            "gyroid_p3_t00",
            "diamond_p3_t00",
        )
        from stage4_cfd import openfoam_protocol

        records = []
        for cid in legacy_tpms_comparison_candidates:
            fam, dp_015, q_015, area_cm2 = hydraulics_015[cid]
            dp_pa = round(dp_015 * scale * power_scale_err, 4)
            q_lpm = round(q_015 * scale, 4)
            w_k = base_temps[cid]
            per_map = {
                m: round(w_k - 0.3 * idx, 4)
                for idx, m in enumerate(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES)
            }
            is_tpms = fam.startswith("tpms_")
            e_nu = (3.5 if tpms_overturns else 1.5) if is_tpms else 1.0
            e_f = (1.0 if tpms_overturns else 2.0) if is_tpms else 1.0
            re_est = openfoam_protocol.estimate_candidate_reynolds_number(cid, p_pump_w)
            turb_spec = openfoam_protocol.select_turbulence_model(re_est)
            prov = {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1500000,
                "fine_cell_count": 4500000,
                "continuity_residual": 1.5e-5,
                "energy_residual": 3.5e-7,
                "energy_balance_error_pct": 0.55,
                "grid_independence_error_pct": grid_err_pct,
                "E_Nu": e_nu,
                "E_f": e_f,
                "turbulence_model": turb_spec["turbulence_model"],
                "reynolds_number": re_est,
            }
            if turb_spec["turbulence_model"] == "kOmegaSST":
                prov["max_wall_y_plus"] = 0.75
            if turb_spec["paired_closures_required"]:
                w_val = max(per_map.values())
                prov["paired_closure_results"] = {
                    "laminar": {"W_unseen_k": w_val},
                    "kOmegaSST": {"W_unseen_k": w_val, "max_wall_y_plus": 0.75},
                }
            records.append({
                "candidate_id": cid,
                "family": fam,
                "W_unseen_k": max(per_map.values()),
                "pressure_drop_pa": dp_pa,
                "flow_rate_lpm": q_lpm,
                "wetted_area_cm2": area_cm2,
                "per_map_temperatures_k": per_map,
                "grid_independence_error_pct": grid_err_pct,
                "evidence_tier": stage5_compare.EVIDENCE_TIER_CHT,
                "conditions": dict(cond),
                "provenance": prov,
            })
        return records

    def test_two_regime_external_cht_keep_and_overturn_decisions(self):
        # Case 1: 3D Navier-Stokes CHT confirms straight channels beat TPMS in both regimes
        keep_study = cht_gate.evaluate_external_cht_results({
            "low_power_0p03w": self._make_external_cht_regime_records(0.03, tpms_overturns=False),
            "nominal_0p15w": self._make_external_cht_regime_records(0.15, tpms_overturns=False),
        })
        assert keep_study["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert keep_study["all_envelopes_passed"] is True
        assert keep_study["all_quality_gates_passed"] is True
        assert keep_study["overall_cht_falsification_verdict"] == "KEEP_STRAIGHT_CHANNEL"
        assert keep_study["regime_summaries"]["low_power_0p03w"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert keep_study["regime_summaries"]["nominal_0p15w"]["reference_candidate_id"] == "straight_ch_20_d50"

        for rname, rdec in keep_study["regimes"].items():
            assert rdec["envelope_verification"]["matched"] is True
            assert len(rdec["per_map_decisions"]) == 6
            for m, mdec in rdec["per_map_decisions"].items():
                assert mdec["decision"] == "KEEP_STRAIGHT_CHANNEL"
            for f in rdec["surviving_finalists"]:
                assert f["pumping_power_error_pct"] <= 2.0
                assert f["grid_independence_error_pct"] <= 3.0
                assert len(f["per_map_peak_temp_rise_k"]) == 6
                assert "W_reference_minus_candidate_k" in f

        # Case 2: 3D Navier-Stokes CHT shows gyroid overturns straight channels across all 6 maps
        overturn_study = cht_gate.evaluate_external_cht_results({
            "low_power_0p03w": self._make_external_cht_regime_records(0.03, tpms_overturns=True),
            "nominal_0p15w": self._make_external_cht_regime_records(0.15, tpms_overturns=True),
        })
        assert overturn_study["all_envelopes_passed"] is True
        assert overturn_study["all_quality_gates_passed"] is True
        assert overturn_study["overall_cht_falsification_verdict"] == "OVERTURN_DARCY_RANKING"
        assert overturn_study["regime_summaries"]["low_power_0p03w"]["selected_candidate_id"] == "gyroid_p3_t00"
        assert overturn_study["regime_summaries"]["nominal_0p15w"]["selected_candidate_id"] == "gyroid_p3_t00"
        for rdec in overturn_study["regimes"].values():
            for mdec in rdec["per_map_decisions"].values():
                assert mdec["decision"] == "OVERTURN_DARCY_RANKING"

    def test_external_cht_gate_rejects_darcy_records_and_excess_grid_error(self):
        darcy_recs = self._make_external_cht_regime_records(0.15)
        darcy_recs[0]["evidence_tier"] = stage5_compare.EVIDENCE_TIER_DARCY
        with pytest.raises(ValueError, match="Cannot ingest non-CHT record"):
            cht_gate.evaluate_external_cht_results(darcy_recs)

        bad_grid = self._make_external_cht_regime_records(0.15, grid_err_pct=4.5)
        with pytest.raises(ValueError, match="grid_independence_error_pct"):
            cht_gate.evaluate_external_cht_results(bad_grid)

    def test_openfoam_cht_protocol_builder_and_manifest(self, tmp_path):
        from stage4_cfd import openfoam_protocol

        proto = openfoam_protocol.build_openfoam_cht_protocol(include_high_power_0p50w=True)
        assert proto["solver"] == "chtMultiRegionFoam"
        assert proto["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert proto["locked_envelope"]["size_mm"] == [20.0, 20.0, 4.0]
        assert proto["locked_envelope"]["k_solid_w_m_k"] == 385.0
        assert proto["locked_envelope"]["total_heat_load_w"] == 100.0
        assert proto["locked_envelope"]["inlet_temperature_c"] == 25.0
        assert proto["locked_envelope"]["max_pressure_drop_pa"] == 30000.0
        assert set(proto["regimes"].keys()) == {"low_power_0p03w", "nominal_0p15w", "high_power_0p50w"}
        assert proto["regimes"]["low_power_0p03w"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert proto["regimes"]["nominal_0p15w"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert proto["regimes"]["high_power_0p50w"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert len(proto["candidates"]) == 5
        assert len(proto["unseen_heat_maps"]) == 6

        case_spec = openfoam_protocol.generate_openfoam_case_spec(
            "gyroid_p3_t00", 0.03, "unseen_downstream_strip", grid_level="fine"
        )
        assert case_spec["reference_candidate_id"] == "straight_ch_20_d50"
        assert case_spec["conditions"]["pumping_power_w"] == 0.03

        manifest_path = openfoam_protocol.write_openfoam_protocol_manifest(
            str(tmp_path / "openfoam_protocol.json"),
            include_high_power_0p50w=False,
        )
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert set(loaded["regimes"].keys()) == {"low_power_0p03w", "nominal_0p15w"}

        mesh = proto["mesh_independence"]
        assert mesh["coarse_grid"] == [160, 160, 32]
        assert mesh["fine_grid"] == [320, 320, 64]
        assert mesh["coarse_voxel_mm"] == pytest.approx(0.125)
        assert mesh["fine_voxel_mm"] == pytest.approx(20.0 / 320.0)
        assert mesh["coarse_cell_spacing_mm"] == {
            "x": pytest.approx(0.125),
            "y": pytest.approx(0.125),
            "z": pytest.approx(0.125),
        }
        assert mesh["fine_cell_spacing_mm"] == {
            "x": pytest.approx(20.0 / 320.0),
            "y": pytest.approx(20.0 / 320.0),
            "z": pytest.approx(4.0 / 64.0),
        }
        assert mesh["refinement_ratio"] == {
            "x": pytest.approx(2.0),
            "y": pytest.approx(2.0),
            "z": pytest.approx(2.0),
        }
        assert mesh["min_cells_per_feature"] == 4
        assert mesh["min_refinement_ratio"] == pytest.approx(1.5)
        assert mesh["integer_channel_alignment_required"] is True

        sc20_coarse = mesh["candidate_resolution"]["coarse"]["straight_ch_20_d50"]
        sc20_fine = mesh["candidate_resolution"]["fine"]["straight_ch_20_d50"]
        assert sc20_coarse["cells_per_fluid_channel"] == pytest.approx(4.0)
        assert sc20_coarse["cells_per_solid_fin"] == pytest.approx(4.0)
        assert sc20_coarse["integer_channel_aligned"] is True
        assert sc20_fine["cells_per_fluid_channel"] == pytest.approx(8.0)
        assert sc20_fine["cells_per_solid_fin"] == pytest.approx(8.0)
        assert sc20_fine["integer_channel_aligned"] is True

        assert case_spec["grid_cells"] == [320, 320, 64]
        assert case_spec["voxel_mm"] == pytest.approx(20.0 / 320.0)
        assert case_spec["cell_spacing_mm"] == {
            "x": pytest.approx(20.0 / 320.0),
            "y": pytest.approx(20.0 / 320.0),
            "z": pytest.approx(4.0 / 64.0),
        }
        assert case_spec["feature_resolution"]["min_cells_per_feature"] >= 4.0

        assert loaded["mesh_independence"]["coarse_grid"] == [160, 160, 32]
        assert loaded["mesh_independence"]["fine_grid"] == [320, 320, 64]

    def test_openfoam_default_grids_discretize_straight_ch_20_without_aliasing(self):
        from stage4_cfd import openfoam_protocol

        for grid, expected_cells in (
            (openfoam_protocol.DEFAULT_COARSE_CELLS, 4),
            (openfoam_protocol.DEFAULT_FINE_CELLS, 8),
        ):
            geom = cht_gate.build_matched_power_geometry("straight_ch_20_d50", *grid)
            row = geom["volume"][0, :, grid[2] // 2]
            boundaries = np.where(np.diff(row) != 0)[0] + 1
            runs = np.split(row, boundaries)
            fluid_widths = {len(r) for r in runs if r[0] == 1}
            solid_widths = {len(r) for r in runs if r[0] == 0}
            assert fluid_widths == {expected_cells}
            assert solid_widths == {expected_cells}
            assert sum(1 for r in runs if r[0] == 1) == 20
            assert sum(1 for r in runs if r[0] == 0) == 20

    def test_openfoam_protocol_dynamic_voxel_spacing_and_grid_guards(self):
        from stage4_cfd import openfoam_protocol

        # Custom aligned grid pair compatible with straight_ch_12_d50, straight_ch_20_d50, and TPMS
        custom = openfoam_protocol.build_openfoam_cht_protocol(
            candidates=("straight_ch_20_d50", "straight_ch_12_d50", "straight_ch_10_d50", "gyroid_p3_t00"),
            coarse_grid=(240, 240, 48),
            fine_grid=(360, 360, 72),
        )
        mesh = custom["mesh_independence"]
        assert mesh["coarse_voxel_mm"] == pytest.approx(20.0 / 240.0)
        assert mesh["fine_voxel_mm"] == pytest.approx(20.0 / 360.0)
        assert mesh["refinement_ratio"] == {
            "x": pytest.approx(1.5),
            "y": pytest.approx(1.5),
            "z": pytest.approx(1.5),
        }
        assert mesh["candidate_resolution"]["coarse"]["straight_ch_12_d50"]["cells_per_fluid_channel"] == pytest.approx(10.0)
        assert mesh["candidate_resolution"]["fine"]["straight_ch_12_d50"]["cells_per_fluid_channel"] == pytest.approx(15.0)

        # Old under-resolved 40x40x8 / 50x50x10 pair is rejected with candidate and axis details
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(40, 40, 8),
                fine_grid=(50, 50, 10),
            )

        # Under-resolved coarse channel (3 cells/channel on straight_ch_20_d50) is rejected
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(120, 120, 24),
                fine_grid=(240, 240, 48),
            )

        # Under-resolved z-axis (3 cells across 1.0 mm baseplate/TPMS half-period) is rejected
        with pytest.raises(ValueError, match=r"axis 'z'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(160, 160, 12),
                fine_grid=(240, 240, 24),
            )

        # Non-integer channel divisor on straight_ch_20_d50 (ny=180 -> 4.5 cells/channel) is rejected
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*integer channel alignment.*axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(180, 180, 32),
                fine_grid=(280, 280, 48),
            )

        # Non-integer channel divisor on straight_ch_12_d50 (ny=160 -> 6.6667 cells/channel) is rejected
        with pytest.raises(ValueError, match=r"straight_ch_12_d50.*integer channel alignment.*axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                candidates=("straight_ch_12_d50",),
                coarse_grid=(160, 160, 32),
                fine_grid=(240, 240, 48),
            )

        # Non-integer channel divisor on fine grid is also rejected
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*fine_grid.*axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(160, 160, 32),
                fine_grid=(260, 260, 48),
            )

        # Refinement ratio < 1.5x on any axis is rejected
        with pytest.raises(ValueError, match=r"refinement ratio on axis 'y'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(160, 160, 32),
                fine_grid=(320, 160, 64),
            )
        with pytest.raises(ValueError, match=r"refinement ratio on axis 'z'"):
            openfoam_protocol.build_openfoam_cht_protocol(
                coarse_grid=(160, 160, 32),
                fine_grid=(320, 320, 40),
            )

        # generate_openfoam_case_spec applies the same validation guard
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*axis 'y'"):
            openfoam_protocol.generate_openfoam_case_spec(
                "straight_ch_20_d50",
                0.03,
                "unseen_downstream_strip",
                grid_level="coarse",
                grid_cells=(40, 40, 8),
            )
        with pytest.raises(ValueError, match=r"straight_ch_20_d50.*integer channel alignment.*axis 'y'"):
            openfoam_protocol.generate_openfoam_case_spec(
                "straight_ch_20_d50",
                0.03,
                "unseen_downstream_strip",
                grid_level="fine",
                grid_cells=(180, 180, 32),
            )


def _make_regime_external_payload(
    target_pumping_power_w: float,
    ref_id: str,
    ref_w_k: float,
    tpms_id: str,
    tpms_family: str,
    tpms_w_k: float,
    tpms_e_nu: float,
    tpms_e_f: float,
    tpms_downstream_offset_k: float = 0.0,
) -> list:
    """Build a valid external OpenFOAM CHT payload matched to target_pumping_power_w."""
    cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
    cond["pumping_power_w"] = target_pumping_power_w

    # Choose realistic Q (LPM) and dP (Pa) satisfying dP * Q_m3_s == target_pumping_power_w
    ref_q_lpm = 1.60 if target_pumping_power_w <= 0.05 else 4.50
    ref_dp_pa = target_pumping_power_w / (ref_q_lpm / 60000.0)

    tpms_q_lpm = 1.25 if target_pumping_power_w <= 0.05 else 3.40
    tpms_dp_pa = target_pumping_power_w / (tpms_q_lpm / 60000.0)

    ref_maps = _build_explicit_per_map(ref_w_k)
    tpms_maps = _build_explicit_per_map(tpms_w_k)
    if tpms_downstream_offset_k != 0.0:
        tpms_maps["unseen_downstream_strip"] = round(ref_maps["unseen_downstream_strip"] + tpms_downstream_offset_k, 2)

    return [
        {
            "candidate_id": ref_id,
            "family": "straight_channel",
            "pressure_drop_pa": round(ref_dp_pa, 4),
            "flow_rate_lpm": ref_q_lpm,
            "wetted_area_cm2": 14.20,
            "per_map_temperatures_k": ref_maps,
            "conditions": dict(cond),
            "provenance": {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1400000,
                "fine_cell_count": 4200000,
                "continuity_residual": 1.5e-5,
                "energy_residual": 3.2e-7,
                "energy_balance_error_pct": 0.45,
                "pumping_power_error_pct": 0.02,
                "grid_independence_error_pct": 1.25,
                "E_Nu": 1.0,
                "E_f": 1.0,
                "turbulence_model": "laminar" if target_pumping_power_w <= 0.05 else "kOmegaSST",
                "reynolds_number": 1116.0 if target_pumping_power_w <= 0.05 else 2197.0,
                "max_wall_y_plus": None if target_pumping_power_w <= 0.05 else 0.78,
                **(
                    {}
                    if target_pumping_power_w <= 0.05
                    else {
                        "paired_closure_results": {
                            "laminar": {"W_unseen_k": max(ref_maps.values())},
                            "kOmegaSST": {
                                "W_unseen_k": max(ref_maps.values()),
                                "max_wall_y_plus": 0.78,
                            },
                        }
                    }
                ),
            },
        },
        {
            "candidate_id": tpms_id,
            "family": tpms_family,
            "pressure_drop_pa": round(tpms_dp_pa, 4),
            "flow_rate_lpm": tpms_q_lpm,
            "wetted_area_cm2": 15.10,
            "per_map_temperatures_k": tpms_maps,
            "conditions": dict(cond),
            "provenance": {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1800000,
                "fine_cell_count": 5400000,
                "continuity_residual": 2.1e-5,
                "energy_residual": 4.0e-7,
                "energy_balance_error_pct": 0.58,
                "pumping_power_error_pct": 0.03,
                "grid_independence_error_pct": 1.65,
                "E_Nu": tpms_e_nu,
                "E_f": tpms_e_f,
                "turbulence_model": "laminar",
                "reynolds_number": 1047.0,
            },
        },
    ]


class TestCrossoverRegimeCHTGate:
    """Verify 0.03 W, 0.15 W, and >= 0.50 W regime scoping, baselines, geometries, and crossover checks."""

    def test_default_reference_candidate_is_straight_ch_20_d50(self):
        assert stage5_compare.DEFAULT_REFERENCE_CANDIDATE == "straight_ch_20_d50"
        for p_w in (0.01, 0.03, 0.09, 0.15, 0.30, 0.50):
            _, ref_id = stage5_compare.select_power_regime_reference(p_w)
            assert ref_id == "straight_ch_20_d50"

    def test_regime_config_table_maps_power_regimes_to_baselines_and_policies(self):
        r003 = cht_gate.get_cht_regime_config(0.03)
        assert r003["regime_id"] == "low_power_003w"
        assert r003["default_reference_candidate"] == "straight_ch_20_d50"
        assert r003["reference_w_unseen_k"] == pytest.approx(31.04)
        assert r003["tpms_escalation_allowed"] is True
        assert r003["crossover_policy"] == "ALLOW_WITH_CROSSOVER_CHECK"
        assert len(r003["crossover_thresholds"]) == 3

        r015 = cht_gate.get_cht_regime_config(0.15)
        assert r015["regime_id"] == "mid_power_015w"
        assert r015["default_reference_candidate"] == "straight_ch_20_d50"
        assert r015["reference_w_unseen_k"] == pytest.approx(26.17)
        assert r015["tpms_escalation_allowed"] is True
        assert r015["crossover_policy"] == "ALLOW_WITH_CROSSOVER_CHECK"
        assert len(r015["crossover_thresholds"]) == 3

        r050 = cht_gate.get_cht_regime_config(0.50)
        assert r050["regime_id"] == "high_power_050w_plus"
        assert r050["default_reference_candidate"] == "straight_ch_20_d50"
        assert r050["reference_w_unseen_k"] == pytest.approx(21.38)
        assert r050["tpms_escalation_allowed"] is True
        assert r050["crossover_policy"] == "ALLOW_WITH_CROSSOVER_CHECK"
        assert len(r050["crossover_thresholds"]) == 4

        with pytest.raises(ValueError, match="target_pumping_power_w"):
            cht_gate.get_cht_regime_config(0.0)
        with pytest.raises(ValueError, match="target_pumping_power_w"):
            cht_gate.get_cht_regime_config(-0.1)

    @pytest.mark.parametrize("power_w", [0.50, 0.75, 1.0])
    def test_pre_cht_regime_screen_allows_tpms_at_or_above_050w_with_crossover_check(self, power_w):
        screen = cht_gate.screen_cht_regime(
            target_pumping_power_w=power_w,
            candidates=("straight_ch_20_d50", "primitive_p4_t00"),
        )
        assert screen["status"] == "ALLOWED"
        assert screen["allowed"] is True
        assert screen["override_applied"] is False
        assert screen["evidence_tier"] is None
        assert screen["reference_candidate_id"] == "straight_ch_20_d50"
        assert screen["reference_w_unseen_k"] == pytest.approx(21.38)
        assert screen["crossover_policy"] == "ALLOW_WITH_CROSSOVER_CHECK"
        assert screen["blocked_candidates"] == []
        assert any(t["min_E_Nu"] == 2.5 and t["max_E_f"] == 1.0 for t in screen["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 3.0 and t["max_E_f"] == 1.5 for t in screen["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 4.0 and t["max_E_f"] == 3.0 for t in screen["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 5.0 and t["max_E_f"] == 5.0 for t in screen["crossover_thresholds"])

    def test_high_power_override_flag_remains_backward_compatible(self):
        screen = cht_gate.screen_cht_regime(
            target_pumping_power_w=0.50,
            candidates=("straight_ch_20_d50", "primitive_p4_t00"),
            allow_high_power_override=True,
        )
        assert screen["status"] == "ALLOWED"
        assert screen["allowed"] is True
        assert screen["reference_candidate_id"] == "straight_ch_20_d50"

        # External CHT at 0.50 W passes crossover when diamond_p4_t00 beats straight_ch_20_d50
        # and meets the E_Nu >= 2.5, E_f <= 1.0 tier (without requiring override)
        payload = _make_regime_external_payload(
            target_pumping_power_w=0.50,
            ref_id="straight_ch_20_d50",
            ref_w_k=21.38,
            tpms_id="diamond_p4_t00",
            tpms_family="tpms_diamond",
            tpms_w_k=20.85,
            tpms_e_nu=2.5,
            tpms_e_f=1.0,
        )
        res = cht_gate.evaluate_external_cht_results(
            payload,
            target_pumping_power_w=0.50,
        )
        assert res["status"] == "COMPLETED"
        assert res["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert res["reference_candidate_id"] == "straight_ch_20_d50"
        assert res["crossover_summary"]["crossover_verdict"] == "PASS"

        # Passing allow_high_power_override=True remains accepted for backward compatibility
        res_override = cht_gate.evaluate_external_cht_results(
            payload,
            target_pumping_power_w=0.50,
            allow_high_power_override=True,
        )
        assert res_override["status"] == "COMPLETED"
        assert res_override["crossover_summary"]["crossover_verdict"] == "PASS"

    @pytest.mark.parametrize(
        "e_nu,e_f,expected_meets,expected_status",
        [
            (2.5, 1.0, True, "CROSSOVER_THRESHOLD_MET"),
            (3.0, 1.5, True, "CROSSOVER_THRESHOLD_MET"),
            (4.0, 3.0, True, "CROSSOVER_THRESHOLD_MET"),
            (5.0, 5.0, True, "CROSSOVER_THRESHOLD_MET"),
            (2.5, 1.2, False, "BELOW_CROSSOVER_THRESHOLD"),
            (2.0, 1.0, False, "BELOW_CROSSOVER_THRESHOLD"),
        ],
    )
    def test_evaluate_crossover_threshold_at_050w_turbulent_tiers(
        self, e_nu, e_f, expected_meets, expected_status
    ):
        ev = cht_gate.evaluate_crossover_threshold(
            e_nu=e_nu,
            e_f=e_f,
            target_pumping_power_w=0.50,
            is_tpms=True,
        )
        assert ev["regime_id"] == "high_power_050w_plus"
        assert ev["meets_crossover_threshold"] is expected_meets
        assert ev["crossover_status"] == expected_status

    def test_pre_cht_regime_screen_allows_003w_and_015w_with_baselines_and_thresholds(self):
        s003 = cht_gate.screen_cht_regime(
            target_pumping_power_w=0.03,
            candidates=("straight_ch_20_d50", "primitive_p4_t00"),
        )
        assert s003["status"] == "ALLOWED"
        assert s003["allowed"] is True
        assert s003["reference_candidate_id"] == "straight_ch_20_d50"
        assert any(t["min_E_Nu"] == 2.5 and t["max_E_f"] == 1.5 for t in s003["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 3.0 and t["max_E_f"] == 3.0 for t in s003["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 4.0 and t["max_E_f"] == 5.0 for t in s003["crossover_thresholds"])

        s015 = cht_gate.screen_cht_regime(
            target_pumping_power_w=0.15,
            candidates=("straight_ch_20_d50", "primitive_p4_t00"),
        )
        assert s015["status"] == "ALLOWED"
        assert s015["allowed"] is True
        assert s015["reference_candidate_id"] == "straight_ch_20_d50"
        assert any(t["min_E_Nu"] == 2.5 and t["max_E_f"] == 1.5 for t in s015["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 3.0 and t["max_E_f"] == 3.0 for t in s015["crossover_thresholds"])
        assert any(t["min_E_Nu"] == 4.0 and t["max_E_f"] == 5.0 for t in s015["crossover_thresholds"])

    @pytest.mark.parametrize(
        "candidate_id,expected_family",
        [
            ("straight_ch_10_d50", "straight_channel"),
            ("straight_ch_12_d50", "straight_channel"),
            ("straight_ch_20_d50", "straight_channel"),
            ("primitive_p4_t00", "tpms_primitive"),
            ("gyroid_p3_t00", "tpms_gyroid"),
            ("diamond_p3_t00", "tpms_diamond"),
            ("diamond_p4_t00", "tpms_diamond"),
        ],
    )
    def test_all_supported_geometries_build_and_solve_matched_power(self, candidate_id, expected_family):
        geom = cht_gate.build_matched_power_geometry(candidate_id, nx=12, ny=40, nz=4)
        assert geom["family"] == expected_family
        assert 0.1 < geom["porosity"] < 0.9
        assert geom["wetted_area_cm2"] > 0.0

        flow = cht_gate._solve_matched_power_flow(geom, target_pumping_power_w=0.03)
        assert flow["pumping_power_w"] == pytest.approx(0.03, rel=1e-4)
        assert flow["pressure_drop_pa"] <= 30000.0
        assert flow["friction_model"] == "turbulent_dw"

    def test_turbulent_dw_matched_power_flow_vs_laminar_darcy(self):
        # High-Re case (Re > 2300): turbulent_dw yields higher dP and lower Q than laminar_darcy
        geom_wide = cht_gate.build_matched_power_geometry("straight_ch_10_d50", nx=16, ny=40, nz=8)
        flow_turb = cht_gate._solve_matched_power_flow(
            geom_wide, target_pumping_power_w=0.50, friction_model="turbulent_dw"
        )
        flow_lam = cht_gate._solve_matched_power_flow(
            geom_wide, target_pumping_power_w=0.50, friction_model="laminar_darcy"
        )
        assert flow_turb["reynolds_number"] > 2300.0
        assert flow_turb["friction_factor_ratio"] > 1.0
        assert flow_turb["pressure_drop_pa"] > flow_lam["pressure_drop_pa"]
        assert flow_turb["flow_rate_lpm"] < flow_lam["flow_rate_lpm"]
        assert flow_turb["pumping_power_w"] == pytest.approx(0.50, rel=0.02)
        assert flow_turb["pressure_drop_pa"] <= 30000.0

        # Minor-loss model increases resistance further
        flow_minor = cht_gate._solve_matched_power_flow(
            geom_wide, target_pumping_power_w=0.50, friction_model="turbulent_dw_minor"
        )
        assert flow_minor["k_minor"] == pytest.approx(1.5)
        assert flow_minor["pressure_drop_pa"] > flow_turb["pressure_drop_pa"]
        assert flow_minor["flow_rate_lpm"] < flow_turb["flow_rate_lpm"]
        assert flow_minor["pumping_power_w"] == pytest.approx(0.50, rel=0.02)

        # Low-Re case (Re <= 2300): turbulent_dw matches laminar_darcy identically
        geom_fine = cht_gate.build_matched_power_geometry("straight_ch_20_d50", nx=16, ny=40, nz=8)
        flow_low_turb = cht_gate._solve_matched_power_flow(
            geom_fine, target_pumping_power_w=0.005, friction_model="turbulent_dw"
        )
        flow_low_lam = cht_gate._solve_matched_power_flow(
            geom_fine, target_pumping_power_w=0.005, friction_model="laminar_darcy"
        )
        assert flow_low_turb["reynolds_number"] <= 2300.0
        assert flow_low_turb["friction_factor_ratio"] == pytest.approx(1.0)
        assert flow_low_turb["pressure_drop_pa"] == pytest.approx(flow_low_lam["pressure_drop_pa"], rel=1e-12)
        assert flow_low_turb["flow_rate_lpm"] == pytest.approx(flow_low_lam["flow_rate_lpm"], rel=1e-12)

        # Invalid friction_model or negative k_minor fails loudly
        with pytest.raises(ValueError, match="friction_model"):
            cht_gate._solve_matched_power_flow(geom_wide, friction_model="invalid_model")
        with pytest.raises(ValueError, match="k_minor"):
            cht_gate._solve_matched_power_flow(geom_wide, k_minor=-0.5)

    def test_external_cht_validation_at_003w_against_straight_ch_20_d50(self):
        payload = _make_regime_external_payload(
            target_pumping_power_w=0.03,
            ref_id="straight_ch_20_d50",
            ref_w_k=31.04,
            tpms_id="primitive_p4_t00",
            tpms_family="tpms_primitive",
            tpms_w_k=30.48,
            tpms_e_nu=2.6,
            tpms_e_f=1.4,
        )
        decision = cht_gate.evaluate_external_cht_results(
            payload,
            target_pumping_power_w=0.03,
            command="pytest tests/test_two_regime_cht_gate.py -k 003w",
        )
        assert decision["status"] == "COMPLETED"
        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert decision["regime_id"] == "low_power_003w"
        assert decision["reference_candidate_id"] == "straight_ch_20_d50"
        assert decision["two_regime_verdict"] == "PASS"
        assert len(decision["unseen_heat_maps"]) == 6

        finalists = {f["candidate_id"]: f for f in decision["surviving_finalists"]}
        prim = finalists["primitive_p4_t00"]
        assert prim["W_reference_minus_candidate_k"] == pytest.approx(0.56, abs=1e-2)
        assert set(prim["per_map_deltas_k"].keys()) == set(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES)
        assert prim["E_Nu"] == pytest.approx(2.6)
        assert prim["E_f"] == pytest.approx(1.4)
        assert prim["crossover_evaluation"]["meets_crossover_threshold"] is True
        assert decision["crossover_summary"]["crossover_verdict"] == "PASS"

    def test_external_cht_validation_at_015w_against_straight_ch_20_d50(self):
        payload = _make_regime_external_payload(
            target_pumping_power_w=0.15,
            ref_id="straight_ch_20_d50",
            ref_w_k=26.17,
            tpms_id="gyroid_p3_t00",
            tpms_family="tpms_gyroid",
            tpms_w_k=25.53,
            tpms_e_nu=3.2,
            tpms_e_f=2.5,
        )
        decision = cht_gate.evaluate_external_cht_results(
            payload,
            target_pumping_power_w=0.15,
            command="pytest tests/test_two_regime_cht_gate.py -k 015w",
        )
        assert decision["status"] == "COMPLETED"
        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert decision["regime_id"] == "mid_power_015w"
        assert decision["reference_candidate_id"] == "straight_ch_20_d50"
        assert decision["two_regime_verdict"] == "PASS"

        finalists = {f["candidate_id"]: f for f in decision["surviving_finalists"]}
        gyr = finalists["gyroid_p3_t00"]
        assert gyr["W_reference_minus_candidate_k"] == pytest.approx(0.64, abs=1e-2)
        assert set(gyr["per_map_deltas_k"].keys()) == set(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES)
        assert gyr["E_Nu"] == pytest.approx(3.2)
        assert gyr["E_f"] == pytest.approx(2.5)
        assert gyr["crossover_evaluation"]["meets_crossover_threshold"] is True
        assert decision["crossover_summary"]["crossover_verdict"] == "PASS"

    def test_external_cht_reports_crossover_fail_when_below_threshold(self):
        payload = _make_regime_external_payload(
            target_pumping_power_w=0.15,
            ref_id="straight_ch_20_d50",
            ref_w_k=26.17,
            tpms_id="diamond_p3_t00",
            tpms_family="tpms_diamond",
            tpms_w_k=26.50,
            tpms_e_nu=2.2,
            tpms_e_f=1.8,
        )
        decision = cht_gate.evaluate_external_cht_results(
            payload,
            target_pumping_power_w=0.15,
        )
        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert decision["crossover_summary"]["crossover_verdict"] == "FAIL"
        cand_summary = decision["crossover_summary"]["candidates"][0]
        assert cand_summary["E_Nu"] == pytest.approx(2.2)
        assert cand_summary["E_f"] == pytest.approx(1.8)
        assert cand_summary["meets_crossover_threshold"] is False
        assert cand_summary["worst_map_regression_k"] < 0.0

    def test_heuristic_benchmark_at_003w_uses_straight_ch_20_d50_and_stays_exploratory(self):
        res = cht_gate.run_matched_power_cht_gate_benchmark(
            target_pumping_power_w=0.03,
            coarse_grid=(12, 24, 4),
            fine_grid=(16, 40, 8),
        )
        assert res["status"] == "COMPLETED"
        assert res["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
        assert res["regime_id"] == "low_power_003w"
        assert res["decision"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert res["pumping_power_check"]["matched"] is True
        for f in res["decision"]["surviving_finalists"]:
            assert f["manufacturing_approved"] is False
            assert f["gate_status"] == "EXPLORATORY_HEURISTIC_ONLY"

    def test_heuristic_benchmark_at_050w_uses_straight_ch_20_d50_and_stays_exploratory(self):
        res = cht_gate.run_matched_power_cht_gate_benchmark(
            target_pumping_power_w=0.50,
            coarse_grid=(12, 24, 4),
            fine_grid=(16, 40, 8),
        )
        assert res["status"] == "COMPLETED"
        assert res["evidence_tier"] == stage5_compare.EVIDENCE_TIER_HEURISTIC
        assert res["regime_id"] == "high_power_050w_plus"
        assert res["decision"]["reference_candidate_id"] == "straight_ch_20_d50"
        assert {c["candidate_id"] for c in res["candidates"]} == {
            "straight_ch_20_d50",
            "manifold_straight_ch_20_d50",
        }
        assert res["pumping_power_check"]["matched"] is True
        for f in res["decision"]["surviving_finalists"]:
            assert f["manufacturing_approved"] is False
            assert f["gate_status"] == "EXPLORATORY_HEURISTIC_ONLY"


class TestFiniteNumericValidationTwoRegimeGates:
    """Verify fail-closed rejection of NaN, +inf, and -inf across all two-regime gates."""

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
    def test_is_finite_number_rejects_non_finite_and_non_numeric(self, bad_val):
        assert stage4_compare.is_finite_number(bad_val) is False
        assert stage4_compare.is_finite_number(True) is False
        assert stage4_compare.is_finite_number(False) is False
        assert stage4_compare.is_finite_number(None) is False
        assert stage4_compare.is_finite_number("NaN") is False
        assert stage4_compare.is_finite_number(1.5) is True
        assert stage4_compare.is_finite_number(0) is True

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), "NaN", "Infinity", "-Infinity"])
    def test_extract_per_map_temperatures_rejects_non_finite(self, bad_val):
        cand = {
            "candidate_id": "gyroid_nan_test",
            "per_map_temperatures_k": {
                m: 85.0 for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
            },
        }
        cand["per_map_temperatures_k"]["unseen_downstream_strip"] = bad_val
        with pytest.raises(ValueError, match="non-finite"):
            load_cases.extract_per_map_temperatures(cand)

    @pytest.mark.parametrize("bad_str", ["NaN", "Infinity", "-Infinity"])
    @pytest.mark.parametrize(
        "field_mutator",
        [
            lambda c, v: c.__setitem__("W_unseen_k", v),
            lambda c, v: c.__setitem__("pressure_drop_pa", v),
            lambda c, v: c.__setitem__("flow_rate_lpm", v),
            lambda c, v: c.__setitem__("pumping_power_w", v),
            lambda c, v: c.__setitem__("wetted_area_cm2", v),
            lambda c, v: c["conditions"].__setitem__("k_solid_w_m_k", v),
            lambda c, v: c["per_map_temperatures_k"].__setitem__("unseen_downstream_strip", v),
        ],
    )
    def test_load_shifting_hotspot_benchmark_json_rejects_string_non_finite(
        self, tmp_path, bad_str, field_mutator
    ):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        field_mutator(bench["candidates"][0], bad_str)
        json_path = tmp_path / "bad_str_benchmark.json"
        json_path.write_text(json.dumps(bench, indent=2))
        with pytest.raises(ValueError, match="non-finite"):
            load_cases.load_shifting_hotspot_benchmark(str(json_path))

    @pytest.mark.parametrize("bad_token", ["NaN", "Infinity", "-Infinity"])
    def test_load_shifting_hotspot_benchmark_json_rejects_bare_tokens(self, tmp_path, bad_token):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        raw_text = json.dumps(bench).replace("89.48", bad_token, 1)
        json_path = tmp_path / "bare_token_benchmark.json"
        json_path.write_text(raw_text)
        with pytest.raises(ValueError, match="Non-finite JSON"):
            load_cases.load_shifting_hotspot_benchmark(str(json_path))

    @pytest.mark.parametrize("bad_str", ["NaN", "inf", "-inf"])
    @pytest.mark.parametrize(
        "col",
        ["W_unseen_k", "pressure_drop_pa", "flow_rate_lpm", "wetted_area_cm2", "unseen_downstream_strip"],
    )
    def test_load_shifting_hotspot_benchmark_csv_rejects_non_finite(self, tmp_path, bad_str, col):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        c0 = bench["candidates"][0]
        fieldnames = [
            "candidate_id", "family", "W_unseen_k", "pressure_drop_pa",
            "flow_rate_lpm", "wetted_area_cm2", "evidence_tier",
            *load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES,
        ]
        row = {
            "candidate_id": c0["candidate_id"],
            "family": c0["family"],
            "W_unseen_k": c0["W_unseen_k"],
            "pressure_drop_pa": c0["pressure_drop_pa"],
            "flow_rate_lpm": c0["flow_rate_lpm"],
            "wetted_area_cm2": c0["wetted_area_cm2"],
            "evidence_tier": c0["evidence_tier"],
            **c0["per_map_temperatures_k"],
        }
        row[col] = bad_str
        csv_path = tmp_path / "bad_benchmark.csv"
        with open(csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerow(row)
        with pytest.raises(ValueError, match="non-finite"):
            load_cases.load_shifting_hotspot_benchmark(str(csv_path))

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), "NaN"])
    @pytest.mark.parametrize("field", ["pressure_drop_pa", "flow_rate_lpm", "pumping_power_w"])
    def test_verify_matched_pumping_power_rejects_non_finite(self, bad_val, field):
        cand = {
            "candidate_id": "gyroid_nan_test",
            "pressure_drop_pa": 2065.09,
            "flow_rate_lpm": 4.36,
            "wetted_area_cm2": 13.80,
        }
        cand[field] = bad_val
        check = stage4_compare.verify_matched_pumping_power([cand])
        assert check["matched"] is False
        assert check["verification"] == "FAIL"
        assert len(check["violations"]) == 1
        assert "non_finite" in check["violations"][0]
        entry = check["per_candidate"][0]
        assert entry["passed"] is False
        assert entry["within_power_tolerance"] is False
        if field == "pressure_drop_pa":
            assert entry["within_dp_ceiling"] is False

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), "NaN"])
    @pytest.mark.parametrize("field", ["pressure_drop_pa", "flow_rate_lpm", "pumping_power_w", "wetted_area_cm2"])
    def test_evaluate_two_regime_hydraulic_screen_rejects_non_finite(self, bad_val, field):
        valid_ref = {
            "candidate_id": "straight_ch_12_d50",
            "family": "straight_channel",
            "pressure_drop_pa": 2065.09,
            "flow_rate_lpm": 4.36,
            "wetted_area_cm2": 13.80,
            "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
        }
        bad_cand = {
            "candidate_id": "gyroid_nan_test",
            "family": "tpms_gyroid",
            "pressure_drop_pa": 2814.12,
            "flow_rate_lpm": 3.20,
            "wetted_area_cm2": 13.94,
            "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
        }
        bad_cand[field] = bad_val
        screen = stage4_compare.evaluate_two_regime_hydraulic_screen([valid_ref, bad_cand])
        assert screen["verdict"] == "FAIL"
        surviving_ids = {c["candidate_id"] for c in screen["surviving_candidates"]}
        assert "gyroid_nan_test" not in surviving_ids
        rej = next(c for c in screen["rejected_candidates"] if c["candidate_id"] == "gyroid_nan_test")
        assert rej["passed_hydraulic_screen"] is False
        assert any("non_finite" in r for r in rej["rejection_reasons"])

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), "NaN"])
    @pytest.mark.parametrize(
        "field",
        ["k_solid_w_m_k", "inlet_temperature_c", "total_heat_load_w", "pumping_power_w", "size_mm"],
    )
    def test_verify_constant_benchmark_envelope_rejects_non_finite(self, bad_val, field):
        cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
        if field == "size_mm":
            cond["size_mm"] = (20.0, bad_val, 4.0)
        else:
            cond[field] = bad_val
        res = stage5_compare.verify_constant_benchmark_envelope([
            {"candidate_id": "gyroid_nan_test", "conditions": cond}
        ])
        assert res["matched"] is False
        assert res["verification"] == "FAIL"
        assert len(res["mismatches"]) >= 1
        assert "non-finite" in res["mismatches"][0]

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
    def test_verify_comparison_preconditions_rejects_non_finite_pumping_powers(self, bad_val):
        base_bc = {
            "inlet_temperature_c": 25.0,
            "k_solid_w_m_k": 385.0,
            "k_fluid_w_m_k": 0.6,
            "heat_flux_w_m2": 1e6,
        }
        c1 = {
            "candidate_id": "cand_1",
            "boundary_conditions": dict(base_bc),
            "target_pumping_power_w": 0.15,
            "metrics": {"flow_simulated_quantities": {"pumping_power": {"pumping_power_w": 0.15}}},
        }
        c2_bad_target = {
            "candidate_id": "cand_2",
            "boundary_conditions": dict(base_bc),
            "target_pumping_power_w": bad_val,
            "metrics": {"flow_simulated_quantities": {"pumping_power": {"pumping_power_w": 0.15}}},
        }
        check_target = stage5_compare.verify_comparison_preconditions([c1, c2_bad_target])
        assert check_target["passed"] is False
        assert any("Non-finite" in e for e in check_target["errors"])

        c2_bad_measured = {
            "candidate_id": "cand_2",
            "boundary_conditions": dict(base_bc),
            "target_pumping_power_w": 0.15,
            "metrics": {"flow_simulated_quantities": {"pumping_power": {"pumping_power_w": bad_val}}},
        }
        check_measured = stage5_compare.verify_comparison_preconditions([c1, c2_bad_measured])
        assert check_measured["passed"] is False
        assert any("Non-finite" in e for e in check_measured["errors"])

    @pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf")])
    @pytest.mark.parametrize(
        "tier",
        [
            stage5_compare.EVIDENCE_TIER_DARCY,
            stage5_compare.EVIDENCE_TIER_HEURISTIC,
            stage5_compare.EVIDENCE_TIER_CHT,
        ],
    )
    def test_evaluate_two_regime_selection_rejects_non_finite_thermal_and_grid_metrics(
        self, bad_val, tier
    ):
        bench = make_synthetic_18_candidate_fixture(evidence_tier=tier)
        ref = dict(next(c for c in bench["candidates"] if c["candidate_id"] == "straight_ch_12_d50"))
        cand = dict(next(c for c in bench["candidates"] if c["candidate_id"] == "diamond_p3_t00"))
        ref["grid_independence_error_pct"] = 1.0
        cand["grid_independence_error_pct"] = 1.0

        # Non-finite W_unseen_k
        cand_bad_w = dict(cand, candidate_id="gyroid_nan_test", W_unseen_k=bad_val)
        decision_w = stage5_compare.evaluate_two_regime_selection([ref, cand_bad_w])
        assert decision_w["two_regime_verdict"] == "FAIL"
        finalist_w = {f["candidate_id"]: f for f in decision_w["surviving_finalists"]}.get("gyroid_nan_test")
        assert finalist_w is None or finalist_w["manufacturing_approved"] is False

        # Non-finite grid_independence_error_pct
        cand_bad_grid = dict(cand, candidate_id="gyroid_nan_test", grid_independence_error_pct=bad_val)
        decision_g = stage5_compare.evaluate_two_regime_selection([ref, cand_bad_grid])
        assert decision_g["two_regime_verdict"] == "FAIL"
        finalist_g = {f["candidate_id"]: f for f in decision_g["surviving_finalists"]}.get("gyroid_nan_test")
        assert finalist_g is None or finalist_g["manufacturing_approved"] is False

    def test_cli_two_regime_fails_closed_on_nan_benchmark_json(self, tmp_path):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        ref = dict(next(c for c in bench["candidates"] if c["candidate_id"] == "straight_ch_12_d50"))
        nan_cand = {
            "candidate_id": "gyroid_nan_test",
            "family": "tpms_gyroid",
            "W_unseen_k": "NaN",
            "pressure_drop_pa": "NaN",
            "flow_rate_lpm": "NaN",
            "wetted_area_cm2": "NaN",
            "per_map_temperatures_k": {
                m: "NaN" for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
            },
            "evidence_tier": stage5_compare.EVIDENCE_TIER_DARCY,
            "conditions": {
                "size_mm": [20.0, 20.0, 4.0],
                "k_solid_w_m_k": "NaN",
                "fluid": "water",
                "inlet_temperature_c": "NaN",
                "total_heat_load_w": "NaN",
                "pumping_power_w": "NaN",
            },
        }
        payload = {
            "benchmark_name": "nan_benchmark",
            "evidence_tier": stage5_compare.EVIDENCE_TIER_DARCY,
            "candidates": [ref, nan_cand],
        }
        nan_path = tmp_path / "nan_benchmark.json"
        nan_path.write_text(json.dumps(payload, indent=2))
        out_dir = tmp_path / "out_nan"

        with pytest.raises(ValueError, match="non-finite"):
            stage5_cli.run_two_regime_cli(
                benchmark_path=str(nan_path),
                output_dir=str(out_dir),
            )


class TestWUnseenConsistencyValidation:
    """Verify W_unseen_k is finite and consistent with max(per_map_temperatures_k) across all gates."""

    @staticmethod
    def _make_worse_candidate_with_fabricated_w(evidence_tier: str, include_provenance: bool = False):
        cand = {
            "candidate_id": "cand_worse",
            "family": "tpms_diamond",
            "W_unseen_k": 40.0,
            "pressure_drop_pa": 2814.12,
            "flow_rate_lpm": 3.20,
            "wetted_area_cm2": 13.94,
            "per_map_temperatures_k": {
                "unseen_downstream_strip": 52.10,
                "unseen_edge_mid_bot": 75.00,
                "unseen_edge_mid_top": 75.00,
                "unseen_corner_inlet_bot": 75.00,
                "unseen_corner_outlet_top": 75.00,
                "unseen_dual_diagonal": 75.00,
            },
            "evidence_tier": evidence_tier,
            "conditions": dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
        }
        if include_provenance:
            cand["grid_independence_error_pct"] = 1.5
            cand["provenance"] = {
                "solver_name": "chtMultiRegionFoam",
                "solver_version": "OpenFOAM-v2312",
                "coarse_cell_count": 1800000,
                "fine_cell_count": 5200000,
                "continuity_residual": 2.4e-5,
                "energy_residual": 3.1e-7,
                "energy_balance_error_pct": 0.65,
                "pumping_power_error_pct": 0.06,
                "grid_independence_error_pct": 1.5,
                "E_Nu": 2.0,
                "E_f": 1.5,
                "turbulence_model": "laminar",
                "reynolds_number": 1047.0,
            }
        return cand

    def test_validate_external_cht_candidate_rejects_fabricated_w_unseen(self):
        payload = make_valid_openfoam_cht_payload()
        worse = self._make_worse_candidate_with_fabricated_w(
            stage5_compare.EVIDENCE_TIER_CHT, include_provenance=True
        )
        with pytest.raises(ValueError, match="W_unseen_k"):
            cht_gate.validate_external_cht_candidate(worse)
        with pytest.raises(ValueError, match="W_unseen_k"):
            cht_gate.evaluate_external_cht_results([payload[0], worse])

    @pytest.mark.parametrize(
        "bad_w",
        ["NaN", "Infinity", "-Infinity", "not-a-number", float("nan"), float("inf"), float("-inf"), True, False],
    )
    def test_validate_external_cht_candidate_rejects_non_finite_w_unseen(self, bad_w):
        payload = make_valid_openfoam_cht_payload()
        cand = dict(payload[1], W_unseen_k=bad_w)
        with pytest.raises(ValueError, match="W_unseen_k"):
            cht_gate.validate_external_cht_candidate(cand)

    def test_validate_external_cht_candidate_allows_omitted_or_rounded_w_unseen(self):
        payload = make_valid_openfoam_cht_payload()
        cand_none = dict(payload[1], W_unseen_k=None)
        rec_none = cht_gate.validate_external_cht_candidate(cand_none)
        assert rec_none["W_unseen_k"] == pytest.approx(50.80, abs=1e-9)

        cand_rounded = dict(payload[1], W_unseen_k=50.8004)
        rec_rounded = cht_gate.validate_external_cht_candidate(cand_rounded)
        assert rec_rounded["W_unseen_k"] == pytest.approx(50.80, abs=1e-9)

    @pytest.mark.parametrize(
        "tier",
        [
            stage5_compare.EVIDENCE_TIER_DARCY,
            stage5_compare.EVIDENCE_TIER_CHT,
        ],
    )
    def test_evaluate_two_regime_selection_rejects_fabricated_w_unseen(self, tier):
        ref = dict(make_valid_openfoam_cht_payload()[0])
        ref["evidence_tier"] = tier
        ref["grid_independence_error_pct"] = 1.45
        worse = self._make_worse_candidate_with_fabricated_w(tier, include_provenance=(tier == stage5_compare.EVIDENCE_TIER_CHT))
        with pytest.raises(ValueError, match="inconsistent with max\\(per_map_temperatures_k\\)"):
            stage5_compare.evaluate_two_regime_selection([ref, worse])

        # Omitting W_unseen_k computes authoritative 75.0 K and denies approval
        worse_honest = dict(worse)
        worse_honest.pop("W_unseen_k")
        decision = stage5_compare.evaluate_two_regime_selection([ref, worse_honest])
        cand_out = next(f for f in decision["surviving_finalists"] if f["candidate_id"] == "cand_worse")
        assert cand_out["W_unseen_k"] == pytest.approx(75.0, abs=1e-9)
        assert cand_out["manufacturing_approved"] is False
        if tier == stage5_compare.EVIDENCE_TIER_DARCY:
            assert cand_out["requires_cht_gate"] is True
        else:
            assert cand_out["gate_status"] == "CHT_NO_IMPROVEMENT"

    def test_evaluate_two_regime_selection_rejects_mismatched_w_on_reference_and_rejected(self):
        bench = make_synthetic_18_candidate_fixture(
            evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY
        )
        # Reference mismatch
        cands_ref_bad = [dict(c) for c in bench["candidates"][:2]]
        for c in cands_ref_bad:
            if c["candidate_id"] == "straight_ch_12_d50":
                c["W_unseen_k"] = 50.0
        with pytest.raises(ValueError, match="W_unseen_k"):
            stage5_compare.evaluate_two_regime_selection(cands_ref_bad)

        # Hydraulically rejected candidate mismatch
        cands_rej_bad = [dict(c) for c in bench["candidates"][:3]]
        cands_rej_bad[2]["W_unseen_k"] = 50.0
        with pytest.raises(ValueError, match="W_unseen_k"):
            stage5_compare.evaluate_two_regime_selection(cands_rej_bad)

    def test_load_cases_rejects_mismatched_w_unseen_in_json_csv_and_builder(self, tmp_path):
        # Builder check
        with pytest.raises(ValueError, match="W_unseen_k"):
            load_cases._make_benchmark_candidate(
                candidate_id="cand_worse",
                family="tpms_diamond",
                w_unseen_k=40.0,
                dp_pa=2814.12,
                q_lpm=3.20,
                wetted_area_cm2=13.94,
                per_map_temperatures_k={
                    m: 75.0 for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
                },
            )

        # JSON benchmark check
        ref = dict(make_valid_openfoam_cht_payload()[0], evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY)
        worse = self._make_worse_candidate_with_fabricated_w(stage5_compare.EVIDENCE_TIER_DARCY)
        json_path = tmp_path / "mismatched_benchmark.json"
        json_path.write_text(json.dumps({"candidates": [ref, worse]}, indent=2))
        with pytest.raises(ValueError, match="W_unseen_k"):
            load_cases.load_shifting_hotspot_benchmark(str(json_path))

        # CSV benchmark check
        csv_path = tmp_path / "mismatched_benchmark.csv"
        fieldnames = [
            "candidate_id", "family", "W_unseen_k", "pressure_drop_pa",
            "flow_rate_lpm", "wetted_area_cm2", "evidence_tier",
            *load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES,
        ]
        with open(csv_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            row = {
                "candidate_id": "cand_worse",
                "family": "tpms_diamond",
                "W_unseen_k": 40.0,
                "pressure_drop_pa": 2814.12,
                "flow_rate_lpm": 3.20,
                "wetted_area_cm2": 13.94,
                "evidence_tier": stage5_compare.EVIDENCE_TIER_DARCY,
                **worse["per_map_temperatures_k"],
            }
            writer.writerow(row)
        with pytest.raises(ValueError, match="W_unseen_k"):
            load_cases.load_shifting_hotspot_benchmark(str(csv_path))

    def test_cli_two_regime_fails_closed_on_mismatched_w_unseen(self, tmp_path):
        ref_darcy = dict(make_valid_openfoam_cht_payload()[0], evidence_tier=stage5_compare.EVIDENCE_TIER_DARCY)
        worse_darcy = self._make_worse_candidate_with_fabricated_w(stage5_compare.EVIDENCE_TIER_DARCY)
        bench_bad = tmp_path / "bad_darcy.json"
        bench_bad.write_text(json.dumps({"candidates": [ref_darcy, worse_darcy]}, indent=2))
        with pytest.raises(ValueError, match="W_unseen_k"):
            stage5_cli.run_two_regime_cli(
                benchmark_path=str(bench_bad),
                output_dir=str(tmp_path / "out_bad_darcy"),
            )

        # Valid Darcy benchmark + mismatched external CHT JSON
        bench_ok = tmp_path / "ok_darcy.json"
        worse_darcy_ok = dict(worse_darcy)
        worse_darcy_ok.pop("W_unseen_k")
        bench_ok.write_text(json.dumps({"candidates": [ref_darcy, worse_darcy_ok]}, indent=2))
        ext_bad = tmp_path / "bad_cht.json"
        worse_cht = self._make_worse_candidate_with_fabricated_w(
            stage5_compare.EVIDENCE_TIER_CHT, include_provenance=True
        )
        ext_bad.write_text(json.dumps({"candidates": [make_valid_openfoam_cht_payload()[0], worse_cht]}, indent=2))
        with pytest.raises(ValueError, match="W_unseen_k"):
            stage5_cli.run_two_regime_cli(
                benchmark_path=str(bench_ok),
                external_cht_json=str(ext_bad),
                output_dir=str(tmp_path / "out_bad_cht"),
            )


class TestConsolidatedChtChecks:
    """Verify consolidated CHT registries, thresholds, finite-number delegation, and shared helpers."""

    def test_supported_cht_registries_share_canonical_tuple_and_exports(self):
        import stage4_cfd

        assert cht_gate.SUPPORTED_CHT_GEOMETRIES is cht_gate.SUPPORTED_CHT_CANDIDATES
        assert stage4_cfd.SUPPORTED_CHT_GEOMETRIES is stage4_cfd.SUPPORTED_CHT_CANDIDATES
        assert stage4_cfd.SUPPORTED_CHT_CANDIDATES is cht_gate.SUPPORTED_CHT_CANDIDATES
        assert "SUPPORTED_CHT_CANDIDATES" in stage4_cfd.__all__
        assert "SUPPORTED_CHT_GEOMETRIES" in stage4_cfd.__all__
        assert len(cht_gate.SUPPORTED_CHT_CANDIDATES) == 14
        assert set(cht_gate.CHT_FALSIFICATION_CANDIDATES).issubset(
            set(cht_gate.SUPPORTED_CHT_CANDIDATES)
        )
        assert len(cht_gate.CHT_FALSIFICATION_CANDIDATES) == 5
        assert "diamond_p3_t00" not in cht_gate.CHT_FALSIFICATION_CANDIDATES
        assert "straight_ch_20_d50" in cht_gate.CHT_FALSIFICATION_CANDIDATES
        assert "manifold_straight_ch_20_d50" in cht_gate.CHT_FALSIFICATION_CANDIDATES

    def test_low_and_mid_power_regimes_share_crossover_thresholds_tuple(self):
        low_cfg = cht_gate.CHT_REGIME_CONFIGS["low_power_003w"]
        mid_cfg = cht_gate.CHT_REGIME_CONFIGS["mid_power_015w"]
        high_cfg = cht_gate.CHT_REGIME_CONFIGS["high_power_050w_plus"]

        assert low_cfg["crossover_thresholds"] is mid_cfg["crossover_thresholds"]
        assert len(low_cfg["crossover_thresholds"]) == 3
        assert len(high_cfg["crossover_thresholds"]) == 4
        assert high_cfg["crossover_thresholds"] is not low_cfg["crossover_thresholds"]

    def test_cht_gate_removes_local_helpers_and_delegates_numpy_scalars(self):
        assert not hasattr(cht_gate, "_is_finite_number")
        assert not hasattr(cht_gate, "_is_tpms_candidate")

        # NumPy floating scalar accepted via stage4_compare.is_finite_number
        cfg = cht_gate.get_cht_regime_config(np.float64(0.15))
        assert cfg["regime_id"] == "mid_power_015w"

        # NumPy bool rejected via stage4_compare.is_finite_number
        with pytest.raises(ValueError, match="finite positive number"):
            cht_gate.get_cht_regime_config(np.bool_(True))

        # NumPy scalar fields accepted in validate_external_cht_candidate
        payload = make_valid_openfoam_cht_payload()
        cand = dict(payload[1])
        cand["provenance"] = dict(cand["provenance"])
        cand["provenance"]["E_Nu"] = np.float64(3.2)
        cand["provenance"]["E_f"] = np.float64(2.1)
        cand["provenance"]["grid_independence_error_pct"] = np.float64(1.4)
        validated = cht_gate.validate_external_cht_candidate(cand)
        assert validated["E_Nu"] == pytest.approx(3.2)
        assert validated["E_f"] == pytest.approx(2.1)
        assert validated["crossover_evaluation"]["crossover_applicable"] is True

    def test_cht_tolerance_reasons_identical_for_reference_and_non_reference(self):
        payload = make_valid_openfoam_cht_payload()
        # Both reference and non-reference exceed grid_independence_error_pct
        bad_ref = dict(payload[0], evidence_tier=stage5_compare.EVIDENCE_TIER_CHT)
        bad_ref["grid_independence_error_pct"] = 4.5

        bad_tpms = dict(payload[1], evidence_tier=stage5_compare.EVIDENCE_TIER_CHT)
        bad_tpms["grid_independence_error_pct"] = 4.5

        res = stage5_compare.evaluate_two_regime_selection(
            [bad_ref, bad_tpms],
            reference_candidate_id="straight_ch_12_d50",
        )
        by_id = {f["candidate_id"]: f for f in res["surviving_finalists"]}
        expected_reasons = [
            "grid_independence_error_exceeds_limit (4.50% > 3.00%)",
        ]
        assert by_id["straight_ch_12_d50"]["gate_reasons"] == expected_reasons
        assert by_id["diamond_p3_t00"]["gate_reasons"] == expected_reasons
        assert by_id["straight_ch_12_d50"]["gate_status"] == "CHT_GATE_FAILED"
        assert by_id["diamond_p3_t00"]["gate_status"] == "CHT_GATE_FAILED"

        # Missing grid_independence_error_pct emits identical reason on both branches
        miss_ref = dict(payload[0], evidence_tier=stage5_compare.EVIDENCE_TIER_CHT)
        miss_ref["grid_independence_error_pct"] = None
        miss_tpms = dict(payload[1], evidence_tier=stage5_compare.EVIDENCE_TIER_CHT)
        miss_tpms["grid_independence_error_pct"] = None
        res_miss = stage5_compare.evaluate_two_regime_selection(
            [miss_ref, miss_tpms],
            reference_candidate_id="straight_ch_12_d50",
        )
        by_id_miss = {f["candidate_id"]: f for f in res_miss["surviving_finalists"]}
        assert by_id_miss["straight_ch_12_d50"]["gate_reasons"] == [
            "missing_grid_independence_error_pct"
        ]
        assert by_id_miss["diamond_p3_t00"]["gate_reasons"] == [
            "missing_grid_independence_error_pct"
        ]


class TestStraightChannelPivotAndTpmsDragGate:
    """Verify straight-channel baseline pivot, E_f <= 3.0 pre-CHT TPMS drag gate, and fresh maps."""

    @pytest.mark.parametrize("power_w", [0.03, 0.15, 0.50])
    def test_screen_cht_regime_blocks_diamond_p3_t00_citing_ef_drag_gate(self, power_w):
        screen = cht_gate.screen_cht_regime(
            target_pumping_power_w=power_w,
            candidates=("straight_ch_20_d50", "diamond_p3_t00"),
        )
        assert screen["status"] == "BLOCKED"
        assert screen["allowed"] is False
        assert screen["override_applied"] is False
        assert screen["drag_screen_verdict"] == "BLOCKED"
        assert screen["reason_code"] == "HIGH_DRAG_TPMS_EXCEEDS_EF_LIMIT"
        assert "E_f <= 3.0" in screen["reason"]
        assert screen["blocked_candidates"] == ["diamond_p3_t00"]
        assert screen["drag_screen_details"]["diamond_p3_t00"]["E_f"] == pytest.approx(9.61)
        assert screen["drag_screen_details"]["diamond_p3_t00"]["verdict"] == "BLOCKED_HIGH_DRAG_TPMS"

    @pytest.mark.parametrize("power_w", [0.03, 0.15])
    def test_screen_cht_regime_allows_diamond_p3_t00_with_explicit_override(self, power_w):
        screen = cht_gate.screen_cht_regime(
            target_pumping_power_w=power_w,
            candidates=("straight_ch_20_d50", "diamond_p3_t00"),
            allow_high_drag_tpms_override=True,
        )
        assert screen["status"] == "ALLOWED_WITH_OVERRIDE"
        assert screen["allowed"] is True
        assert screen["override_applied"] is True
        assert screen["drag_screen_verdict"] == "ALLOWED_WITH_OVERRIDE"
        assert screen["blocked_candidates"] == []
        assert screen["drag_screen_details"]["diamond_p3_t00"]["verdict"] == "OVERRIDDEN_HIGH_DRAG_TPMS"

    def test_screen_cht_regime_defaults_to_finned_straight_channels(self):
        for power_w in (0.03, 0.15, 0.50):
            screen = cht_gate.screen_cht_regime(target_pumping_power_w=power_w)
            assert screen["status"] == "ALLOWED"
            assert screen["allowed"] is True
            assert screen["reference_candidate_id"] == "straight_ch_20_d50"
            assert screen["candidates"] == ["straight_ch_20_d50", "manifold_straight_ch_20_d50"]
            assert screen["tpms_candidates"] == []
            assert screen["drag_screen_verdict"] == "PASS"

    @pytest.mark.parametrize(
        "candidate_id,expected_family,expected_meets_min_feature",
        [
            ("straight_ch_16_d50", "straight_channel", True),
            ("straight_ch_20_d50", "straight_channel", True),
            ("straight_ch_24_d50", "straight_channel", False),
            ("straight_ch_28_d50", "straight_channel", False),
            ("straight_ch_32_d50", "straight_channel", False),
            ("manifold_straight_ch_16_d50", "manifold_straight_channel", True),
            ("manifold_straight_ch_20_d50", "manifold_straight_channel", True),
            ("manifold_straight_ch_24_d50", "manifold_straight_channel", False),
        ],
    )
    def test_new_straight_and_manifold_geometries_build_and_solve_matched_power(
        self, candidate_id, expected_family, expected_meets_min_feature
    ):
        geom = cht_gate.build_matched_power_geometry(candidate_id, nx=20, ny=64, nz=8)
        assert geom["family"] == expected_family
        assert geom["meets_min_feature_size"] is expected_meets_min_feature
        assert geom["manufacturing_exception_required"] is (not expected_meets_min_feature)
        assert 0.1 < geom["porosity"] < 0.9
        assert geom["wetted_area_cm2"] > 0.0

        flow = cht_gate._solve_matched_power_flow(geom, target_pumping_power_w=0.15)
        assert flow["pumping_power_w"] == pytest.approx(0.15, rel=0.02)
        assert flow["pressure_drop_pa"] <= 30000.0

        if not expected_meets_min_feature:
            with pytest.raises(ValueError, match="MIN_FEATURE_SIZE_MM"):
                cht_gate.build_matched_power_geometry(
                    candidate_id, nx=20, ny=64, nz=8, enforce_min_feature_size=True
                )
            geom_exc = cht_gate.build_matched_power_geometry(
                candidate_id,
                nx=20,
                ny=64,
                nz=8,
                enforce_min_feature_size=True,
                allow_manufacturing_exception=True,
            )
            assert geom_exc["candidate_id"] == candidate_id

    def test_openfoam_protocol_generates_two_grid_specs_for_straight_variants_and_fresh_maps(self):
        from stage4_cfd import openfoam_protocol

        proto = openfoam_protocol.build_openfoam_cht_protocol()
        assert proto["candidates"] == list(cht_gate.CHT_PRIMARY_CANDIDATES)
        assert "diamond_p3_t00" not in proto["candidates"]
        assert proto["tpms_drag_gate"]["max_E_f"] == pytest.approx(3.0)
        assert proto["fresh_confirmation_heat_maps"] == [
            "fresh_outlet_edge_bot",
            "fresh_center_sharp",
        ]
        assert "drag_screen_verdict" in proto["required_report_fields"]

        for cid in ("straight_ch_20_d50", "manifold_straight_ch_20_d50", "straight_ch_24_d50"):
            for grid_level in ("coarse", "fine"):
                for map_name in ("unseen_downstream_strip", "fresh_outlet_edge_bot", "fresh_center_sharp"):
                    spec = openfoam_protocol.generate_openfoam_case_spec(
                        cid, 0.15, map_name, grid_level=grid_level
                    )
                    assert spec["candidate_id"] == cid
                    assert spec["heat_map_name"] == map_name
                    assert spec["grid_level"] == grid_level
                    assert spec["reference_candidate_id"] == "straight_ch_20_d50"

        # Verify fresh confirmation heat maps integrate to exactly 100 W on 20x20 mm
        for fresh_map in load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES:
            q = load_cases.generate_unseen_heat_map_flux(fresh_map, nx=20, ny=20, total_heat_load_w=100.0)
            cell_area_m2 = (0.02 / 20) * (0.02 / 20)
            assert float(np.sum(q) * cell_area_m2) == pytest.approx(100.0, rel=1e-9)

    def test_evaluate_external_cht_results_blocks_high_drag_tpms_and_records_drag_and_fresh_summary(self):
        # High-drag TPMS (E_f = 9.61) blocked without override
        high_drag_payload = _make_regime_external_payload(
            target_pumping_power_w=0.15,
            ref_id="straight_ch_20_d50",
            ref_w_k=27.444,
            tpms_id="diamond_p3_t00",
            tpms_family="tpms_diamond",
            tpms_w_k=44.010,
            tpms_e_nu=0.60,
            tpms_e_f=9.61,
        )
        blocked = cht_gate.evaluate_external_cht_results(
            high_drag_payload, target_pumping_power_w=0.15
        )
        assert blocked["status"] == "BLOCKED"
        assert blocked["evidence_tier"] is None
        assert blocked["drag_screen_summary"]["drag_screen_verdict"] == "BLOCKED"
        assert blocked["drag_screen_summary"]["blocked_candidates"] == ["diamond_p3_t00"]

        # With explicit override and fresh maps, external CHT records E_f verdict, drag ratio, and W_fresh
        high_drag_payload[0]["fresh_map_temperatures_k"] = {
            "fresh_outlet_edge_bot": 33.913,
            "fresh_center_sharp": 31.200,
        }
        high_drag_payload[1]["fresh_map_temperatures_k"] = {
            "fresh_outlet_edge_bot": 51.908,
            "fresh_center_sharp": 48.500,
        }
        overridden = cht_gate.evaluate_external_cht_results(
            high_drag_payload,
            target_pumping_power_w=0.15,
            allow_high_drag_tpms_override=True,
        )
        assert overridden["status"] == "COMPLETED"
        assert overridden["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert overridden["drag_screen_summary"]["drag_screen_verdict"] == "ALLOWED_WITH_OVERRIDE"
        assert overridden["drag_screen_summary"]["override_applied"] is True
        by_cid = {c["candidate_id"]: c for c in overridden["drag_screen_summary"]["candidates"]}
        assert by_cid["diamond_p3_t00"]["E_f"] == pytest.approx(9.61)
        assert by_cid["diamond_p3_t00"]["drag_screen_verdict"] == "OVERRIDDEN_HIGH_DRAG_TPMS"
        assert by_cid["diamond_p3_t00"]["W_reference_minus_candidate_k"] == pytest.approx(-16.566, abs=1e-2)
        assert overridden["fresh_confirmation_summary"]["reference_W_fresh_k"] == pytest.approx(33.913)
        fresh_by_cid = {c["candidate_id"]: c for c in overridden["fresh_confirmation_summary"]["candidates"]}
        assert fresh_by_cid["diamond_p3_t00"]["W_fresh_k"] == pytest.approx(51.908)
        assert fresh_by_cid["diamond_p3_t00"]["W_fresh_reference_minus_candidate_k"] == pytest.approx(-17.995, abs=1e-2)


class TestReynoldsRegimeTurbulenceSelectorAndGate:
    """Verify Reynolds-regime turbulence selection, y+ enforcement, transitional audit, and docs alignment."""

    @pytest.mark.parametrize(
        "re_val,expected_regime,expected_model,expected_y_plus,expected_trans_req",
        [
            (500.0, "laminar", "laminar", None, False),
            (1047.0, "laminar", "laminar", None, False),
            (2099.9, "laminar", "laminar", None, False),
            (2100.0, "transitional", "kOmegaSST", 1.0, True),
            (2197.0, "transitional", "kOmegaSST", 1.0, True),
            (3999.9, "transitional", "kOmegaSST", 1.0, True),
            (4000.0, "turbulent", "kOmegaSST", 1.0, False),
            (4713.0, "turbulent", "kOmegaSST", 1.0, False),
        ],
    )
    def test_select_turbulence_model_regime_boundaries(
        self, re_val, expected_regime, expected_model, expected_y_plus, expected_trans_req
    ):
        from stage4_cfd import openfoam_protocol

        spec = openfoam_protocol.select_turbulence_model(re_val)
        assert spec["estimated_reynolds_number"] == pytest.approx(re_val)
        assert spec["flow_regime"] == expected_regime
        assert spec["turbulence_model"] == expected_model
        assert spec["max_wall_y_plus_target"] == expected_y_plus
        assert spec["transitional_sensitivity_required"] is expected_trans_req

    @pytest.mark.parametrize("bad_re", [-10.0, float("nan"), float("inf"), True, "2500"])
    def test_select_turbulence_model_rejects_invalid_reynolds(self, bad_re):
        from stage4_cfd import openfoam_protocol

        with pytest.raises(ValueError, match="reynolds_number"):
            openfoam_protocol.select_turbulence_model(bad_re)

    def test_protocol_and_case_spec_assign_turbulence_metadata_and_replace_placeholder(self):
        from stage4_cfd import openfoam_protocol

        default_proto = openfoam_protocol.build_openfoam_cht_protocol(include_high_power_0p50w=True)
        assert default_proto["regions"]["fluid"]["turbulence_model"] == "reynolds_regime_selected"

        proto = openfoam_protocol.build_openfoam_cht_protocol(
            include_high_power_0p50w=True,
            candidates=("straight_ch_20_d50", "straight_ch_10_d50", "diamond_p3_t00"),
        )
        fluid_cfg = proto["regions"]["fluid"]
        assert fluid_cfg["turbulence_model"] != "laminar_or_kOmegaSST_lowRe"
        assert fluid_cfg["turbulence_model"] == "reynolds_regime_selected"
        rule = fluid_cfg["turbulence_selection_rule"]
        assert rule["laminar_max_re_exclusive"] == 2100.0
        assert rule["transitional_re_range"] == [2100.0, 4000.0]
        assert rule["turbulent_min_re_inclusive"] == 4000.0
        assert rule["max_wall_y_plus_turbulent"] == 1.0

        # Check nominal 0.15 W per-candidate specs in protocol manifest
        nom_specs = proto["regimes"]["nominal_0p15w"]["candidate_turbulence_specs"]
        assert nom_specs["straight_ch_10_d50"]["turbulence_model"] == "kOmegaSST"
        assert nom_specs["straight_ch_10_d50"]["max_wall_y_plus_target"] == 1.0
        assert nom_specs["straight_ch_10_d50"]["transitional_sensitivity_required"] is False
        assert nom_specs["straight_ch_10_d50"]["estimated_reynolds_number"] >= 4000.0

        assert nom_specs["diamond_p3_t00"]["turbulence_model"] == "laminar"
        assert nom_specs["diamond_p3_t00"]["max_wall_y_plus_target"] is None
        assert nom_specs["diamond_p3_t00"]["transitional_sensitivity_required"] is False
        assert nom_specs["diamond_p3_t00"]["estimated_reynolds_number"] < 2100.0

        assert nom_specs["straight_ch_20_d50"]["turbulence_model"] == "kOmegaSST"
        assert nom_specs["straight_ch_20_d50"]["max_wall_y_plus_target"] == 1.0
        assert nom_specs["straight_ch_20_d50"]["transitional_sensitivity_required"] is True
        assert 2100.0 <= nom_specs["straight_ch_20_d50"]["estimated_reynolds_number"] < 4000.0

        # Check generate_openfoam_case_spec matches manifest rules
        spec_10ch = openfoam_protocol.generate_openfoam_case_spec(
            "straight_ch_10_d50", 0.15, "unseen_downstream_strip", grid_level="fine"
        )
        assert spec_10ch["turbulence_model"] == "kOmegaSST"
        assert spec_10ch["max_wall_y_plus_target"] == 1.0
        assert spec_10ch["transitional_sensitivity_required"] is False
        assert spec_10ch["estimated_reynolds_number"] >= 4000.0

        spec_diamond = openfoam_protocol.generate_openfoam_case_spec(
            "diamond_p3_t00", 0.15, "unseen_downstream_strip", grid_level="fine"
        )
        assert spec_diamond["turbulence_model"] == "laminar"
        assert spec_diamond["max_wall_y_plus_target"] is None
        assert spec_diamond["transitional_sensitivity_required"] is False
        assert spec_diamond["estimated_reynolds_number"] < 2100.0

        spec_trans = openfoam_protocol.generate_openfoam_case_spec(
            "straight_ch_20_d50", 0.15, "unseen_downstream_strip", grid_level="fine"
        )
        assert spec_trans["turbulence_model"] == "kOmegaSST"
        assert spec_trans["max_wall_y_plus_target"] == 1.0
        assert spec_trans["transitional_sensitivity_required"] is True

        # Custom estimated_reynolds_number override
        spec_override = openfoam_protocol.generate_openfoam_case_spec(
            "diamond_p3_t00",
            0.15,
            "unseen_downstream_strip",
            estimated_reynolds_number=2500.0,
        )
        assert spec_override["turbulence_model"] == "kOmegaSST"
        assert spec_override["transitional_sensitivity_required"] is True
        assert spec_override["max_wall_y_plus_target"] == 1.0

    def test_validate_external_cht_candidate_rejects_laminar_on_turbulent_and_high_y_plus(self):
        payload = make_valid_openfoam_cht_payload()
        cand_10ch = dict(payload[0])
        cand_10ch["candidate_id"] = "straight_ch_10_d50"
        cand_10ch["provenance"] = dict(payload[0]["provenance"])
        cand_10ch["provenance"]["reynolds_number"] = 4713.0
        cand_10ch["provenance"]["turbulence_model"] = "laminar"
        cand_10ch["provenance"].pop("max_wall_y_plus", None)

        with pytest.raises(ValueError, match="turbulence_model='laminar' is rejected for turbulent flow"):
            cht_gate.validate_external_cht_candidate(cand_10ch)

        # Even attaching a transitional_sensitivity_delta cannot bypass Re >= 4000 rejection
        cand_10ch["provenance"]["transitional_sensitivity_delta"] = {
            "comparison_turbulence_model": "kOmegaSST",
            "delta_W_unseen_k": 0.1,
            "delta_dp_pct": 0.2,
        }
        with pytest.raises(ValueError, match="turbulence_model='laminar' is rejected for turbulent flow"):
            cht_gate.validate_external_cht_candidate(cand_10ch)

        # kOmegaSST with max_wall_y_plus > 1.0 must fail closed
        cand_bad_y = dict(payload[0])
        cand_bad_y["candidate_id"] = "straight_ch_10_d50"
        cand_bad_y["provenance"] = dict(payload[0]["provenance"])
        cand_bad_y["provenance"]["reynolds_number"] = 4713.0
        cand_bad_y["provenance"]["turbulence_model"] = "kOmegaSST"
        cand_bad_y["provenance"]["max_wall_y_plus"] = 1.45
        with pytest.raises(ValueError, match="max_wall_y_plus"):
            cht_gate.validate_external_cht_candidate(cand_bad_y)

        # kOmegaSST missing max_wall_y_plus must fail closed
        cand_miss_y = dict(cand_bad_y)
        cand_miss_y["provenance"] = dict(cand_bad_y["provenance"])
        cand_miss_y["provenance"].pop("max_wall_y_plus")
        with pytest.raises(ValueError, match="max_wall_y_plus"):
            cht_gate.validate_external_cht_candidate(cand_miss_y)

    def test_validate_external_cht_candidate_transitional_sensitivity_rules(self):
        payload = make_valid_openfoam_cht_payload()
        cand_trans = dict(payload[0])
        cand_trans["candidate_id"] = "straight_ch_20_d50"
        cand_trans["provenance"] = dict(payload[0]["provenance"])
        cand_trans["provenance"]["reynolds_number"] = 2197.0
        cand_trans["provenance"]["turbulence_model"] = "laminar"
        cand_trans["provenance"].pop("max_wall_y_plus", None)
        cand_trans["provenance"].pop("paired_closure_results", None)

        # Rejected without transitional_sensitivity_delta
        with pytest.raises(ValueError, match="transitional_sensitivity_delta"):
            cht_gate.validate_external_cht_candidate(cand_trans)

        # Rejected when delta_W_unseen_k exceeds tolerance
        cand_trans_bad_w = dict(cand_trans)
        cand_trans_bad_w["provenance"] = dict(
            cand_trans["provenance"],
            transitional_sensitivity_delta={
                "comparison_turbulence_model": "kOmegaSST",
                "delta_W_unseen_k": -5.5,
                "delta_dp_pct": 1.0,
            },
        )
        with pytest.raises(ValueError, match="delta_W_unseen_k"):
            cht_gate.validate_external_cht_candidate(cand_trans_bad_w)

        # Rejected when comparison_turbulence_model is not kOmegaSST
        cand_trans_bad_model = dict(cand_trans)
        cand_trans_bad_model["provenance"] = dict(
            cand_trans["provenance"],
            transitional_sensitivity_delta={
                "comparison_turbulence_model": "laminar",
                "delta_W_unseen_k": 0.2,
                "delta_dp_pct": 0.3,
            },
        )
        with pytest.raises(ValueError, match="comparison_turbulence_model"):
            cht_gate.validate_external_cht_candidate(cand_trans_bad_model)

        # Accepted with valid transitional_sensitivity_delta
        cand_trans_ok = dict(cand_trans)
        cand_trans_ok["provenance"] = dict(
            cand_trans["provenance"],
            transitional_sensitivity_delta={
                "comparison_turbulence_model": "kOmegaSST",
                "delta_W_unseen_k": -0.35,
                "delta_dp_pct": 0.85,
                "max_wall_y_plus": 0.82,
            },
        )
        rec = cht_gate.validate_external_cht_candidate(cand_trans_ok)
        assert rec["provenance"]["turbulence_model"] == "laminar"
        assert rec["provenance"]["reynolds_number"] == pytest.approx(2197.0)
        assert rec["provenance"]["transitional_sensitivity_delta"]["delta_W_unseen_k"] == pytest.approx(-0.35)

    def test_validate_external_cht_candidate_accepts_compliant_records_and_persists_provenance(self):
        payload = make_valid_openfoam_cht_payload()

        # Compliant kOmegaSST record
        cand_turb = dict(payload[0])
        cand_turb["candidate_id"] = "straight_ch_10_d50"
        cand_turb["provenance"] = dict(payload[0]["provenance"])
        cand_turb["provenance"]["reynolds_number"] = 4713.0
        cand_turb["provenance"]["turbulence_model"] = "kOmegaSST"
        cand_turb["provenance"]["max_wall_y_plus"] = 0.88
        rec_turb = cht_gate.validate_external_cht_candidate(cand_turb)
        assert rec_turb["provenance"]["turbulence_model"] == "kOmegaSST"
        assert rec_turb["provenance"]["reynolds_number"] == pytest.approx(4713.0)
        assert rec_turb["provenance"]["max_wall_y_plus"] == pytest.approx(0.88)

        # Compliant laminar record (Re < 2100)
        rec_lam = cht_gate.validate_external_cht_candidate(payload[1])
        assert rec_lam["provenance"]["turbulence_model"] == "laminar"
        assert rec_lam["provenance"]["reynolds_number"] == pytest.approx(1047.0)
        assert rec_lam["provenance"]["max_wall_y_plus"] is None

    @pytest.mark.parametrize(
        "mutator,expected_msg",
        [
            (lambda p: p.pop("turbulence_model"), "turbulence_model"),
            (lambda p: p.__setitem__("turbulence_model", "laminar_or_kOmegaSST_lowRe"), "turbulence_model"),
            (lambda p: p.pop("reynolds_number"), "reynolds_number"),
            (lambda p: p.__setitem__("reynolds_number", 0.0), "reynolds_number"),
            (lambda p: p.__setitem__("reynolds_number", float("nan")), "reynolds_number"),
        ],
    )
    def test_validate_external_cht_candidate_rejects_missing_or_invalid_turbulence_fields(
        self, mutator, expected_msg
    ):
        payload = make_valid_openfoam_cht_payload()
        cand = dict(payload[1])
        cand["provenance"] = dict(payload[1]["provenance"])
        mutator(cand["provenance"])
        with pytest.raises(ValueError, match=expected_msg):
            cht_gate.validate_external_cht_candidate(cand)

    def test_protocol_doc_and_docstring_lock_straight_ch_20_baseline_and_turbulence_rules(self):
        from pathlib import Path

        doc_path = Path(__file__).resolve().parent.parent / "docs" / "openfoam_cht_falsification_protocol.md"
        doc_text = doc_path.read_text(encoding="utf-8")
        assert "Nominal power (`P_pump = 0.15 W`): `straight_ch_20_d50`" in doc_text
        assert "Re < 2100" in doc_text
        assert "2100 <= Re < 4000" in doc_text
        assert "Re >= 4000" in doc_text
        assert "y+ <= 1.0" in doc_text

        docstring = cht_gate._resolve_reference_candidate_id.__doc__ or ""
        assert "straight_ch_20_d50" in docstring
        assert "straight_ch_10_d50" not in docstring


class TestWallInflationAndTransitionalBracketing:
    """Verify y+ <= 1.0 wall-inflation sizing, _STRAIGHT_CHANNEL_SPECS coverage, and transitional overlap bracketing."""

    def test_wall_inflation_calculator_straight_ch_16_d50_at_015w(self):
        from stage4_cfd import openfoam_protocol

        sizing = openfoam_protocol.compute_candidate_wall_inflation(
            "straight_ch_16_d50",
            reynolds_number=2400.0,
        )
        assert sizing["candidate_id"] == "straight_ch_16_d50"
        assert sizing["channel_half_width_mm"] == pytest.approx(0.3125, abs=1e-6)
        assert sizing["first_cell_height_um"] <= 1.5
        assert sizing["first_cell_height_um"] > 0.0
        assert sizing["expansion_ratio"] <= 1.2
        assert sizing["expansion_ratio"] >= 1.0
        assert sizing["predicted_max_wall_y_plus"] <= 1.0
        assert sizing["wall_normal_cells_per_half_channel"] >= 2
        assert sizing["wall_normal_cells_total"] == 2 * sizing["wall_normal_cells_per_half_channel"]

        # Verify geometric progression sum matches channel_half_width_m accurately
        y1 = sizing["first_cell_height_m"]
        r = sizing["expansion_ratio"]
        n = sizing["wall_normal_cells_per_half_channel"]
        half_w = sizing["channel_half_width_mm"] * 1e-3
        geom_span = y1 * (r ** n - 1.0) / (r - 1.0) if r > 1.0 else n * y1
        assert geom_span == pytest.approx(half_w, rel=1e-4)

        # Rejects wall-function fallback (y+ > 1.0) and excessive expansion ratio (> 1.2)
        with pytest.raises(ValueError, match="target_max_wall_y_plus"):
            openfoam_protocol.compute_candidate_wall_inflation(
                "straight_ch_16_d50",
                reynolds_number=2400.0,
                target_max_wall_y_plus=5.0,
            )
        with pytest.raises(ValueError, match="max_expansion_ratio"):
            openfoam_protocol.compute_candidate_wall_inflation(
                "straight_ch_16_d50",
                reynolds_number=2400.0,
                max_expansion_ratio=1.5,
            )
        with pytest.raises(ValueError, match="reynolds_number"):
            openfoam_protocol.compute_candidate_wall_inflation(
                "straight_ch_16_d50",
                reynolds_number=float("nan"),
            )

    def test_all_primary_and_straight_candidates_registered_with_paired_transitional_specs(self):
        from stage4_cfd import openfoam_protocol

        # Every candidate in CHT_PRIMARY_CANDIDATES must be registered in _STRAIGHT_CHANNEL_SPECS
        for cid in cht_gate.CHT_PRIMARY_CANDIDATES:
            assert cid in openfoam_protocol._STRAIGHT_CHANNEL_SPECS

        proto = openfoam_protocol.build_openfoam_cht_protocol(include_high_power_0p50w=True)
        nom_specs = proto["regimes"]["nominal_0p15w"]["candidate_turbulence_specs"]

        # straight_ch_16_d50 is transitional at 0.15 W -> paired laminar + kOmegaSST + wall inflation
        sc16 = nom_specs["straight_ch_16_d50"]
        assert sc16["flow_regime"] == "transitional"
        assert sc16["paired_closures_required"] is True
        assert sc16["required_turbulence_models"] == ["laminar", "kOmegaSST"]
        assert sc16["wall_inflation"] is not None
        assert sc16["wall_inflation"]["first_cell_height_um"] <= 1.5
        assert sc16["wall_inflation"]["expansion_ratio"] <= 1.2
        assert sc16["wall_inflation"]["predicted_max_wall_y_plus"] <= 1.0
        assert len(sc16["paired_closure_runs"]) == 2
        assert {r["turbulence_model"] for r in sc16["paired_closure_runs"]} == {"laminar", "kOmegaSST"}

        # Case spec for straight_ch_16_d50 includes wall inflation and paired closure specs
        case_16 = openfoam_protocol.generate_openfoam_case_spec(
            "straight_ch_16_d50",
            0.15,
            "unseen_downstream_strip",
            grid_level="fine",
            estimated_reynolds_number=2400.0,
        )
        assert case_16["flow_regime"] == "transitional"
        assert case_16["paired_closures_required"] is True
        assert case_16["wall_inflation"]["first_cell_height_um"] <= 1.5
        assert case_16["wall_inflation"]["expansion_ratio"] <= 1.2
        assert len(case_16["paired_closure_specs"]) == 2
        sst_pair = next(p for p in case_16["paired_closure_specs"] if p["turbulence_model"] == "kOmegaSST")
        lam_pair = next(p for p in case_16["paired_closure_specs"] if p["turbulence_model"] == "laminar")
        assert sst_pair["max_wall_y_plus_target"] == pytest.approx(1.0)
        assert sst_pair["wall_inflation"]["first_cell_height_um"] <= 1.5
        assert lam_pair["max_wall_y_plus_target"] is None
        assert lam_pair["wall_inflation"] is None

        # Non-transitional laminar (Re < 2100) and turbulent (Re >= 4000) do not emit paired runs
        case_lam = openfoam_protocol.generate_openfoam_case_spec(
            "straight_ch_20_d50", 0.03, "unseen_downstream_strip", grid_level="fine"
        )
        assert case_lam["flow_regime"] == "laminar"
        assert case_lam["paired_closures_required"] is False
        assert case_lam["wall_inflation"] is None
        assert case_lam["paired_closure_specs"] == []

        case_turb = openfoam_protocol.generate_openfoam_case_spec(
            "straight_ch_10_d50", 0.15, "unseen_downstream_strip", grid_level="fine"
        )
        assert case_turb["flow_regime"] == "turbulent"
        assert case_turb["paired_closures_required"] is False
        assert case_turb["wall_inflation"] is not None
        assert case_turb["wall_inflation"]["expansion_ratio"] <= 1.2
        assert case_turb["paired_closure_specs"] == []

    @staticmethod
    def _make_run2_straight_channel_payload(
        sc16_laminar_w: float = 30.1273,
        sc16_sst_w: float = 26.4480,
        sc16_sst_y_plus: float = 0.82,
        sc20_w: float = 27.5222,
        include_fresh: bool = False,
        sc16_primary_model: str = "kOmegaSST",
    ) -> list:
        """Build paired straight_ch_20_d50 (laminar baseline) vs straight_ch_16_d50 (transitional) payload."""
        cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
        cond["pumping_power_w"] = 0.15

        def _per_map_4dp(w_k: float) -> dict:
            offsets = (0.0, 1.4, 1.2, 2.1, 0.8, 1.7)
            return {
                m: round(w_k - off, 4)
                for m, off in zip(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES, offsets)
            }

        sc20_maps = _per_map_4dp(sc20_w)
        sc16_primary_w = sc16_sst_w if sc16_primary_model == "kOmegaSST" else sc16_laminar_w
        sc16_maps = _per_map_4dp(sc16_primary_w)

        sc20 = {
            "candidate_id": "straight_ch_20_d50",
            "family": "straight_channel",
            "pressure_drop_pa": 1341.64,
            "flow_rate_lpm": 6.7082,
            "wetted_area_cm2": 20.80,
            "per_map_temperatures_k": sc20_maps,
            "conditions": dict(cond),
            "provenance": {
                "solver_name": "chtMultiRegionSimpleFoam",
                "solver_version": "OpenFOAM-v1912",
                "coarse_cell_count": 1600000,
                "fine_cell_count": 4800000,
                "continuity_residual": 1.2e-5,
                "energy_residual": 3.1e-7,
                "energy_balance_error_pct": 0.45,
                "pumping_power_error_pct": 0.05,
                "grid_independence_error_pct": 1.10,
                "E_Nu": 1.0,
                "E_f": 1.0,
                "turbulence_model": "laminar",
                "reynolds_number": 1819.2,
            },
        }
        sc16_prov = {
            "solver_name": "chtMultiRegionSimpleFoam",
            "solver_version": "OpenFOAM-v1912",
            "coarse_cell_count": 1600000,
            "fine_cell_count": 4800000,
            "continuity_residual": 1.4e-5,
            "energy_residual": 2.9e-7,
            "energy_balance_error_pct": 0.50,
            "pumping_power_error_pct": 0.04,
            "grid_independence_error_pct": 1.25,
            "E_Nu": 1.0,
            "E_f": 1.0,
            "turbulence_model": sc16_primary_model,
            "reynolds_number": 2365.3 if sc16_primary_model == "kOmegaSST" else 2447.1,
            "paired_closure_results": {
                "laminar": {"W_unseen_k": sc16_laminar_w, "reynolds_number": 2447.1},
                "kOmegaSST": {
                    "W_unseen_k": sc16_sst_w,
                    "max_wall_y_plus": sc16_sst_y_plus,
                    "reynolds_number": 2365.3,
                },
            },
        }
        if sc16_primary_model == "kOmegaSST":
            sc16_prov["max_wall_y_plus"] = sc16_sst_y_plus

        sc16 = {
            "candidate_id": "straight_ch_16_d50",
            "family": "straight_channel",
            "pressure_drop_pa": 1125.00,
            "flow_rate_lpm": 8.0000,
            "wetted_area_cm2": 17.60,
            "per_map_temperatures_k": sc16_maps,
            "conditions": dict(cond),
            "provenance": sc16_prov,
        }
        if include_fresh:
            sc20["fresh_map_temperatures_k"] = {
                "fresh_outlet_edge_bot": 33.90,
                "fresh_center_sharp": 31.20,
            }
            sc16_primary_fresh = 31.80 if sc16_primary_model == "kOmegaSST" else 35.60
            sc16["fresh_map_temperatures_k"] = {
                "fresh_outlet_edge_bot": sc16_primary_fresh,
                "fresh_center_sharp": sc16_primary_fresh - 2.0,
            }
            sc16_prov["paired_closure_results"]["laminar"]["W_fresh_k"] = 35.60
            sc16_prov["paired_closure_results"]["kOmegaSST"]["W_fresh_k"] = 31.80
        return [sc20, sc16]

    def test_validate_external_cht_candidate_enforces_paired_closures_yplus_and_records_intervals(self):
        payload = self._make_run2_straight_channel_payload(include_fresh=True)
        sc16_valid = cht_gate.validate_external_cht_candidate(payload[1])
        bracket = sc16_valid["provenance"]["transitional_uncertainty_bracket"]
        assert bracket["laminar_W_unseen_k"] == pytest.approx(30.1273, abs=1e-4)
        assert bracket["kOmegaSST_W_unseen_k"] == pytest.approx(26.4480, abs=1e-4)
        assert bracket["W_unseen_interval_k"] == [pytest.approx(26.4480, abs=1e-4), pytest.approx(30.1273, abs=1e-4)]
        assert bracket["W_fresh_interval_k"] == [pytest.approx(31.80, abs=1e-4), pytest.approx(35.60, abs=1e-4)]
        assert bracket["kOmegaSST_max_wall_y_plus"] == pytest.approx(0.82)

        # Rejects transitional kOmegaSST exceeding y+ = 1.0 (e.g. Run 2 grade=6.0 at y+ = 8.1225)
        bad_y = self._make_run2_straight_channel_payload(sc16_sst_y_plus=8.1225)[1]
        with pytest.raises(ValueError, match="max_wall_y_plus"):
            cht_gate.validate_external_cht_candidate(bad_y)

        # Rejects transitional kOmegaSST omitting paired closure metrics
        no_pair = self._make_run2_straight_channel_payload()[1]
        no_pair["provenance"].pop("paired_closure_results")
        with pytest.raises(ValueError, match="paired_closure_results"):
            cht_gate.validate_external_cht_candidate(no_pair)

        # Rejects transitional laminar omitting paired closure metrics
        no_pair_lam = self._make_run2_straight_channel_payload(sc16_primary_model="laminar")[1]
        no_pair_lam["provenance"].pop("paired_closure_results")
        with pytest.raises(ValueError, match="paired_closure_results"):
            cht_gate.validate_external_cht_candidate(no_pair_lam)

    def test_evaluate_external_cht_results_blocks_overlapping_transitional_bracket(self):
        # Run 2 scenario: straight_ch_16_d50 [26.4480, 30.1273] straddles straight_ch_20_d50 (27.5222 K)
        payload = self._make_run2_straight_channel_payload(
            sc16_laminar_w=30.1273,
            sc16_sst_w=26.4480,
            sc16_sst_y_plus=0.82,
            sc20_w=27.5222,
            include_fresh=True,
        )
        decision = cht_gate.evaluate_external_cht_results(payload, target_pumping_power_w=0.15)
        assert decision["status"] == cht_gate.TRANSITIONAL_OVERLAP_STATUS
        assert decision["cht_falsification_verdict"] == cht_gate.TRANSITIONAL_OVERLAP_STATUS
        assert decision["selected_candidate_id"] == "straight_ch_20_d50"

        finalists = {f["candidate_id"]: f for f in decision["surviving_finalists"]}
        sc16 = finalists["straight_ch_16_d50"]
        assert sc16["manufacturing_approved"] is False
        assert sc16["gate_status"] == cht_gate.TRANSITIONAL_OVERLAP_STATUS

        summary = decision["transitional_uncertainty_summary"]
        assert summary["status"] == cht_gate.TRANSITIONAL_OVERLAP_STATUS
        assert summary["overlapping_candidates"] == ["straight_ch_16_d50"]
        assert summary["reference_W_unseen_k"] == pytest.approx(27.5222, abs=1e-4)
        assert "26.4480" in summary["diagnostic_summary"]
        assert "30.1273" in summary["diagnostic_summary"]
        assert "27.5222" in summary["diagnostic_summary"]

    def test_evaluate_external_cht_results_permits_non_overlapping_transitional_win_and_clean_loss(self):
        # Entire bracket [24.20, 26.80] strictly beats baseline 27.5222 K -> promotion permitted
        win_payload = self._make_run2_straight_channel_payload(
            sc16_laminar_w=26.80,
            sc16_sst_w=24.20,
            sc16_sst_y_plus=0.75,
            sc20_w=27.5222,
        )
        win_decision = cht_gate.evaluate_external_cht_results(win_payload, target_pumping_power_w=0.15)
        assert win_decision["status"] == "COMPLETED"
        assert win_decision["selected_candidate_id"] == "straight_ch_16_d50"
        assert win_decision["cht_falsification_verdict"] == "OVERTURN_DARCY_RANKING"
        win_finalists = {f["candidate_id"]: f for f in win_decision["surviving_finalists"]}
        assert win_finalists["straight_ch_16_d50"]["manufacturing_approved"] is True
        assert win_finalists["straight_ch_16_d50"]["gate_status"] == "CHT_GATE_PASSED"
        assert win_decision["transitional_uncertainty_summary"]["status"] == "DECISIVE"
        assert win_decision["transitional_uncertainty_summary"]["overlapping_candidates"] == []

        # Entire bracket [28.10, 30.50] strictly worse than baseline 27.5222 K -> clean baseline retention
        loss_payload = self._make_run2_straight_channel_payload(
            sc16_laminar_w=30.50,
            sc16_sst_w=28.10,
            sc16_sst_y_plus=0.75,
            sc20_w=27.5222,
        )
        loss_decision = cht_gate.evaluate_external_cht_results(loss_payload, target_pumping_power_w=0.15)
        assert loss_decision["status"] == "COMPLETED"
        assert loss_decision["selected_candidate_id"] == "straight_ch_20_d50"
        assert loss_decision["cht_falsification_verdict"] == "KEEP_STRAIGHT_CHANNEL"
        assert loss_decision["transitional_uncertainty_summary"]["status"] == "DECISIVE"
        assert loss_decision["transitional_uncertainty_summary"]["overlapping_candidates"] == []


