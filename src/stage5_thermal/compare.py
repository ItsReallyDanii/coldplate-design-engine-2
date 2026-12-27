"""
Comparison framework for Stage 5 thermal validation.

Compares candidates under matched thermal boundary conditions.
"""

from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from common.provenance import get_git_sha
from stage4_sim import compare as stage4_compare
from stage4_sim.compare import _coerce_float, is_finite_number

from . import load_cases

# Strictly separated evidence tiers (re-exported from canonical stage4_sim.compare)
EVIDENCE_TIER_DARCY = stage4_compare.EVIDENCE_TIER_DARCY
EVIDENCE_TIER_HEURISTIC = stage4_compare.EVIDENCE_TIER_HEURISTIC
EVIDENCE_TIER_CHT = stage4_compare.EVIDENCE_TIER_CHT
EVIDENCE_TIER_SYNTHETIC_FIXTURE = stage4_compare.EVIDENCE_TIER_SYNTHETIC_FIXTURE

# Power-regime straight-channel-first equal-power selection rule constants
LOW_POWER_REFERENCE_CANDIDATE = "straight_ch_20_d50"  # Low pumping power near 0.03 W
HIGH_POWER_REFERENCE_CANDIDATE = (
    "straight_ch_20_d50"  # Nominal/high pumping power 0.15 W to 0.50 W (turbulent_dw)
)
LEGACY_REFERENCE_CANDIDATE = (
    "straight_ch_12_d50"  # Legacy 18-candidate benchmark baseline
)
LOW_POWER_REGIME_MAX_W = (
    0.075  # <= 0.075 W -> low_power_0p03w; > 0.075 W -> nominal/high power
)
DEFAULT_REFERENCE_CANDIDATE = HIGH_POWER_REFERENCE_CANDIDATE
DEFAULT_DARCY_CHT_GATE_MARGIN_K = (
    5.0  # Candidates beating reference by < 5 K require CHT gate
)
DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT = 3.0
DOWNSTREAM_STRIP_MAP = "unseen_downstream_strip"

POWER_REGIME_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "low_power_0p03w": {
        "target_pumping_power_w": 0.03,
        "reference_candidate_id": LOW_POWER_REFERENCE_CANDIDATE,
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    },
    "nominal_0p15w": {
        "target_pumping_power_w": 0.15,
        "reference_candidate_id": HIGH_POWER_REFERENCE_CANDIDATE,
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    },
    "high_power_0p50w": {
        "target_pumping_power_w": 0.50,
        "reference_candidate_id": HIGH_POWER_REFERENCE_CANDIDATE,
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    },
}


def is_tpms_candidate(candidate_id: str, family: Optional[str] = None) -> bool:
    """Return True if candidate ID or family corresponds to a TPMS geometry."""
    fam_str = str(family or "").lower()
    cid_str = str(candidate_id or "").lower()
    return "tpms" in fam_str or any(
        tok in cid_str for tok in ("diamond", "gyroid", "primitive")
    )


def _check_cht_tolerances(
    grid_err_val: Optional[float],
    max_cht_grid_error_pct: float,
    p_err_pct: Optional[float],
    pumping_power_tolerance: float,
) -> List[str]:
    """Validate CHT grid-independence and pumping-power tolerances (fail-closed)."""
    reasons: List[str] = []
    if grid_err_val is None:
        reasons.append("missing_grid_independence_error_pct")
    elif not (
        is_finite_number(grid_err_val)
        and is_finite_number(max_cht_grid_error_pct)
        and 0.0 <= grid_err_val <= max_cht_grid_error_pct
    ):
        reasons.append(
            f"grid_independence_error_exceeds_limit ({grid_err_val:.2f}% > {max_cht_grid_error_pct:.2f}%)"
        )
    if not (
        is_finite_number(p_err_pct)
        and is_finite_number(pumping_power_tolerance)
        and (p_err_pct / 100.0) <= pumping_power_tolerance
    ):
        reasons.append("pumping_power_tolerance_exceeded")
    return reasons


def select_power_regime_reference(target_pumping_power_w: float) -> Tuple[str, str]:
    """Return (power_regime_name, straight_channel_reference_id) for a target pumping power.

    Codifies the calibrated equal-power straight-channel-first rule under dP <= 30 kPa
    with Stage 4 `turbulent_dw` friction:
    - Low power near 0.03 W (<= 0.075 W): ``straight_ch_20_d50``
    - Nominal to high power 0.15 W to 0.50 W (> 0.075 W): ``straight_ch_20_d50``
    """
    p_w = float(target_pumping_power_w)
    if p_w <= 0.0:
        raise ValueError(
            f"target_pumping_power_w must be positive, got {target_pumping_power_w}"
        )
    if p_w <= LOW_POWER_REGIME_MAX_W:
        return "low_power_0p03w", LOW_POWER_REFERENCE_CANDIDATE
    if p_w <= 0.30:
        return "nominal_0p15w", HIGH_POWER_REFERENCE_CANDIDATE
    return "high_power_0p50w", HIGH_POWER_REFERENCE_CANDIDATE


def _resolve_w_unseen_k(
    raw: Dict[str, Any],
    per_map: Dict[str, float],
    tol: float = load_cases.W_UNSEEN_CONSISTENCY_TOL_K,
) -> float:
    """Resolve authoritative W_unseen_k from per-map temperatures.

    Preserves caller-supplied non-finite W_unseen_k values so existing
    fail-closed non-finite checks reject them cleanly. Raises ValueError if a
    finite caller-supplied W_unseen_k disagrees with max(per_map.values())
    beyond ``tol``. Otherwise returns the authoritative max(per_map.values()).
    """
    computed_w = float(max(per_map.values()))
    if "W_unseen_k" in raw and raw["W_unseen_k"] is not None:
        supplied_w = _coerce_float(raw["W_unseen_k"])
        if not is_finite_number(supplied_w):
            return supplied_w if supplied_w is not None else float("nan")
        if abs(supplied_w - computed_w) > tol:
            cid = raw.get("candidate_id") or "unknown"
            raise ValueError(
                f"Candidate '{cid}' has W_unseen_k ({supplied_w:.4f}) inconsistent "
                f"with max(per_map_temperatures_k) ({computed_w:.4f})"
            )
    return computed_w


def _extract_target_pumping_power(result: Dict[str, Any]) -> Optional[float]:
    """Extract target hydraulic pumping power (W) from a Stage 5 result."""
    if result.get("target_pumping_power_w") is not None:
        return float(result["target_pumping_power_w"])
    bc = result.get("boundary_conditions", {})
    if bc.get("target_pumping_power_w") is not None:
        return float(bc["target_pumping_power_w"])
    stage4_prov = (
        result.get("provenance", {}).get("stage4_source", {}).get("provenance", {})
    )
    sim_bc = stage4_prov.get("simulation", {}).get("boundary_conditions", {})
    if sim_bc.get("target_pumping_power_w") is not None:
        return float(sim_bc["target_pumping_power_w"])
    scaling = stage4_prov.get("simulation", {}).get("pumping_power_scaling", {})
    if scaling.get("target_pumping_power_w") is not None:
        return float(scaling["target_pumping_power_w"])
    return None


def _extract_measured_pumping_power(result: Dict[str, Any]) -> Optional[float]:
    """Extract simulated Stage 4 pumping power (W) carried into Stage 5."""
    flow_q = result.get("metrics", {}).get("flow_simulated_quantities", {})
    pp = flow_q.get("pumping_power")
    if isinstance(pp, dict) and pp.get("pumping_power_w") is not None:
        return float(pp["pumping_power_w"])
    dp = flow_q.get("pressure_drop", {}).get("pressure_drop_pa")
    q = flow_q.get("flow_rate", {}).get("flow_rate_m3_s")
    if dp is not None and q is not None:
        return float(dp) * float(q)
    return None


def _extract_heatmap_suite_signature(
    result: Dict[str, Any],
) -> Optional[Tuple[Any, ...]]:
    """Extract canonical heat map suite signature (suite_id, suite_hash, splits)."""
    hs = result.get("hotspot_evaluation")
    if isinstance(hs, dict):
        return (
            hs.get("suite_id"),
            hs.get("suite_hash"),
            tuple(sorted(hs.get("splits", {}).keys())),
        )
    bc = result.get("boundary_conditions", {})
    if (
        bc.get("heatmap_suite_id") is not None
        or bc.get("heatmap_suite_hash") is not None
    ):
        return (
            bc.get("heatmap_suite_id"),
            bc.get("heatmap_suite_hash"),
            (),
        )
    return None


def _extract_pressure_cap_status(result: Dict[str, Any]) -> Dict[str, Any]:
    """Extract normalized pressure-cap feasibility status from a Stage 5 result dict."""
    prov = (
        result.get("provenance", {})
        if isinstance(result.get("provenance"), dict)
        else {}
    )
    s4_src = (
        prov.get("stage4_source", {})
        if isinstance(prov.get("stage4_source"), dict)
        else {}
    )
    s4_prov = (
        s4_src.get("provenance", {})
        if isinstance(s4_src.get("provenance"), dict)
        else {}
    )
    s4_sim = (
        s4_prov.get("simulation", {})
        if isinstance(s4_prov.get("simulation"), dict)
        else {}
    )
    s4_scaling = (
        s4_sim.get("pumping_power_scaling", {})
        if isinstance(s4_sim.get("pumping_power_scaling"), dict)
        else {}
    )
    s4_bc = (
        s4_sim.get("boundary_conditions", {})
        if isinstance(s4_sim.get("boundary_conditions"), dict)
        else {}
    )

    metrics = (
        result.get("metrics", {}) if isinstance(result.get("metrics"), dict) else {}
    )
    met_si = (
        metrics.get("solver_info", {})
        if isinstance(metrics.get("solver_info"), dict)
        else {}
    )
    flow_q = (
        metrics.get("flow_simulated_quantities", {})
        if isinstance(metrics.get("flow_simulated_quantities"), dict)
        else {}
    )
    dp_dict = (
        flow_q.get("pressure_drop", {})
        if isinstance(flow_q.get("pressure_drop"), dict)
        else {}
    )
    bc = (
        result.get("boundary_conditions", {})
        if isinstance(result.get("boundary_conditions"), dict)
        else {}
    )

    # Measured uncapped pressure drop (Pa)
    dp_pa = None
    for val in (
        result.get("pressure_drop_pa"),
        dp_dict.get("pressure_drop_pa"),
        s4_scaling.get("scaled_pressure_drop_pa"),
    ):
        if val is not None:
            dp_pa = _coerce_float(val)
            break

    # Max pressure drop cap (Pa)
    max_dp = None
    for val in (
        result.get("max_pressure_drop_pa"),
        s4_src.get("max_pressure_drop_pa"),
        met_si.get("max_pressure_drop_pa"),
        dp_dict.get("max_pressure_drop_pa"),
        s4_scaling.get("max_pressure_drop_pa"),
        s4_bc.get("max_pressure_drop_pa"),
        bc.get("max_pressure_drop_pa"),
    ):
        if val is not None:
            max_dp = _coerce_float(val)
            break

    raw_exceeds = None
    for val in (
        result.get("exceeds_max_pressure_drop"),
        s4_src.get("exceeds_max_pressure_drop"),
        met_si.get("exceeds_max_pressure_drop"),
        dp_dict.get("exceeds_max_pressure_drop"),
        s4_scaling.get("exceeds_max_pressure_drop"),
    ):
        if val is not None:
            raw_exceeds = bool(val)
            break

    raw_feasible = None
    for val in (
        result.get("pressure_cap_feasible"),
        s4_src.get("pressure_cap_feasible"),
        met_si.get("pressure_cap_feasible"),
        dp_dict.get("pressure_cap_feasible"),
        s4_scaling.get("pressure_cap_feasible"),
    ):
        if val is not None:
            raw_feasible = bool(val)
            break

    computed_exceeds = (
        is_finite_number(max_dp)
        and is_finite_number(dp_pa)
        and float(dp_pa) > float(max_dp)
    )
    exceeds = bool((raw_exceeds is True) or (raw_feasible is False) or computed_exceeds)
    feasible = not exceeds

    return {
        "pressure_drop_pa": dp_pa,
        "max_pressure_drop_pa": max_dp,
        "exceeds_max_pressure_drop": exceeds,
        "pressure_cap_feasible": feasible,
    }


def _build_infeasible_record(
    result: Dict[str, Any], cap_status: Dict[str, Any]
) -> Dict[str, Any]:
    """Create a normalized infeasible candidate report entry."""
    dp_pa = cap_status.get("pressure_drop_pa")
    max_dp = cap_status.get("max_pressure_drop_pa")
    if is_finite_number(dp_pa) and is_finite_number(max_dp):
        reason = (
            f"Uncapped pressure drop {float(dp_pa):.2f} Pa exceeds "
            f"max_pressure_drop_pa ceiling {float(max_dp):.2f} Pa"
        )
    else:
        reason = "Flagged pressure_cap_feasible=False / exceeds_max_pressure_drop=True"
    return {
        "candidate_id": result.get("candidate_id", "unknown"),
        "pressure_drop_pa": float(dp_pa) if is_finite_number(dp_pa) else dp_pa,
        "max_pressure_drop_pa": float(max_dp) if is_finite_number(max_dp) else max_dp,
        "exceeds_max_pressure_drop": True,
        "pressure_cap_feasible": False,
        "reason": reason,
    }


def verify_comparison_preconditions(
    results: List[Dict[str, Any]], pumping_power_rel_tol: float = 0.005
) -> Dict[str, Any]:
    """Verify all Stage 5 comparison preconditions (fail-closed guard).

    Checks:
    1. Matched thermal boundary conditions across all candidates.
    2. Matching target hydraulic pumping power across candidates (and that
       measured pumping power matches target within ``pumping_power_rel_tol``
       when equal-pumping-power mode is active).
    3. Matching locked heat map suite ID, checksum hash, and evaluated splits.
    4. Matching ``max_pressure_drop_pa`` ceilings across compared candidates
       and at least one pressure-cap feasible candidate remaining.

    Returns:
        Dictionary with ``passed`` (bool) and ``errors`` (list of strings)
    """
    if not results:
        return {"passed": True, "errors": []}

    errors: List[str] = []

    # Pressure-cap feasibility and ceiling validity (applies even for 1 candidate)
    cap_statuses = [_extract_pressure_cap_status(r) for r in results]
    for r, st in zip(results, cap_statuses):
        cap = st["max_pressure_drop_pa"]
        if cap is not None and (not is_finite_number(cap) or float(cap) <= 0.0):
            errors.append(
                f"Invalid max_pressure_drop_pa ceiling for {r.get('candidate_id')}: {cap!r}"
            )

    if not any(st["pressure_cap_feasible"] for st in cap_statuses):
        errors.append(
            "Zero feasible candidates remain: all compared candidates exceed "
            "the max_pressure_drop_pa cap"
        )

    if len(results) < 2:
        return {
            "passed": len(errors) == 0,
            "errors": errors,
        }

    from . import boundary_conditions

    # 1. Thermal boundary conditions match
    bc_ref = results[0].get("boundary_conditions", {})
    for idx, result in enumerate(results[1:], start=1):
        bc = result.get("boundary_conditions", {})
        if not boundary_conditions.verify_matched_thermal_conditions(bc_ref, bc):
            errors.append(
                f"Thermal boundary condition mismatch between "
                f"{results[0].get('candidate_id', 'cand_0')} and "
                f"{result.get('candidate_id', f'cand_{idx}')}"
            )
            break

    # 2. Target hydraulic pumping power match
    target_powers = [_extract_target_pumping_power(r) for r in results]
    if any(t is not None for t in target_powers):
        if any(t is None for t in target_powers):
            errors.append(
                "Target pumping power mismatch: some candidates specify "
                "target_pumping_power_w while others do not"
            )
        elif any(not is_finite_number(t) for t in target_powers):
            errors.append(
                f"Non-finite target_pumping_power_w detected across candidates: {target_powers}"
            )
        else:
            ref_target = target_powers[0]
            for r, tp in zip(results, target_powers):
                if not (
                    is_finite_number(pumping_power_rel_tol)
                    and abs(tp - ref_target)
                    <= pumping_power_rel_tol * max(abs(ref_target), 1e-15)
                ):
                    errors.append(
                        f"Target pumping power mismatch: "
                        f"{results[0].get('candidate_id')}={ref_target} W vs "
                        f"{r.get('candidate_id')}={tp} W"
                    )
                    break

            # Also verify measured pumping power matches target when present
            measured_powers = [_extract_measured_pumping_power(r) for r in results]
            if any(p is not None and not is_finite_number(p) for p in measured_powers):
                for r, mp in zip(results, measured_powers):
                    if mp is not None and not is_finite_number(mp):
                        errors.append(
                            f"Non-finite measured pumping power for {r.get('candidate_id')}: {mp!r}"
                        )
            elif all(p is not None for p in measured_powers):
                for r, mp in zip(results, measured_powers):
                    rel_err = abs(mp - ref_target) / max(abs(ref_target), 1e-15)
                    if not (
                        is_finite_number(rel_err)
                        and is_finite_number(pumping_power_rel_tol)
                        and rel_err <= pumping_power_rel_tol
                    ):
                        errors.append(
                            f"Measured pumping power out of tolerance for "
                            f"{r.get('candidate_id')}: {mp:.6f} W vs target {ref_target:.6f} W "
                            f"(rel_err={rel_err:.4%}, tol={pumping_power_rel_tol:.4%})"
                        )

    # 3. Heat map suite consistency
    signatures = [_extract_heatmap_suite_signature(r) for r in results]
    if any(sig is not None for sig in signatures):
        ref_sig = signatures[0]
        if ref_sig is None or any(sig != ref_sig for sig in signatures[1:]):
            errors.append(
                f"Mismatched heat map suites across compared candidates: {signatures}"
            )

    # 4. Pressure-drop ceiling (max_pressure_drop_pa) consistency
    caps = [st["max_pressure_drop_pa"] for st in cap_statuses]
    if any(c is not None for c in caps):
        if any(c is None for c in caps):
            errors.append(
                "Mismatched max_pressure_drop_pa ceilings: some candidates specify "
                "max_pressure_drop_pa while others do not"
            )
        elif all(is_finite_number(c) and float(c) > 0.0 for c in caps):
            ref_cap = float(caps[0])
            for r, cap in zip(results[1:], caps[1:]):
                cap_f = float(cap)
                if abs(cap_f - ref_cap) > 1e-9 * max(abs(ref_cap), 1.0):
                    errors.append(
                        f"Mismatched max_pressure_drop_pa ceilings: "
                        f"{results[0].get('candidate_id')}={ref_cap} Pa vs "
                        f"{r.get('candidate_id')}={cap_f} Pa"
                    )
                    break

    return {
        "passed": len(errors) == 0,
        "errors": errors,
    }


def verify_constant_benchmark_envelope(
    results: List[Dict[str, Any]],
    expected_conditions: Optional[Dict[str, Any]] = None,
    target_pumping_power_w: Optional[float] = None,
    max_pressure_drop_pa: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Verify that every candidate holds physical size (20 mm x 20 mm x 4 mm),
    materials (k_solid = 385 W/m-K, water at T_inlet = 25 C), total heat load
    (100 W), and target pumping power (within 2%) constant across families.
    """
    expected = dict(expected_conditions or load_cases.LOCKED_BENCHMARK_CONDITIONS)
    if target_pumping_power_w is not None:
        expected["pumping_power_w"] = float(target_pumping_power_w)
    if max_pressure_drop_pa is not None:
        expected["max_pressure_drop_pa"] = float(max_pressure_drop_pa)
    mismatches: List[str] = []

    for r in results:
        cid = r.get("candidate_id", "unknown")
        cond = r.get("conditions", {})
        if not cond:
            continue

        size_raw = cond.get("size_mm", expected["size_mm"])
        expected_size = tuple(float(x) for x in expected["size_mm"])
        if not isinstance(size_raw, (list, tuple)):
            mismatches.append(
                f"{cid}: non-finite or invalid size_mm={size_raw!r} != {expected_size}"
            )
        else:
            coerced_size = [_coerce_float(x) for x in size_raw]
            if any(not is_finite_number(x) for x in coerced_size):
                mismatches.append(f"{cid}: non-finite size_mm={size_raw!r}")
            elif tuple(coerced_size) != expected_size:
                mismatches.append(
                    f"{cid}: size_mm={tuple(coerced_size)} != {expected_size}"
                )

        for key in (
            "k_solid_w_m_k",
            "inlet_temperature_c",
            "total_heat_load_w",
            "pumping_power_w",
        ):
            if key in cond and cond[key] is not None:
                val = _coerce_float(cond[key])
                ref = _coerce_float(expected[key])
                if not (is_finite_number(val) and is_finite_number(ref)):
                    mismatches.append(f"{cid}: non-finite {key}={cond[key]!r}")
                else:
                    rel_err = abs(val - ref) / max(abs(ref), 1e-12)
                    if not (is_finite_number(rel_err) and rel_err <= 0.02):
                        mismatches.append(f"{cid}: {key}={val} != {ref}")

        for extra_key in ("max_pressure_drop_pa", "pumping_power_tolerance"):
            if extra_key in cond and cond[extra_key] is not None:
                val = _coerce_float(cond[extra_key])
                if not is_finite_number(val):
                    mismatches.append(
                        f"{cid}: non-finite {extra_key}={cond[extra_key]!r}"
                    )

        fluid = cond.get("fluid")
        if fluid is not None and str(fluid).lower() != str(expected["fluid"]).lower():
            mismatches.append(f"{cid}: fluid={fluid} != {expected['fluid']}")

    return {
        "matched": len(mismatches) == 0,
        "verification": "PASS" if len(mismatches) == 0 else "FAIL",
        "expected_conditions": expected,
        "mismatches": mismatches,
    }


def evaluate_two_regime_selection(
    results: List[Dict[str, Any]],
    reference_candidate_id: Optional[str] = None,
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    min_flow_rate_lpm: Optional[float] = None,
    min_wetted_area_cm2: float = stage4_compare.DEFAULT_MIN_WETTED_AREA_CM2,
    min_darcy_margin_k: float = DEFAULT_DARCY_CHT_GATE_MARGIN_K,
    max_cht_grid_error_pct: float = DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
    required_maps: Tuple[str, ...] = load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluate fixed cold plate candidates using the straight-channel-first equal-power
    selection rule with a mandatory matched-power 3D Navier-Stokes CHT CFD gate.

    Rules enforced:
    1. Strictly separates exploratory Darcy screening results (``EXPLORATORY_DARCY``)
       from calibrated Navier-Stokes CHT CFD results (``CALIBRATED_NAVIER_STOKES_CHT``);
       mixed-tier batches raise ValueError.
    2. Codifies the power-regime straight-channel-first baseline under ``dP <= 30 kPa``:
       - Low power near 0.03 W (<= 0.075 W): ``straight_ch_20_d50``
       - Nominal/high power 0.15 W to 0.50 W (> 0.075 W): ``straight_ch_20_d50``
       (Falls back to legacy ``straight_ch_12_d50`` only when evaluating legacy
       benchmarks that do not contain the regime baseline.)
    3. Keeps TopoBridge secondary ranking strictly disabled (``PROMOTION_BLOCKED``)
       for all ``EXPLORATORY_DARCY`` runs.
    4. Verifies constant physical/operating envelope (20x20x4 mm, Cu 385 W/m-K,
       water at 25 C, 100 W heat load) and matched pumping power
       (``P_pump = dP * Q`` within 2% of ``target_pumping_power_w``) under ``dP <= 30 kPa``.
    5. Evaluates all six locked unseen shifting heat maps without hiding
       per-map regressions inside an average, computing ``W(reference) - W(candidate)``
       in kelvin, per-map peak temperature rise, per-map deltas, pumping-power error,
       and two-grid mesh independence, and emitting a clear keep-or-overturn decision
       for every unseen heat map on ``CALIBRATED_NAVIER_STOKES_CHT`` runs.

    Returns:
        Structured decision summary dictionary.
    """
    if not results:
        raise ValueError(
            "At least one candidate result is required for two-regime selection"
        )

    power_regime, regime_default_ref = select_power_regime_reference(
        target_pumping_power_w
    )

    # Enforce strict evidence-tier separation
    tiers = sorted({r.get("evidence_tier", EVIDENCE_TIER_DARCY) for r in results})
    if len(tiers) > 1:
        raise ValueError(f"Cannot mix evidence tiers in one evaluation: {tiers}")
    evidence_tier = tiers[0]

    # Scale hydraulic flow-capacity guard physically as Q ~ sqrt(P_pump) when not explicitly overridden
    if min_flow_rate_lpm is None:
        resolved_min_flow_rate_lpm = float(
            stage4_compare.DEFAULT_MIN_FLOW_RATE_LPM
            * np.sqrt(
                float(target_pumping_power_w)
                / stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W
            )
        )
    else:
        resolved_min_flow_rate_lpm = float(min_flow_rate_lpm)

    # Verify constant envelope and Stage 4 two-regime hydraulic/wetted-area guards
    envelope_check = verify_constant_benchmark_envelope(
        results,
        target_pumping_power_w=target_pumping_power_w,
        max_pressure_drop_pa=max_pressure_drop_pa,
    )
    hydraulic_screen = stage4_compare.evaluate_two_regime_hydraulic_screen(
        results,
        target_pumping_power_w=target_pumping_power_w,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        min_flow_rate_lpm=resolved_min_flow_rate_lpm,
        min_wetted_area_cm2=min_wetted_area_cm2,
        command=command,
        commit=commit,
    )

    # Index raw candidates by ID
    by_id = {r["candidate_id"]: r for r in results}
    surviving_ids = [
        c["candidate_id"] for c in hydraulic_screen["surviving_candidates"]
    ]

    rejected_records = []
    has_non_finite_rejected = False
    for rej in hydraulic_screen["rejected_candidates"]:
        raw = by_id[rej["candidate_id"]]
        per_map = load_cases.extract_per_map_temperatures(
            raw, required_maps=required_maps
        )
        w_unseen = _resolve_w_unseen_k(raw, per_map)
        reasons = list(rej["rejection_reasons"])
        if not is_finite_number(w_unseen):
            reasons.append("non_finite_W_unseen_k")
            has_non_finite_rejected = True
        rejected_records.append(
            {
                "candidate_id": rej["candidate_id"],
                "family": raw.get("family", "unknown"),
                "W_unseen_k": w_unseen,
                "pressure_drop_pa": rej["pressure_drop_pa"],
                "flow_rate_lpm": rej["flow_rate_lpm"],
                "pumping_power_w": rej["pumping_power_w"],
                "wetted_area_cm2": rej["wetted_area_cm2"],
                "rejection_reasons": reasons,
                "evidence_tier": evidence_tier,
            }
        )

    if reference_candidate_id is not None:
        resolved_reference_id = reference_candidate_id
    elif regime_default_ref in by_id:
        resolved_reference_id = regime_default_ref
    elif LEGACY_REFERENCE_CANDIDATE in by_id:
        resolved_reference_id = LEGACY_REFERENCE_CANDIDATE
    else:
        resolved_reference_id = regime_default_ref

    if resolved_reference_id not in by_id:
        raise ValueError(
            f"Reference candidate '{resolved_reference_id}' not found in candidate results"
        )

    ref_raw = by_id[resolved_reference_id]
    ref_per_map = load_cases.extract_per_map_temperatures(
        ref_raw, required_maps=required_maps
    )
    ref_w_unseen = _resolve_w_unseen_k(ref_raw, ref_per_map)
    if not is_finite_number(ref_w_unseen):
        raise ValueError(
            f"Reference candidate '{resolved_reference_id}' has non-finite W_unseen_k: {ref_raw.get('W_unseen_k')!r}"
        )

    finalist_comparisons: List[Dict[str, Any]] = []
    has_non_finite_finalist = False
    global_worst_regression_k = 0.0
    global_worst_counterexample: Dict[str, Any] = {
        "candidate_id": resolved_reference_id,
        "map_name": None,
        "delta_k": 0.0,
    }

    for cid in surviving_ids:
        raw = by_id[cid]
        hyd = stage4_compare._extract_hydraulic_record(raw)
        per_map = load_cases.extract_per_map_temperatures(
            raw, required_maps=required_maps
        )
        w_unseen = _resolve_w_unseen_k(raw, per_map)

        # Preserve explicit peak temperature rise if provided; otherwise normalize from per_map
        if isinstance(raw.get("per_map_peak_temp_rise_k"), dict):
            per_map_rise_k = {
                m: float(raw["per_map_peak_temp_rise_k"][m]) for m in required_maps
            }
        else:
            inlet_c = float(raw.get("conditions", {}).get("inlet_temperature_c", 25.0))
            if min(per_map.values()) > 273.15:
                per_map_rise_k = {
                    m: round(per_map[m] - (273.15 + inlet_c), 4) for m in required_maps
                }
            else:
                per_map_rise_k = {m: round(per_map[m], 4) for m in required_maps}

        # Positive delta means candidate is cooler (better) than reference
        margin_vs_ref_k = (
            round(ref_w_unseen - w_unseen, 4)
            if is_finite_number(w_unseen)
            else float("nan")
        )
        per_map_deltas_k = {
            m: round(ref_per_map[m] - per_map[m], 4) for m in required_maps
        }

        worst_map = min(per_map_deltas_k, key=lambda m: per_map_deltas_k[m])
        worst_delta_k = per_map_deltas_k[worst_map]
        best_map = max(per_map_deltas_k, key=lambda m: per_map_deltas_k[m])
        best_delta_k = per_map_deltas_k[best_map]
        downstream_delta_k = per_map_deltas_k.get(DOWNSTREAM_STRIP_MAP, 0.0)

        if (
            cid != resolved_reference_id
            and is_finite_number(worst_delta_k)
            and worst_delta_k < global_worst_regression_k
        ):
            global_worst_regression_k = worst_delta_k
            global_worst_counterexample = {
                "candidate_id": cid,
                "map_name": worst_map,
                "delta_k": worst_delta_k,
                "candidate_temp_k": per_map[worst_map],
                "reference_temp_k": ref_per_map[worst_map],
            }

        is_reference = cid == resolved_reference_id
        is_tpms = is_tpms_candidate(cid, raw.get("family"))

        # CHT CFD gate & manufacturing approval logic
        gate_reasons: List[str] = []
        grid_err_raw = raw.get("grid_independence_error_pct")
        grid_err_val = _coerce_float(grid_err_raw) if grid_err_raw is not None else None
        if hyd["pumping_power_w"] is not None:
            if is_finite_number(hyd["pumping_power_w"]) and is_finite_number(
                target_pumping_power_w
            ):
                p_err_pct: Optional[float] = (
                    abs(hyd["pumping_power_w"] - target_pumping_power_w)
                    / max(target_pumping_power_w, 1e-12)
                    * 100.0
                )
            else:
                p_err_pct = float("nan")
        else:
            p_err_pct = None
        per_map_keep_or_overturn: Dict[str, str] = {}
        darcy_ranking_decision: Optional[str] = None

        non_finite_reasons: List[str] = []
        if not is_finite_number(w_unseen):
            non_finite_reasons.append("non_finite_W_unseen_k")
        if not is_finite_number(margin_vs_ref_k):
            non_finite_reasons.append("non_finite_margin_vs_ref_k")
        for m, delta_val in per_map_deltas_k.items():
            if not is_finite_number(delta_val):
                non_finite_reasons.append(f"non_finite_per_map_delta ({m})")
        if not is_finite_number(downstream_delta_k):
            non_finite_reasons.append("non_finite_downstream_delta_k")
        if p_err_pct is not None and not is_finite_number(p_err_pct):
            non_finite_reasons.append("non_finite_pumping_power_error_pct")
        if grid_err_raw is not None and not is_finite_number(grid_err_val):
            non_finite_reasons.append("non_finite_grid_independence_error_pct")

        if non_finite_reasons:
            has_non_finite_finalist = True
            gate_reasons.extend(non_finite_reasons)
            requires_cht_gate = evidence_tier != EVIDENCE_TIER_CHT
            manufacturing_approved = False
            gate_status = (
                "CHT_GATE_FAILED"
                if evidence_tier == EVIDENCE_TIER_CHT
                else "NON_FINITE_METRIC_REJECTED"
            )
            if evidence_tier == EVIDENCE_TIER_CHT:
                darcy_ranking_decision = "INCONCLUSIVE_GATE_FAILED"
                per_map_keep_or_overturn = {
                    m: "INCONCLUSIVE_GATE_FAILED" for m in required_maps
                }
            workload_recommendation = (
                "Rejected due to non-finite thermal, hydraulic, or convergence metrics."
            )
        elif evidence_tier == EVIDENCE_TIER_HEURISTIC:
            # Exploratory heuristic tier: fast local sanity check only; NEVER approves manufacturing
            requires_cht_gate = not is_reference
            manufacturing_approved = False
            gate_status = "EXPLORATORY_HEURISTIC_ONLY"
            gate_reasons.append(
                "exploratory_heuristic_tier_cannot_approve_manufacturing"
            )
            if not is_reference and not (
                is_finite_number(downstream_delta_k) and downstream_delta_k >= 0.0
            ):
                gate_reasons.append(
                    f"downstream_strip_regression ({downstream_delta_k:+.2f} K on {DOWNSTREAM_STRIP_MAP})"
                )
            if grid_err_val is not None and not (
                is_finite_number(grid_err_val)
                and is_finite_number(max_cht_grid_error_pct)
                and grid_err_val <= max_cht_grid_error_pct
            ):
                gate_reasons.append(
                    f"grid_independence_error_exceeds_limit ({grid_err_val:.2f}% > {max_cht_grid_error_pct:.2f}%)"
                )
            workload_recommendation = (
                "Exploratory heuristic sanity check only; submit converged external "
                "Navier-Stokes CHT CFD results with full provenance for manufacturing approval."
            )
        elif is_reference:
            if evidence_tier == EVIDENCE_TIER_CHT:
                gate_reasons.extend(
                    _check_cht_tolerances(
                        grid_err_val=grid_err_val,
                        max_cht_grid_error_pct=max_cht_grid_error_pct,
                        p_err_pct=p_err_pct,
                        pumping_power_tolerance=pumping_power_tolerance,
                    )
                )
                requires_cht_gate = False
                manufacturing_approved = len(gate_reasons) == 0
                gate_status = (
                    "REFERENCE_BASELINE_ELIGIBLE"
                    if len(gate_reasons) == 0
                    else "CHT_GATE_FAILED"
                )
                darcy_ranking_decision = (
                    "KEEP_STRAIGHT_CHANNEL"
                    if len(gate_reasons) == 0
                    else "INCONCLUSIVE_GATE_FAILED"
                )
                per_map_keep_or_overturn = {
                    m: darcy_ranking_decision for m in required_maps
                }
            else:
                requires_cht_gate = False
                manufacturing_approved = True
                gate_status = "REFERENCE_BASELINE_ELIGIBLE"
            workload_recommendation = (
                f"Select {resolved_reference_id} (machined straight channels) as the "
                f"equal-power baseline at {target_pumping_power_w:.2f} W (dP <= {max_pressure_drop_pa / 1000.0:.0f} kPa)."
            )
        elif evidence_tier != EVIDENCE_TIER_CHT:
            # Exploratory Darcy tier: enforce mandatory CHT gate (fail-closed compliance checks)
            if not (
                is_finite_number(margin_vs_ref_k)
                and is_finite_number(min_darcy_margin_k)
                and margin_vs_ref_k >= min_darcy_margin_k
            ):
                gate_reasons.append(
                    f"darcy_margin_below_5k ({margin_vs_ref_k:+.2f} K < {min_darcy_margin_k:.2f} K)"
                )
            if not (is_finite_number(downstream_delta_k) and downstream_delta_k >= 0.0):
                gate_reasons.append(
                    f"downstream_strip_regression ({downstream_delta_k:+.2f} K on {DOWNSTREAM_STRIP_MAP})"
                )
            # Never approve a TPMS design from Darcy screening alone when downstream strip regresses
            requires_cht_gate = len(gate_reasons) > 0
            manufacturing_approved = not requires_cht_gate and (
                not is_tpms
                or (is_finite_number(downstream_delta_k) and downstream_delta_k >= 0.0)
            )
            gate_status = (
                "ROUTED_TO_MANDATORY_CHT_GATE"
                if requires_cht_gate
                else "DARCY_ELIGIBLE"
            )
            if is_tpms:
                workload_recommendation = (
                    "Reserve for edge-dominated or corner-dominated hotspot profiles ONLY "
                    "after passing the mandatory matched-power Navier-Stokes CHT CFD gate; "
                    "do NOT use on downstream-strip workloads."
                )
            else:
                workload_recommendation = (
                    "Requires CHT CFD verification before manufacturing approval."
                    if requires_cht_gate
                    else "Eligible based on screening margin."
                )
        else:
            # Calibrated Navier-Stokes CHT CFD tier (fail-closed compliance checks)
            requires_cht_gate = False
            gate_reasons.extend(
                _check_cht_tolerances(
                    grid_err_val=grid_err_val,
                    max_cht_grid_error_pct=max_cht_grid_error_pct,
                    p_err_pct=p_err_pct,
                    pumping_power_tolerance=pumping_power_tolerance,
                )
            )

            if len(gate_reasons) > 0:
                manufacturing_approved = False
                gate_status = "CHT_GATE_FAILED"
                darcy_ranking_decision = "INCONCLUSIVE_GATE_FAILED"
                per_map_keep_or_overturn = {
                    m: "INCONCLUSIVE_GATE_FAILED" for m in required_maps
                }
            elif not (
                is_finite_number(downstream_delta_k) and downstream_delta_k >= 0.0
            ):
                manufacturing_approved = False
                gate_status = "CHT_VERIFIED_REGIME_SPECIFIC_ONLY"
                gate_reasons.append(
                    f"confirmed_downstream_strip_regression ({downstream_delta_k:+.2f} K)"
                )
                darcy_ranking_decision = (
                    "OVERTURN_REGIME_SPECIFIC"
                    if margin_vs_ref_k > 0.0
                    else "KEEP_STRAIGHT_CHANNEL"
                )
                per_map_keep_or_overturn = {
                    m: (
                        "OVERTURN_DARCY_RANKING"
                        if per_map_deltas_k[m] > 0.0
                        else "KEEP_STRAIGHT_CHANNEL"
                    )
                    for m in required_maps
                }
            else:
                manufacturing_approved = bool(
                    is_finite_number(margin_vs_ref_k) and margin_vs_ref_k > 0.0
                )
                gate_status = (
                    "CHT_GATE_PASSED"
                    if manufacturing_approved
                    else "CHT_NO_IMPROVEMENT"
                )
                darcy_ranking_decision = (
                    "OVERTURN_DARCY_RANKING"
                    if (manufacturing_approved and worst_delta_k >= 0.0)
                    else (
                        "OVERTURN_REGIME_SPECIFIC"
                        if manufacturing_approved
                        else "KEEP_STRAIGHT_CHANNEL"
                    )
                )
                per_map_keep_or_overturn = {
                    m: (
                        "OVERTURN_DARCY_RANKING"
                        if per_map_deltas_k[m] > 0.0
                        else "KEEP_STRAIGHT_CHANNEL"
                    )
                    for m in required_maps
                }

            workload_recommendation = (
                f"CHT-verified for edge/corner-dominated profiles; use {resolved_reference_id} "
                "for downstream-strip workloads."
                if not (
                    is_finite_number(downstream_delta_k) and downstream_delta_k >= 0.0
                )
                else "CHT-verified across all six unseen maps."
            )

        finalist_entry = {
            "candidate_id": cid,
            "family": raw.get("family", "unknown"),
            "is_reference": is_reference,
            "W_unseen_k": w_unseen,
            "W_reference_minus_candidate_k": margin_vs_ref_k,
            "per_map_temperatures_k": per_map,
            "per_map_peak_temp_rise_k": per_map_rise_k,
            "per_map_deltas_k": per_map_deltas_k,
            "per_map_keep_or_overturn": per_map_keep_or_overturn,
            "darcy_ranking_decision": darcy_ranking_decision,
            "worst_map_regression_k": worst_delta_k,
            "worst_counterexample_map": worst_map,
            "best_map_gain_k": best_delta_k,
            "best_gain_map": best_map,
            "downstream_strip_delta_k": downstream_delta_k,
            "flow_rate_lpm": hyd["flow_rate_lpm"],
            "pressure_drop_pa": hyd["pressure_drop_pa"],
            "pumping_power_w": hyd["pumping_power_w"],
            "pumping_power_error_pct": round(p_err_pct, 4)
            if is_finite_number(p_err_pct)
            else None,
            "wetted_area_cm2": hyd["wetted_area_cm2"],
            "grid_independence_error_pct": grid_err_val
            if is_finite_number(grid_err_val)
            else None,
            "evidence_tier": evidence_tier,
            "requires_cht_gate": requires_cht_gate,
            "manufacturing_approved": manufacturing_approved,
            "gate_status": gate_status,
            "gate_reasons": gate_reasons,
            "workload_recommendation": workload_recommendation,
        }
        if "E_Nu" in raw and raw["E_Nu"] is not None:
            finalist_entry["E_Nu"] = float(raw["E_Nu"])
        if "E_f" in raw and raw["E_f"] is not None:
            finalist_entry["E_f"] = float(raw["E_f"])
        if "crossover_evaluation" in raw and isinstance(
            raw["crossover_evaluation"], dict
        ):
            finalist_entry["crossover_evaluation"] = dict(raw["crossover_evaluation"])

        finalist_comparisons.append(finalist_entry)

    # Rank finalists by lowest W_unseen_k (best thermal worst-case first)
    finalist_comparisons.sort(
        key=lambda x: (
            x["W_unseen_k"] if is_finite_number(x["W_unseen_k"]) else float("inf")
        )
    )

    # Determine overall two-regime rule verdict
    if (
        not envelope_check["matched"]
        or not hydraulic_screen["matched_pumping_power"]["matched"]
        or hydraulic_screen["verdict"] != "PASS"
        or has_non_finite_finalist
        or has_non_finite_rejected
    ):
        two_regime_verdict = "FAIL"
    elif len(finalist_comparisons) == 0:
        two_regime_verdict = "FAIL"
    elif evidence_tier == EVIDENCE_TIER_HEURISTIC:
        two_regime_verdict = "EXPLORATORY_HEURISTIC_ONLY"
    elif evidence_tier != EVIDENCE_TIER_CHT and any(
        f["requires_cht_gate"] for f in finalist_comparisons
    ):
        two_regime_verdict = "PASS_SCREENING_CHT_GATE_REQUIRED"
    elif evidence_tier == EVIDENCE_TIER_CHT and any(
        f["gate_status"] == "CHT_GATE_FAILED" for f in finalist_comparisons
    ):
        two_regime_verdict = "FAIL"
    else:
        two_regime_verdict = "PASS"

    # Straight-channel-first selection and per-map keep-or-overturn summary
    per_map_decisions: Dict[str, Dict[str, Any]] = {}
    if evidence_tier == EVIDENCE_TIER_CHT:
        valid_non_ref = [
            f
            for f in finalist_comparisons
            if not f["is_reference"] and f["gate_status"] != "CHT_GATE_FAILED"
        ]
        ref_failed = any(
            f["is_reference"] and f["gate_status"] == "CHT_GATE_FAILED"
            for f in finalist_comparisons
        )
        for m in required_maps:
            if ref_failed or two_regime_verdict == "FAIL":
                per_map_decisions[m] = {
                    "reference_candidate_id": resolved_reference_id,
                    "reference_temp_k": ref_per_map[m],
                    "best_candidate_id": resolved_reference_id,
                    "best_candidate_temp_k": ref_per_map[m],
                    "delta_ref_minus_best_k": 0.0,
                    "decision": "INCONCLUSIVE_GATE_FAILED",
                }
            elif valid_non_ref:
                best_f = min(
                    valid_non_ref, key=lambda f: f["per_map_temperatures_k"][m]
                )
                delta_k = round(ref_per_map[m] - best_f["per_map_temperatures_k"][m], 4)
                overturn = delta_k > 0.0
                per_map_decisions[m] = {
                    "reference_candidate_id": resolved_reference_id,
                    "reference_temp_k": ref_per_map[m],
                    "best_candidate_id": best_f["candidate_id"]
                    if overturn
                    else resolved_reference_id,
                    "best_candidate_temp_k": best_f["per_map_temperatures_k"][m]
                    if overturn
                    else ref_per_map[m],
                    "delta_ref_minus_best_k": delta_k,
                    "decision": "OVERTURN_DARCY_RANKING"
                    if overturn
                    else "KEEP_STRAIGHT_CHANNEL",
                }
            else:
                per_map_decisions[m] = {
                    "reference_candidate_id": resolved_reference_id,
                    "reference_temp_k": ref_per_map[m],
                    "best_candidate_id": resolved_reference_id,
                    "best_candidate_temp_k": ref_per_map[m],
                    "delta_ref_minus_best_k": 0.0,
                    "decision": "KEEP_STRAIGHT_CHANNEL",
                }

        approved_overturns = [
            f
            for f in finalist_comparisons
            if not f["is_reference"] and f["gate_status"] == "CHT_GATE_PASSED"
        ]
        if two_regime_verdict == "FAIL":
            selected_candidate_id = resolved_reference_id
            cht_falsification_verdict = "INCONCLUSIVE_GATE_FAILED"
        elif approved_overturns:
            selected_candidate_id = approved_overturns[0]["candidate_id"]
            cht_falsification_verdict = "OVERTURN_DARCY_RANKING"
        else:
            selected_candidate_id = resolved_reference_id
            cht_falsification_verdict = "KEEP_STRAIGHT_CHANNEL"
        topobridge_gate_status = "REQUIRES_LOFO_8_CHECK_GATE"
    else:
        # Under EXPLORATORY_DARCY, straight-channel-first rule selects the power-regime baseline
        # and keeps TopoBridge secondary ranking strictly gated off (PROMOTION_BLOCKED).
        selected_candidate_id = resolved_reference_id
        cht_falsification_verdict = None
        topobridge_gate_status = "PROMOTION_BLOCKED"
        for m in required_maps:
            per_map_decisions[m] = {
                "reference_candidate_id": resolved_reference_id,
                "reference_temp_k": ref_per_map[m],
                "best_candidate_id": resolved_reference_id,
                "best_candidate_temp_k": ref_per_map[m],
                "delta_ref_minus_best_k": 0.0,
                "decision": "KEEP_STRAIGHT_CHANNEL_PENDING_CHT",
            }

    return {
        "commit": commit or get_git_sha(),
        "command": command or "stage5_thermal.compare.evaluate_two_regime_selection",
        "evidence_tier": evidence_tier,
        "power_regime": power_regime,
        "target_pumping_power_w": float(target_pumping_power_w),
        "max_pressure_drop_pa": float(max_pressure_drop_pa),
        "recommended_baseline_id": regime_default_ref,
        "reference_candidate_id": resolved_reference_id,
        "selected_candidate_id": selected_candidate_id,
        "topobridge_secondary_ranking_enabled": False,
        "topobridge_gate_status": topobridge_gate_status,
        "cht_falsification_verdict": cht_falsification_verdict,
        "unseen_heat_maps": list(required_maps),
        "per_map_decisions": per_map_decisions,
        "envelope_verification": envelope_check,
        "hydraulic_screen": hydraulic_screen,
        "n_candidates_total": len(results),
        "n_surviving_finalists": len(finalist_comparisons),
        "n_rejected": len(rejected_records),
        "surviving_finalists": finalist_comparisons,
        "rejected_candidates": rejected_records,
        "worst_counterexample": global_worst_counterexample,
        "two_regime_verdict": two_regime_verdict,
    }


def _render_tier_section(decision: Dict[str, Any], section_title: str) -> List[str]:
    """Render a single evidence-tier section cleanly without mixing tiers."""
    lines: List[str] = [f"## {section_title}", ""]
    lines.append(f"- **Evidence Tier:** `{decision['evidence_tier']}`")
    lines.append(
        f"- **Power Regime:** `{decision.get('power_regime', 'nominal_0p15w')}` (`P_pump = {decision.get('target_pumping_power_w', 0.15):.2f} W`)"
    )
    lines.append(f"- **Verdict:** `{decision['two_regime_verdict']}`")
    lines.append(f"- **Reference Baseline:** `{decision['reference_candidate_id']}`")
    lines.append(
        f"- **Selected Candidate:** `{decision.get('selected_candidate_id', decision['reference_candidate_id'])}`"
    )
    if decision["evidence_tier"] == EVIDENCE_TIER_DARCY:
        lines.append(
            f"- **TopoBridge Secondary Ranking:** `DISABLED` (`{decision.get('topobridge_gate_status', 'PROMOTION_BLOCKED')}`)"
        )
    elif decision.get("cht_falsification_verdict"):
        lines.append(
            f"- **CHT Falsification Verdict:** `{decision['cht_falsification_verdict']}`"
        )
    lines.append(
        f"- **Candidates:** {decision['n_candidates_total']} total | "
        f"{decision['n_surviving_finalists']} surviving finalists | "
        f"{decision['n_rejected']} rejected"
    )
    wc = decision.get("worst_counterexample", {})
    if wc.get("map_name"):
        lines.append(
            f"- **Worst Counterexample:** `{wc['candidate_id']}` on `{wc['map_name']}` "
            f"(`{wc['delta_k']:+.2f} K`, candidate `{wc['candidate_temp_k']:.2f} K` vs "
            f"reference `{wc['reference_temp_k']:.2f} K`)"
        )
    else:
        lines.append("- **Worst Counterexample:** None (no regression vs reference)")
    lines.append("")

    # Surviving finalists table
    lines.append("### Surviving Finalists (Matched Pumping Power)")
    lines.append("")
    lines.append(
        "| Candidate | W_unseen (K) | W(ref)-W(cand) (K) | Worst-Map Reg. (K) | "
        "Q (LPM) | dP (Pa) | P_pump (W) | Wetted Area (cm²) | Gate Status | Mfg Approved |"
    )
    lines.append(
        "|-----------|--------------|--------------------|--------------------|"
        "---------|---------|------------|-------------------|-------------|--------------|"
    )
    for f in decision["surviving_finalists"]:
        lines.append(
            f"| `{f['candidate_id']}` | {f['W_unseen_k']:.2f} | "
            f"{f['W_reference_minus_candidate_k']:+.2f} | "
            f"{f['worst_map_regression_k']:+.2f} ({f['worst_counterexample_map']}) | "
            f"{f['flow_rate_lpm']:.2f} | {f['pressure_drop_pa']:.2f} | "
            f"{f['pumping_power_w']:.4f} | {f['wetted_area_cm2']:.2f} | "
            f"`{f['gate_status']}` | {'YES' if f['manufacturing_approved'] else 'NO'} |"
        )
    lines.append("")

    # Per-map deltas across all six unseen maps (never hidden inside an average)
    lines.append(
        "### Per-Map Deltas Across All Six Locked Unseen Heat Maps (`T_ref - T_cand`, K)"
    )
    lines.append("")
    maps = decision["unseen_heat_maps"]
    header = "| Candidate | " + " | ".join(maps) + " |"
    sep = "|-----------|" + "|".join(["---"] * len(maps)) + "|"
    lines.append(header)
    lines.append(sep)
    for f in decision["surviving_finalists"]:
        vals = " | ".join(f"{f['per_map_deltas_k'][m]:+.2f}" for m in maps)
        lines.append(f"| `{f['candidate_id']}` | {vals} |")
    lines.append("")

    # Grid independence & pumping-power tolerance if present (CHT tier)
    if decision["evidence_tier"] == EVIDENCE_TIER_CHT:
        lines.append("### CHT Verification Quality Metrics")
        lines.append("")
        for f in decision["surviving_finalists"]:
            g_err = f.get("grid_independence_error_pct")
            p_err = f.get("pumping_power_error_pct")
            g_str = f"{g_err:.2f}%" if g_err is not None else "N/A"
            p_str = f"{p_err:.2f}%" if p_err is not None else "N/A"
            extra = ""
            if f.get("E_Nu") is not None and f.get("E_f") is not None:
                ce = f.get("crossover_evaluation") or {}
                c_stat = ce.get("crossover_status", "N/A")
                extra = f", E_Nu = {f['E_Nu']:.2f}, E_f = {f['E_f']:.2f} ({c_stat})"
            lines.append(
                f"- `{f['candidate_id']}`: grid-independence error = {g_str}, "
                f"pumping-power error = {p_str}{extra}"
            )
        lines.append("")

    # Rejected candidates table
    if decision["rejected_candidates"]:
        lines.append("### Rejected Candidates (Two-Regime Screening Guards)")
        lines.append("")
        lines.append(
            "| Candidate | Family | W_unseen (K) | Q (LPM) | dP (Pa) | Wetted Area (cm²) | Rejection Reasons |"
        )
        lines.append(
            "|-----------|--------|--------------|---------|---------|-------------------|-------------------|"
        )
        for r in decision["rejected_candidates"]:
            reasons = ", ".join(r["rejection_reasons"])
            lines.append(
                f"| `{r['candidate_id']}` | {r['family']} | {r['W_unseen_k']:.2f} | "
                f"{r['flow_rate_lpm']:.2f} | {r['pressure_drop_pa']:.2f} | "
                f"{r['wetted_area_cm2']:.2f} | `{reasons}` |"
            )
        lines.append("")

    return lines


def generate_two_regime_decision_report(
    darcy_decision: Optional[Dict[str, Any]] = None,
    cht_decision: Optional[Dict[str, Any]] = None,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> str:
    """
    Generate the two-regime cold plate selection decision report in Markdown.

    Strictly separates exploratory Darcy screening results from calibrated
    Navier-Stokes CHT CFD results, and states the exact commit, command,
    evidence tier, worst counterexample, and pass/fail verdict.
    """
    if darcy_decision is None and cht_decision is None:
        raise ValueError(
            "At least one of darcy_decision or cht_decision must be provided"
        )

    if (
        darcy_decision is not None
        and darcy_decision.get("evidence_tier") != EVIDENCE_TIER_DARCY
    ):
        raise ValueError(
            f"darcy_decision must have evidence_tier={EVIDENCE_TIER_DARCY}, "
            f"got {darcy_decision.get('evidence_tier')!r}"
        )

    if (
        cht_decision is not None
        and cht_decision.get("evidence_tier") != EVIDENCE_TIER_CHT
    ):
        raise ValueError(
            f"cht_decision must have evidence_tier={EVIDENCE_TIER_CHT} to populate Section B, "
            f"got {cht_decision.get('evidence_tier')!r}"
        )

    primary = cht_decision or darcy_decision
    resolved_commit = commit or primary.get("commit") or get_git_sha()
    resolved_command = (
        command
        or primary.get("command")
        or "stage5_thermal.compare.generate_two_regime_decision_report"
    )

    tiers_present = []
    if darcy_decision is not None:
        tiers_present.append(darcy_decision["evidence_tier"])
    if cht_decision is not None:
        tiers_present.append(cht_decision["evidence_tier"])

    lines: List[str] = [
        "# Two-Regime Fixed Cold Plate Selection Decision Report",
        "",
        "## Provenance & Governance Verdict",
        "",
        f"- **Commit:** `{resolved_commit}`",
        f"- **Command:** `{resolved_command}`",
        f"- **Evidence Tiers Reported (Strictly Separated):** {', '.join(f'`{t}`' for t in tiers_present)}",
        f"- **Two-Regime Rule Verdict:** `{primary['two_regime_verdict']}`",
    ]

    wc = primary.get("worst_counterexample", {})
    if wc.get("map_name"):
        lines.append(
            f"- **Worst Counterexample:** `{wc['candidate_id']}` on `{wc['map_name']}` "
            f"(`{wc['delta_k']:+.2f} K`)"
        )
    else:
        lines.append("- **Worst Counterexample:** None")

    p_target = primary.get("target_pumping_power_w", 0.15)
    ref_id = primary.get("reference_candidate_id", DEFAULT_REFERENCE_CANDIDATE)
    lines.extend(
        [
            "- **Locked Operating Envelope:** `20 mm x 20 mm x 4 mm`, Copper `k_solid = 385 W/m-K`, "
            f"Water `T_inlet = 25 C`, `Q_heat = 100 W`, `P_pump = {p_target:.2f} W (±2%)`, `dP_max = 30 kPa`",
            "",
            "---",
            "",
        ]
    )

    if darcy_decision is not None:
        lines.extend(
            _render_tier_section(
                darcy_decision,
                "Section A: Exploratory Darcy Screening Results (EXPLORATORY_DARCY)",
            )
        )
        lines.extend(["---", ""])

    if cht_decision is not None:
        lines.extend(
            _render_tier_section(
                cht_decision,
                "Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)",
            )
        )
    else:
        lines.extend(
            [
                "## Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)",
                "",
                f"- **Status:** `NOT_EXECUTED` — Mandatory matched-power Navier-Stokes CHT CFD gate is required before manufacturing approval for any candidate beating `{ref_id}` by `< 5 K` or regressing on `unseen_downstream_strip`.",
                "",
            ]
        )

    return "\n".join(lines)


def verify_matched_thermal_conditions(
    results: List[Dict[str, Any]], pumping_power_rel_tol: float = 0.005
) -> bool:
    """
    Verify all candidates use matched thermal boundary conditions,
    matched target pumping power, and matched heat map suites.

    Args:
        results: List of candidate result dictionaries
        pumping_power_rel_tol: Relative tolerance for pumping power matching

    Returns:
        True if all conditions match
    """
    check = verify_comparison_preconditions(
        results, pumping_power_rel_tol=pumping_power_rel_tol
    )
    return check["passed"]


def _get_split_W(result: Dict[str, Any], split: str) -> float:
    """Extract W = max_m (T_peak(m) - T_inlet) for a given split."""
    hs = result.get("hotspot_evaluation", {})
    split_data = hs.get("splits", {}).get(split, {})
    if "W_c" in split_data:
        return float(split_data["W_c"])
    if "worst_case_peak_temp_rise_c" in split_data:
        return float(split_data["worst_case_peak_temp_rise_c"])
    return float("inf")


def rank_candidates_by_thermal_performance(
    results: List[Dict[str, Any]],
    split: Optional[str] = None,
    exclude_infeasible: bool = True,
) -> List[Dict[str, Any]]:
    """
    Rank candidates by thermal performance.

    By default (``exclude_infeasible=True``), candidates with
    ``exceeds_max_pressure_drop=True`` or ``pressure_cap_feasible=False`` are
    excluded from the ranking.

    When ``split`` is specified (e.g., ``'dev'`` or ``'held_out'``), or when all
    results contain locked shifting-hotspot evaluations (defaulting to ``'dev'``),
    candidates are ranked by worst-case peak temperature rise
    ``W = max_m (T_peak(m) - T_inlet)`` for that split (lower is better).

    For legacy single-case uniform-flux results without hotspot evaluations,
    falls back to primary metric Thermal Resistance (lower is better) and
    secondary metric Peak Temperature (lower is better).

    Args:
        results: List of candidate result dictionaries
        split: Optional hotspot split name ('dev' or 'held_out')
        exclude_infeasible: If True (default), exclude pressure-cap infeasible candidates

    Returns:
        Sorted list (best to worst)
    """
    if exclude_infeasible:
        eligible = [
            r
            for r in results
            if _extract_pressure_cap_status(r)["pressure_cap_feasible"]
        ]
    else:
        eligible = list(results)

    if not eligible:
        return []

    def get_thermal_resistance(result):
        metrics = result.get("metrics", {})
        thermal_sim = metrics.get("thermal_simulated_quantities", {})
        R_th_dict = thermal_sim.get("thermal_resistance", {})
        return R_th_dict.get("thermal_resistance_k_w", float("inf"))

    def get_peak_temperature(result):
        metrics = result.get("metrics", {})
        thermal_sim = metrics.get("thermal_simulated_quantities", {})
        temp_stats = thermal_sim.get("temperature_statistics", {})
        return temp_stats.get("T_max_c", float("inf"))

    has_hotspot = bool(eligible) and all(
        isinstance(r.get("hotspot_evaluation"), dict)
        and bool(r["hotspot_evaluation"].get("splits"))
        for r in eligible
    )

    active_split = split
    if active_split is None and has_hotspot:
        # Default to 'dev' split for candidate selection to avoid overfitting to held_out
        if all("dev" in r["hotspot_evaluation"]["splits"] for r in eligible):
            active_split = "dev"
        else:
            first_splits = list(eligible[0]["hotspot_evaluation"]["splits"].keys())
            active_split = first_splits[0] if first_splits else None

    if active_split is not None:
        return sorted(
            eligible,
            key=lambda r: (
                _get_split_W(r, active_split),
                get_thermal_resistance(r),
                get_peak_temperature(r),
            ),
        )

    # Legacy single-case ranking: sort by thermal resistance, then peak temperature
    return sorted(
        eligible, key=lambda r: (get_thermal_resistance(r), get_peak_temperature(r))
    )


def compute_comparison_metrics(
    results: List[Dict[str, Any]],
    fail_closed: bool = True,
    pumping_power_rel_tol: float = 0.005,
    infeasible_candidates: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Compute comparison metrics across feasible candidates.

    Fails closed (raises ``ValueError``) when ``fail_closed=True`` and compared
    candidates differ in target pumping power, thermal BCs, heat map suites, or
    ``max_pressure_drop_pa`` ceilings, or when zero feasible candidates remain.

    Infeasible candidates (``exceeds_max_pressure_drop=True`` or
    ``pressure_cap_feasible=False``) are excluded from ``best_candidate``
    selection and feasible statistics, and recorded separately under
    ``infeasible_candidates``.

    Args:
        results: List of candidate result dictionaries
        fail_closed: Whether to raise ValueError on precondition mismatch
        pumping_power_rel_tol: Relative tolerance for pumping power verification
        infeasible_candidates: Optional pre-excluded infeasible candidate records
            (e.g., filtered during Stage 4 loading in ``cli.py``)

    Returns:
        Comparison metrics dictionary
    """
    if not results:
        if fail_closed and infeasible_candidates:
            raise ValueError(
                "Stage 5 comparison failed closed: Zero feasible candidates remain "
                "(all candidates exceeded the max_pressure_drop_pa cap)"
            )
        return {}

    preconditions = verify_comparison_preconditions(
        results, pumping_power_rel_tol=pumping_power_rel_tol
    )

    # Also verify cap ceiling consistency against any pre-excluded infeasible candidates
    if infeasible_candidates:
        result_caps = [
            _extract_pressure_cap_status(r)["max_pressure_drop_pa"] for r in results
        ]
        extra_caps = [
            _coerce_float(ic.get("max_pressure_drop_pa"))
            for ic in infeasible_candidates
            if isinstance(ic, dict)
        ]
        all_caps = result_caps + extra_caps
        if any(c is not None for c in all_caps):
            if any(c is None for c in all_caps):
                preconditions["passed"] = False
                preconditions["errors"].append(
                    "Mismatched max_pressure_drop_pa ceilings across feasible and infeasible candidates"
                )
            elif all(is_finite_number(c) and float(c) > 0.0 for c in all_caps):
                ref_cap = float(all_caps[0])
                for cap in all_caps[1:]:
                    if abs(float(cap) - ref_cap) > 1e-9 * max(abs(ref_cap), 1.0):
                        preconditions["passed"] = False
                        preconditions["errors"].append(
                            f"Mismatched max_pressure_drop_pa ceilings across feasible and infeasible candidates: "
                            f"{ref_cap} Pa vs {float(cap)} Pa"
                        )
                        break

    if fail_closed and not preconditions["passed"]:
        raise ValueError(
            "Stage 5 comparison failed closed due to mismatched conditions: "
            + "; ".join(preconditions["errors"])
        )

    # Partition candidates into feasible vs infeasible
    feasible_results: List[Dict[str, Any]] = []
    excluded_by_id: Dict[str, Dict[str, Any]] = {}
    if infeasible_candidates:
        for ic in infeasible_candidates:
            if isinstance(ic, dict) and ic.get("candidate_id"):
                excluded_by_id[ic["candidate_id"]] = dict(ic)

    max_dp_cap: Optional[float] = None
    for result in results:
        cap_status = _extract_pressure_cap_status(result)
        if max_dp_cap is None and is_finite_number(cap_status["max_pressure_drop_pa"]):
            max_dp_cap = float(cap_status["max_pressure_drop_pa"])
        if cap_status["pressure_cap_feasible"]:
            feasible_results.append(result)
        else:
            cid = result.get("candidate_id", "unknown")
            excluded_by_id[cid] = _build_infeasible_record(result, cap_status)

    excluded_list = list(excluded_by_id.values())

    if not feasible_results:
        return {
            "n_candidates": 0,
            "n_feasible_candidates": 0,
            "n_infeasible_candidates": len(excluded_list),
            "candidate_ids": [],
            "max_pressure_drop_pa": max_dp_cap,
            "preconditions_verified": preconditions["passed"],
            "infeasible_candidates": excluded_list,
            "thermal_resistance": {
                "values_k_w": [],
                "best_k_w": None,
                "worst_k_w": None,
                "mean_k_w": None,
                "std_k_w": None,
                "range_k_w": None,
                "best_candidate": None,
            },
            "peak_temperature": {
                "values_c": [],
                "lowest_c": None,
                "highest_c": None,
                "mean_c": None,
                "std_c": None,
                "range_c": None,
                "best_candidate": None,
            },
        }

    # Extract thermal resistances strictly over feasible candidates
    R_th_list = []
    T_max_list = []
    candidate_ids = []

    for result in feasible_results:
        candidate_ids.append(result["candidate_id"])

        metrics = result.get("metrics", {})
        thermal_sim = metrics.get("thermal_simulated_quantities", {})

        R_th_dict = thermal_sim.get("thermal_resistance", {})
        R_th_list.append(R_th_dict.get("thermal_resistance_k_w", float("inf")))

        temp_stats = thermal_sim.get("temperature_statistics", {})
        T_max_list.append(temp_stats.get("T_max_c", float("inf")))

    R_th_arr = np.array(R_th_list)
    T_max_arr = np.array(T_max_list)

    # Compute statistics over feasible candidates only
    comparison: Dict[str, Any] = {
        "n_candidates": len(feasible_results),
        "n_feasible_candidates": len(feasible_results),
        "n_infeasible_candidates": len(excluded_list),
        "candidate_ids": candidate_ids,
        "max_pressure_drop_pa": max_dp_cap,
        "preconditions_verified": preconditions["passed"],
        "infeasible_candidates": excluded_list,
        "thermal_resistance": {
            "values_k_w": R_th_list,
            "best_k_w": float(np.min(R_th_arr)),
            "worst_k_w": float(np.max(R_th_arr)),
            "mean_k_w": float(np.mean(R_th_arr)),
            "std_k_w": float(np.std(R_th_arr)),
            "range_k_w": float(np.max(R_th_arr) - np.min(R_th_arr)),
            "best_candidate": candidate_ids[int(np.argmin(R_th_arr))],
        },
        "peak_temperature": {
            "values_c": T_max_list,
            "lowest_c": float(np.min(T_max_arr)),
            "highest_c": float(np.max(T_max_arr)),
            "mean_c": float(np.mean(T_max_arr)),
            "std_c": float(np.std(T_max_arr)),
            "range_c": float(np.max(T_max_arr) - np.min(T_max_arr)),
            "best_candidate": candidate_ids[int(np.argmin(T_max_arr))],
        },
    }

    # Include per-split worst-case peak temperature rise W if hotspot evaluations present
    if all(isinstance(r.get("hotspot_evaluation"), dict) for r in feasible_results):
        hs_ref = feasible_results[0]["hotspot_evaluation"]
        split_names = list(hs_ref.get("splits", {}).keys())
        hotspot_splits: Dict[str, Any] = {}
        for split_name in split_names:
            W_vals = [_get_split_W(r, split_name) for r in feasible_results]
            W_arr = np.array(W_vals, dtype=float)
            ranked_split = rank_candidates_by_thermal_performance(
                feasible_results, split=split_name, exclude_infeasible=False
            )
            hotspot_splits[split_name] = {
                "metric": "W = max_m (T_peak(m) - T_inlet)",
                "values_c": W_vals,
                "best_W_c": float(np.min(W_arr)),
                "worst_W_c": float(np.max(W_arr)),
                "mean_W_c": float(np.mean(W_arr)),
                "std_W_c": float(np.std(W_arr)),
                "best_candidate": ranked_split[0]["candidate_id"],
                "ranking": [r["candidate_id"] for r in ranked_split],
                "label": "SIMULATED",
            }

        comparison["hotspot_suite"] = {
            "suite_id": hs_ref.get("suite_id"),
            "suite_hash": hs_ref.get("suite_hash"),
            "locked": hs_ref.get("locked", True),
            "splits": hotspot_splits,
        }

    return comparison


def generate_comparison_summary(
    results: List[Dict[str, Any]],
    comparison: Dict[str, Any],
    fail_closed: bool = True,
    pumping_power_rel_tol: float = 0.005,
) -> str:
    """
    Generate human-readable comparison summary.

    Fails closed (raises ``ValueError``) if preconditions fail when
    ``fail_closed=True``.

    Args:
        results: List of candidate result dictionaries
        comparison: Comparison metrics
        fail_closed: Whether to raise ValueError on precondition mismatch
        pumping_power_rel_tol: Relative tolerance for pumping power verification

    Returns:
        Markdown-formatted summary string
    """
    if fail_closed:
        preconditions = verify_comparison_preconditions(
            results, pumping_power_rel_tol=pumping_power_rel_tol
        )
        if not preconditions["passed"]:
            raise ValueError(
                "Stage 5 comparison report failed closed: "
                + "; ".join(preconditions["errors"])
            )

    lines = []
    lines.append("# Stage 5 Thermal Validation Comparison\n")
    lines.append(f"**Candidates evaluated:** {comparison['n_candidates']}\n")
    lines.append("")

    # Thermal resistance summary
    R_th = comparison["thermal_resistance"]
    lines.append("## Thermal Resistance (lower is better)\n")
    lines.append(f"- **Best:** {R_th['best_k_w']:.6f} K/W ({R_th['best_candidate']})")
    lines.append(f"- **Worst:** {R_th['worst_k_w']:.6f} K/W")
    lines.append(f"- **Mean:** {R_th['mean_k_w']:.6f} K/W")
    lines.append(f"- **Range:** {R_th['range_k_w']:.6f} K/W")
    lines.append("")

    # Peak temperature summary
    T_max = comparison["peak_temperature"]
    lines.append("## Peak Temperature (lower is better)\n")
    lines.append(
        f"- **Lowest:** {T_max['lowest_c']:.2f} °C ({T_max['best_candidate']})"
    )
    lines.append(f"- **Highest:** {T_max['highest_c']:.2f} °C")
    lines.append(f"- **Mean:** {T_max['mean_c']:.2f} °C")
    lines.append(f"- **Range:** {T_max['range_c']:.2f} °C")
    lines.append("")

    # Per-split shifting-hotspot worst-case temperature rise W tables
    if "hotspot_suite" in comparison:
        hs_comp = comparison["hotspot_suite"]
        lines.append(
            "## Shifting-Hotspot Benchmark Splits (W = max_m (T_peak(m) - T_inlet))\n"
        )
        lines.append(
            f"- **Suite ID:** `{hs_comp['suite_id']}` (locked={hs_comp['locked']})"
        )
        lines.append(f"- **Suite Hash:** `{hs_comp['suite_hash'][:16]}...`")
        lines.append("")

        for split_name, split_stats in hs_comp["splits"].items():
            ranked_split = rank_candidates_by_thermal_performance(
                results, split=split_name
            )
            lines.append(
                f"### Split: `{split_name}` (Best: {split_stats['best_candidate']}, W = {split_stats['best_W_c']:.2f} °C)\n"
            )
            lines.append(
                "| Rank | Candidate | W (°C) | Worst Map | T_peak_worst (°C) |"
            )
            lines.append(
                "|------|-----------|--------|-----------|-------------------|"
            )
            for idx, res in enumerate(ranked_split, 1):
                split_info = res["hotspot_evaluation"]["splits"][split_name]
                lines.append(
                    f"| {idx} | {res['candidate_id']} | {split_info['W_c']:.2f} | "
                    f"{split_info['worst_map_id']} | {split_info['T_peak_worst_c']:.2f} |"
                )
            lines.append("")

    # Ranking table
    ranked = rank_candidates_by_thermal_performance(results)
    lines.append("## Thermal Performance Ranking\n")
    lines.append("| Rank | Candidate | R_th (K/W) | T_max (°C) | T_mean (°C) |")
    lines.append("|------|-----------|------------|------------|-------------|")

    for i, result in enumerate(ranked, 1):
        cand_id = result["candidate_id"]
        metrics = result["metrics"]
        thermal_sim = metrics["thermal_simulated_quantities"]

        R_th_val = thermal_sim["thermal_resistance"]["thermal_resistance_k_w"]
        T_max_val = thermal_sim["temperature_statistics"]["T_max_c"]
        T_mean_val = thermal_sim["temperature_statistics"]["T_mean_c"]

        lines.append(
            f"| {i} | {cand_id} | {R_th_val:.6f} | {T_max_val:.2f} | {T_mean_val:.2f} |"
        )

    lines.append("")

    infeasible = comparison.get("infeasible_candidates") or []
    if infeasible:
        lines.append("## Infeasible Candidates (Excluded from Ranking)\n")
        lines.append("| Candidate | Uncapped ΔP (Pa) | Cap (Pa) | Reason |")
        lines.append("|-----------|------------------|----------|--------|")
        for ic in infeasible:
            dp_val = ic.get("pressure_drop_pa")
            cap_val = ic.get("max_pressure_drop_pa")
            dp_str = f"{float(dp_val):.2f}" if is_finite_number(dp_val) else "N/A"
            cap_str = f"{float(cap_val):.2f}" if is_finite_number(cap_val) else "N/A"
            reason = ic.get("reason", "Exceeds max_pressure_drop_pa cap")
            lines.append(
                f"| {ic.get('candidate_id', 'unknown')} | {dp_str} | {cap_str} | {reason} |"
            )
        lines.append("")
    lines.append("## Quantity Labeling\n")
    lines.append("- **SIMULATED**: Thermal quantities from Stage 5 thermal solver")
    lines.append("- **FLOW_SIMULATED**: Flow quantities from Stage 4 flow solver")
    lines.append("- **GEOMETRIC**: Geometric quantities from Stage 3 geometry")
    lines.append("")

    return "\n".join(lines)
