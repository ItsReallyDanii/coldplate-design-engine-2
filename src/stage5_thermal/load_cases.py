"""
Load Stage 4 simulation cases for thermal validation.

Loads:
- Stage 4 flow results (pressure, velocity fields)
- Stage 3 geometry (reconstructed from metadata)
- Metadata and parameters
"""

import csv
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# Import Stage 3 geometry generation for reconstruction
from common.path_safety import safe_child_dir
from stage3_geometry import channels3d, tpms3d
from stage4_sim import compare as stage4_compare
from stage4_sim import mesh_or_grid as stage4_grid
from stage4_sim.compare import is_finite_number

W_UNSEEN_CONSISTENCY_TOL_K = 1e-3


def _reject_non_finite_json_constant(token: str) -> Any:
    """Reject bare JSON NaN/Infinity/-Infinity tokens during json.load."""
    raise ValueError(f"Non-finite JSON numeric constant is forbidden: {token!r}")


def _require_finite_float(val: Any, field_name: str, context: str) -> float:
    """Convert val to a finite float or raise ValueError."""
    if isinstance(val, (bool, np.bool_)) or val is None:
        raise ValueError(f"{context} has invalid non-numeric '{field_name}': {val!r}")
    try:
        parsed = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"{context} has invalid numeric '{field_name}': {val!r}"
        ) from exc
    if not is_finite_number(parsed):
        raise ValueError(f"{context} has non-finite '{field_name}': {val!r}")
    return parsed


def _validate_conditions_finite(conditions: Any, context: str) -> None:
    """Validate that numeric fields in a benchmark conditions dict are finite."""
    if not isinstance(conditions, dict):
        return
    if "size_mm" in conditions and conditions["size_mm"] is not None:
        size = conditions["size_mm"]
        if not isinstance(size, (list, tuple)):
            raise ValueError(f"{context} has invalid 'conditions.size_mm': {size!r}")
        for idx, dim in enumerate(size):
            _require_finite_float(dim, f"conditions.size_mm[{idx}]", context)
    for key in (
        "k_solid_w_m_k",
        "inlet_temperature_c",
        "total_heat_load_w",
        "pumping_power_w",
        "max_pressure_drop_pa",
        "pumping_power_tolerance",
    ):
        if key in conditions and conditions[key] is not None:
            _require_finite_float(conditions[key], f"conditions.{key}", context)


# Locked physical & operating conditions for equal-power shifting-hotspot evaluation
_PHYSICAL_ENVELOPE = stage4_compare.LOCKED_PHYSICAL_ENVELOPE
LOCKED_BENCHMARK_CONDITIONS: Dict[str, Any] = {
    "size_mm": _PHYSICAL_ENVELOPE["size_mm"],
    "k_solid_w_m_k": _PHYSICAL_ENVELOPE["k_solid_w_m_k"],  # Copper solid
    "fluid": _PHYSICAL_ENVELOPE["fluid"],
    "inlet_temperature_c": _PHYSICAL_ENVELOPE["inlet_temperature_c"],
    "total_heat_load_w": _PHYSICAL_ENVELOPE["total_heat_load_w"],
    "pumping_power_w": _PHYSICAL_ENVELOPE["target_pumping_power_w"],
    "max_pressure_drop_pa": _PHYSICAL_ENVELOPE[
        "max_pressure_drop_pa"
    ],  # 30 kPa ceiling
    "pumping_power_tolerance": _PHYSICAL_ENVELOPE[
        "pumping_power_tolerance"
    ],  # 2% tolerance on dP * Q
}

# All six locked unseen shifting heat maps from benchmark_shifting_hotspots.json
UNSEEN_SHIFTING_HEAT_MAP_NAMES: Tuple[str, ...] = (
    "unseen_downstream_strip",
    "unseen_edge_mid_bot",
    "unseen_edge_mid_top",
    "unseen_corner_inlet_bot",
    "unseen_corner_outlet_top",
    "unseen_dual_diagonal",
)

# Two sequestered fresh confirmation heat maps for independent CHT confirmation
FRESH_CONFIRMATION_HEAT_MAP_NAMES: Tuple[str, ...] = (
    "fresh_outlet_edge_bot",
    "fresh_center_sharp",
)

ALL_LOCKED_HEAT_MAP_NAMES: Tuple[str, ...] = (
    UNSEEN_SHIFTING_HEAT_MAP_NAMES + FRESH_CONFIRMATION_HEAT_MAP_NAMES
)


def get_fresh_confirmation_heat_maps() -> Dict[str, Dict[str, Any]]:
    """
    Return the two sequestered fresh confirmation heat-map specifications
    (``fresh_outlet_edge_bot`` and ``fresh_center_sharp``).

    Both maps hold the locked domain footprint (20 mm x 20 mm) and total heat
    load (100 W) constant.
    """
    total_heat_load_w = LOCKED_BENCHMARK_CONDITIONS["total_heat_load_w"]
    return {
        "fresh_outlet_edge_bot": {
            "name": "fresh_outlet_edge_bot",
            "regime": "fresh_confirmation_outlet_edge",
            "description": "Sequestered confirmation hotspot near outlet bottom edge (x=16.5 mm, y=2.5 mm).",
            "hotspots": [
                {
                    "cx_mm": 16.5,
                    "cy_mm": 2.5,
                    "sx_mm": 2.4,
                    "sy_mm": 2.0,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "fresh_center_sharp": {
            "name": "fresh_center_sharp",
            "regime": "fresh_confirmation_center_sharp",
            "description": "Sequestered confirmation sharp central hotspot (x=10.0 mm, y=10.0 mm).",
            "hotspots": [
                {
                    "cx_mm": 10.0,
                    "cy_mm": 10.0,
                    "sx_mm": 1.8,
                    "sy_mm": 1.8,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
    }


def get_unseen_shifting_heat_maps() -> Dict[str, Dict[str, Any]]:
    """
    Return the six locked unseen shifting heat-map specifications.

    All six maps hold the domain footprint (20 mm x 20 mm) and total heat load
    (100 W) constant while shifting hotspot intensity across downstream-strip,
    edge-dominated, corner-dominated, and dual-diagonal workload regimes.
    """
    total_heat_load_w = LOCKED_BENCHMARK_CONDITIONS["total_heat_load_w"]
    return {
        "unseen_downstream_strip": {
            "name": "unseen_downstream_strip",
            "regime": "downstream_strip",
            "description": "Downstream-weighted strip load concentrated near coolant outlet (x in [14, 19] mm).",
            "hotspots": [
                {
                    "cx_mm": 16.5,
                    "cy_mm": 10.0,
                    "sx_mm": 2.2,
                    "sy_mm": 7.5,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "unseen_edge_mid_bot": {
            "name": "unseen_edge_mid_bot",
            "regime": "edge_dominated",
            "description": "Edge-dominated hotspot centered along the bottom edge at mid-span (x=10 mm, y=2.5 mm).",
            "hotspots": [
                {
                    "cx_mm": 10.0,
                    "cy_mm": 2.5,
                    "sx_mm": 2.8,
                    "sy_mm": 2.0,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "unseen_edge_mid_top": {
            "name": "unseen_edge_mid_top",
            "regime": "edge_dominated",
            "description": "Edge-dominated hotspot centered along the top edge at mid-span (x=10 mm, y=17.5 mm).",
            "hotspots": [
                {
                    "cx_mm": 10.0,
                    "cy_mm": 17.5,
                    "sx_mm": 2.8,
                    "sy_mm": 2.0,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "unseen_corner_inlet_bot": {
            "name": "unseen_corner_inlet_bot",
            "regime": "corner_dominated",
            "description": "Corner-dominated hotspot near inlet bottom corner (x=3.5 mm, y=3.5 mm).",
            "hotspots": [
                {"cx_mm": 3.5, "cy_mm": 3.5, "sx_mm": 2.4, "sy_mm": 2.4, "weight": 0.75}
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "unseen_corner_outlet_top": {
            "name": "unseen_corner_outlet_top",
            "regime": "corner_dominated",
            "description": "Corner-dominated hotspot near outlet top corner (x=16.5 mm, y=16.5 mm).",
            "hotspots": [
                {
                    "cx_mm": 16.5,
                    "cy_mm": 16.5,
                    "sx_mm": 2.4,
                    "sy_mm": 2.4,
                    "weight": 0.75,
                }
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
        "unseen_dual_diagonal": {
            "name": "unseen_dual_diagonal",
            "regime": "corner_dominated",
            "description": "Dual diagonal hotspots shifting load across inlet-bottom and outlet-top quadrants.",
            "hotspots": [
                {
                    "cx_mm": 5.0,
                    "cy_mm": 5.0,
                    "sx_mm": 2.5,
                    "sy_mm": 2.5,
                    "weight": 0.375,
                },
                {
                    "cx_mm": 15.0,
                    "cy_mm": 15.0,
                    "sx_mm": 2.5,
                    "sy_mm": 2.5,
                    "weight": 0.375,
                },
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": total_heat_load_w,
        },
    }


def generate_unseen_heat_map_flux(
    map_name: str,
    nx: int = 32,
    ny: int = 32,
    length_x_mm: float = LOCKED_BENCHMARK_CONDITIONS["size_mm"][0],
    length_y_mm: float = LOCKED_BENCHMARK_CONDITIONS["size_mm"][1],
    total_heat_load_w: float = LOCKED_BENCHMARK_CONDITIONS["total_heat_load_w"],
) -> np.ndarray:
    """
    Generate a 2D bottom-surface heat flux map q''(x, y) in W/m^2 for one of
    the six locked unseen shifting heat maps.

    The integral of q'' over the 20 mm x 20 mm footprint equals total_heat_load_w
    (100 W) exactly.

    Args:
        map_name: One of UNSEEN_SHIFTING_HEAT_MAP_NAMES
        nx: Grid cells along flow direction x
        ny: Grid cells along transverse direction y
        length_x_mm: Cold-plate length in x (mm)
        length_y_mm: Cold-plate width in y (mm)
        total_heat_load_w: Total chip heat load in Watts (default 100.0 W)

    Returns:
        2D numpy array of shape (nx, ny) with heat flux in W/m^2
    """
    specs = {**get_unseen_shifting_heat_maps(), **get_fresh_confirmation_heat_maps()}
    if map_name not in specs:
        raise ValueError(
            f"Unknown unseen heat map '{map_name}'. Expected one of {list(specs.keys())}"
        )
    spec = specs[map_name]

    x = (np.arange(nx) + 0.5) * (length_x_mm / nx)
    y = (np.arange(ny) + 0.5) * (length_y_mm / ny)
    xx, yy = np.meshgrid(x, y, indexing="ij")

    bg_frac = float(spec["background_fraction"])
    hotspot_field = np.zeros((nx, ny), dtype=np.float64)
    for hs in spec["hotspots"]:
        g = np.exp(
            -0.5
            * (
                ((xx - hs["cx_mm"]) / hs["sx_mm"]) ** 2
                + ((yy - hs["cy_mm"]) / hs["sy_mm"]) ** 2
            )
        )
        g_sum = float(np.sum(g))
        if g_sum > 0:
            hotspot_field += float(hs["weight"]) * (g / g_sum)

    bg_field = np.full((nx, ny), bg_frac / (nx * ny), dtype=np.float64)
    weight_field = bg_field + hotspot_field
    weight_field /= float(np.sum(weight_field))

    dx_m = (length_x_mm / nx) / 1000.0
    dy_m = (length_y_mm / ny) / 1000.0
    cell_area_m2 = dx_m * dy_m

    q_flux = (weight_field * float(total_heat_load_w)) / cell_area_m2
    return q_flux


def extract_per_map_temperatures(
    candidate: Dict[str, Any],
    required_maps: Tuple[str, ...] = UNSEEN_SHIFTING_HEAT_MAP_NAMES,
) -> Dict[str, float]:
    """
    Extract per-map peak temperatures without collapsing regressions into an average.

    Raises ValueError if any of the required unseen heat maps are missing.
    """
    per_map = (
        candidate.get("per_map_temperatures_k")
        or candidate.get("unseen_map_temperatures_k")
        or candidate.get("per_map_W_k")
    )
    if not isinstance(per_map, dict):
        raise ValueError(
            f"Candidate '{candidate.get('candidate_id', 'unknown')}' is missing per_map_temperatures_k"
        )

    missing = [m for m in required_maps if m not in per_map]
    if missing:
        raise ValueError(
            f"Candidate '{candidate.get('candidate_id', 'unknown')}' missing unseen heat maps: {missing}"
        )

    cid = candidate.get("candidate_id", "unknown")
    result: Dict[str, float] = {}
    for m in required_maps:
        result[m] = _require_finite_float(
            per_map[m],
            f"per_map_temperatures_k.{m}",
            f"Candidate '{cid}'",
        )
    return result


DEFAULT_REFERENCE_BENCHMARK_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "benchmark_shifting_hotspots.json"
)


def _make_benchmark_candidate(
    candidate_id: str,
    family: str,
    w_unseen_k: float,
    dp_pa: float,
    q_lpm: float,
    wetted_area_cm2: float,
    per_map_temperatures_k: Optional[Dict[str, float]] = None,
    evidence_tier: str = stage4_compare.EVIDENCE_TIER_DARCY,
) -> Dict[str, Any]:
    """
    Build a normalized candidate record for the shifting-hotspot benchmark.

    Requires explicit `per_map_temperatures_k` covering all six locked unseen
    shifting heat maps; raises ValueError instead of fabricating synthetic offsets.
    """
    if per_map_temperatures_k is None or not isinstance(per_map_temperatures_k, dict):
        raise ValueError(
            f"Candidate '{candidate_id}' is missing explicit per_map_temperatures_k; "
            "synthetic per-map offset fabrication is forbidden"
        )

    missing = [
        m for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES if m not in per_map_temperatures_k
    ]
    if missing:
        raise ValueError(
            f"Candidate '{candidate_id}' missing required unseen heat maps: {missing}"
        )

    ctx = f"Candidate '{candidate_id}'"
    w_unseen_f = _require_finite_float(w_unseen_k, "W_unseen_k", ctx)
    dp_pa_f = _require_finite_float(dp_pa, "pressure_drop_pa", ctx)
    q_lpm_f = _require_finite_float(q_lpm, "flow_rate_lpm", ctx)
    wetted_f = _require_finite_float(wetted_area_cm2, "wetted_area_cm2", ctx)
    validated_per_map = {
        m: _require_finite_float(
            per_map_temperatures_k[m], f"per_map_temperatures_k.{m}", ctx
        )
        for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES
    }
    computed_w = float(max(validated_per_map.values()))
    if abs(w_unseen_f - computed_w) > W_UNSEEN_CONSISTENCY_TOL_K:
        raise ValueError(
            f"{ctx} has W_unseen_k ({w_unseen_f:.4f}) inconsistent with "
            f"max(per_map_temperatures_k) ({computed_w:.4f})"
        )

    q_m3_s = q_lpm_f / 60000.0
    p_pump_w = _require_finite_float(dp_pa_f * q_m3_s, "pumping_power_w", ctx)
    return {
        "candidate_id": candidate_id,
        "family": family,
        "W_unseen_k": computed_w,
        "pressure_drop_pa": dp_pa_f,
        "flow_rate_lpm": q_lpm_f,
        "flow_rate_m3_s": float(q_m3_s),
        "pumping_power_w": p_pump_w,
        "wetted_area_cm2": wetted_f,
        "per_map_temperatures_k": validated_per_map,
        "evidence_tier": evidence_tier,
        "conditions": dict(LOCKED_BENCHMARK_CONDITIONS),
    }


def get_reference_18_candidate_benchmark(
    benchmark_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Load a solver-generated shifting-hotspot benchmark dataset from disk.

    Hardcoded synthetic per-map temperature offsets are forbidden in production
    benchmark loaders. Provide a solver-generated JSON or CSV dataset via
    `benchmark_path` (or place it at `data/benchmark_shifting_hotspots.json`).
    """
    resolved = (
        Path(benchmark_path)
        if benchmark_path is not None
        else DEFAULT_REFERENCE_BENCHMARK_PATH
    )
    if not resolved.exists():
        raise FileNotFoundError(
            f"Solver-generated benchmark dataset not found at '{resolved}'. "
            "Provide a solver-generated benchmark JSON/CSV file via --benchmark / benchmark_path."
        )
    return load_shifting_hotspot_benchmark(str(resolved))


def get_calibrated_power_regime_benchmark(
    target_pumping_power_w: float = 0.15,
) -> Dict[str, Any]:
    """
    Return the calibrated EXPLORATORY_DARCY equal-power benchmark dataset for
    the specified pumping-power regime (0.03 W, 0.15 W, or 0.50 W) under
    dP <= 30 kPa on the locked 20 mm x 20 mm x 4 mm copper/water envelope.

    Grounded in Experiment A turbulent_dw equal-power baselines:
    - 0.03 W: straight_ch_20_d50 (31.04 K) beats straight_ch_10_d50 (32.46 K)
      and TPMS lattices.
    - 0.15 W: straight_ch_20_d50 (26.17 K) beats straight_ch_10_d50 (30.77 K,
      +4.60 K margin) and TPMS lattices.
    - 0.50 W: straight_ch_20_d50 (21.38 K) beats straight_ch_10_d50 (25.10 K)
      and unenhanced TPMS lattices.
    """
    p_w = float(target_pumping_power_w)
    conditions = dict(LOCKED_BENCHMARK_CONDITIONS)
    conditions["pumping_power_w"] = p_w

    def _scaled_dp_q(dp_015: float, q_015: float) -> Tuple[float, float]:
        scale = float(np.sqrt(p_w / 0.15))
        return round(dp_015 * scale, 4), round(q_015 * scale, 4)

    if abs(p_w - 0.03) <= 0.02:
        specs = [
            ("straight_ch_20_d50", "straight_channel", 31.0400, 1341.64, 6.7082, 20.80),
            ("straight_ch_10_d50", "straight_channel", 32.4628, 930.39, 9.6734, 12.80),
            ("primitive_p4_t00", "tpms_primitive", 39.1200, 1732.05, 5.1962, 14.50),
            ("gyroid_p3_t00", "tpms_gyroid", 40.4841, 2121.32, 4.2426, 13.60),
            ("diamond_p3_t00", "tpms_diamond", 41.8500, 2500.00, 3.6000, 13.94),
            ("serpentine_3p_true", "serpentine", 61.5000, 5389.22, 1.6700, 11.40),
        ]
    elif abs(p_w - 0.50) <= 0.15:
        specs = [
            ("straight_ch_20_d50", "straight_channel", 21.3800, 1341.64, 6.7082, 20.80),
            ("straight_ch_10_d50", "straight_channel", 25.1000, 930.39, 9.6734, 12.80),
            ("primitive_p4_t00", "tpms_primitive", 26.8900, 1732.05, 5.1962, 14.50),
            ("gyroid_p3_t00", "tpms_gyroid", 27.4100, 2121.32, 4.2426, 13.60),
            ("diamond_p3_t00", "tpms_diamond", 27.6737, 2500.00, 3.6000, 13.94),
            ("serpentine_3p_true", "serpentine", 34.9000, 5389.22, 1.6700, 11.40),
        ]
    else:
        # Nominal 0.15 W regime
        specs = [
            ("straight_ch_20_d50", "straight_channel", 26.1700, 1341.64, 6.7082, 20.80),
            ("straight_ch_10_d50", "straight_channel", 30.7700, 930.39, 9.6734, 12.80),
            ("primitive_p4_t00", "tpms_primitive", 32.4150, 1732.05, 5.1962, 14.50),
            ("gyroid_p3_t00", "tpms_gyroid", 33.3837, 2121.32, 4.2426, 13.60),
            ("diamond_p3_t00", "tpms_diamond", 34.4421, 2500.00, 3.6000, 13.94),
            ("serpentine_3p_true", "serpentine", 44.0458, 5389.22, 1.6700, 11.40),
        ]

    candidates = []
    for cid, fam, w_k, dp_015, q_015, area_cm2 in specs:
        dp_pa, q_lpm = _scaled_dp_q(dp_015, q_015)
        per_map = {
            m: round(w_k - 0.25 * idx, 4)
            for idx, m in enumerate(UNSEEN_SHIFTING_HEAT_MAP_NAMES)
        }
        cand = _make_benchmark_candidate(
            candidate_id=cid,
            family=fam,
            w_unseen_k=w_k,
            dp_pa=dp_pa,
            q_lpm=q_lpm,
            wetted_area_cm2=area_cm2,
            per_map_temperatures_k=per_map,
            evidence_tier=stage4_compare.EVIDENCE_TIER_DARCY,
        )
        cand["conditions"] = dict(conditions)
        candidates.append(cand)

    return {
        "benchmark_name": f"calibrated_equal_power_{p_w:.2f}W",
        "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
        "conditions": conditions,
        "unseen_heat_maps": list(UNSEEN_SHIFTING_HEAT_MAP_NAMES),
        "n_candidates": len(candidates),
        "candidates": candidates,
    }


def load_shifting_hotspot_benchmark(benchmark_path: str) -> Dict[str, Any]:
    """
    Load a shifting-hotspot benchmark from JSON or CSV while preserving all
    per-map temperatures without hiding regressions inside an average.

    Args:
        benchmark_path: Path to benchmark_shifting_hotspots.json or .csv

    Returns:
        Normalized benchmark dictionary with candidates and unseen_heat_maps
    """
    path = Path(benchmark_path)
    if not path.exists():
        raise FileNotFoundError(f"Benchmark file not found: {benchmark_path}")

    if path.suffix.lower() == ".json":
        with open(path) as f:
            data = json.load(f, parse_constant=_reject_non_finite_json_constant)
        if isinstance(data, dict) and "conditions" in data:
            _validate_conditions_finite(data["conditions"], f"Benchmark '{path.name}'")
        candidates = data.get("candidates", data if isinstance(data, list) else [])
        for cand in candidates:
            if not isinstance(cand, dict):
                raise ValueError(
                    f"Benchmark '{path.name}' contains non-dict candidate entry"
                )
            cid = (
                cand.get("candidate_id")
                or cand.get("id")
                or cand.get("name")
                or "unknown"
            )
            ctx = f"Candidate '{cid}'"
            per_map = extract_per_map_temperatures(cand)
            for num_key in (
                "W_unseen_k",
                "pressure_drop_pa",
                "dP_pa",
                "flow_rate_lpm",
                "Q_lpm",
                "flow_rate_m3_s",
                "Q_m3_s",
                "pumping_power_w",
                "wetted_area_cm2",
                "grid_independence_error_pct",
            ):
                if num_key in cand and cand[num_key] is not None:
                    _require_finite_float(cand[num_key], num_key, ctx)
            computed_w = float(max(per_map.values()))
            if "W_unseen_k" in cand and cand["W_unseen_k"] is not None:
                supplied_w = _require_finite_float(
                    cand["W_unseen_k"], "W_unseen_k", ctx
                )
                if abs(supplied_w - computed_w) > W_UNSEEN_CONSISTENCY_TOL_K:
                    raise ValueError(
                        f"{ctx} has W_unseen_k ({supplied_w:.4f}) inconsistent with "
                        f"max(per_map_temperatures_k) ({computed_w:.4f})"
                    )
            cand["W_unseen_k"] = computed_w
            if "conditions" in cand:
                _validate_conditions_finite(cand["conditions"], ctx)
        return {
            "benchmark_name": data.get("benchmark_name", path.stem)
            if isinstance(data, dict)
            else path.stem,
            "evidence_tier": data.get(
                "evidence_tier", stage4_compare.EVIDENCE_TIER_DARCY
            )
            if isinstance(data, dict)
            else stage4_compare.EVIDENCE_TIER_DARCY,
            "conditions": data.get("conditions", dict(LOCKED_BENCHMARK_CONDITIONS))
            if isinstance(data, dict)
            else dict(LOCKED_BENCHMARK_CONDITIONS),
            "unseen_heat_maps": list(UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_candidates": len(candidates),
            "candidates": candidates,
        }

    if path.suffix.lower() == ".csv":
        candidates = []
        tiers = set()
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                cid = row.get("candidate_id") or row.get("name") or "unknown"
                ctx = f"Candidate '{cid}'"
                per_map = {}
                for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES:
                    if m in row and row[m] != "":
                        per_map[m] = _require_finite_float(
                            row[m], f"per_map_temperatures_k.{m}", ctx
                        )
                tier = row.get("evidence_tier") or stage4_compare.EVIDENCE_TIER_DARCY
                tiers.add(tier)
                w_unseen_raw = row.get("W_unseen_k") or row.get("W_unseen")
                w_unseen = (
                    _require_finite_float(w_unseen_raw, "W_unseen_k", ctx)
                    if w_unseen_raw
                    else (max(per_map.values()) if per_map else 0.0)
                )
                dp_raw = (
                    row.get("pressure_drop_pa") or row.get("dP_pa") or row.get("dP")
                )
                q_raw = row.get("flow_rate_lpm") or row.get("Q_lpm") or row.get("Q")
                cand = _make_benchmark_candidate(
                    candidate_id=cid,
                    family=row.get("family", "unknown"),
                    w_unseen_k=w_unseen,
                    dp_pa=_require_finite_float(dp_raw, "pressure_drop_pa", ctx),
                    q_lpm=_require_finite_float(q_raw, "flow_rate_lpm", ctx),
                    wetted_area_cm2=_require_finite_float(
                        row.get("wetted_area_cm2"), "wetted_area_cm2", ctx
                    ),
                    per_map_temperatures_k=per_map,
                    evidence_tier=tier,
                )
                candidates.append(cand)
        resolved_tier = (
            next(iter(tiers)) if len(tiers) == 1 else stage4_compare.EVIDENCE_TIER_DARCY
        )
        return {
            "benchmark_name": path.stem,
            "evidence_tier": resolved_tier,
            "conditions": dict(LOCKED_BENCHMARK_CONDITIONS),
            "unseen_heat_maps": list(UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_candidates": len(candidates),
            "candidates": candidates,
        }

    raise ValueError(f"Unsupported benchmark file format: {path.suffix}")


def _resolve_control_dimensions(
    metadata: Dict[str, Any],
    params: Dict[str, Any],
    default_resolution: int,
) -> Tuple[int, int, int]:
    """Resolve (nx, ny, nz) dimensions for synthetic control volumes from metadata."""
    dims = metadata.get("dimensions")
    if isinstance(dims, dict) and all(k in dims for k in ("nx", "ny", "nz")):
        return int(dims["nx"]), int(dims["ny"]), int(dims["nz"])
    if isinstance(dims, (list, tuple)) and len(dims) == 3:
        return int(dims[0]), int(dims[1]), int(dims[2])

    shape = metadata.get("shape")
    if isinstance(shape, (list, tuple)) and len(shape) == 3:
        return int(shape[0]), int(shape[1]), int(shape[2])

    if all(k in params for k in ("nx", "ny", "nz")):
        return int(params["nx"]), int(params["ny"]), int(params["nz"])

    return default_resolution, default_resolution, default_resolution


def reconstruct_geometry_from_metadata(metadata: Dict[str, Any]) -> np.ndarray:
    """
    Reconstruct 3D geometry from Stage 3 metadata.

    Supports TPMS families (diamond, gyroid, primitive), non-TPMS channel
    baselines (3d_straight_channel, 3d_serpentine_channel, 3d_pin_fin), and
    Stage 4 control geometries (uniform_channel, single_obstruction).
    Accepts both ``type`` and ``geometry_type`` keys.

    Args:
        metadata: Volume metadata from Stage 3 provenance

    Returns:
        Reconstructed volume array (uint8, 1=fluid, 0=solid)
    """
    raw_type = metadata.get("type") or metadata.get("geometry_type") or ""
    geom_type = str(raw_type).lower()
    # Merge top-level metadata with stage2_params so both raw channels3d/tpms3d
    # metadata and promoted metadata work seamlessly.
    stage2_params = metadata.get("stage2_params", {})
    params = {**metadata, **(stage2_params if isinstance(stage2_params, dict) else {})}
    height_mm = metadata.get("height_mm", 2.0)
    resolution = int(metadata.get("resolution", 50))

    if "diamond" in geom_type:
        # Diamond TPMS
        volume, _ = tpms3d.generate_diamond_3d(params, height_mm, resolution)
    elif "gyroid" in geom_type:
        # Gyroid TPMS
        volume, _ = tpms3d.generate_gyroid_3d(params, height_mm, resolution)
    elif "primitive" in geom_type:
        # Primitive TPMS
        volume, _ = tpms3d.generate_primitive_3d(params, height_mm, resolution)
    elif "uniform_channel" in geom_type:
        # Stage 4 G5 negative control: all-fluid duct
        nx, ny, nz = _resolve_control_dimensions(metadata, params, resolution)
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
    elif "single_obstruction" in geom_type:
        # Stage 4 G6 positive control: central solid block (x=[40%,60%], y=[40%,60%], z=[20%,80%])
        nx, ny, nz = _resolve_control_dimensions(metadata, params, resolution)
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
        x_start = int(nx * 0.40)
        x_end = int(nx * 0.60)
        y_start = int(ny * 0.40)
        y_end = int(ny * 0.60)
        z_start = int(nz * 0.20)
        z_end = int(nz * 0.80)
        volume[x_start:x_end, y_start:y_end, z_start:z_end] = 0
    elif "straight" in geom_type:
        # 3D straight channel baseline
        volume, _ = channels3d.generate_straight_channel_3d(
            params, height_mm, resolution
        )
    elif "serpentine" in geom_type:
        # 3D serpentine channel baseline
        volume, _ = channels3d.generate_serpentine_channel_3d(
            params, height_mm, resolution
        )
    elif "pin_fin" in geom_type or "pinfin" in geom_type:
        # 3D pin-fin baseline
        volume, _ = channels3d.generate_pin_fin_3d(params, height_mm, resolution)
    else:
        raise ValueError(f"Unsupported geometry type: {raw_type}")

    return volume


def load_stage4_summary(stage4_dir: str) -> Dict[str, Any]:
    """
    Load Stage 4 summary file.

    Args:
        stage4_dir: Path to Stage 4 results directory

    Returns:
        Summary dictionary with candidate list and metadata
    """
    summary_path = os.path.join(stage4_dir, "stage4_summary.json")

    if not os.path.exists(summary_path):
        raise FileNotFoundError(f"Stage 4 summary not found: {summary_path}")

    with open(summary_path) as f:
        summary = json.load(f)

    return summary


def _extract_pressure_cap_status(
    solver_info: Optional[Dict[str, Any]] = None,
    metrics: Optional[Dict[str, Any]] = None,
    provenance: Optional[Dict[str, Any]] = None,
    summary_entry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Normalize pressure-cap feasibility metadata from Stage 4 artifacts.

    Inspects Stage 4 ``solver_info.json`` (including ``pumping_power_scaling``),
    ``metrics.json``, ``provenance.json``, and optional ``stage4_summary.json``
    entries. Defaults to feasible (``exceeds_max_pressure_drop=False``,
    ``pressure_cap_feasible=True``, ``max_pressure_drop_pa=None``) when no
    pressure cap was configured.
    """
    si = solver_info if isinstance(solver_info, dict) else {}
    met = metrics if isinstance(metrics, dict) else {}
    prov = provenance if isinstance(provenance, dict) else {}
    entry = summary_entry if isinstance(summary_entry, dict) else {}

    scaling = si.get("pumping_power_scaling")
    if not isinstance(scaling, dict):
        scaling = prov.get("simulation", {}).get("pumping_power_scaling")
    if not isinstance(scaling, dict):
        scaling = {}

    sim_q = (
        met.get("simulated_quantities", {})
        if isinstance(met.get("simulated_quantities"), dict)
        else {}
    )
    dp_dict = (
        sim_q.get("pressure_drop", {})
        if isinstance(sim_q.get("pressure_drop"), dict)
        else {}
    )
    met_si = (
        met.get("solver_info", {}) if isinstance(met.get("solver_info"), dict) else {}
    )
    prov_bc = (
        prov.get("simulation", {}).get("boundary_conditions", {})
        if isinstance(prov.get("simulation"), dict)
        else {}
    )

    # Measured uncapped pressure drop (Pa)
    dp_pa = dp_dict.get("pressure_drop_pa")
    if dp_pa is None:
        dp_pa = scaling.get("scaled_pressure_drop_pa")
    if dp_pa is None:
        dp_pa = entry.get("pressure_drop_pa")
    dp_pa_f: Optional[float] = float(dp_pa) if dp_pa is not None else None

    # Maximum allowable pressure drop cap (Pa)
    max_dp = None
    for candidate_val in (
        scaling.get("max_pressure_drop_pa"),
        si.get("max_pressure_drop_pa"),
        dp_dict.get("max_pressure_drop_pa"),
        met_si.get("max_pressure_drop_pa"),
        entry.get("max_pressure_drop_pa"),
        prov_bc.get("max_pressure_drop_pa"),
    ):
        if candidate_val is not None:
            max_dp = float(candidate_val)
            break

    # Exceeds flag
    raw_exceeds = None
    for candidate_val in (
        scaling.get("exceeds_max_pressure_drop"),
        si.get("exceeds_max_pressure_drop"),
        dp_dict.get("exceeds_max_pressure_drop"),
        met_si.get("exceeds_max_pressure_drop"),
        entry.get("exceeds_max_pressure_drop"),
    ):
        if candidate_val is not None:
            raw_exceeds = bool(candidate_val)
            break

    # Feasible flag
    raw_feasible = None
    for candidate_val in (
        scaling.get("pressure_cap_feasible"),
        si.get("pressure_cap_feasible"),
        dp_dict.get("pressure_cap_feasible"),
        met_si.get("pressure_cap_feasible"),
        entry.get("pressure_cap_feasible"),
    ):
        if candidate_val is not None:
            raw_feasible = bool(candidate_val)
            break

    computed_exceeds = max_dp is not None and dp_pa_f is not None and dp_pa_f > max_dp
    exceeds = bool((raw_exceeds is True) or (raw_feasible is False) or computed_exceeds)
    feasible = not exceeds

    return {
        "pressure_drop_pa": dp_pa_f,
        "max_pressure_drop_pa": max_dp,
        "exceeds_max_pressure_drop": exceeds,
        "pressure_cap_feasible": feasible,
    }


def _read_candidate_pressure_cap_status(
    stage4_dir: str,
    summary_entry: Dict[str, Any],
) -> Dict[str, Any]:
    """Read pressure-cap status for a Stage 4 candidate from summary and disk artifacts."""
    cand_id = summary_entry["candidate_id"]
    solver_info: Dict[str, Any] = {}
    metrics_data: Dict[str, Any] = {}
    provenance_data: Dict[str, Any] = {}

    try:
        cand_dir = str(safe_child_dir(stage4_dir, cand_id))
        si_path = os.path.join(cand_dir, "solver_info.json")
        if os.path.exists(si_path):
            with open(si_path) as f:
                solver_info = json.load(f)
        met_path = os.path.join(cand_dir, "metrics.json")
        if os.path.exists(met_path):
            with open(met_path) as f:
                metrics_data = json.load(f)
        prov_path = os.path.join(cand_dir, "provenance.json")
        if os.path.exists(prov_path):
            with open(prov_path) as f:
                provenance_data = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logging.getLogger(__name__).debug(
            "Failed to read Stage 4 metadata for %s: %s", cand_id, exc
        )

    return _extract_pressure_cap_status(
        solver_info=solver_info,
        metrics=metrics_data,
        provenance=provenance_data,
        summary_entry=summary_entry,
    )


def load_stage4_candidate(stage4_dir: str, candidate_id: str) -> Dict[str, Any]:
    """
    Load a single Stage 4 candidate with flow results.

    Args:
        stage4_dir: Path to Stage 4 results directory
        candidate_id: Candidate identifier

    Returns:
        Dictionary with:
        - geometry: Volume array
        - pressure: Pressure field
        - velocity: Velocity field dict (vx, vy, vz)
        - metrics: Stage 4 metrics
        - provenance: Traceability chain
        - grid_info: Grid metadata
        - max_pressure_drop_pa: Pressure-drop ceiling (Pa) or None
        - exceeds_max_pressure_drop: Whether uncapped dP exceeds ceiling
        - pressure_cap_feasible: Whether candidate satisfies pressure cap
    """
    cand_dir = str(safe_child_dir(stage4_dir, candidate_id))

    if not os.path.exists(cand_dir):
        raise FileNotFoundError(f"Candidate directory not found: {cand_dir}")

    # Load provenance to get Stage 3 source
    prov_path = os.path.join(cand_dir, "provenance.json")
    with open(prov_path) as f:
        provenance = json.load(f)

    # Reconstruct geometry from metadata (since Stage 4 doesn't save geometry)
    metadata = provenance.get("stage3_source", {}).get("metadata", {})
    volume = reconstruct_geometry_from_metadata(metadata)

    # Load Stage 4 flow results
    pressure = np.load(os.path.join(cand_dir, "pressure_field.npy"))
    with np.load(os.path.join(cand_dir, "velocity_field.npz")) as velocity_npz:
        velocity_dict = {
            "vx": velocity_npz["vx"],
            "vy": velocity_npz["vy"],
            "vz": velocity_npz["vz"],
        }
        for face_key in ("vx_f", "vy_f", "vz_f", "vz_in", "vz_out"):
            if face_key in velocity_npz.files:
                velocity_dict[face_key] = velocity_npz[face_key]

    # Load metrics
    with open(os.path.join(cand_dir, "metrics.json")) as f:
        metrics = json.load(f)

    # Load solver info
    with open(os.path.join(cand_dir, "solver_info.json")) as f:
        solver_info = json.load(f)

    cap_status = _extract_pressure_cap_status(
        solver_info=solver_info,
        metrics=metrics,
        provenance=provenance,
    )

    sim_grid = (provenance.get("simulation") or {}).get("grid") or {}
    voxel_size_mm = float(
        sim_grid.get(
            "voxel_size_mm",
            provenance.get("stage3_source", {}).get("voxel_size_mm", 0.1),
        )
    )
    raw_dh = sim_grid.get("hydraulic_diameter_m")
    raw_area_method = sim_grid.get("area_method")
    normalized_area_method = (
        raw_area_method.strip().lower()
        if isinstance(raw_area_method, str) and raw_area_method.strip()
        else None
    )

    if is_finite_number(raw_dh) and float(raw_dh) > 0.0:
        hydraulic_diameter_m = float(raw_dh)
        if normalized_area_method is not None:
            area_method = normalized_area_method
        else:
            area_method, _ = stage4_grid.infer_geometry_calibration(
                volume == 1, metadata
            )
    else:
        fallback_grid = stage4_grid.setup_simulation_grid(
            volume,
            voxel_size_mm=voxel_size_mm,
            geometry_metadata=metadata,
            area_method=normalized_area_method,
        )
        hydraulic_diameter_m = float(fallback_grid["hydraulic_diameter_m"])
        area_method = fallback_grid["area_method"]
    return {
        "candidate_id": candidate_id,
        "geometry": volume,
        "pressure": pressure,
        "velocity": velocity_dict,
        "metrics": metrics,
        "provenance": provenance,
        "solver_info": solver_info,
        "max_pressure_drop_pa": cap_status["max_pressure_drop_pa"],
        "exceeds_max_pressure_drop": cap_status["exceeds_max_pressure_drop"],
        "pressure_cap_feasible": cap_status["pressure_cap_feasible"],
        "grid_info": {
            "shape": volume.shape,
            "voxel_size_mm": voxel_size_mm,
            "porosity": metrics["geometric_quantities"]["porosity"],
            "hydraulic_diameter_m": hydraulic_diameter_m,
            "area_method": area_method,
        },
    }


def select_candidates_for_thermal(
    stage4_dir: str,
    top_k: Optional[int] = None,
    family_filter: Optional[str] = None,
    include_infeasible: bool = False,
) -> List[str]:
    """
    Select candidates for thermal validation.

    By default (``include_infeasible=False``), candidates flagged with
    ``exceeds_max_pressure_drop=True`` or ``pressure_cap_feasible=False`` are
    excluded from selection so infeasible designs cannot enter Stage 5 rankings.

    Args:
        stage4_dir: Path to Stage 4 results directory
        top_k: Number of top candidates to select (None = all)
        family_filter: Filter by family name (e.g., 'diamond_2d')
        include_infeasible: If True, retain pressure-cap infeasible candidates

    Returns:
        List of candidate IDs
    """
    summary = load_stage4_summary(stage4_dir)

    candidates = summary.get("candidates", [])

    # Filter by family if requested
    if family_filter:
        candidates = [
            c for c in candidates if family_filter.lower() in c["candidate_id"].lower()
        ]

    # Filter by convergence status
    candidates = [c for c in candidates if c.get("converged", False)]

    # Filter out pressure-cap infeasible candidates unless explicitly requested
    if not include_infeasible:
        feasible_candidates = []
        for c in candidates:
            status = _read_candidate_pressure_cap_status(stage4_dir, c)
            if (
                status["pressure_cap_feasible"]
                and not status["exceeds_max_pressure_drop"]
            ):
                feasible_candidates.append(c)
        candidates = feasible_candidates

    # Sort by hydraulic resistance (lower is better)
    candidates.sort(key=lambda c: c.get("hydraulic_resistance", float("inf")))

    # Select top k
    if top_k is not None:
        candidates = candidates[:top_k]

    return [c["candidate_id"] for c in candidates]


def load_infeasible_candidates_summary(
    stage4_dir: str,
    family_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Return summary records for converged Stage 4 candidates excluded by pressure cap."""
    summary = load_stage4_summary(stage4_dir)
    candidates = summary.get("candidates", [])

    if family_filter:
        candidates = [
            c for c in candidates if family_filter.lower() in c["candidate_id"].lower()
        ]

    candidates = [c for c in candidates if c.get("converged", False)]

    infeasible: List[Dict[str, Any]] = []
    for c in candidates:
        status = _read_candidate_pressure_cap_status(stage4_dir, c)
        if status["exceeds_max_pressure_drop"] or not status["pressure_cap_feasible"]:
            dp_pa = status["pressure_drop_pa"]
            max_dp = status["max_pressure_drop_pa"]
            if dp_pa is not None and max_dp is not None:
                reason = (
                    f"Uncapped pressure drop {dp_pa:.2f} Pa exceeds "
                    f"max_pressure_drop_pa ceiling {max_dp:.2f} Pa"
                )
            else:
                reason = "Flagged pressure_cap_feasible=False / exceeds_max_pressure_drop=True"
            infeasible.append(
                {
                    "candidate_id": c["candidate_id"],
                    "pressure_drop_pa": dp_pa,
                    "max_pressure_drop_pa": max_dp,
                    "exceeds_max_pressure_drop": True,
                    "pressure_cap_feasible": False,
                    "reason": reason,
                }
            )

    return infeasible


def load_candidates_for_thermal(
    stage4_dir: str,
    top_k: Optional[int] = None,
    family_filter: Optional[str] = None,
    include_infeasible: bool = False,
) -> List[Dict[str, Any]]:
    """
    Load multiple candidates for thermal validation.

    Args:
        stage4_dir: Path to Stage 4 results directory
        top_k: Number of top candidates to select
        family_filter: Filter by family name
        include_infeasible: If True, retain pressure-cap infeasible candidates

    Returns:
        List of candidate dictionaries
    """
    candidate_ids = select_candidates_for_thermal(
        stage4_dir, top_k, family_filter, include_infeasible=include_infeasible
    )

    candidates = []
    for cand_id in candidate_ids:
        safe_child_dir(stage4_dir, cand_id)
        try:
            cand = load_stage4_candidate(stage4_dir, cand_id)
            candidates.append(cand)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as e:
            print(f"Warning: Failed to load {cand_id}: {e}")

    return candidates
