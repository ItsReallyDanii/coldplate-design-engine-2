"""
Fair comparison of Stage 4 simulation results across candidates.

Ensures matched conditions and honest relative ranking.
"""

import math
from typing import Any, Dict, List, Optional

import numpy as np

from common.provenance import get_git_sha


def is_finite_number(val: Any) -> bool:
    """Return True iff val is a real number (not bool) and math.isfinite."""
    if isinstance(val, (bool, np.bool_)):
        return False
    if isinstance(val, (int, float, np.integer, np.floating)):
        return math.isfinite(float(val))
    return False


def _coerce_float(val: Any) -> Optional[float]:
    """Coerce a value to float, returning None if missing and NaN for bool/non-numeric."""
    if val is None:
        return None
    if isinstance(val, (bool, np.bool_)):
        return float("nan")
    try:
        return float(val)
    except (TypeError, ValueError):
        return float("nan")


# Locked matched-power and two-regime screening defaults
DEFAULT_TARGET_PUMPING_POWER_W = 0.15
DEFAULT_PUMPING_POWER_TOLERANCE = 0.02  # 2% tolerance on P_pump = dP * Q
DEFAULT_MAX_PRESSURE_DROP_PA = 30000.0  # 30 kPa common dP_max ceiling
DEFAULT_MIN_FLOW_RATE_LPM = 2.0  # Rejects flow-starved serpentines (1.67 / 1.28 LPM)
DEFAULT_MIN_WETTED_AREA_CM2 = 8.75  # Rejects sparse pin-fins (<= 8.75 cm^2)

EVIDENCE_TIER_DARCY = "EXPLORATORY_DARCY"
EVIDENCE_TIER_HEURISTIC = "EXPLORATORY_HEURISTIC"
EVIDENCE_TIER_CHT = "CALIBRATED_NAVIER_STOKES_CHT"
EVIDENCE_TIER_SYNTHETIC_FIXTURE = "SYNTHETIC_TEST_FIXTURE"

LOCKED_PHYSICAL_ENVELOPE: Dict[str, Any] = {
    "size_mm": (20.0, 20.0, 4.0),
    "k_solid_w_m_k": 385.0,
    "fluid": "water",
    "inlet_temperature_c": 25.0,
    "total_heat_load_w": 100.0,
    "target_pumping_power_w": DEFAULT_TARGET_PUMPING_POWER_W,
    "max_pressure_drop_pa": DEFAULT_MAX_PRESSURE_DROP_PA,
    "pumping_power_tolerance": DEFAULT_PUMPING_POWER_TOLERANCE,
}


def compute_pumping_power_w(
    pressure_drop_pa: float,
    flow_rate_m3_s: Optional[float] = None,
    flow_rate_lpm: Optional[float] = None,
) -> float:
    """
    Compute hydraulic pumping power P_pump = dP * Q in Watts.

    Args:
        pressure_drop_pa: Pressure drop across the cold plate (Pa)
        flow_rate_m3_s: Volumetric flow rate in m^3/s (optional if flow_rate_lpm given)
        flow_rate_lpm: Volumetric flow rate in L/min (optional if flow_rate_m3_s given)

    Returns:
        Pumping power in Watts (J/s)
    """
    if flow_rate_m3_s is None:
        if flow_rate_lpm is None:
            raise ValueError("Either flow_rate_m3_s or flow_rate_lpm must be provided")
        flow_rate_m3_s = float(flow_rate_lpm) / 60000.0
    return float(pressure_drop_pa) * float(flow_rate_m3_s)


def _extract_hydraulic_record(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Normalize hydraulic and geometric fields from either a nested Stage 4 result
    dictionary or a flat benchmark candidate record.
    """
    candidate_id = (
        result.get("candidate_id")
        or result.get("id")
        or result.get("name")
        or "unknown"
    )
    metrics = result.get("metrics", {})
    sim_q = metrics.get("simulated_quantities", {})
    flow_q = metrics.get("flow_simulated_quantities", {})
    geom_q = metrics.get("geometric_quantities", {})

    # Pressure drop (Pa)
    dp_pa = result.get("pressure_drop_pa", result.get("dP_pa"))
    if dp_pa is None:
        dp_pa = sim_q.get("pressure_drop", {}).get("pressure_drop_pa")
    if dp_pa is None:
        dp_pa = flow_q.get("pressure_drop", {}).get("pressure_drop_pa")
    dp_pa_f = _coerce_float(dp_pa)

    # Flow rate (m^3/s and LPM)
    q_m3_s = result.get("flow_rate_m3_s", result.get("Q_m3_s"))
    q_lpm = result.get("flow_rate_lpm", result.get("Q_lpm"))
    if q_m3_s is None:
        q_m3_s = sim_q.get("flow_rate", {}).get("flow_rate_m3_s")
    if q_m3_s is None:
        q_m3_s = flow_q.get("flow_rate", {}).get("flow_rate_m3_s")
    if q_lpm is None:
        q_lpm = sim_q.get("flow_rate", {}).get("flow_rate_lpm")
    if q_lpm is None:
        q_lpm = flow_q.get("flow_rate", {}).get("flow_rate_lpm")

    q_m3_s_f = _coerce_float(q_m3_s)
    q_lpm_f = _coerce_float(q_lpm)
    if q_m3_s_f is None and q_lpm_f is not None:
        q_m3_s_f = q_lpm_f / 60000.0
    elif q_lpm_f is None and q_m3_s_f is not None:
        q_lpm_f = q_m3_s_f * 60000.0

    # Wetted area (cm^2)
    wetted_area_cm2 = result.get("wetted_area_cm2")
    if wetted_area_cm2 is None:
        wetted_area_cm2 = geom_q.get("wetted_area_cm2")
    wetted_area_f = _coerce_float(wetted_area_cm2)

    # Pumping power (W): preserve explicitly supplied non-finite pumping_power_w
    raw_p_pump_w = result.get("pumping_power_w")
    if raw_p_pump_w is None:
        pp_sim = sim_q.get("pumping_power")
        if isinstance(pp_sim, dict):
            raw_p_pump_w = pp_sim.get("pumping_power_w")
    if raw_p_pump_w is None:
        pp_flow = flow_q.get("pumping_power")
        if isinstance(pp_flow, dict):
            raw_p_pump_w = pp_flow.get("pumping_power_w")
    raw_p_pump_f = _coerce_float(raw_p_pump_w)

    p_pump_w: Optional[float] = None
    if raw_p_pump_f is not None and not is_finite_number(raw_p_pump_f):
        p_pump_w = raw_p_pump_f
    elif dp_pa_f is not None and q_m3_s_f is not None:
        p_pump_w = compute_pumping_power_w(dp_pa_f, flow_rate_m3_s=q_m3_s_f)
    elif raw_p_pump_f is not None:
        p_pump_w = raw_p_pump_f

    evidence_tier = (
        result.get("evidence_tier")
        or metrics.get("evidence_tier")
        or EVIDENCE_TIER_DARCY
    )

    return {
        "candidate_id": candidate_id,
        "family": result.get("family", "unknown"),
        "pressure_drop_pa": dp_pa_f,
        "flow_rate_m3_s": q_m3_s_f,
        "flow_rate_lpm": q_lpm_f,
        "pumping_power_w": p_pump_w,
        "wetted_area_cm2": wetted_area_f,
        "evidence_tier": evidence_tier,
    }


def verify_matched_pumping_power(
    results: List[Dict[str, Any]],
    target_pumping_power_w: float = DEFAULT_TARGET_PUMPING_POWER_W,
    tolerance: float = DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = DEFAULT_MAX_PRESSURE_DROP_PA,
) -> Dict[str, Any]:
    """
    Verify that all candidates operate at matched pumping power
    (P_pump = dP * Q within `tolerance`) under a common `dP_max` ceiling.

    Args:
        results: List of Stage 4 or benchmark candidate dictionaries
        target_pumping_power_w: Target pumping power in Watts (default 0.15 W)
        tolerance: Fractional tolerance on pumping power (default 0.02 = 2%)
        max_pressure_drop_pa: Common pressure-drop ceiling in Pa (default 30000 Pa)

    Returns:
        Dictionary with per-candidate checks, max error, and PASS/FAIL status
    """
    per_candidate: List[Dict[str, Any]] = []
    violations: List[str] = []
    max_rel_error = 0.0

    for raw in results:
        rec = _extract_hydraulic_record(raw)
        cid = rec["candidate_id"]
        dp_pa = rec["pressure_drop_pa"]
        q_lpm = rec["flow_rate_lpm"]
        p_pump_w = rec["pumping_power_w"]

        cand_violations: List[str] = []
        rel_error: Optional[float] = None

        if p_pump_w is None or dp_pa is None or q_lpm is None:
            cand_violations.append("missing_hydraulic_quantities")
        elif not (
            is_finite_number(dp_pa)
            and is_finite_number(q_lpm)
            and is_finite_number(p_pump_w)
        ):
            non_finite_fields = [
                name
                for name, val in (
                    ("pressure_drop_pa", dp_pa),
                    ("flow_rate_lpm", q_lpm),
                    ("pumping_power_w", p_pump_w),
                )
                if not is_finite_number(val)
            ]
            cand_violations.append(
                f"non_finite_hydraulic_quantities ({', '.join(non_finite_fields)})"
            )
        else:
            rel_error = abs(p_pump_w - target_pumping_power_w) / max(
                target_pumping_power_w, 1e-12
            )
            if not is_finite_number(rel_error):
                cand_violations.append("non_finite_pumping_power_rel_error")
            else:
                max_rel_error = max(max_rel_error, rel_error)
                if not (is_finite_number(tolerance) and rel_error <= tolerance):
                    cand_violations.append(
                        f"pumping_power_out_of_tolerance ({p_pump_w:.4f} W vs {target_pumping_power_w:.4f} W, err={rel_error * 100:.2f}%)"
                    )
            if not (
                is_finite_number(max_pressure_drop_pa) and dp_pa <= max_pressure_drop_pa
            ):
                cand_violations.append(
                    f"exceeds_dp_max ({dp_pa:.2f} Pa > {max_pressure_drop_pa:.2f} Pa)"
                )

        if cand_violations:
            violations.append(f"{cid}: " + "; ".join(cand_violations))

        per_candidate.append(
            {
                "candidate_id": cid,
                "pressure_drop_pa": dp_pa,
                "flow_rate_lpm": q_lpm,
                "pumping_power_w": p_pump_w,
                "pumping_power_rel_error": rel_error,
                "within_power_tolerance": (
                    is_finite_number(rel_error)
                    and is_finite_number(tolerance)
                    and (rel_error <= tolerance)
                ),
                "within_dp_ceiling": (
                    is_finite_number(dp_pa)
                    and is_finite_number(max_pressure_drop_pa)
                    and (dp_pa <= max_pressure_drop_pa)
                ),
                "passed": len(cand_violations) == 0,
                "violations": cand_violations,
            }
        )

    matched = len(violations) == 0
    return {
        "matched": matched,
        "verification": "PASS" if matched else "FAIL",
        "target_pumping_power_w": target_pumping_power_w,
        "pumping_power_tolerance": tolerance,
        "max_pressure_drop_pa": max_pressure_drop_pa,
        "max_observed_power_rel_error": max_rel_error,
        "violations": violations,
        "per_candidate": per_candidate,
    }


def evaluate_two_regime_hydraulic_screen(
    results: List[Dict[str, Any]],
    target_pumping_power_w: float = DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = DEFAULT_MAX_PRESSURE_DROP_PA,
    min_flow_rate_lpm: float = DEFAULT_MIN_FLOW_RATE_LPM,
    min_wetted_area_cm2: float = DEFAULT_MIN_WETTED_AREA_CM2,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Apply the two-regime hydraulic-capacity and wetted-area screening rule at
    matched pumping power under a common dP_max ceiling.

    Screening guards:
    1. Matched pumping power: |dP * Q - P_target| / P_target <= tolerance (2%)
    2. Pressure-drop ceiling: dP <= dP_max (30 kPa)
    3. Hydraulic-capacity / flow-starvation guard: Q >= min_flow_rate_lpm (2.0 LPM)
       -> automatically rejects high-resistance serpentines (1.67 LPM, 1.28 LPM)
    4. Wetted-area guard: wetted_area_cm2 > min_wetted_area_cm2 (8.75 cm^2)
       -> automatically rejects sparse pin-fins (<= 8.75 cm^2)

    Args:
        results: List of Stage 4 or benchmark candidate dictionaries
        target_pumping_power_w: Target pumping power in Watts (default 0.15 W)
        pumping_power_tolerance: Fractional tolerance (default 0.02)
        max_pressure_drop_pa: Common dP_max ceiling in Pa (default 30000 Pa)
        min_flow_rate_lpm: Minimum acceptable coolant flow rate in LPM (default 2.0)
        min_wetted_area_cm2: Wetted-area rejection threshold in cm^2 (<= fails; default 8.75)
        command: Optional CLI command string recorded for provenance
        commit: Optional git commit SHA recorded for provenance

    Returns:
        Structured two-regime hydraulic screening report dictionary
    """
    evidence_tiers = sorted(
        {_extract_hydraulic_record(r)["evidence_tier"] for r in results}
    )
    if len(evidence_tiers) > 1:
        raise ValueError(
            f"Mixed evidence tiers are forbidden in a single screening batch: {evidence_tiers}"
        )
    evidence_tier = evidence_tiers[0] if evidence_tiers else EVIDENCE_TIER_DARCY

    power_check = verify_matched_pumping_power(
        results,
        target_pumping_power_w=target_pumping_power_w,
        tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
    )

    surviving: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    has_non_finite = False

    for raw in results:
        rec = _extract_hydraulic_record(raw)
        reasons: List[str] = []

        dp_pa = rec["pressure_drop_pa"]
        q_lpm = rec["flow_rate_lpm"]
        p_pump_w = rec["pumping_power_w"]
        wetted = rec["wetted_area_cm2"]

        if dp_pa is None or q_lpm is None or p_pump_w is None:
            reasons.append("missing_hydraulic_quantities")
        elif not (
            is_finite_number(dp_pa)
            and is_finite_number(q_lpm)
            and is_finite_number(p_pump_w)
        ):
            reasons.append("non_finite_hydraulic_quantities")
            has_non_finite = True
        else:
            rel_err = abs(p_pump_w - target_pumping_power_w) / max(
                target_pumping_power_w, 1e-12
            )
            if not (
                is_finite_number(rel_err)
                and is_finite_number(pumping_power_tolerance)
                and rel_err <= pumping_power_tolerance
            ):
                reasons.append("pumping_power_mismatch")
            if not (
                is_finite_number(max_pressure_drop_pa) and dp_pa <= max_pressure_drop_pa
            ):
                reasons.append("exceeds_dp_max")
            if not (is_finite_number(min_flow_rate_lpm) and q_lpm >= min_flow_rate_lpm):
                reasons.append("flow_starvation")

        if wetted is None:
            reasons.append("missing_wetted_area")
        elif not is_finite_number(wetted):
            reasons.append("non_finite_wetted_area")
            has_non_finite = True
        elif not (
            is_finite_number(min_wetted_area_cm2) and wetted > min_wetted_area_cm2
        ):
            reasons.append("low_wetted_area")

        entry = {
            **rec,
            "passed_hydraulic_screen": len(reasons) == 0,
            "rejection_reasons": reasons,
        }
        if len(reasons) == 0:
            surviving.append(entry)
        else:
            rejected.append(entry)

    # Sort surviving candidates by flow rate descending (higher hydraulic capacity first)
    surviving.sort(
        key=lambda x: (
            -(
                x["flow_rate_lpm"]
                if is_finite_number(x["flow_rate_lpm"])
                else float("-inf")
            )
        )
    )

    return {
        "commit": commit or get_git_sha(),
        "command": command or "stage4_sim.compare.evaluate_two_regime_hydraulic_screen",
        "evidence_tier": evidence_tier,
        "thresholds": {
            "target_pumping_power_w": target_pumping_power_w,
            "pumping_power_tolerance": pumping_power_tolerance,
            "max_pressure_drop_pa": max_pressure_drop_pa,
            "min_flow_rate_lpm": min_flow_rate_lpm,
            "min_wetted_area_cm2": min_wetted_area_cm2,
        },
        "matched_pumping_power": power_check,
        "n_total": len(results),
        "n_surviving": len(surviving),
        "n_rejected": len(rejected),
        "surviving_candidates": surviving,
        "rejected_candidates": rejected,
        "verdict": "PASS"
        if len(surviving) > 0 and power_check["matched"] and not has_non_finite
        else "FAIL",
    }


def _extract_pumping_power_w(result: Dict[str, Any]) -> float:
    """Extract hydraulic pumping power (W) from a Stage 4 result dictionary."""
    sim_q = result.get("metrics", {}).get("simulated_quantities", {})
    pp_dict = sim_q.get("pumping_power")
    if isinstance(pp_dict, dict) and "pumping_power_w" in pp_dict:
        return float(pp_dict["pumping_power_w"])
    dp = sim_q.get("pressure_drop", {}).get("pressure_drop_pa")
    q = sim_q.get("flow_rate", {}).get("flow_rate_m3_s")
    if dp is not None and q is not None:
        return float(dp) * float(q)
    return float("nan")


def verify_matched_conditions(
    results: List[Dict[str, Any]], pumping_power_rel_tol: float = 0.005
) -> Dict[str, Any]:
    """
    Verify that all candidates were simulated under matched conditions.

    In ``equal_pumping_power`` mode, verifies that all candidates share the
    same target pumping power and that their simulated ``pumping_power_w``
    values match the target and each other within ``pumping_power_rel_tol``.
    In legacy ``fixed_pressure_drop`` mode, verifies identical inlet/outlet
    pressures, fluid viscosity, and voxel size.

    Args:
        results: List of simulation result dictionaries
        pumping_power_rel_tol: Relative tolerance for pumping power matching
            (default: 0.005 = 0.5%)

    Returns:
        Dictionary with verification status and any mismatches
    """
    if len(results) < 2:
        return {
            "matched": True,
            "mismatches": [],
            "verification": "PASS",
            "pumping_power_rel_tol": float(pumping_power_rel_tol),
            "note": "Less than 2 candidates, no comparison needed",
        }

    mismatches = []

    # Check boundary condition mode consistency
    modes = [
        r["boundary_conditions"].get("bc_mode", "fixed_pressure_drop") for r in results
    ]
    if not all(m == modes[0] for m in modes):
        mismatches.append("bc_mode")

    # Always check fluid viscosity and voxel size
    viscosities = [
        r["boundary_conditions"].get("fluid_viscosity_pa_s") for r in results
    ]
    if not all(v == viscosities[0] for v in viscosities):
        mismatches.append("fluid_viscosity_pa_s")

    voxel_sizes = [r["grid"]["voxel_size_mm"] for r in results]
    if not all(v == voxel_sizes[0] for v in voxel_sizes):
        mismatches.append("voxel_size_mm")

    # Extract pumping powers if available
    pumping_powers = [_extract_pumping_power_w(r) for r in results]
    has_valid_powers = all(np.isfinite(p) and p > 0 for p in pumping_powers)
    max_rel_diff = None
    if has_valid_powers:
        mean_p = float(np.mean(pumping_powers))
        max_rel_diff = float(
            (max(pumping_powers) - min(pumping_powers)) / max(mean_p, 1e-15)
        )

    max_pressure_drop_pa: Optional[float] = None
    pressure_cap_violations: List[str] = []

    if modes[0] == "equal_pumping_power":
        targets = [
            r["boundary_conditions"].get("target_pumping_power_w") for r in results
        ]
        if any(t is None or not is_finite_number(t) for t in targets) or not all(
            abs(float(t) - float(targets[0]))
            <= pumping_power_rel_tol * max(abs(float(targets[0])), 1e-15)
            for t in targets
        ):
            mismatches.append("target_pumping_power_w")
        else:
            target_p = float(targets[0])
            if not has_valid_powers:
                mismatches.append("pumping_power_w")
            else:
                within_target = all(
                    abs(p - target_p) / max(abs(target_p), 1e-15)
                    <= pumping_power_rel_tol
                    for p in pumping_powers
                )
                within_spread = (max_rel_diff is not None) and (
                    max_rel_diff <= pumping_power_rel_tol
                )
                if not (within_target and within_spread):
                    mismatches.append("pumping_power_w")

        # Check max_pressure_drop_pa consistency across candidates
        max_dps = [
            r["boundary_conditions"].get("max_pressure_drop_pa") for r in results
        ]
        if any(m is None for m in max_dps):
            if not all(m is None for m in max_dps):
                mismatches.append("max_pressure_drop_pa")
        else:
            first_cap = float(max_dps[0])
            if not all(
                abs(float(m) - first_cap) <= 1e-9 * max(abs(first_cap), 1.0)
                for m in max_dps
            ):
                mismatches.append("max_pressure_drop_pa")
            else:
                max_pressure_drop_pa = first_cap

        # Flag any candidate that exceeds its configured max_pressure_drop_pa ceiling
        for idx, r in enumerate(results):
            cid = r.get("candidate_id", f"candidate_{idx}")
            cap_val = r["boundary_conditions"].get("max_pressure_drop_pa")
            scaling = r.get("simulation_result", {}).get("pumping_power_scaling", {})
            sim_dp = (
                r.get("metrics", {})
                .get("simulated_quantities", {})
                .get("pressure_drop", {})
                .get("pressure_drop_pa")
            )
            if sim_dp is None:
                sim_dp = scaling.get("scaled_pressure_drop_pa")

            exceeds_cap = bool(scaling.get("exceeds_max_pressure_drop", False))
            if (
                cap_val is not None
                and sim_dp is not None
                and float(sim_dp) > float(cap_val)
            ):
                exceeds_cap = True
            if exceeds_cap:
                pressure_cap_violations.append(cid)

        if pressure_cap_violations:
            mismatches.append("exceeds_max_pressure_drop")
    else:
        # Legacy fixed-pressure-drop mode
        for key in ("inlet_pressure_pa", "outlet_pressure_pa"):
            values = [r["boundary_conditions"].get(key) for r in results]
            if not all(v == values[0] for v in values):
                mismatches.append(key)

    return {
        "matched": len(mismatches) == 0,
        "mismatches": mismatches,
        "verification": "PASS" if len(mismatches) == 0 else "FAIL",
        "bc_mode": modes[0],
        "pumping_power_rel_tol": float(pumping_power_rel_tol),
        "pumping_power_w_values": [
            float(p) if np.isfinite(p) else None for p in pumping_powers
        ],
        "pumping_power_max_rel_diff": max_rel_diff,
        "max_pressure_drop_pa": max_pressure_drop_pa,
        "pressure_cap_violations": pressure_cap_violations,
    }


def compute_comparison_metrics(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compute comparison metrics across all candidates.

    Args:
        results: List of simulation result dictionaries

    Returns:
        Dictionary with comparison results
    """
    # Extract key metrics
    candidate_ids = [r["candidate_id"] for r in results]
    pressure_drops = [
        r["metrics"]["simulated_quantities"]["pressure_drop"]["pressure_drop_pa"]
        for r in results
    ]
    flow_rates = [
        r["metrics"]["simulated_quantities"]["flow_rate"]["flow_rate_m3_s"]
        for r in results
    ]
    hydraulic_resistances = [
        r["metrics"]["simulated_quantities"]["hydraulic_resistance"][
            "hydraulic_resistance_pa_s_m3"
        ]
        for r in results
    ]
    pumping_powers = [_extract_pumping_power_w(r) for r in results]
    porosities = [r["metrics"]["geometric_quantities"]["porosity"] for r in results]

    # Rankings (lower pressure drop is better)
    pressure_drop_ranking = np.argsort(pressure_drops).tolist()
    flow_rate_ranking = np.argsort(flow_rates)[::-1].tolist()  # Higher flow is better
    resistance_ranking = np.argsort(
        hydraulic_resistances
    ).tolist()  # Lower resistance is better

    return {
        "n_candidates": len(results),
        "candidate_ids": candidate_ids,
        "pressure_drop_pa": {
            "values": pressure_drops,
            "ranking": pressure_drop_ranking,
            "best_candidate": candidate_ids[pressure_drop_ranking[0]],
            "best_value": pressure_drops[pressure_drop_ranking[0]],
            "worst_value": pressure_drops[pressure_drop_ranking[-1]],
            "mean": float(np.mean(pressure_drops)),
            "std": float(np.std(pressure_drops)),
            "label": "SIMULATED",
        },
        "flow_rate_m3_s": {
            "values": flow_rates,
            "ranking": flow_rate_ranking,
            "best_candidate": candidate_ids[flow_rate_ranking[0]],
            "best_value": flow_rates[flow_rate_ranking[0]],
            "worst_value": flow_rates[flow_rate_ranking[-1]],
            "mean": float(np.mean(flow_rates)),
            "std": float(np.std(flow_rates)),
            "label": "SIMULATED",
        },
        "hydraulic_resistance_pa_s_m3": {
            "values": hydraulic_resistances,
            "ranking": resistance_ranking,
            "best_candidate": candidate_ids[resistance_ranking[0]],
            "best_value": hydraulic_resistances[resistance_ranking[0]],
            "worst_value": hydraulic_resistances[resistance_ranking[-1]],
            "mean": float(np.mean(hydraulic_resistances)),
            "std": float(np.std(hydraulic_resistances)),
            "label": "SIMULATED",
        },
        "pumping_power_w": {
            "values": pumping_powers,
            "min_value": float(np.min(pumping_powers)),
            "max_value": float(np.max(pumping_powers)),
            "mean": float(np.mean(pumping_powers)),
            "std": float(np.std(pumping_powers)),
            "label": "SIMULATED",
        },
        "porosity": {
            "values": porosities,
            "mean": float(np.mean(porosities)),
            "std": float(np.std(porosities)),
            "label": "GEOMETRIC",
        },
    }


def generate_comparison_summary(
    results: List[Dict[str, Any]],
    comparison_metrics: Dict[str, Any],
    matched_conditions: Dict[str, Any],
) -> str:
    """
    Generate human-readable comparison summary.

    Args:
        results: List of simulation result dictionaries
        comparison_metrics: Output from compute_comparison_metrics
        matched_conditions: Output from verify_matched_conditions

    Returns:
        Markdown-formatted summary string
    """
    lines = ["# Stage 4 Simulation Comparison", ""]

    # Matched conditions check
    lines.append("## Matched Conditions Verification")
    if matched_conditions["matched"]:
        lines.append("✓ All candidates simulated under matched conditions")
    else:
        lines.append(
            "✗ MISMATCH DETECTED: " + ", ".join(matched_conditions["mismatches"])
        )
    lines.append("")

    # Number of candidates
    lines.append(f"## Candidates Compared: {comparison_metrics['n_candidates']}")
    lines.append("")
    for cid in comparison_metrics["candidate_ids"]:
        lines.append(f"- {cid}")
    lines.append("")

    # Pressure drop comparison
    lines.append("## Pressure Drop (SIMULATED)")
    pd = comparison_metrics["pressure_drop_pa"]
    lines.append(f"- Best: {pd['best_candidate']} = {pd['best_value']:.2f} Pa")
    lines.append(f"- Worst: {pd['worst_value']:.2f} Pa")
    lines.append(f"- Mean: {pd['mean']:.2f} Pa")
    lines.append(f"- Std: {pd['std']:.2f} Pa")
    lines.append("")

    # Flow rate comparison
    lines.append("## Flow Rate (SIMULATED)")
    fr = comparison_metrics["flow_rate_m3_s"]
    lines.append(f"- Best: {fr['best_candidate']} = {fr['best_value'] * 1e6:.4f} mL/s")
    lines.append(f"- Worst: {fr['worst_value'] * 1e6:.4f} mL/s")
    lines.append(f"- Mean: {fr['mean'] * 1e6:.4f} mL/s")
    lines.append(f"- Std: {fr['std'] * 1e6:.4f} mL/s")
    lines.append("")

    # Hydraulic resistance comparison
    lines.append("## Hydraulic Resistance (SIMULATED)")
    hr = comparison_metrics["hydraulic_resistance_pa_s_m3"]
    lines.append(f"- Best: {hr['best_candidate']} = {hr['best_value']:.2e} Pa·s/m³")
    lines.append(f"- Worst: {hr['worst_value']:.2e} Pa·s/m³")
    lines.append(f"- Mean: {hr['mean']:.2e} Pa·s/m³")
    lines.append(f"- Std: {hr['std']:.2e} Pa·s/m³")
    lines.append("")

    # Hydraulic pumping power comparison
    if "pumping_power_w" in comparison_metrics:
        pp = comparison_metrics["pumping_power_w"]
        lines.append("## Hydraulic Pumping Power (SIMULATED)")
        lines.append(f"- Min: {pp['min_value']:.6f} W")
        lines.append(f"- Max: {pp['max_value']:.6f} W")
        lines.append(f"- Mean: {pp['mean']:.6f} W")
        lines.append(f"- Std: {pp['std']:.6f} W")
        lines.append("")

    # Porosity (geometric)
    lines.append("## Porosity (GEOMETRIC)")
    por = comparison_metrics["porosity"]
    lines.append(f"- Mean: {por['mean']:.3f}")
    lines.append(f"- Std: {por['std']:.3f}")
    lines.append("")

    # Labels reminder
    lines.append("## Quantity Labels")
    lines.append("- **SIMULATED**: Computed from actual flow solver")
    lines.append("- **GEOMETRIC**: Derived from geometry only")
    lines.append("- **NOT COMPUTED**: Thermal simulation not yet implemented")
    lines.append("")

    return "\n".join(lines)
