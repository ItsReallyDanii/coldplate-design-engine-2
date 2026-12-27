"""Unit tests for consolidated Stage 5 pressure-cap normalization and infeasible records."""

import ast
import json
import math
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest

import stage5_thermal
from stage5_thermal import _pressure_cap as pcap
from stage5_thermal import (
    boundary_conditions as s5_bc,
)
from stage5_thermal import (
    compare as s5_compare,
)
from stage5_thermal import (
    load_cases as s5_load,
)
from stage5_thermal import (
    metrics as s5_metrics,
)
from stage5_thermal import (
    provenance as s5_prov,
)


def _assert_same_optional_number(actual: Any, expected: Any) -> None:
    if expected is None:
        assert actual is None
    elif isinstance(expected, float) and math.isnan(expected):
        assert isinstance(actual, float) and math.isnan(actual)
    else:
        assert actual == expected


def _make_minimal_candidate_for_metrics_and_prov(
    candidate_id: str,
    *,
    dp_pa: Any = None,
    max_dp: Any = None,
    exceeds: Any = None,
    feasible: Any = None,
) -> Dict[str, Any]:
    vol = np.zeros((4, 4, 4), dtype=np.uint8)
    vol[:, :, 2:] = 1  # fluid half
    vel = {
        "vx": np.zeros((4, 4, 4), dtype=np.float64),
        "vy": np.zeros((4, 4, 4), dtype=np.float64),
        "vz": np.full((4, 4, 4), 0.1, dtype=np.float64),
    }
    return {
        "candidate_id": candidate_id,
        "geometry": vol,
        "velocity": vel,
        "max_pressure_drop_pa": max_dp,
        "exceeds_max_pressure_drop": exceeds,
        "pressure_cap_feasible": feasible,
        "solver_info": {
            "converged": True,
            "pumping_power_scaling": {
                "scaled_pressure_drop_pa": dp_pa,
                "max_pressure_drop_pa": max_dp,
                "exceeds_max_pressure_drop": exceeds,
                "pressure_cap_feasible": feasible,
            },
        },
        "metrics": {
            "simulated_quantities": {
                "pressure_drop": {
                    "pressure_drop_pa": dp_pa,
                    "max_pressure_drop_pa": max_dp,
                    "exceeds_max_pressure_drop": exceeds,
                    "pressure_cap_feasible": feasible,
                    "label": "SIMULATED",
                }
            },
            "geometric_quantities": {"porosity": 0.5},
        },
        "provenance": {"stage": "stage4_sim"},
        "grid_info": {
            "shape": (4, 4, 4),
            "voxel_size_mm": 0.5,
            "porosity": 0.5,
            "hydraulic_diameter_m": 0.001,
        },
    }


def _make_minimal_thermal_result() -> Dict[str, Any]:
    T = np.full((4, 4, 4), 35.0, dtype=np.float64)
    return {
        "temperature": T,
        "converged": True,
        "solve_time_s": 0.01,
        "residual": 1e-10,
        "solver": "direct",
        "h_effective": 1000.0,
    }


class TestCorePressureCapNormalization:
    """Verify core normalization rules for finite, missing, boolean, and non-finite inputs."""

    def test_defaults_when_no_pressure_cap_configured(self):
        status = pcap.normalize_pressure_cap_status()
        assert status == {
            "pressure_drop_pa": None,
            "max_pressure_drop_pa": None,
            "exceeds_max_pressure_drop": False,
            "pressure_cap_feasible": True,
        }

    def test_finite_pressure_drop_below_equal_and_above_cap(self):
        below = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[25000.0],
            max_pressure_drop_candidates=[30000.0],
        )
        assert below["pressure_drop_pa"] == 25000.0
        assert below["max_pressure_drop_pa"] == 30000.0
        assert below["exceeds_max_pressure_drop"] is False
        assert below["pressure_cap_feasible"] is True

        equal = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[30000.0],
            max_pressure_drop_candidates=[30000.0],
        )
        assert equal["exceeds_max_pressure_drop"] is False
        assert equal["pressure_cap_feasible"] is True

        above = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[30000.01],
            max_pressure_drop_candidates=[30000.0],
        )
        assert above["exceeds_max_pressure_drop"] is True
        assert above["pressure_cap_feasible"] is False

    @pytest.mark.parametrize(
        "raw_dp,raw_cap",
        [
            (float("nan"), 30000.0),
            (35000.0, float("nan")),
            (float("inf"), 30000.0),
            (float("-inf"), 30000.0),
            ("not_a_number", 30000.0),
            (35000.0, "bad_cap"),
            (True, 30000.0),
            (35000.0, True),
            (np.bool_(True), 30000.0),
        ],
    )
    def test_non_finite_or_boolean_numeric_inputs_do_not_crash_or_trigger_computed_exceeds(
        self, raw_dp, raw_cap
    ):
        status = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[raw_dp],
            max_pressure_drop_candidates=[raw_cap],
        )
        assert status["exceeds_max_pressure_drop"] is False
        assert status["pressure_cap_feasible"] is True
        if isinstance(raw_dp, (bool, np.bool_)) or raw_dp == "not_a_number":
            assert math.isnan(status["pressure_drop_pa"])
        if isinstance(raw_cap, (bool, np.bool_)) or raw_cap == "bad_cap":
            assert math.isnan(status["max_pressure_drop_pa"])

    def test_explicit_flags_override_missing_or_non_finite_numbers(self):
        by_exceeds = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[float("nan")],
            max_pressure_drop_candidates=[30000.0],
            exceeds_candidates=[True],
        )
        assert by_exceeds["exceeds_max_pressure_drop"] is True
        assert by_exceeds["pressure_cap_feasible"] is False

        by_feasible = pcap.normalize_pressure_cap_status(
            pressure_drop_candidates=[None],
            max_pressure_drop_candidates=[None],
            feasible_candidates=[False],
        )
        assert by_feasible["exceeds_max_pressure_drop"] is True
        assert by_feasible["pressure_cap_feasible"] is False


class TestAdapterFallbackPrecedence:
    """Verify exact fallback key precedence for each Stage 5 adapter."""

    def test_stage4_adapter_fallback_precedence(self):
        # Lowest priority -> highest priority for max_pressure_drop_pa:
        # prov_bc < entry < met_si < dp_dict < si < scaling
        prov = {
            "simulation": {"boundary_conditions": {"max_pressure_drop_pa": 60000.0}}
        }
        assert (
            pcap.extract_stage4_pressure_cap_status(provenance=prov)[
                "max_pressure_drop_pa"
            ]
            == 60000.0
        )

        entry = {"max_pressure_drop_pa": 50000.0, "pressure_drop_pa": 15000.0}
        st = pcap.extract_stage4_pressure_cap_status(
            provenance=prov, summary_entry=entry
        )
        assert st["max_pressure_drop_pa"] == 50000.0
        assert st["pressure_drop_pa"] == 15000.0

        metrics = {"solver_info": {"max_pressure_drop_pa": 40000.0}}
        st = pcap.extract_stage4_pressure_cap_status(
            metrics=metrics, provenance=prov, summary_entry=entry
        )
        assert st["max_pressure_drop_pa"] == 40000.0

        metrics["simulated_quantities"] = {
            "pressure_drop": {
                "max_pressure_drop_pa": 35000.0,
                "pressure_drop_pa": 12000.0,
            }
        }
        st = pcap.extract_stage4_pressure_cap_status(
            metrics=metrics, provenance=prov, summary_entry=entry
        )
        assert st["max_pressure_drop_pa"] == 35000.0
        assert st["pressure_drop_pa"] == 12000.0

        solver_info = {"max_pressure_drop_pa": 32000.0}
        st = pcap.extract_stage4_pressure_cap_status(
            solver_info=solver_info,
            metrics=metrics,
            provenance=prov,
            summary_entry=entry,
        )
        assert st["max_pressure_drop_pa"] == 32000.0

        solver_info["pumping_power_scaling"] = {
            "max_pressure_drop_pa": 30000.0,
            "scaled_pressure_drop_pa": 18000.0,
        }
        st = pcap.extract_stage4_pressure_cap_status(
            solver_info=solver_info,
            metrics=metrics,
            provenance=prov,
            summary_entry=entry,
        )
        assert st["max_pressure_drop_pa"] == 30000.0
        # dp_dict.pressure_drop_pa still beats scaling.scaled_pressure_drop_pa
        assert st["pressure_drop_pa"] == 12000.0

    def test_stage5_result_adapter_fallback_precedence(self):
        # Lowest -> highest for max_pressure_drop_pa:
        # bc < s4_bc < s4_scaling < dp_dict < met_si < s4_src < result
        result: Dict[str, Any] = {
            "boundary_conditions": {"max_pressure_drop_pa": 70000.0}
        }
        assert (
            pcap.extract_stage5_result_pressure_cap_status(result)[
                "max_pressure_drop_pa"
            ]
            == 70000.0
        )

        result["provenance"] = {
            "stage4_source": {
                "provenance": {
                    "simulation": {
                        "boundary_conditions": {"max_pressure_drop_pa": 60000.0},
                        "pumping_power_scaling": {
                            "max_pressure_drop_pa": 50000.0,
                            "scaled_pressure_drop_pa": 21000.0,
                        },
                    }
                }
            }
        }
        st = pcap.extract_stage5_result_pressure_cap_status(result)
        assert st["max_pressure_drop_pa"] == 50000.0
        assert st["pressure_drop_pa"] == 21000.0

        result["metrics"] = {
            "flow_simulated_quantities": {
                "pressure_drop": {
                    "max_pressure_drop_pa": 45000.0,
                    "pressure_drop_pa": 22000.0,
                }
            },
            "solver_info": {"max_pressure_drop_pa": 40000.0},
        }
        st = pcap.extract_stage5_result_pressure_cap_status(result)
        assert st["max_pressure_drop_pa"] == 40000.0
        assert st["pressure_drop_pa"] == 22000.0

        result["provenance"]["stage4_source"]["max_pressure_drop_pa"] = 35000.0
        assert (
            pcap.extract_stage5_result_pressure_cap_status(result)[
                "max_pressure_drop_pa"
            ]
            == 35000.0
        )

        result["max_pressure_drop_pa"] = 30000.0
        result["pressure_drop_pa"] = 23000.0
        st = pcap.extract_stage5_result_pressure_cap_status(result)
        assert st["max_pressure_drop_pa"] == 30000.0
        assert st["pressure_drop_pa"] == 23000.0

    def test_candidate_adapter_fallback_precedence(self):
        # dp_dict < s4_scaling < candidate top-level
        cand: Dict[str, Any] = {
            "metrics": {
                "simulated_quantities": {
                    "pressure_drop": {
                        "max_pressure_drop_pa": 45000.0,
                        "exceeds_max_pressure_drop": True,
                    }
                }
            }
        }
        st = pcap.extract_candidate_pressure_cap_status(cand)
        assert st["max_pressure_drop_pa"] == 45000.0
        assert st["exceeds_max_pressure_drop"] is True
        assert st["pressure_cap_feasible"] is False

        cand["solver_info"] = {
            "pumping_power_scaling": {
                "max_pressure_drop_pa": 35000.0,
                "exceeds_max_pressure_drop": False,
                "pressure_cap_feasible": True,
            }
        }
        st = pcap.extract_candidate_pressure_cap_status(cand)
        assert st["max_pressure_drop_pa"] == 35000.0
        assert st["exceeds_max_pressure_drop"] is False
        assert st["pressure_cap_feasible"] is True

        cand["max_pressure_drop_pa"] = 30000.0
        cand["pressure_cap_feasible"] = False
        st = pcap.extract_candidate_pressure_cap_status(cand)
        assert st["max_pressure_drop_pa"] == 30000.0
        assert st["exceeds_max_pressure_drop"] is True
        assert st["pressure_cap_feasible"] is False


class TestInfeasibleRecordFormattingAndCrossCallerEquivalence:
    """Verify build_infeasible_record and equivalence across all four Stage 5 modules."""

    def test_build_infeasible_record_finite_and_non_finite(self):
        finite_rec = pcap.build_infeasible_record(
            "cand_high_dp",
            {"pressure_drop_pa": 42123.456, "max_pressure_drop_pa": 30000.0},
        )
        assert finite_rec == {
            "candidate_id": "cand_high_dp",
            "pressure_drop_pa": 42123.456,
            "max_pressure_drop_pa": 30000.0,
            "exceeds_max_pressure_drop": True,
            "pressure_cap_feasible": False,
            "reason": (
                "Uncapped pressure drop 42123.46 Pa exceeds "
                "max_pressure_drop_pa ceiling 30000.00 Pa"
            ),
        }

        nan_rec = pcap.build_infeasible_record(
            "cand_nan",
            {"pressure_drop_pa": float("nan"), "max_pressure_drop_pa": 30000.0},
        )
        assert set(nan_rec.keys()) == set(finite_rec.keys())
        assert math.isnan(nan_rec["pressure_drop_pa"])
        assert nan_rec["max_pressure_drop_pa"] == 30000.0
        assert nan_rec["exceeds_max_pressure_drop"] is True
        assert nan_rec["pressure_cap_feasible"] is False
        assert nan_rec["reason"] == (
            "Flagged pressure_cap_feasible=False / exceeds_max_pressure_drop=True"
        )

        missing_rec = pcap.build_infeasible_record(
            "cand_missing",
            {"pressure_drop_pa": None, "max_pressure_drop_pa": None},
        )
        assert missing_rec["pressure_drop_pa"] is None
        assert missing_rec["max_pressure_drop_pa"] is None
        assert missing_rec["reason"] == (
            "Flagged pressure_cap_feasible=False / exceeds_max_pressure_drop=True"
        )

    @pytest.mark.parametrize(
        "dp_pa,max_dp,exceeds,feasible",
        [
            (20000.0, 30000.0, False, True),
            (45000.0, 30000.0, None, None),
            (None, None, None, None),
            (True, 30000.0, True, False),
            (float("nan"), 30000.0, True, False),
            (float("inf"), float("nan"), False, False),
        ],
    )
    def test_four_callers_produce_identical_pressure_cap_status(
        self, dp_pa, max_dp, exceeds, feasible
    ):
        # 1. Stage 4 artifacts (load_cases path)
        s4_status = pcap.extract_stage4_pressure_cap_status(
            solver_info={
                "pumping_power_scaling": {
                    "scaled_pressure_drop_pa": dp_pa,
                    "max_pressure_drop_pa": max_dp,
                    "exceeds_max_pressure_drop": exceeds,
                    "pressure_cap_feasible": feasible,
                }
            },
            metrics={
                "simulated_quantities": {
                    "pressure_drop": {
                        "pressure_drop_pa": dp_pa,
                        "max_pressure_drop_pa": max_dp,
                        "exceeds_max_pressure_drop": exceeds,
                        "pressure_cap_feasible": feasible,
                    }
                }
            },
        )

        # 2. Loaded candidate -> metrics.py and provenance.py
        cand = _make_minimal_candidate_for_metrics_and_prov(
            "cand_eq", dp_pa=dp_pa, max_dp=max_dp, exceeds=exceeds, feasible=feasible
        )
        bc = s5_bc.get_matched_thermal_boundary_conditions()
        thermal_res = _make_minimal_thermal_result()

        met = s5_metrics.compute_all_thermal_metrics(thermal_res, cand, bc)
        prov = s5_prov.create_stage5_provenance(
            cand, bc, {"solver": "direct"}, thermal_res
        )

        # 3. Stage 5 result dict (compare.py path)
        s5_result = {
            "candidate_id": "cand_eq",
            "metrics": met,
            "provenance": prov,
            "boundary_conditions": bc,
        }
        s5_status = pcap.extract_stage5_result_pressure_cap_status(s5_result)

        # All four callers must agree on cap and feasibility flags
        _assert_same_optional_number(
            met["solver_info"]["max_pressure_drop_pa"],
            s4_status["max_pressure_drop_pa"],
        )
        _assert_same_optional_number(
            prov["stage4_source"]["max_pressure_drop_pa"],
            s4_status["max_pressure_drop_pa"],
        )
        _assert_same_optional_number(
            s5_status["max_pressure_drop_pa"], s4_status["max_pressure_drop_pa"]
        )
        _assert_same_optional_number(
            s5_status["pressure_drop_pa"], s4_status["pressure_drop_pa"]
        )

        assert (
            met["solver_info"]["exceeds_max_pressure_drop"]
            is s4_status["exceeds_max_pressure_drop"]
        )
        assert (
            prov["stage4_source"]["exceeds_max_pressure_drop"]
            is s4_status["exceeds_max_pressure_drop"]
        )
        assert (
            s5_status["exceeds_max_pressure_drop"]
            is s4_status["exceeds_max_pressure_drop"]
        )

        assert (
            met["solver_info"]["pressure_cap_feasible"]
            is s4_status["pressure_cap_feasible"]
        )
        assert (
            prov["stage4_source"]["pressure_cap_feasible"]
            is s4_status["pressure_cap_feasible"]
        )
        assert s5_status["pressure_cap_feasible"] is s4_status["pressure_cap_feasible"]

    def test_load_cases_and_compare_emit_identical_infeasible_records_and_filter_consistently(
        self, tmp_path
    ):
        stage4_dir = tmp_path / "stage4_summary_case"
        stage4_dir.mkdir()

        summary = {
            "candidates": [
                {
                    "candidate_id": "Diamond_2D_feasible",
                    "converged": True,
                    "hydraulic_resistance": 100.0,
                    "pressure_drop_pa": 21000.0,
                    "max_pressure_drop_pa": 30000.0,
                    "exceeds_max_pressure_drop": False,
                    "pressure_cap_feasible": True,
                },
                {
                    "candidate_id": "diamond_2d_infeasible_finite",
                    "converged": True,
                    "hydraulic_resistance": 80.0,
                    "pressure_drop_pa": 48500.25,
                    "max_pressure_drop_pa": 30000.0,
                    "exceeds_max_pressure_drop": True,
                    "pressure_cap_feasible": False,
                },
                {
                    "candidate_id": "DIAMOND_2D_infeasible_nonfinite",
                    "converged": True,
                    "hydraulic_resistance": 70.0,
                    "pressure_drop_pa": "invalid_dp",
                    "max_pressure_drop_pa": 30000.0,
                    "exceeds_max_pressure_drop": True,
                    "pressure_cap_feasible": False,
                },
                {
                    "candidate_id": "diamond_2d_unconverged",
                    "converged": False,
                    "hydraulic_resistance": 50.0,
                    "pressure_drop_pa": 60000.0,
                    "max_pressure_drop_pa": 30000.0,
                    "exceeds_max_pressure_drop": True,
                    "pressure_cap_feasible": False,
                },
                {
                    "candidate_id": "pin_fin_infeasible",
                    "converged": True,
                    "hydraulic_resistance": 60.0,
                    "pressure_drop_pa": 55000.0,
                    "max_pressure_drop_pa": 30000.0,
                    "exceeds_max_pressure_drop": True,
                    "pressure_cap_feasible": False,
                },
            ]
        }
        (stage4_dir / "stage4_summary.json").write_text(json.dumps(summary))

        # Case-insensitive family_filter + convergence filtering shared by both functions
        selected = s5_load.select_candidates_for_thermal(
            str(stage4_dir), family_filter="DiAmOnD_2d"
        )
        assert selected == ["Diamond_2D_feasible"]

        infeasible_from_load = s5_load.load_infeasible_candidates_summary(
            str(stage4_dir), family_filter="DiAmOnD_2d"
        )
        assert [r["candidate_id"] for r in infeasible_from_load] == [
            "diamond_2d_infeasible_finite",
            "DIAMOND_2D_infeasible_nonfinite",
        ]

        # Build matching Stage 5 results for compare.compute_comparison_metrics
        bc = s5_bc.get_matched_thermal_boundary_conditions()
        s5_results = [
            {
                "candidate_id": "Diamond_2D_feasible",
                "pressure_drop_pa": 21000.0,
                "max_pressure_drop_pa": 30000.0,
                "exceeds_max_pressure_drop": False,
                "pressure_cap_feasible": True,
                "metrics": {
                    "thermal_simulated_quantities": {
                        "thermal_resistance": {"thermal_resistance_k_w": 0.25},
                        "temperature_statistics": {"T_max_c": 50.0, "T_mean_c": 45.0},
                        "uniformity": {"temperature_spread_c": 10.0},
                    }
                },
                "boundary_conditions": bc,
            },
            {
                "candidate_id": "diamond_2d_infeasible_finite",
                "pressure_drop_pa": 48500.25,
                "max_pressure_drop_pa": 30000.0,
                "exceeds_max_pressure_drop": True,
                "pressure_cap_feasible": False,
                "metrics": {
                    "thermal_simulated_quantities": {
                        "thermal_resistance": {"thermal_resistance_k_w": 0.15},
                        "temperature_statistics": {"T_max_c": 40.0, "T_mean_c": 36.0},
                        "uniformity": {"temperature_spread_c": 8.0},
                    }
                },
                "boundary_conditions": bc,
            },
            {
                "candidate_id": "DIAMOND_2D_infeasible_nonfinite",
                "pressure_drop_pa": "invalid_dp",
                "max_pressure_drop_pa": 30000.0,
                "exceeds_max_pressure_drop": True,
                "pressure_cap_feasible": False,
                "metrics": {
                    "thermal_simulated_quantities": {
                        "thermal_resistance": {"thermal_resistance_k_w": 0.12},
                        "temperature_statistics": {"T_max_c": 38.0, "T_mean_c": 34.0},
                        "uniformity": {"temperature_spread_c": 7.0},
                    }
                },
                "boundary_conditions": bc,
            },
        ]
        comp = s5_compare.compute_comparison_metrics(s5_results, fail_closed=True)
        infeasible_from_compare = comp["infeasible_candidates"]

        assert len(infeasible_from_compare) == len(infeasible_from_load) == 2
        for rec_load, rec_comp in zip(infeasible_from_load, infeasible_from_compare):
            assert (
                set(rec_load.keys())
                == set(rec_comp.keys())
                == {
                    "candidate_id",
                    "pressure_drop_pa",
                    "max_pressure_drop_pa",
                    "exceeds_max_pressure_drop",
                    "pressure_cap_feasible",
                    "reason",
                }
            )
            assert rec_load["candidate_id"] == rec_comp["candidate_id"]
            _assert_same_optional_number(
                rec_load["pressure_drop_pa"], rec_comp["pressure_drop_pa"]
            )
            _assert_same_optional_number(
                rec_load["max_pressure_drop_pa"], rec_comp["max_pressure_drop_pa"]
            )
            assert (
                rec_load["exceeds_max_pressure_drop"]
                is rec_comp["exceeds_max_pressure_drop"]
                is True
            )
            assert (
                rec_load["pressure_cap_feasible"]
                is rec_comp["pressure_cap_feasible"]
                is False
            )
            assert rec_load["reason"] == rec_comp["reason"]


class TestConsolidationGuardrails:
    """Verify structural consolidation and lightweight import guardrails."""

    def test_no_duplicate_pressure_cap_extractors_or_infeasible_builders_in_callers(
        self,
    ):
        repo_root = Path(__file__).resolve().parents[1]
        for rel_path in (
            "src/stage5_thermal/load_cases.py",
            "src/stage5_thermal/compare.py",
            "src/stage5_thermal/metrics.py",
            "src/stage5_thermal/provenance.py",
        ):
            tree = ast.parse((repo_root / rel_path).read_text())
            func_names = {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, ast.FunctionDef)
            }
            assert "_extract_pressure_cap_status" not in func_names, rel_path
            assert "_build_infeasible_record" not in func_names, rel_path

    def test_pressure_cap_module_is_package_private_and_lightweight(self):
        assert "_pressure_cap" not in stage5_thermal.__all__

        repo_root = Path(__file__).resolve().parents[1]
        tree = ast.parse(
            (repo_root / "src/stage5_thermal/_pressure_cap.py").read_text()
        )
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)

        forbidden_prefixes = (
            "stage3_geometry",
            "scipy",
            "stage4_sim.solver",
            "stage4_sim.mesh_or_grid",
            "stage5_thermal.solver",
        )
        for mod in imported_modules:
            assert not mod.startswith(forbidden_prefixes), f"Heavy import found: {mod}"
