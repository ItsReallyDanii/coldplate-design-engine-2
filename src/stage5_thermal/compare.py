"""
Comparison framework for Stage 5 thermal validation.

Compares candidates under matched thermal boundary conditions.
"""

import subprocess
import numpy as np
from typing import Dict, List, Any, Optional, Tuple

from stage4_sim import compare as stage4_compare
from . import load_cases

# Strictly separated evidence tiers
EVIDENCE_TIER_DARCY = "EXPLORATORY_DARCY"
EVIDENCE_TIER_HEURISTIC = "EXPLORATORY_HEURISTIC"
EVIDENCE_TIER_CHT = "CALIBRATED_NAVIER_STOKES_CHT"
EVIDENCE_TIER_SYNTHETIC_FIXTURE = "SYNTHETIC_TEST_FIXTURE"

# Two-regime selection rule & CHT gate constants
DEFAULT_REFERENCE_CANDIDATE = "straight_ch_12_d50"
DEFAULT_DARCY_CHT_GATE_MARGIN_K = 5.0  # Candidates beating reference by < 5 K require CHT gate
DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT = 3.0
DOWNSTREAM_STRIP_MAP = "unseen_downstream_strip"


def _get_git_commit() -> str:
    """Return current git HEAD SHA or 'unknown' if unavailable."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception:
        pass
    return "unknown"


def verify_constant_benchmark_envelope(
    results: List[Dict[str, Any]],
    expected_conditions: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Verify that every candidate holds physical size (20 mm x 20 mm x 4 mm),
    materials (k_solid = 385 W/m-K, water at T_inlet = 25 C), total heat load
    (100 W), and pumping power (0.15 W) constant across families.
    """
    expected = dict(expected_conditions or load_cases.LOCKED_BENCHMARK_CONDITIONS)
    mismatches: List[str] = []

    for r in results:
        cid = r.get("candidate_id", "unknown")
        cond = r.get("conditions", {})
        if not cond:
            continue

        size = tuple(cond.get("size_mm", expected["size_mm"]))
        if size != tuple(expected["size_mm"]):
            mismatches.append(f"{cid}: size_mm={size} != {tuple(expected['size_mm'])}")

        for key in ("k_solid_w_m_k", "inlet_temperature_c", "total_heat_load_w", "pumping_power_w"):
            if key in cond and cond[key] is not None:
                val = float(cond[key])
                ref = float(expected[key])
                if abs(val - ref) / max(abs(ref), 1e-12) > 0.02:
                    mismatches.append(f"{cid}: {key}={val} != {ref}")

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
    reference_candidate_id: str = DEFAULT_REFERENCE_CANDIDATE,
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    min_flow_rate_lpm: float = stage4_compare.DEFAULT_MIN_FLOW_RATE_LPM,
    min_wetted_area_cm2: float = stage4_compare.DEFAULT_MIN_WETTED_AREA_CM2,
    min_darcy_margin_k: float = DEFAULT_DARCY_CHT_GATE_MARGIN_K,
    max_cht_grid_error_pct: float = DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
    required_maps: Tuple[str, ...] = load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluate fixed cold plate candidates using the two-regime wetted-area and
    flow-capacity screening rule with a mandatory matched-power CHT CFD gate.

    Rules enforced:
    1. Strictly separates exploratory Darcy screening results from calibrated
       Navier-Stokes CHT CFD results (mixed-tier batches raise ValueError).
    2. Verifies constant physical/operating envelope (20x20x4 mm, Cu 385 W/m-K,
       water at 25 C, 100 W heat load) and matched pumping power
       (P_pump = dP * Q within 2% of 0.15 W) under dP_max = 30 kPa.
    3. Rejects candidates violating hydraulic capacity (Q < 2.0 LPM, e.g.
       serpentine_3p at 1.67 LPM and serpentine_4p at 1.28 LPM) or wetted area
       (wetted_area_cm2 <= 8.75 cm^2, e.g. sparse pin-fins).
    4. Evaluates all six locked unseen shifting heat maps without hiding
       per-map regressions inside an average, computing W(reference) - W(candidate)
       in kelvin, per-map deltas, and worst-map regression.
    5. Routes any candidate that beats `straight_ch_12_d50` by < 5 K in Darcy
       screening OR exhibits any regression on `unseen_downstream_strip` through
       a mandatory matched-power Navier-Stokes CHT CFD verification gate before
       manufacturing approval.

    Returns:
        Structured decision summary dictionary.
    """
    if not results:
        raise ValueError("At least one candidate result is required for two-regime selection")

    # Enforce strict evidence-tier separation
    tiers = sorted({r.get("evidence_tier", EVIDENCE_TIER_DARCY) for r in results})
    if len(tiers) > 1:
        raise ValueError(
            f"Cannot mix evidence tiers in one evaluation: {tiers}"
        )
    evidence_tier = tiers[0]

    # Verify constant envelope and Stage 4 two-regime hydraulic/wetted-area guards
    envelope_check = verify_constant_benchmark_envelope(results)
    hydraulic_screen = stage4_compare.evaluate_two_regime_hydraulic_screen(
        results,
        target_pumping_power_w=target_pumping_power_w,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        min_flow_rate_lpm=min_flow_rate_lpm,
        min_wetted_area_cm2=min_wetted_area_cm2,
        command=command,
        commit=commit,
    )

    # Index raw candidates by ID
    by_id = {r["candidate_id"]: r for r in results}
    surviving_ids = [c["candidate_id"] for c in hydraulic_screen["surviving_candidates"]]

    rejected_records = []
    for rej in hydraulic_screen["rejected_candidates"]:
        raw = by_id[rej["candidate_id"]]
        per_map = load_cases.extract_per_map_temperatures(raw, required_maps=required_maps)
        w_unseen = float(raw.get("W_unseen_k", max(per_map.values())))
        rejected_records.append({
            "candidate_id": rej["candidate_id"],
            "family": raw.get("family", "unknown"),
            "W_unseen_k": w_unseen,
            "pressure_drop_pa": rej["pressure_drop_pa"],
            "flow_rate_lpm": rej["flow_rate_lpm"],
            "pumping_power_w": rej["pumping_power_w"],
            "wetted_area_cm2": rej["wetted_area_cm2"],
            "rejection_reasons": list(rej["rejection_reasons"]),
            "evidence_tier": evidence_tier,
        })

    if reference_candidate_id not in by_id:
        raise ValueError(
            f"Reference candidate '{reference_candidate_id}' not found in candidate results"
        )

    ref_raw = by_id[reference_candidate_id]
    ref_per_map = load_cases.extract_per_map_temperatures(ref_raw, required_maps=required_maps)
    ref_w_unseen = float(ref_raw.get("W_unseen_k", max(ref_per_map.values())))

    finalist_comparisons: List[Dict[str, Any]] = []
    global_worst_regression_k = 0.0
    global_worst_counterexample: Dict[str, Any] = {
        "candidate_id": reference_candidate_id,
        "map_name": None,
        "delta_k": 0.0,
    }

    for cid in surviving_ids:
        raw = by_id[cid]
        hyd = stage4_compare._extract_hydraulic_record(raw)
        per_map = load_cases.extract_per_map_temperatures(raw, required_maps=required_maps)
        w_unseen = float(raw.get("W_unseen_k", max(per_map.values())))

        # Positive delta means candidate is cooler (better) than reference
        margin_vs_ref_k = round(ref_w_unseen - w_unseen, 4)
        per_map_deltas_k = {
            m: round(ref_per_map[m] - per_map[m], 4) for m in required_maps
        }

        worst_map = min(per_map_deltas_k, key=lambda m: per_map_deltas_k[m])
        worst_delta_k = per_map_deltas_k[worst_map]
        best_map = max(per_map_deltas_k, key=lambda m: per_map_deltas_k[m])
        best_delta_k = per_map_deltas_k[best_map]
        downstream_delta_k = per_map_deltas_k.get(DOWNSTREAM_STRIP_MAP, 0.0)

        if cid != reference_candidate_id and worst_delta_k < global_worst_regression_k:
            global_worst_regression_k = worst_delta_k
            global_worst_counterexample = {
                "candidate_id": cid,
                "map_name": worst_map,
                "delta_k": worst_delta_k,
                "candidate_temp_k": per_map[worst_map],
                "reference_temp_k": ref_per_map[worst_map],
            }

        is_reference = (cid == reference_candidate_id)
        is_tpms = "tpms" in str(raw.get("family", "")).lower() or any(
            tok in cid.lower() for tok in ("diamond", "gyroid", "primitive")
        )

        # CHT CFD gate & manufacturing approval logic
        gate_reasons: List[str] = []
        grid_err_pct = raw.get("grid_independence_error_pct")
        p_err_pct = (
            abs(hyd["pumping_power_w"] - target_pumping_power_w) / target_pumping_power_w * 100.0
            if hyd["pumping_power_w"] is not None
            else None
        )

        if evidence_tier == EVIDENCE_TIER_HEURISTIC:
            # Exploratory heuristic tier: fast local sanity check only; NEVER approves manufacturing
            requires_cht_gate = not is_reference
            manufacturing_approved = False
            gate_status = "EXPLORATORY_HEURISTIC_ONLY"
            gate_reasons.append("exploratory_heuristic_tier_cannot_approve_manufacturing")
            if not is_reference and downstream_delta_k < 0.0:
                gate_reasons.append(
                    f"downstream_strip_regression ({downstream_delta_k:+.2f} K on {DOWNSTREAM_STRIP_MAP})"
                )
            if grid_err_pct is not None and float(grid_err_pct) > max_cht_grid_error_pct:
                gate_reasons.append(
                    f"grid_independence_error_exceeds_limit ({float(grid_err_pct):.2f}% > {max_cht_grid_error_pct:.2f}%)"
                )
            workload_recommendation = (
                "Exploratory heuristic sanity check only; submit converged external "
                "Navier-Stokes CHT CFD results with full provenance for manufacturing approval."
            )
        elif is_reference:
            requires_cht_gate = False
            manufacturing_approved = True
            gate_status = "REFERENCE_BASELINE_ELIGIBLE"
            workload_recommendation = (
                "Select straight_ch_12_d50 (machined fine channels) when downstream strip "
                "loads dominate or lowest fabrication cost is required."
            )
        elif evidence_tier != EVIDENCE_TIER_CHT:
            # Exploratory Darcy tier: enforce mandatory CHT gate
            if margin_vs_ref_k < min_darcy_margin_k:
                gate_reasons.append(
                    f"darcy_margin_below_5k ({margin_vs_ref_k:+.2f} K < {min_darcy_margin_k:.2f} K)"
                )
            if downstream_delta_k < 0.0:
                gate_reasons.append(
                    f"downstream_strip_regression ({downstream_delta_k:+.2f} K on {DOWNSTREAM_STRIP_MAP})"
                )
            # Never approve a TPMS design from Darcy screening alone when downstream strip regresses
            requires_cht_gate = len(gate_reasons) > 0
            manufacturing_approved = not requires_cht_gate and not (is_tpms and downstream_delta_k < 0.0)
            gate_status = (
                "ROUTED_TO_MANDATORY_CHT_GATE" if requires_cht_gate else "DARCY_ELIGIBLE"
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
            # Calibrated Navier-Stokes CHT CFD tier
            requires_cht_gate = False
            if grid_err_pct is None:
                gate_reasons.append("missing_grid_independence_error_pct")
            elif float(grid_err_pct) > max_cht_grid_error_pct:
                gate_reasons.append(
                    f"grid_independence_error_exceeds_limit ({grid_err_pct:.2f}% > {max_cht_grid_error_pct:.2f}%)"
                )
            if p_err_pct is None or (p_err_pct / 100.0) > pumping_power_tolerance:
                gate_reasons.append("pumping_power_tolerance_exceeded")

            if len(gate_reasons) > 0:
                manufacturing_approved = False
                gate_status = "CHT_GATE_FAILED"
            elif downstream_delta_k < 0.0:
                manufacturing_approved = False
                gate_status = "CHT_VERIFIED_REGIME_SPECIFIC_ONLY"
                gate_reasons.append(
                    f"confirmed_downstream_strip_regression ({downstream_delta_k:+.2f} K)"
                )
            else:
                manufacturing_approved = margin_vs_ref_k > 0.0
                gate_status = "CHT_GATE_PASSED" if manufacturing_approved else "CHT_NO_IMPROVEMENT"

            workload_recommendation = (
                "CHT-verified for edge/corner-dominated profiles; use straight_ch_12_d50 "
                "for downstream-strip workloads."
                if downstream_delta_k < 0.0
                else "CHT-verified across all six unseen maps."
            )

        finalist_comparisons.append({
            "candidate_id": cid,
            "family": raw.get("family", "unknown"),
            "is_reference": is_reference,
            "W_unseen_k": w_unseen,
            "W_reference_minus_candidate_k": margin_vs_ref_k,
            "per_map_temperatures_k": per_map,
            "per_map_deltas_k": per_map_deltas_k,
            "worst_map_regression_k": worst_delta_k,
            "worst_counterexample_map": worst_map,
            "best_map_gain_k": best_delta_k,
            "best_gain_map": best_map,
            "downstream_strip_delta_k": downstream_delta_k,
            "flow_rate_lpm": hyd["flow_rate_lpm"],
            "pressure_drop_pa": hyd["pressure_drop_pa"],
            "pumping_power_w": hyd["pumping_power_w"],
            "pumping_power_error_pct": round(p_err_pct, 4) if p_err_pct is not None else None,
            "wetted_area_cm2": hyd["wetted_area_cm2"],
            "grid_independence_error_pct": float(grid_err_pct) if grid_err_pct is not None else None,
            "evidence_tier": evidence_tier,
            "requires_cht_gate": requires_cht_gate,
            "manufacturing_approved": manufacturing_approved,
            "gate_status": gate_status,
            "gate_reasons": gate_reasons,
            "workload_recommendation": workload_recommendation,
        })

    # Rank finalists by lowest W_unseen_k (best thermal worst-case first)
    finalist_comparisons.sort(key=lambda x: x["W_unseen_k"])

    # Determine overall two-regime rule verdict
    if not envelope_check["matched"] or not hydraulic_screen["matched_pumping_power"]["matched"]:
        two_regime_verdict = "FAIL"
    elif len(finalist_comparisons) == 0:
        two_regime_verdict = "FAIL"
    elif evidence_tier == EVIDENCE_TIER_HEURISTIC:
        two_regime_verdict = "EXPLORATORY_HEURISTIC_ONLY"
    elif evidence_tier != EVIDENCE_TIER_CHT and any(f["requires_cht_gate"] for f in finalist_comparisons):
        two_regime_verdict = "PASS_SCREENING_CHT_GATE_REQUIRED"
    elif evidence_tier == EVIDENCE_TIER_CHT and any(f["gate_status"] == "CHT_GATE_FAILED" for f in finalist_comparisons):
        two_regime_verdict = "FAIL"
    else:
        two_regime_verdict = "PASS"

    return {
        "commit": commit or _get_git_commit(),
        "command": command or "stage5_thermal.compare.evaluate_two_regime_selection",
        "evidence_tier": evidence_tier,
        "reference_candidate_id": reference_candidate_id,
        "unseen_heat_maps": list(required_maps),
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
    lines.append(f"- **Verdict:** `{decision['two_regime_verdict']}`")
    lines.append(f"- **Reference Baseline:** `{decision['reference_candidate_id']}`")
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
    lines.append("### Per-Map Deltas Across All Six Locked Unseen Heat Maps (`T_ref - T_cand`, K)")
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
            lines.append(
                f"- `{f['candidate_id']}`: grid-independence error = {g_str}, "
                f"pumping-power error = {p_str}"
            )
        lines.append("")

    # Rejected candidates table
    if decision["rejected_candidates"]:
        lines.append("### Rejected Candidates (Two-Regime Screening Guards)")
        lines.append("")
        lines.append("| Candidate | Family | W_unseen (K) | Q (LPM) | dP (Pa) | Wetted Area (cm²) | Rejection Reasons |")
        lines.append("|-----------|--------|--------------|---------|---------|-------------------|-------------------|")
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
        raise ValueError("At least one of darcy_decision or cht_decision must be provided")

    if darcy_decision is not None and darcy_decision.get("evidence_tier") != EVIDENCE_TIER_DARCY:
        raise ValueError(
            f"darcy_decision must have evidence_tier={EVIDENCE_TIER_DARCY}, "
            f"got {darcy_decision.get('evidence_tier')!r}"
        )

    if cht_decision is not None and cht_decision.get("evidence_tier") != EVIDENCE_TIER_CHT:
        raise ValueError(
            f"cht_decision must have evidence_tier={EVIDENCE_TIER_CHT} to populate Section B, "
            f"got {cht_decision.get('evidence_tier')!r}"
        )

    primary = cht_decision or darcy_decision
    resolved_commit = commit or primary.get("commit") or _get_git_commit()
    resolved_command = command or primary.get("command") or "stage5_thermal.compare.generate_two_regime_decision_report"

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

    lines.extend([
        "- **Locked Operating Envelope:** `20 mm x 20 mm x 4 mm`, Copper `k_solid = 385 W/m-K`, "
        "Water `T_inlet = 25 C`, `Q_heat = 100 W`, `P_pump = 0.15 W (±2%)`, `dP_max = 30 kPa`",
        "",
        "---",
        "",
    ])

    if darcy_decision is not None:
        if darcy_decision["evidence_tier"] != EVIDENCE_TIER_DARCY:
            raise ValueError(
                f"darcy_decision must have evidence_tier={EVIDENCE_TIER_DARCY}, got {darcy_decision['evidence_tier']}"
            )
        lines.extend(_render_tier_section(darcy_decision, "Section A: Exploratory Darcy Screening Results (EXPLORATORY_DARCY)"))
        lines.extend(["---", ""])

    if cht_decision is not None:
        if cht_decision["evidence_tier"] != EVIDENCE_TIER_CHT:
            raise ValueError(
                f"cht_decision must have evidence_tier={EVIDENCE_TIER_CHT}, got {cht_decision['evidence_tier']}"
            )
        lines.extend(_render_tier_section(cht_decision, "Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)"))
    else:
        lines.extend([
            "## Section B: Calibrated Navier-Stokes CHT CFD Verification (CALIBRATED_NAVIER_STOKES_CHT)",
            "",
            "- **Status:** `NOT_EXECUTED` — Mandatory matched-power Navier-Stokes CHT CFD gate is required before manufacturing approval for any candidate beating `straight_ch_12_d50` by `< 5 K` or regressing on `unseen_downstream_strip`.",
            "",
        ])

    return "\n".join(lines)


def verify_matched_thermal_conditions(
    results: List[Dict[str, Any]]
) -> bool:
    """
    Verify all candidates use matched thermal boundary conditions.
    
    Args:
        results: List of candidate result dictionaries
        
    Returns:
        True if all conditions match
    """
    if len(results) < 2:
        return True
    
    from . import boundary_conditions
    
    # Extract BCs from first candidate
    bc_ref = results[0].get('boundary_conditions', {})
    
    # Check all others match
    for result in results[1:]:
        bc = result.get('boundary_conditions', {})
        if not boundary_conditions.verify_matched_thermal_conditions(bc_ref, bc):
            return False
    
    return True


def rank_candidates_by_thermal_performance(
    results: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """
    Rank candidates by thermal performance.
    
    Primary metric: Thermal resistance (lower is better)
    Secondary metric: Peak temperature (lower is better)
    
    Args:
        results: List of candidate result dictionaries
        
    Returns:
        Sorted list (best to worst)
    """
    def get_thermal_resistance(result):
        metrics = result.get('metrics', {})
        thermal_sim = metrics.get('thermal_simulated_quantities', {})
        R_th_dict = thermal_sim.get('thermal_resistance', {})
        return R_th_dict.get('thermal_resistance_k_w', float('inf'))
    
    def get_peak_temperature(result):
        metrics = result.get('metrics', {})
        thermal_sim = metrics.get('thermal_simulated_quantities', {})
        temp_stats = thermal_sim.get('temperature_statistics', {})
        return temp_stats.get('T_max_c', float('inf'))
    
    # Sort by thermal resistance, then by peak temperature
    sorted_results = sorted(
        results,
        key=lambda r: (get_thermal_resistance(r), get_peak_temperature(r))
    )
    
    return sorted_results


def compute_comparison_metrics(
    results: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Compute comparison metrics across candidates.
    
    Args:
        results: List of candidate result dictionaries
        
    Returns:
        Comparison metrics dictionary
    """
    if not results:
        return {}
    
    # Extract thermal resistances
    R_th_list = []
    T_max_list = []
    candidate_ids = []
    
    for result in results:
        candidate_ids.append(result['candidate_id'])
        
        metrics = result.get('metrics', {})
        thermal_sim = metrics.get('thermal_simulated_quantities', {})
        
        R_th_dict = thermal_sim.get('thermal_resistance', {})
        R_th_list.append(R_th_dict.get('thermal_resistance_k_w', float('inf')))
        
        temp_stats = thermal_sim.get('temperature_statistics', {})
        T_max_list.append(temp_stats.get('T_max_c', float('inf')))
    
    R_th_arr = np.array(R_th_list)
    T_max_arr = np.array(T_max_list)
    
    # Compute statistics
    comparison = {
        'n_candidates': len(results),
        'candidate_ids': candidate_ids,
        'thermal_resistance': {
            'values_k_w': R_th_list,
            'best_k_w': float(np.min(R_th_arr)),
            'worst_k_w': float(np.max(R_th_arr)),
            'mean_k_w': float(np.mean(R_th_arr)),
            'std_k_w': float(np.std(R_th_arr)),
            'range_k_w': float(np.max(R_th_arr) - np.min(R_th_arr)),
            'best_candidate': candidate_ids[int(np.argmin(R_th_arr))]
        },
        'peak_temperature': {
            'values_c': T_max_list,
            'lowest_c': float(np.min(T_max_arr)),
            'highest_c': float(np.max(T_max_arr)),
            'mean_c': float(np.mean(T_max_arr)),
            'std_c': float(np.std(T_max_arr)),
            'range_c': float(np.max(T_max_arr) - np.min(T_max_arr)),
            'best_candidate': candidate_ids[int(np.argmin(T_max_arr))]
        }
    }
    
    return comparison


def generate_comparison_summary(
    results: List[Dict[str, Any]],
    comparison: Dict[str, Any]
) -> str:
    """
    Generate human-readable comparison summary.
    
    Args:
        results: List of candidate result dictionaries
        comparison: Comparison metrics
        
    Returns:
        Markdown-formatted summary string
    """
    lines = []
    lines.append("# Stage 5 Thermal Validation Comparison\n")
    lines.append(f"**Candidates evaluated:** {comparison['n_candidates']}\n")
    lines.append("")
    
    # Thermal resistance summary
    R_th = comparison['thermal_resistance']
    lines.append("## Thermal Resistance (lower is better)\n")
    lines.append(f"- **Best:** {R_th['best_k_w']:.6f} K/W ({R_th['best_candidate']})")
    lines.append(f"- **Worst:** {R_th['worst_k_w']:.6f} K/W")
    lines.append(f"- **Mean:** {R_th['mean_k_w']:.6f} K/W")
    lines.append(f"- **Range:** {R_th['range_k_w']:.6f} K/W")
    lines.append("")
    
    # Peak temperature summary
    T_max = comparison['peak_temperature']
    lines.append("## Peak Temperature (lower is better)\n")
    lines.append(f"- **Lowest:** {T_max['lowest_c']:.2f} °C ({T_max['best_candidate']})")
    lines.append(f"- **Highest:** {T_max['highest_c']:.2f} °C")
    lines.append(f"- **Mean:** {T_max['mean_c']:.2f} °C")
    lines.append(f"- **Range:** {T_max['range_c']:.2f} °C")
    lines.append("")
    
    # Ranking table
    ranked = rank_candidates_by_thermal_performance(results)
    lines.append("## Thermal Performance Ranking\n")
    lines.append("| Rank | Candidate | R_th (K/W) | T_max (°C) | T_mean (°C) |")
    lines.append("|------|-----------|------------|------------|-------------|")
    
    for i, result in enumerate(ranked, 1):
        cand_id = result['candidate_id']
        metrics = result['metrics']
        thermal_sim = metrics['thermal_simulated_quantities']
        
        R_th_val = thermal_sim['thermal_resistance']['thermal_resistance_k_w']
        T_max_val = thermal_sim['temperature_statistics']['T_max_c']
        T_mean_val = thermal_sim['temperature_statistics']['T_mean_c']
        
        lines.append(f"| {i} | {cand_id} | {R_th_val:.6f} | {T_max_val:.2f} | {T_mean_val:.2f} |")
    
    lines.append("")
    lines.append("## Quantity Labeling\n")
    lines.append("- **SIMULATED**: Thermal quantities from Stage 5 thermal solver")
    lines.append("- **FLOW_SIMULATED**: Flow quantities from Stage 4 flow solver")
    lines.append("- **GEOMETRIC**: Geometric quantities from Stage 3 geometry")
    lines.append("")
    
    return "\n".join(lines)
