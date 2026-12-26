"""
Tests for the two-regime wetted-area & flow-capacity selection rule,
six locked unseen shifting heat maps, matched pumping-power enforcement,
and mandatory matched-power CHT CFD verification gate.
"""

import json
import os
import sys
import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stage4_sim import compare as stage4_compare
from stage5_thermal import load_cases, compare as stage5_compare
from stage4_cfd import cht_gate


class TestUnseenShiftingHeatMaps:
    """Verify all six locked unseen shifting heat maps in stage5_thermal.load_cases."""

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

        # Downstream strip concentrates heat near outlet (x > 10 mm)
        q_down = fluxes["unseen_downstream_strip"]
        assert float(np.sum(q_down[nx // 2 :, :])) > float(np.sum(q_down[: nx // 2, :]))

        # Edge mid-bottom concentrates heat near bottom edge (y < 10 mm)
        q_bot = fluxes["unseen_edge_mid_bot"]
        assert float(np.sum(q_bot[:, : ny // 2])) > float(np.sum(q_bot[:, ny // 2 :]))

    def test_load_shifting_hotspot_benchmark_from_json_and_csv(self, tmp_path):
        bench = load_cases.get_reference_18_candidate_benchmark()
        assert bench["n_candidates"] == 18

        json_path = tmp_path / "benchmark_shifting_hotspots.json"
        json_path.write_text(json.dumps(bench, indent=2))
        loaded = load_cases.load_shifting_hotspot_benchmark(str(json_path))
        assert loaded["n_candidates"] == 18
        assert len(loaded["unseen_heat_maps"]) == 6

        # Missing a map must fail loudly instead of silently averaging
        broken = json.loads(json_path.read_text())
        del broken["candidates"][0]["per_map_temperatures_k"]["unseen_downstream_strip"]
        broken_path = tmp_path / "broken.json"
        broken_path.write_text(json.dumps(broken))
        with pytest.raises(ValueError, match="unseen_downstream_strip"):
            load_cases.load_shifting_hotspot_benchmark(str(broken_path))


class TestStage4MatchedPowerAndHydraulicGuards:
    """Verify matched pumping power (0.15 W +/- 2%) and two-regime hydraulic guards."""

    def test_matched_pumping_power_passes_18_candidate_benchmark(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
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
                "flow_rate_lpm": 4.0,  # P = 0.20 W (+33% > 2%)
                "wetted_area_cm2": 14.0,
            },
            {
                "candidate_id": "over_dp_max",
                "pressure_drop_pa": 35000.0,  # > 30 kPa ceiling
                "flow_rate_lpm": 0.2571,
                "wetted_area_cm2": 14.0,
            },
        ]
        check = stage4_compare.verify_matched_pumping_power(bad_candidates)
        assert check["matched"] is False
        assert check["verification"] == "FAIL"
        assert len(check["violations"]) == 2

    def test_stage4_two_regime_hydraulic_screen_18_candidates(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
        screen = stage4_compare.evaluate_two_regime_hydraulic_screen(bench["candidates"])

        surviving_ids = {c["candidate_id"] for c in screen["surviving_candidates"]}
        rejected_map = {c["candidate_id"]: c["rejection_reasons"] for c in screen["rejected_candidates"]}

        assert surviving_ids == {"diamond_p3_t00", "straight_ch_12_d50"}
        assert "flow_starvation" in rejected_map["serpentine_3p"]
        assert "flow_starvation" in rejected_map["serpentine_4p"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_4x4"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_5x5"]
        assert "low_wetted_area" in rejected_map["pin_fin_sparse_6x6"]


class TestStage5TwoRegimeSelectionAndCHTGate:
    """Verify full two-regime decision rule, per-map deltas, and mandatory CHT gate."""

    def test_18_candidate_benchmark_two_surviving_finalists_and_downstream_regression(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
        decision = stage5_compare.evaluate_two_regime_selection(
            bench["candidates"],
            command="pytest tests/test_two_regime_cht_gate.py",
        )

        # Acceptance Criterion 1: serpentine_3p, serpentine_4p, and sparse pin-fins rejected
        rejected_ids = {r["candidate_id"]: r for r in decision["rejected_candidates"]}
        assert "serpentine_3p" in rejected_ids
        assert "flow_starvation" in rejected_ids["serpentine_3p"]["rejection_reasons"]
        assert "serpentine_4p" in rejected_ids
        assert "flow_starvation" in rejected_ids["serpentine_4p"]["rejection_reasons"]
        for pin_id in ("pin_fin_sparse_4x4", "pin_fin_sparse_5x5", "pin_fin_sparse_6x6"):
            assert pin_id in rejected_ids
            assert "low_wetted_area" in rejected_ids[pin_id]["rejection_reasons"]
            assert 124.78 <= rejected_ids[pin_id]["W_unseen_k"] <= 143.97

        # Acceptance Criterion 2: exact two surviving finalists + exact margins & regressions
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

        # Requirement 4 & Guardrail: must route to CHT gate and never approve TPMS from Darcy alone
        assert diamond["requires_cht_gate"] is True
        assert diamond["manufacturing_approved"] is False
        assert diamond["gate_status"] == "ROUTED_TO_MANDATORY_CHT_GATE"
        assert straight["manufacturing_approved"] is True

        # Worst counterexample tracked at top level
        assert decision["worst_counterexample"]["candidate_id"] == "diamond_p3_t00"
        assert decision["worst_counterexample"]["map_name"] == "unseen_downstream_strip"
        assert decision["worst_counterexample"]["delta_k"] == pytest.approx(-2.16, abs=1e-2)

    def test_tpms_with_large_darcy_margin_still_blocked_if_downstream_regresses(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
        subset = [c for c in bench["candidates"] if c["candidate_id"] in ("straight_ch_12_d50", "diamond_p3_t00")]
        # Give diamond a > 5 K overall margin but keep a downstream strip regression
        for c in subset:
            if c["candidate_id"] == "diamond_p3_t00":
                c["W_unseen_k"] = 84.0
                c["per_map_temperatures_k"]["unseen_downstream_strip"] = 88.50  # hotter than 87.32 K ref
        decision = stage5_compare.evaluate_two_regime_selection(subset)
        diamond = next(f for f in decision["surviving_finalists"] if f["candidate_id"] == "diamond_p3_t00")
        assert diamond["requires_cht_gate"] is True
        assert diamond["manufacturing_approved"] is False

    def test_strict_separation_of_darcy_and_cht_tiers(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
        mixed = [dict(c) for c in bench["candidates"][:2]]
        mixed[0]["evidence_tier"] = stage5_compare.EVIDENCE_TIER_DARCY
        mixed[1]["evidence_tier"] = stage5_compare.EVIDENCE_TIER_CHT
        with pytest.raises(ValueError, match="Cannot mix exploratory Darcy and calibrated CHT CFD"):
            stage5_compare.evaluate_two_regime_selection(mixed)

    def test_decision_report_contains_required_provenance_and_separated_sections(self):
        bench = load_cases.get_reference_18_candidate_benchmark()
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
        assert "CALIBRATED_NAVIER_STOKES_CHT" in report
        assert "unseen_downstream_strip" in report
        assert "-2.16" in report
        assert "+12.27" in report
        assert "Two-Regime Rule Verdict:" in report
        assert "Section A: Exploratory Darcy Screening Results" in report
        assert "Section B: Calibrated Navier-Stokes CHT CFD Verification" in report


class TestReproducibleMatchedPowerCHTCFDGate:
    """Acceptance Criterion 3: reproducible matched-power CHT CFD test on all 6 unseen maps."""

    def test_matched_power_cht_gate_compares_finalists_on_all_six_maps(self):
        cht_run = cht_gate.run_matched_power_cht_gate_benchmark(
            coarse_grid=(12, 24, 4),
            fine_grid=(16, 24, 8),
            command="pytest tests/test_two_regime_cht_gate.py -k cht_gate",
        )

        assert cht_run["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert cht_run["pumping_power_check"]["matched"] is True
        assert cht_run["pumping_power_check"]["max_observed_power_rel_error"] <= 0.02

        decision = cht_run["decision"]
        assert decision["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert len(decision["unseen_heat_maps"]) == 6

        finalists = {f["candidate_id"]: f for f in decision["surviving_finalists"]}
        assert set(finalists.keys()) == {"straight_ch_12_d50", "diamond_p3_t00"}

        for cid in ("straight_ch_12_d50", "diamond_p3_t00"):
            gi = cht_run["grid_independence"][cid]
            assert gi["max_grid_independence_error_pct"] >= 0.0
            assert gi["pumping_power_error_pct"] <= 2.0
            assert len(finalists[cid]["per_map_deltas_k"]) == 6
            assert finalists[cid]["grid_independence_error_pct"] == gi["max_grid_independence_error_pct"]

        # Verify strictly separated combined report (Section A = Darcy, Section B = CHT)
        bench = load_cases.get_reference_18_candidate_benchmark()
        darcy_decision = stage5_compare.evaluate_two_regime_selection(bench["candidates"])
        report = stage5_compare.generate_two_regime_decision_report(
            darcy_decision=darcy_decision,
            cht_decision=decision,
            command="python src/stage5_thermal/cli.py two-regime --run-cht-gate",
        )
        assert "Section A: Exploratory Darcy Screening Results (EXPLORATORY_DARCY)" in report
        assert "Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)" in report
        assert "grid-independence error" in report
        assert "pumping-power error" in report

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
        )

        # 2 candidates x 2 grids (fine + coarse) = 4 factorizations (not 24)
        assert len(splu_calls) == len(candidates) * 2
