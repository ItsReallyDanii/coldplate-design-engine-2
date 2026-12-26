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


class TestStraightChannelPowerRegimeRule:
    """Codified straight-channel-first equal-power screening rule under dP <= 30 kPa."""

    @pytest.mark.parametrize(
        "p_pump_w,expected_baseline,expected_regime",
        [
            (0.03, "straight_ch_20_d50", "low_power_0p03w"),
            (0.15, "straight_ch_10_d50", "nominal_0p15w"),
            (0.50, "straight_ch_10_d50", "high_power_0p50w"),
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
                "straight_ch_20_d50": 23.2,
                "straight_ch_10_d50": 21.8,
                "primitive_p4_t00": 19.5 if tpms_overturns else 26.5,
                "gyroid_p3_t00": 18.9 if tpms_overturns else 27.1,
                "diamond_p3_t00": 19.2 if tpms_overturns else 27.8,
            }

        hydraulics_015 = {
            "straight_ch_20_d50": ("straight_channel", 1341.64, 6.7082, 20.80),
            "straight_ch_10_d50": ("straight_channel", 930.39, 9.6734, 12.80),
            "primitive_p4_t00": ("tpms_primitive", 1732.05, 5.1962, 14.50),
            "gyroid_p3_t00": ("tpms_gyroid", 2121.32, 4.2426, 13.60),
            "diamond_p3_t00": ("tpms_diamond", 2500.00, 3.6000, 13.94),
        }

        records = []
        for cid in cht_gate.CHT_FALSIFICATION_CANDIDATES:
            fam, dp_015, q_015, area_cm2 = hydraulics_015[cid]
            dp_pa = round(dp_015 * scale * power_scale_err, 4)
            q_lpm = round(q_015 * scale, 4)
            w_k = base_temps[cid]
            per_map = {
                m: round(w_k - 0.3 * idx, 4)
                for idx, m in enumerate(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES)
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
        assert keep_study["regime_summaries"]["nominal_0p15w"]["reference_candidate_id"] == "straight_ch_10_d50"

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
        dec_bad_grid = cht_gate.evaluate_external_cht_results(bad_grid)
        assert dec_bad_grid["two_regime_verdict"] == "FAIL"
        assert dec_bad_grid["cht_falsification_verdict"] == "INCONCLUSIVE_GATE_FAILED"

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
        assert proto["regimes"]["nominal_0p15w"]["reference_candidate_id"] == "straight_ch_10_d50"
        assert proto["regimes"]["high_power_0p50w"]["reference_candidate_id"] == "straight_ch_10_d50"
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
