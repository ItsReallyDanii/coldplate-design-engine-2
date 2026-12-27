"""
Reproducible matched-power Conjugate Heat Transfer (CHT) CFD verification gate.

Compares TPMS candidates (e.g., `primitive_p4_t00`, `gyroid_p3_t00`, `diamond_p3_t00`,
`diamond_p4_t00`) against `straight_ch_20_d50` (20-channel straight microchannel
baseline) on all six locked unseen shifting heat maps under:
- Physical domain: 20 mm x 20 mm x 4 mm
- Solid material: Copper (k_solid = 385 W/m-K)
- Fluid: Water at T_inlet = 25 C (rho = 997 kg/m^3, cp = 4180 J/kg-K, mu = 0.00089 Pa-s, k = 0.607 W/m-K)
- Total heat load: 100 W
- Matched pumping power: P_pump = dP * Q = 0.15 W within 2% tolerance
- Common pressure-drop ceiling: dP_max = 30 kPa

Records two-grid (coarse vs fine) grid-independence error and pumping-power
tolerance for every candidate, and supports ingesting external OpenFOAM
`chtMultiRegionFoam` CHT outputs under the identical contract.
"""

from concurrent.futures import ProcessPoolExecutor
import contextlib
import ctypes
import os
import numpy as np
from scipy import ndimage, sparse
from scipy.sparse import linalg as splinalg
from typing import Dict, Any, Iterator, Tuple, List, Optional, Sequence, Union

from stage3_geometry.config import MIN_FEATURE_SIZE_MM
from stage4_sim import (
    boundary_conditions as stage4_bc,
    compare as stage4_compare,
    mesh_or_grid as stage4_mesh,
)
from stage5_thermal import (
    boundary_conditions as stage5_bc,
    compare as stage5_compare,
    load_cases,
)


# Locked copper + water physical properties at 25 C
_PHYSICAL_ENVELOPE = stage4_compare.LOCKED_PHYSICAL_ENVELOPE
COPPER_K_W_M_K = _PHYSICAL_ENVELOPE["k_solid_w_m_k"]
WATER_K_W_M_K = 0.607
WATER_RHO_KG_M3 = 997.0
WATER_CP_J_KG_K = 4180.0
WATER_MU_PA_S = 0.00089
INLET_TEMP_C = _PHYSICAL_ENVELOPE["inlet_temperature_c"]
DOMAIN_SIZE_MM = _PHYSICAL_ENVELOPE["size_mm"]

# Pumping-power crossover regime boundaries (W)
CHT_HIGH_POWER_BLOCK_THRESHOLD_W = 0.50

# Pre-CHT low-drag gate threshold for uniform TPMS lattices relative to straight_ch_20_d50
CHT_TPMS_MAX_DRAG_RATIO_EF = 3.0

# Prior-measured (OpenFOAM v1912 3D NS CHT) and screened quadratic drag ratios E_f
# relative to straight_ch_20_d50 for uniform TPMS lattices.
PRIOR_MEASURED_TPMS_DRAG_RATIOS: Dict[str, Dict[str, Any]] = {
    "diamond_p3_t00": {
        "E_f": 9.61,
        "source": "openfoam_v1912_cht_audit",
        "is_uniform_tpms": True,
        "notes": "Measured E_f = 9.61x vs straight_ch_20_d50 in audited OpenFOAM v1912 3D NS CHT.",
    },
    "diamond_p4_t00": {
        "E_f": 11.2,
        "source": "screened_quadratic_drag_vs_straight_ch_20_d50",
        "is_uniform_tpms": True,
        "notes": "Finer-period uniform Diamond TPMS exceeds diamond_p3_t00 drag penalty.",
    },
    "gyroid_p3_t00": {
        "E_f": 3.95,
        "source": "screened_quadratic_drag_vs_straight_ch_20_d50",
        "is_uniform_tpms": True,
        "notes": "Screened quadratic drag ratio relative to straight_ch_20_d50.",
    },
    "primitive_p4_t00": {
        "E_f": 2.15,
        "source": "screened_quadratic_drag_vs_straight_ch_20_d50",
        "is_uniform_tpms": True,
        "notes": "Lowest-drag uniform TPMS lattice; passes E_f <= 3.0 pre-CHT drag screen.",
    },
}

# Supported CHT gate candidate geometries (straight-channel baselines, finer-pitch &
# manifold-fed straight channels, and uniform TPMS families)
SUPPORTED_CHT_CANDIDATES: Tuple[str, ...] = (
    "straight_ch_10_d50",
    "straight_ch_12_d50",
    "straight_ch_16_d50",
    "straight_ch_20_d50",
    "straight_ch_24_d50",
    "straight_ch_28_d50",
    "straight_ch_32_d50",
    "manifold_straight_ch_16_d50",
    "manifold_straight_ch_20_d50",
    "manifold_straight_ch_24_d50",
    "primitive_p4_t00",
    "gyroid_p3_t00",
    "diamond_p3_t00",
    "diamond_p4_t00",
)

# Shared (E_Nu, E_f) crossover thresholds for low-power (0.03 W) and mid-power (0.15 W) regimes
_LOW_MID_POWER_CROSSOVER_THRESHOLDS: Tuple[Dict[str, Any], ...] = (
    {
        "min_E_Nu": 2.5,
        "max_E_f": 1.5,
        "label": "E_Nu >= 2.5 with E_f <= 1.5",
    },
    {
        "min_E_Nu": 3.0,
        "max_E_f": 3.0,
        "label": "E_Nu >= 3.0 with E_f <= 3.0",
    },
    {
        "min_E_Nu": 4.0,
        "max_E_f": 5.0,
        "label": "E_Nu >= 4.0 with E_f <= 5.0",
    },
)

# Regime configuration table mapping pumping-power regimes to default straight-channel
# baselines, primary finned straight-channel targets, low-drag TPMS gate (E_f <= 3.0),
# and required (E_Nu, E_f) crossover thresholds.
CHT_REGIME_CONFIGS: Dict[str, Dict[str, Any]] = {
    "low_power_003w": {
        "regime_id": "low_power_003w",
        "nominal_pumping_power_w": 0.03,
        "min_pumping_power_w": 0.03,
        "max_pumping_power_w": 0.09,
        "default_reference_candidate": "straight_ch_20_d50",
        "default_primary_candidate": "manifold_straight_ch_20_d50",
        "default_tpms_candidate": "primitive_p4_t00",
        "reference_w_unseen_k": 29.41,
        "tpms_escalation_allowed": True,
        "max_tpms_drag_ratio_ef": CHT_TPMS_MAX_DRAG_RATIO_EF,
        "crossover_policy": "ALLOW_WITH_CROSSOVER_CHECK",
        "crossover_thresholds": _LOW_MID_POWER_CROSSOVER_THRESHOLDS,
        "family_crossover_thresholds": {
            "tpms_diamond": _LOW_MID_POWER_CROSSOVER_THRESHOLDS,
            "tpms_gyroid": (_LOW_MID_POWER_CROSSOVER_THRESHOLDS[2],),
        },
        "min_flow_rate_lpm": 0.85,
        "rationale": (
            "Low-power turbulent_dw crossover regime (0.03 W) vs straight_ch_20_d50 (29.41 K): "
            "finned straight channels (straight_ch_20_d50 and manifold_straight_ch_20_d50) are "
            "primary targets; uniform TPMS lattices require E_f <= 3.0 before CHT launch. "
            "diamond_p4_t00 crosses over at all three tiers (E_Nu >= 2.5 with E_f <= 1.5, "
            "E_Nu >= 3.0 with E_f <= 3.0, and E_Nu >= 4.0 with E_f <= 5.0), whereas "
            "gyroid_p4_t00 crosses over only at E_Nu >= 4.0 with E_f <= 5.0."
        ),
    },
    "mid_power_015w": {
        "regime_id": "mid_power_015w",
        "nominal_pumping_power_w": 0.15,
        "min_pumping_power_w": 0.09,
        "max_pumping_power_w": CHT_HIGH_POWER_BLOCK_THRESHOLD_W,
        "default_reference_candidate": "straight_ch_20_d50",
        "default_primary_candidate": "manifold_straight_ch_20_d50",
        "default_tpms_candidate": "primitive_p4_t00",
        "reference_w_unseen_k": 25.58,
        "openfoam_reference_w_unseen_k": 27.444,
        "tpms_escalation_allowed": True,
        "max_tpms_drag_ratio_ef": CHT_TPMS_MAX_DRAG_RATIO_EF,
        "crossover_policy": "ALLOW_WITH_CROSSOVER_CHECK",
        "crossover_thresholds": _LOW_MID_POWER_CROSSOVER_THRESHOLDS,
        "min_flow_rate_lpm": stage4_compare.DEFAULT_MIN_FLOW_RATE_LPM,
        "rationale": (
            "Mid-power turbulent_dw crossover regime (0.15 W): finned straight channels "
            "(straight_ch_20_d50 at 25.58 K solver baseline / 27.444 K OpenFOAM G2 and "
            "manifold_straight_ch_20_d50) replace high-drag diamond_p3_t00 (E_f = 9.61x); "
            "uniform TPMS lattices require E_f <= 3.0 before CHT launch."
        ),
    },
    "high_power_050w_plus": {
        "regime_id": "high_power_050w_plus",
        "nominal_pumping_power_w": 0.50,
        "min_pumping_power_w": CHT_HIGH_POWER_BLOCK_THRESHOLD_W,
        "max_pumping_power_w": None,
        "default_reference_candidate": "straight_ch_20_d50",
        "default_primary_candidate": "manifold_straight_ch_20_d50",
        "default_tpms_candidate": "primitive_p4_t00",
        "reference_w_unseen_k": 21.35,
        "tpms_escalation_allowed": True,
        "max_tpms_drag_ratio_ef": CHT_TPMS_MAX_DRAG_RATIO_EF,
        "crossover_policy": "ALLOW_WITH_CROSSOVER_CHECK",
        "crossover_thresholds": (
            {
                "min_E_Nu": 2.5,
                "max_E_f": 1.0,
                "label": "E_Nu >= 2.5 with E_f <= 1.0",
            },
            {
                "min_E_Nu": 3.0,
                "max_E_f": 1.5,
                "label": "E_Nu >= 3.0 with E_f <= 1.5",
            },
            {
                "min_E_Nu": 4.0,
                "max_E_f": 3.0,
                "label": "E_Nu >= 4.0 with E_f <= 3.0",
            },
            {
                "min_E_Nu": 5.0,
                "max_E_f": 5.0,
                "label": "E_Nu >= 5.0 with E_f <= 5.0",
            },
        ),
        "min_flow_rate_lpm": stage4_compare.DEFAULT_MIN_FLOW_RATE_LPM,
        "rationale": (
            "High-power turbulent_dw crossover regime (P_pump >= 0.50 W): finned straight "
            "channels (straight_ch_20_d50 at 21.35 K and manifold_straight_ch_20_d50) are "
            "primary targets; uniform TPMS lattices require E_f <= 3.0 before CHT launch."
        ),
    },
}

# Primary finned straight-channel CHT evaluation targets (all meeting MIN_FEATURE_SIZE_MM >= 0.5 mm)
CHT_PRIMARY_CANDIDATES: Tuple[str, ...] = (
    "straight_ch_20_d50",
    "manifold_straight_ch_20_d50",
    "straight_ch_16_d50",
    "manifold_straight_ch_16_d50",
    "straight_ch_10_d50",
)

# Locked 2-regime 3D Navier-Stokes CHT evaluation candidates (pivoted to finned straight channels)
CHT_FALSIFICATION_CANDIDATES: Tuple[str, ...] = CHT_PRIMARY_CANDIDATES

SUPPORTED_CHT_GEOMETRIES: Tuple[str, ...] = SUPPORTED_CHT_CANDIDATES

# Strict external Navier-Stokes CHT provenance & convergence guardrails
EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL = 1e-4
EXTERNAL_CHT_MAX_ENERGY_RESIDUAL = 1e-6
EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT = 2.0
EXTERNAL_CHT_MAX_GRID_INDEPENDENCE_ERROR_PCT = stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT
# Conservative Re = 2100 lower transition threshold (below Stage 4 RE_LAMINAR_MAX = 2300.0)
# so borderline transitional runs (e.g. straight_ch_20_d50 at 0.15 W, Re = 1,941-2,197)
# trigger transitional sensitivity validation rather than bypassing it.
EXTERNAL_CHT_RE_TRANSITIONAL_MIN = 2100.0
EXTERNAL_CHT_RE_TURBULENT_MIN = stage4_mesh.RE_TURBULENT_MIN
EXTERNAL_CHT_MAX_WALL_Y_PLUS = 1.0
EXTERNAL_CHT_VALID_TURBULENCE_MODELS: Tuple[str, ...] = ("laminar", "kOmegaSST")
EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_W_K = 2.0
EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_DP_PCT = 5.0
_DISALLOWED_EXTERNAL_SOLVER_TOKENS = (
    "heuristic",
    "plug_flow",
    "darcy",
    "synthetic",
    "mock",
    "3d_coupled_advection_conduction_cht_verification",
)


def get_cht_regime_config(target_pumping_power_w: float) -> Dict[str, Any]:
    """
    Resolve the CHT pumping-power regime configuration for `target_pumping_power_w`.

    Maps:
    - P_pump >= 0.50 W -> `high_power_050w_plus` (0.50 W+ turbulent_dw crossover regime; baseline `straight_ch_20_d50`)
    - P_pump <= 0.09 W -> `low_power_003w` (0.03 W turbulent_dw crossover regime; baseline `straight_ch_20_d50`)
    - 0.09 W < P_pump < 0.50 W -> `mid_power_015w` (0.15 W turbulent_dw crossover regime; baseline `straight_ch_20_d50`)
    """
    if not stage4_compare.is_finite_number(target_pumping_power_w) or float(target_pumping_power_w) <= 0.0:
        raise ValueError(
            f"target_pumping_power_w must be a finite positive number, got {target_pumping_power_w!r}"
        )
    p = float(target_pumping_power_w)
    if p >= CHT_HIGH_POWER_BLOCK_THRESHOLD_W:
        return dict(CHT_REGIME_CONFIGS["high_power_050w_plus"])
    if p <= 0.09:
        return dict(CHT_REGIME_CONFIGS["low_power_003w"])
    return dict(CHT_REGIME_CONFIGS["mid_power_015w"])


def evaluate_crossover_threshold(
    e_nu: float,
    e_f: float,
    target_pumping_power_w: float,
    is_tpms: bool = True,
    candidate_id: Optional[str] = None,
    family: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compare measured Nusselt enhancement `E_Nu` and drag multiplier `E_f`
    against the pumping-power regime crossover threshold.
    """
    regime = get_cht_regime_config(target_pumping_power_w)
    thresholds = list(regime["crossover_thresholds"])
    family_map = regime.get("family_crossover_thresholds") or {}
    if is_tpms and family_map:
        fam_tok = str(family or "").strip().lower()
        cid_tok = str(candidate_id or "").strip().lower()
        if fam_tok in family_map:
            thresholds = list(family_map[fam_tok])
        elif "gyroid" in fam_tok or "gyroid" in cid_tok:
            if "tpms_gyroid" in family_map:
                thresholds = list(family_map["tpms_gyroid"])
        elif "diamond" in fam_tok or "diamond" in cid_tok:
            if "tpms_diamond" in family_map:
                thresholds = list(family_map["tpms_diamond"])
    required_labels = [t["label"] for t in thresholds]

    if not is_tpms:
        return {
            "regime_id": regime["regime_id"],
            "E_Nu": float(e_nu),
            "E_f": float(e_f),
            "crossover_applicable": False,
            "meets_crossover_threshold": True,
            "matched_threshold_tier": None,
            "required_thresholds": required_labels,
            "crossover_status": "REFERENCE_BASELINE",
        }

    matched_tier: Optional[str] = None
    for tier in thresholds:
        if float(e_nu) >= float(tier["min_E_Nu"]) and float(e_f) <= float(tier["max_E_f"]):
            matched_tier = str(tier["label"])
            break

    meets = matched_tier is not None
    if not regime.get("tpms_escalation_allowed", True) or not thresholds:
        status = "NO_CROSSOVER_IN_HIGH_POWER_REGIME"
    else:
        status = "CROSSOVER_THRESHOLD_MET" if meets else "BELOW_CROSSOVER_THRESHOLD"

    return {
        "regime_id": regime["regime_id"],
        "E_Nu": float(e_nu),
        "E_f": float(e_f),
        "crossover_applicable": True,
        "meets_crossover_threshold": meets,
        "matched_threshold_tier": matched_tier,
        "required_thresholds": required_labels,
        "crossover_status": status,
    }


def _resolve_candidate_drag_ratio(
    candidate_id: str,
    candidate_item: Optional[Union[str, Dict[str, Any]]] = None,
) -> Tuple[Optional[float], str]:
    """Resolve the quadratic drag ratio E_f relative to straight_ch_20_d50.

    If `candidate_item` is an external CHT payload dict containing `provenance`,
    only an explicit finite `E_f` on the record is used so schema validation
    can reject missing or invalid `E_f` fields loudly. Otherwise falls back to
    `PRIOR_MEASURED_TPMS_DRAG_RATIOS` for uniform TPMS lattices.
    """
    has_provenance = False
    if isinstance(candidate_item, dict):
        prov = candidate_item.get("provenance")
        has_provenance = isinstance(prov, dict)
        raw_ef = None
        if has_provenance and "E_f" in prov and prov["E_f"] is not None:
            raw_ef = prov["E_f"]
        elif "E_f" in candidate_item and candidate_item["E_f"] is not None:
            raw_ef = candidate_item["E_f"]
        if raw_ef is not None:
            if stage4_compare.is_finite_number(raw_ef) and float(raw_ef) > 0.0:
                return float(raw_ef), "candidate_payload"
            return None, "invalid_candidate_payload"
        if has_provenance:
            return None, "missing_in_provenance"

    prior = PRIOR_MEASURED_TPMS_DRAG_RATIOS.get(candidate_id)
    if prior is not None:
        return float(prior["E_f"]), str(prior["source"])
    return None, "unscreened"


def screen_cht_regime(
    target_pumping_power_w: float,
    candidates: Optional[Sequence[Union[str, Dict[str, Any]]]] = None,
    allow_high_power_override: bool = False,
    allow_high_drag_tpms_override: bool = False,
    max_tpms_drag_ratio_ef: float = CHT_TPMS_MAX_DRAG_RATIO_EF,
) -> Dict[str, Any]:
    """
    Pre-CHT regime and low-drag screen selecting the regime-matched straight-channel
    baseline (`straight_ch_20_d50`) and primary finned straight-channel targets, while
    blocking uniform TPMS candidates whose screened or prior-measured quadratic drag
    ratio exceeds `E_f <= 3.0` relative to `straight_ch_20_d50`.

    Pass `allow_high_drag_tpms_override=True` to document an explicit override for
    high-drag uniform TPMS lattices. Accepts `allow_high_power_override` for backward
    API compatibility. Never launches heuristic simulation or external CHT promotion.
    """
    if not stage4_compare.is_finite_number(max_tpms_drag_ratio_ef) or float(max_tpms_drag_ratio_ef) <= 0.0:
        raise ValueError(
            f"max_tpms_drag_ratio_ef must be a finite positive number, got {max_tpms_drag_ratio_ef!r}"
        )
    max_ef = float(max_tpms_drag_ratio_ef)
    regime = get_cht_regime_config(target_pumping_power_w)
    p = float(target_pumping_power_w)

    candidate_items: List[Union[str, Dict[str, Any]]] = []
    if candidates is None:
        default_ref = regime["default_reference_candidate"]
        default_primary = regime.get("default_primary_candidate") or "manifold_straight_ch_20_d50"
        candidate_items = [default_ref, default_primary]
    else:
        candidate_items = list(candidates)

    candidate_ids: List[str] = []
    tpms_candidates: List[str] = []
    high_drag_tpms_candidates: List[str] = []
    drag_screen_details: Dict[str, Dict[str, Any]] = {}

    for item in candidate_items:
        if isinstance(item, dict):
            cid = str(item.get("candidate_id") or item.get("id") or item.get("name") or "unknown")
            fam = item.get("family")
        else:
            cid = str(item)
            fam = None
        candidate_ids.append(cid)
        is_tpms = stage5_compare.is_tpms_candidate(cid, fam)
        e_f_val, e_f_source = _resolve_candidate_drag_ratio(cid, item)

        if is_tpms:
            tpms_candidates.append(cid)
            exceeds_drag = (e_f_val is not None) and (e_f_val > max_ef)
            if exceeds_drag:
                high_drag_tpms_candidates.append(cid)
                cand_verdict = (
                    "OVERRIDDEN_HIGH_DRAG_TPMS"
                    if allow_high_drag_tpms_override
                    else "BLOCKED_HIGH_DRAG_TPMS"
                )
            elif e_f_val is not None:
                cand_verdict = "PASS_LOW_DRAG_TPMS"
            else:
                cand_verdict = "UNSCREENED_TPMS"
        else:
            if e_f_val is None and e_f_source == "unscreened":
                e_f_val = 1.0
                e_f_source = "non_tpms_baseline_family"
            cand_verdict = "NOT_APPLICABLE_NON_TPMS"

        drag_screen_details[cid] = {
            "candidate_id": cid,
            "is_tpms": is_tpms,
            "E_f": e_f_val,
            "E_f_source": e_f_source,
            "max_E_f": max_ef,
            "verdict": cand_verdict,
        }

    in_high_drag_block = len(high_drag_tpms_candidates) > 0
    in_high_power_block = (not regime.get("tpms_escalation_allowed", True)) and (len(tpms_candidates) > 0)

    if in_high_drag_block and not allow_high_drag_tpms_override:
        status = "BLOCKED"
        allowed = False
        override_applied = False
        blocked_candidates = list(high_drag_tpms_candidates)
        drag_screen_verdict = "BLOCKED"
        reason_code = "HIGH_DRAG_TPMS_EXCEEDS_EF_LIMIT"
        offenders = ", ".join(
            f"{cid} (E_f={drag_screen_details[cid]['E_f']:.2f}x > {max_ef:.1f}x)"
            for cid in high_drag_tpms_candidates
        )
        reason = (
            f"Uniform TPMS CHT launch blocked by E_f <= {max_ef:.1f} drag gate relative to "
            f"{regime['default_reference_candidate']}: {offenders}. "
            "Pass allow_high_drag_tpms_override=True to document an explicit override."
        )
    elif in_high_power_block and not allow_high_power_override:
        status = "BLOCKED"
        allowed = False
        override_applied = False
        blocked_candidates = list(tpms_candidates)
        drag_screen_verdict = "PASS" if not in_high_drag_block else "ALLOWED_WITH_OVERRIDE"
        reason_code = "BASEPLATE_CONDUCTION_DOMINATED_HIGH_POWER"
        reason = (
            f"TPMS CHT escalation blocked at P_pump = {p:.3f} W: "
            f"{regime['rationale']} Pass allow_high_power_override=True to explicitly override."
        )
    elif in_high_drag_block and allow_high_drag_tpms_override:
        status = "ALLOWED_WITH_OVERRIDE"
        allowed = True
        override_applied = True
        blocked_candidates = []
        drag_screen_verdict = "ALLOWED_WITH_OVERRIDE"
        reason_code = "HIGH_DRAG_TPMS_OVERRIDE_ENABLED"
        offenders = ", ".join(
            f"{cid} (E_f={drag_screen_details[cid]['E_f']:.2f}x > {max_ef:.1f}x)"
            for cid in high_drag_tpms_candidates
        )
        reason = (
            f"Explicit high-drag TPMS override enabled for E_f <= {max_ef:.1f} gate at "
            f"P_pump = {p:.3f} W: {offenders}."
        )
    elif in_high_power_block and allow_high_power_override:
        status = "ALLOWED_WITH_OVERRIDE"
        allowed = True
        override_applied = True
        blocked_candidates = []
        drag_screen_verdict = "PASS"
        reason_code = "HIGH_POWER_OVERRIDE_ENABLED"
        reason = (
            f"Explicit high-power override enabled at P_pump = {p:.3f} W."
        )
    else:
        status = "ALLOWED"
        allowed = True
        override_applied = False
        blocked_candidates = []
        drag_screen_verdict = "PASS"
        reason_code = "CROSSOVER_REGIME_ELIGIBLE"
        reason = regime["rationale"]

    return {
        "status": status,
        "allowed": allowed,
        "override_applied": override_applied,
        "target_pumping_power_w": p,
        "regime_id": regime["regime_id"],
        "crossover_policy": regime["crossover_policy"],
        "reference_candidate_id": regime["default_reference_candidate"],
        "reference_w_unseen_k": regime["reference_w_unseen_k"],
        "crossover_thresholds": [dict(t) for t in regime["crossover_thresholds"]],
        "min_flow_rate_lpm": regime["min_flow_rate_lpm"],
        "max_tpms_drag_ratio_ef": max_ef,
        "drag_screen_verdict": drag_screen_verdict,
        "drag_screen_details": drag_screen_details,
        "high_drag_tpms_candidates": high_drag_tpms_candidates,
        "candidates": candidate_ids,
        "tpms_candidates": tpms_candidates,
        "blocked_candidates": blocked_candidates,
        "reason_code": reason_code,
        "reason": reason,
        "evidence_tier": None,
    }


def _resolve_reference_candidate_id(
    candidate_ids: Sequence[str],
    target_pumping_power_w: float,
    explicit_reference_candidate_id: Optional[str] = None,
) -> str:
    """
    Resolve the straight-channel baseline for a batch:
    1. Explicit caller-provided `reference_candidate_id` if specified.
    2. Regime default (`straight_ch_20_d50` across 0.03 W, 0.15 W, and 0.50 W) if present.
    3. Legacy `straight_ch_12_d50` baseline if present in the batch.
    4. Otherwise the regime default (letting downstream validation fail loudly).
    """
    if explicit_reference_candidate_id is not None:
        return explicit_reference_candidate_id
    regime = get_cht_regime_config(target_pumping_power_w)
    default_ref = regime["default_reference_candidate"]
    if default_ref in candidate_ids:
        return default_ref
    if stage5_compare.DEFAULT_REFERENCE_CANDIDATE in candidate_ids:
        return stage5_compare.DEFAULT_REFERENCE_CANDIDATE
    if stage5_compare.LEGACY_REFERENCE_CANDIDATE in candidate_ids:
        return stage5_compare.LEGACY_REFERENCE_CANDIDATE
    return default_ref


def build_matched_power_geometry(
    candidate_id: str,
    nx: int = 24,
    ny: int = 24,
    nz: int = 8,
    enforce_min_feature_size: bool = False,
    allow_manufacturing_exception: bool = False,
) -> Dict[str, Any]:
    """
    Build deterministic 3D voxel geometry (1=fluid, 0=solid) on the locked
    20 mm x 20 mm x 4 mm cold plate domain with a solid copper baseplate layer
    at z=0 and internal cooling passages above.

    Supported candidate IDs:
    - `straight_ch_10_d50`: 10 parallel straight microchannels along x (50% duty cycle)
    - `straight_ch_12_d50`: 12 parallel straight microchannels along x (50% duty cycle, legacy)
    - `straight_ch_16_d50`: 16 parallel straight microchannels along x (50% duty cycle)
    - `straight_ch_20_d50`: 20 parallel straight microchannels along x (50% duty cycle, 0.50 mm min feature)
    - `straight_ch_24_d50`: 24 parallel straight microchannels along x (50% duty cycle, requires fine-feature exception)
    - `straight_ch_28_d50`: 28 parallel straight microchannels along x (50% duty cycle, requires fine-feature exception)
    - `straight_ch_32_d50`: 32 parallel straight microchannels along x (50% duty cycle, requires fine-feature exception)
    - `manifold_straight_ch_16_d50`: 2-zone manifold-fed 16-channel straight microchannels (0.625 mm min feature)
    - `manifold_straight_ch_20_d50`: 2-zone manifold-fed 20-channel straight microchannels (0.50 mm min feature)
    - `manifold_straight_ch_24_d50`: 2-zone manifold-fed 24-channel straight microchannels (requires fine-feature exception)
    - `primitive_p4_t00`: 4-period Schwarz-Primitive TPMS (isovalue t=0.0)
    - `gyroid_p3_t00`: 3-period Schoen-Gyroid TPMS (isovalue t=0.0)
    - `diamond_p3_t00`: 3-period Schwarz-Diamond TPMS (isovalue t=0.0)
    - `diamond_p4_t00`: 4-period Schwarz-Diamond TPMS (isovalue t=0.0)
    """
    lx, ly, lz = DOMAIN_SIZE_MM
    dx = lx / nx
    dy = ly / ny
    dz = lz / nz

    volume = np.zeros((nx, ny, nz), dtype=np.uint8)
    # z=0..z_fluid_start is the solid copper baseplate; top cap is symmetric
    z_fluid_start = max(1, nz // 4)
    z_fluid_end = max(z_fluid_start + 1, nz - max(1, nz // 4))

    straight_channel_counts = {
        "straight_ch_10_d50": 10,
        "straight_ch_12_d50": 12,
        "straight_ch_16_d50": 16,
        "straight_ch_20_d50": 20,
        "straight_ch_24_d50": 24,
        "straight_ch_28_d50": 28,
        "straight_ch_32_d50": 32,
    }
    manifold_channel_specs = {
        "manifold_straight_ch_16_d50": (16, 2),
        "manifold_straight_ch_20_d50": (20, 2),
        "manifold_straight_ch_24_d50": (24, 2),
    }

    channel_width_mm: Optional[float] = None
    fin_thickness_mm: Optional[float] = None
    min_feature_mm: Optional[float] = None
    meets_min_feature_size = True
    manifold_zones = 1

    if candidate_id in straight_channel_counts or candidate_id in manifold_channel_specs:
        is_manifold = candidate_id in manifold_channel_specs
        if is_manifold:
            n_channels, manifold_zones = manifold_channel_specs[candidate_id]
        else:
            n_channels = int(straight_channel_counts[candidate_id])

        pitch_mm = ly / float(n_channels)
        channel_width_mm = 0.5 * pitch_mm
        fin_thickness_mm = 0.5 * pitch_mm
        min_feature_mm = min(channel_width_mm, fin_thickness_mm)
        meets_min_feature_size = bool(min_feature_mm >= MIN_FEATURE_SIZE_MM - 1e-9)

        if enforce_min_feature_size and not allow_manufacturing_exception and not meets_min_feature_size:
            raise ValueError(
                f"Candidate '{candidate_id}' has min_feature_mm={min_feature_mm:.3f} mm < "
                f"MIN_FEATURE_SIZE_MM ({MIN_FEATURE_SIZE_MM:.2f} mm). "
                "Pass allow_manufacturing_exception=True only with an approved tolerance exception."
            )

        if ny < 2 * n_channels:
            raise ValueError(
                f"Nyquist channel resolution violated for '{candidate_id}': "
                f"ny={ny} is below the minimum 2 * n_channels = {2 * n_channels} "
                f"required to resolve {n_channels} straight channels without aliasing."
            )

        y_coords = (np.arange(ny) + 0.5) * dy
        phase = (y_coords / ly) * float(n_channels)
        fluid_y = (phase - np.floor(phase)) < 0.5
        padded = np.concatenate(([False], fluid_y, [False]))
        realized_channels = int(np.sum(np.diff(padded.astype(np.int8)) == 1))
        if realized_channels != n_channels:
            raise ValueError(
                f"Channel sampling mismatch for '{candidate_id}' at ny={ny}: "
                f"realized {realized_channels} contiguous fluid channels instead of {n_channels}."
            )
        volume[:, fluid_y, z_fluid_start:z_fluid_end] = 1

        if is_manifold:
            # Transverse inlet/outlet plenums and mid-span manifold distribution header
            plenum_nx = max(1, nx // 10)
            if 2 * plenum_nx < nx:
                volume[:plenum_nx, :, z_fluid_start:z_fluid_end] = 1
                volume[nx - plenum_nx:, :, z_fluid_start:z_fluid_end] = 1
            header_w = max(1, nx // (manifold_zones * 8))
            for z_idx in range(1, manifold_zones):
                x_c = int(round(z_idx * nx / manifold_zones))
                x_lo = max(0, x_c - header_w // 2)
                x_hi = min(nx, x_lo + header_w)
                volume[x_lo:x_hi, :, z_fluid_start:z_fluid_end] = 1
            # 2-zone manifold halves effective channel flow length with header minor-loss factor
            hydraulic_factor = 0.55
            family = "manifold_straight_channel"
        else:
            hydraulic_factor = 1.0
            family = "straight_channel"

        aspect_ratio = max(lz, channel_width_mm) / min(lz, channel_width_mm)
        geom_metadata: Dict[str, Any] = {
            "type": "3d_straight_channel",
            "family": family,
            "num_channels": n_channels,
            "aspect_ratio": float(aspect_ratio),
        }
    elif candidate_id in ("diamond_p3_t00", "diamond_p4_t00", "gyroid_p3_t00", "primitive_p4_t00"):
        x = (np.arange(nx) + 0.5) * dx
        y = (np.arange(ny) + 0.5) * dy
        z = (np.arange(z_fluid_end - z_fluid_start) + 0.5) * dz
        xx, yy, zz = np.meshgrid(x, y, z, indexing="ij")
        z_span = (z_fluid_end - z_fluid_start) * dz
        kz = 2.0 * np.pi * 1.0 / z_span

        if candidate_id in ("diamond_p3_t00", "diamond_p4_t00"):
            periods = 4.0 if candidate_id == "diamond_p4_t00" else 3.0
            kx = 2.0 * np.pi * periods / lx
            ky = 2.0 * np.pi * periods / ly
            phi = (
                np.sin(kx * xx) * np.sin(ky * yy) * np.sin(kz * zz)
                + np.sin(kx * xx) * np.cos(ky * yy) * np.cos(kz * zz)
                + np.cos(kx * xx) * np.sin(ky * yy) * np.cos(kz * zz)
                + np.cos(kx * xx) * np.cos(ky * yy) * np.sin(kz * zz)
            )
            hydraulic_factor = 1.95 if candidate_id == "diamond_p4_t00" else 1.85
            family = "tpms_diamond"
        elif candidate_id == "gyroid_p3_t00":
            kx = 2.0 * np.pi * 3.0 / lx
            ky = 2.0 * np.pi * 3.0 / ly
            phi = (
                np.sin(kx * xx) * np.cos(ky * yy)
                + np.sin(ky * yy) * np.cos(kz * zz)
                + np.sin(kz * zz) * np.cos(kx * xx)
            )
            hydraulic_factor = 1.65
            family = "tpms_gyroid"
        else:  # primitive_p4_t00
            kx = 2.0 * np.pi * 4.0 / lx
            ky = 2.0 * np.pi * 4.0 / ly
            phi = np.cos(kx * xx) + np.cos(ky * yy) + np.cos(kz * zz)
            hydraulic_factor = 1.45
            family = "tpms_primitive"

        volume[:, :, z_fluid_start:z_fluid_end] = (phi > 0.0).astype(np.uint8)
        geom_metadata = {
            "type": family,
            "family": family,
        }
    else:
        raise ValueError(
            f"Unsupported geometry '{candidate_id}'. Expected one of {SUPPORTED_CHT_CANDIDATES}."
        )

    # Delegate wetted-area calibration and Shah-London Po(AR) to shared PR #93 helpers
    v_bool = volume.astype(bool)
    area_method, poiseuille_number = stage4_mesh.infer_geometry_calibration(
        v_bool, geom_metadata
    )
    h_eq_mm = float((dx * dy * dz) ** (1.0 / 3.0))
    d_h_m = float(
        stage4_mesh.compute_hydraulic_diameter(
            v_bool,
            voxel_size_mm=h_eq_mm,
            include_outer_walls=False,
            area_method=area_method,
            voxel_spacing_mm=(dx, dy, dz),
        )
    )
    fluid_vol_m3 = float(np.sum(v_bool)) * (dx * dy * dz) * 1e-9
    wetted_area_m2 = (4.0 * fluid_vol_m3 / d_h_m) if d_h_m > 0.0 else 0.0
    wetted_area_cm2 = wetted_area_m2 * 1e4

    # Raw 6-connected voxel face area for normalizing FVM staircase faces to unbiased area
    area_voxel_mm2 = (
        float(np.sum(v_bool[1:, :, :] != v_bool[:-1, :, :])) * (dy * dz)
        + float(np.sum(v_bool[:, 1:, :] != v_bool[:, :-1, :])) * (dx * dz)
        + float(np.sum(v_bool[:, :, 1:] != v_bool[:, :, :-1])) * (dx * dy)
    )
    area_correction_factor = (
        float((wetted_area_cm2 * 100.0) / area_voxel_mm2)
        if area_voxel_mm2 > 0.0
        else 1.0
    )

    return {
        "candidate_id": candidate_id,
        "family": family,
        "volume": volume,
        "shape": (nx, ny, nz),
        "dx_mm": dx,
        "dy_mm": dy,
        "dz_mm": dz,
        "porosity": float(np.mean(v_bool)),
        "wetted_area_cm2": float(wetted_area_cm2),
        "hydraulic_diameter_m": float(d_h_m),
        "area_method": area_method,
        "poiseuille_number": float(poiseuille_number),
        "area_correction_factor": float(area_correction_factor),
        "hydraulic_factor": hydraulic_factor,
        "channel_width_mm": channel_width_mm,
        "fin_thickness_mm": fin_thickness_mm,
        "min_feature_mm": min_feature_mm,
        "min_feature_limit_mm": MIN_FEATURE_SIZE_MM,
        "meets_min_feature_size": meets_min_feature_size,
        "manufacturing_exception_required": not meets_min_feature_size,
        "manifold_zones": manifold_zones,
    }


def _solve_matched_power_flow(
    geom: Dict[str, Any],
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    friction_model: str = stage4_bc.DEFAULT_FRICTION_MODEL,
    k_minor: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Solve flow distribution at matched pumping power P_pump = dP * Q = target_pumping_power_w.

    Uses Poiseuille laminar hydraulic resistance R_h_lam scaled iteratively by the
    Darcy-Weisbach turbulent friction factor ratio (`compute_friction_factor_ratio`)
    and optional minor-loss coefficient `k_minor` matching Stage 4 `turbulent_dw`
    physics (exact laminar Poiseuille when Re <= 2300 and k_minor == 0).
    Preserves P_pump = dP * Q within the 2% tolerance and enforces the
    `max_pressure_drop_pa` (30 kPa) pressure-drop ceiling.
    """
    if friction_model not in stage4_bc.VALID_FRICTION_MODELS:
        raise ValueError(
            f"Unsupported friction_model: {friction_model!r}. "
            f"Expected one of {stage4_bc.VALID_FRICTION_MODELS}."
        )
    if k_minor is None:
        resolved_k_minor = (
            stage4_bc.DEFAULT_K_MINOR if friction_model == "turbulent_dw_minor" else 0.0
        )
    else:
        resolved_k_minor = float(k_minor)
        if resolved_k_minor < 0.0:
            raise ValueError(f"k_minor must be non-negative, got {resolved_k_minor}")

    lx_m, ly_m, lz_m = (s / 1000.0 for s in DOMAIN_SIZE_MM)
    volume = geom["volume"].astype(bool)
    nx, ny, nz = geom["shape"]
    dx_m = geom["dx_mm"] / 1000.0
    dy_m = geom["dy_mm"] / 1000.0
    dz_m = geom["dz_mm"] / 1000.0

    # Cross-sectional fluid area averaged along flow axis x
    fluid_area_x = np.sum(volume, axis=(1, 2)) * (dy_m * dz_m)
    a_flow_m2 = float(np.mean(np.maximum(fluid_area_x, 1e-9)))
    wetted_area_m2 = max(geom["wetted_area_cm2"] / 1e4, 1e-6)
    fluid_vol_m3 = float(np.sum(volume)) * (dx_m * dy_m * dz_m)

    # Hydraulic diameter D_h = 4 * V_fluid / A_wetted and Shah-London Po(AR)
    d_h_m = max(
        float(geom.get("hydraulic_diameter_m", 4.0 * fluid_vol_m3 / wetted_area_m2)),
        1e-4,
    )
    po = float(geom.get("poiseuille_number", stage4_mesh.DEFAULT_POISEUILLE_NUMBER))

    # Laminar Poiseuille hydraulic resistance R_h_lam = (Po / 2) * mu * L * factor / (A_flow * D_h^2)
    r_h_lam = (0.5 * po * WATER_MU_PA_S * lx_m * geom["hydraulic_factor"]) / (a_flow_m2 * (d_h_m ** 2))
    r_h = r_h_lam

    if friction_model != "laminar_darcy" or resolved_k_minor > 0.0:
        omega = 0.5
        max_iter = 60
        rel_tol = 1e-8
        for _ in range(max_iter):
            dp_iter = min(float(np.sqrt(target_pumping_power_w * r_h)), float(max_pressure_drop_pa))
            q_iter = dp_iter / r_h
            u_bulk = q_iter / a_flow_m2
            re_bulk = (WATER_RHO_KG_M3 * u_bulk * d_h_m) / WATER_MU_PA_S
            ratio = (
                1.0
                if friction_model == "laminar_darcy"
                else float(stage4_mesh.compute_friction_factor_ratio(re_bulk, poiseuille_number=po))
            )
            if resolved_k_minor > 0.0:
                total_ratio = ratio + (resolved_k_minor * d_h_m * re_bulk) / (po * lx_m)
            else:
                total_ratio = ratio
            r_h_target = r_h_lam * max(total_ratio, 1.0)
            if abs(r_h_target - r_h) / max(r_h, 1e-30) <= rel_tol:
                r_h = r_h_target
                break
            r_h = float(np.exp((1.0 - omega) * np.log(r_h) + omega * np.log(r_h_target)))

    # Match pumping power P_pump = dP * Q = R_h * Q^2 = dP^2 / R_h
    dp_pa = float(np.sqrt(target_pumping_power_w * r_h))
    if dp_pa > max_pressure_drop_pa:
        dp_pa = max_pressure_drop_pa
    q_m3_s = dp_pa / r_h
    q_lpm = q_m3_s * 60000.0
    p_pump_w = dp_pa * q_m3_s

    u_bulk_final = q_m3_s / a_flow_m2
    re_final = (WATER_RHO_KG_M3 * u_bulk_final * d_h_m) / WATER_MU_PA_S
    f_ratio_final = (
        1.0
        if friction_model == "laminar_darcy"
        else float(stage4_mesh.compute_friction_factor_ratio(re_final, poiseuille_number=po))
    )
    flow_regime = stage4_mesh.classify_flow_regime(re_final)

    # Local axial velocity field u_x(x, y, z) in fluid cells conserving Q at every x-slice
    u_x = np.zeros((nx, ny, nz), dtype=np.float64)
    for i in range(nx):
        slice_fluid = volume[i, :, :]
        n_fluid = int(np.sum(slice_fluid))
        if n_fluid > 0:
            u_x[i, slice_fluid] = q_m3_s / (n_fluid * dy_m * dz_m)

    return {
        "pressure_drop_pa": dp_pa,
        "flow_rate_m3_s": q_m3_s,
        "flow_rate_lpm": q_lpm,
        "pumping_power_w": p_pump_w,
        "hydraulic_resistance_pa_s_m3": r_h,
        "hydraulic_diameter_m": d_h_m,
        "poiseuille_number": po,
        "u_bulk_m_s": float(u_bulk_final),
        "friction_model": friction_model,
        "k_minor": float(resolved_k_minor),
        "reynolds_number": float(re_final),
        "friction_factor_ratio": float(f_ratio_final),
        "flow_regime": flow_regime,
        "u_x": u_x,
    }


def _compute_divergence_free_face_flows(
    volume: np.ndarray,
    dx: float,
    dy: float,
    dz: float,
    q_m3_s: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Solve fluid-only Laplace potential from inlet (x=0) to outlet (x=nx-1) to
    construct strictly mass-conserving volumetric face flows (m^3/s) across
    interior fluid-fluid faces and inlet/outlet boundaries, scaled to `q_m3_s`.
    """
    v = np.asarray(volume, dtype=bool)
    nx, ny, nz = v.shape
    structure = ndimage.generate_binary_structure(3, 1)
    labeled, _ = ndimage.label(v, structure=structure)
    in_labels = set(np.unique(labeled[0, :, :])) - {0}
    out_labels = set(np.unique(labeled[-1, :, :])) - {0}
    conn = in_labels & out_labels
    active = np.isin(labeled, list(conn)) if conn else np.zeros_like(v, dtype=bool)
    n_act = int(np.sum(active))
    if n_act == 0:
        return (
            np.zeros((max(nx - 1, 0), ny, nz), dtype=np.float64),
            np.zeros((nx, max(ny - 1, 0), nz), dtype=np.float64),
            np.zeros((nx, ny, max(nz - 1, 0)), dtype=np.float64),
            np.zeros((ny, nz), dtype=np.float64),
            np.zeros((ny, nz), dtype=np.float64),
        )

    act_id = np.full((nx, ny, nz), -1, dtype=np.int64)
    act_id[active] = np.arange(n_act, dtype=np.int64)

    gx = (dy * dz) / dx
    gy = (dx * dz) / dy
    gz = (dx * dy) / dz

    fx_mask = active[:-1, :, :] & active[1:, :, :]
    fy_mask = active[:, :-1, :] & active[:, 1:, :]
    fz_mask = active[:, :, :-1] & active[:, :, 1:]

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    vals: List[np.ndarray] = []
    diag = np.zeros(n_act, dtype=np.float64)
    rhs = np.zeros(n_act, dtype=np.float64)

    def add_faces(mask: np.ndarray, id_a: np.ndarray, id_b: np.ndarray, g: float) -> None:
        if not np.any(mask):
            return
        u = id_a[mask]
        w = id_b[mask]
        gv = np.full(u.shape, g, dtype=np.float64)
        rows.extend([u, w])
        cols.extend([w, u])
        vals.extend([-gv, -gv])
        np.add.at(diag, u, g)
        np.add.at(diag, w, g)

    add_faces(fx_mask, act_id[:-1, :, :], act_id[1:, :, :], gx)
    add_faces(fy_mask, act_id[:, :-1, :], act_id[:, 1:, :], gy)
    add_faces(fz_mask, act_id[:, :, :-1], act_id[:, :, 1:], gz)

    g_bc = 2.0 * gx
    in_mask = active[0, :, :]
    out_mask = active[-1, :, :]
    if np.any(in_mask):
        in_ids = act_id[0, :, :][in_mask]
        np.add.at(diag, in_ids, g_bc)
        np.add.at(rhs, in_ids, g_bc)
    if np.any(out_mask):
        out_ids = act_id[-1, :, :][out_mask]
        np.add.at(diag, out_ids, g_bc)

    idx_all = np.arange(n_act, dtype=np.int64)
    rows.append(idx_all)
    cols.append(idx_all)
    vals.append(diag)
    L = sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n_act, n_act),
    )
    phi = np.zeros((nx, ny, nz), dtype=np.float64)
    phi[active] = splinalg.spsolve(L, rhs)

    qx_f = np.where(fx_mask, gx * (phi[:-1, :, :] - phi[1:, :, :]), 0.0)
    qy_f = np.where(fy_mask, gy * (phi[:, :-1, :] - phi[:, 1:, :]), 0.0)
    qz_f = np.where(fz_mask, gz * (phi[:, :, :-1] - phi[:, :, 1:]), 0.0)
    q_in = np.where(in_mask, g_bc * (1.0 - phi[0, :, :]), 0.0)
    q_out = np.where(out_mask, g_bc * phi[-1, :, :], 0.0)

    q_tot = float(np.sum(q_in))
    scale = (float(q_m3_s) / q_tot) if q_tot > 0.0 else 0.0
    return qx_f * scale, qy_f * scale, qz_f * scale, q_in * scale, q_out * scale


# Direct SuperLU factorization is faster on small/default grids (e.g. 16x24x8, 24x48x8);
# larger 3D grids switch to left-scaled CSR BiCGSTAB to avoid 3D LU fill-in.
DIRECT_LU_MAX_CELLS = 12000


def _build_cht_linear_operator(
    geom: Dict[str, Any],
    flow: Dict[str, Any],
    inlet_temp_c: float = INLET_TEMP_C,
) -> Dict[str, Any]:
    """
    Assemble the 3D CHT sparse linear operator A for a given
    `(geom, flow, inlet_temp_c)` tuple.

    For grids with `n <= DIRECT_LU_MAX_CELLS`, assembles A in CSC format and
    pre-computes its SuperLU factorization (`solver_mode="direct_lu"`).
    For larger grids (`n > DIRECT_LU_MAX_CELLS`), assembles A in CSR format and
    builds a left-scaled operator for iterative BiCGSTAB solves
    (`solver_mode="iterative_bicgstab"`).

    Uses uniform physical water thermal conductivity (`WATER_K_W_M_K = 0.607 W/m-K`)
    across all geometry families without family-specific multipliers, physical
    series solid-fluid convective interface conductance (`estimate_convective_coefficient`),
    and strictly mass-conserving 3D fluid-only upwind advection.
    """
    volume = geom["volume"].astype(bool)
    nx, ny, nz = geom["shape"]
    dx = geom["dx_mm"] / 1000.0
    dy = geom["dy_mm"] / 1000.0
    dz = geom["dz_mm"] / 1000.0
    cell_vol = dx * dy * dz
    n = nx * ny * nz

    # Uniform physical conductivity across all geometry families (no family multipliers)
    k_fluid_eff = WATER_K_W_M_K
    k_3d = np.where(volume, k_fluid_eff, COPPER_K_W_M_K)

    # Physical flow-informed convective film at solid-fluid interfaces
    fluid_props = {
        "rho_fluid_kg_m3": WATER_RHO_KG_M3,
        "mu_fluid_pa_s": WATER_MU_PA_S,
        "cp_fluid_j_kg_k": WATER_CP_J_KG_K,
        "k_fluid_w_m_k": k_fluid_eff,
    }
    lx_m = DOMAIN_SIZE_MM[0] / 1000.0
    u_bulk = float(flow.get("u_bulk_m_s", float(np.mean(flow["u_x"][volume])) if np.any(volume) else 0.0))
    d_h_m = float(flow["hydraulic_diameter_m"])
    h_conv = stage5_bc.estimate_convective_coefficient(
        u_bulk, fluid_props, d_h_m, channel_length_m=lx_m
    )
    area_corr = float(geom.get("area_correction_factor", 1.0))
    h_conv_eff = max(h_conv * area_corr, 1e-6)

    # Flat index: idx = (i * ny + j) * nz + k
    ids = np.arange(n, dtype=np.int64).reshape((nx, ny, nz))

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    vals: List[np.ndarray] = []
    diag = np.zeros(n, dtype=np.float64)
    base_rhs = np.zeros(n, dtype=np.float64)

    def add_diffusion_pair(
        a_idx: np.ndarray,
        b_idx: np.ndarray,
        v_a: np.ndarray,
        v_b: np.ndarray,
        k_a: np.ndarray,
        k_b: np.ndarray,
        h_step: float,
    ) -> None:
        is_sf = v_a != v_b
        k_int = 2.0 * k_a * k_b / (k_a + k_b + 1e-12)
        c_same = k_int / (h_step * h_step)
        r_sf = (h_step / (2.0 * COPPER_K_W_M_K)) + (1.0 / h_conv_eff)
        c_sf = 1.0 / (h_step * r_sf)
        c = np.where(is_sf, c_sf, c_same)
        a_f = a_idx.ravel()
        b_f = b_idx.ravel()
        c_f = c.ravel()
        rows.extend([a_f, b_f])
        cols.extend([b_f, a_f])
        vals.extend([-c_f, -c_f])
        np.add.at(diag, a_f, c_f)
        np.add.at(diag, b_f, c_f)

    # 3D conduction (harmonic-mean in same phase, series wall+film at solid-fluid interfaces)
    add_diffusion_pair(ids[:-1, :, :], ids[1:, :, :], volume[:-1, :, :], volume[1:, :, :], k_3d[:-1, :, :], k_3d[1:, :, :], dx)
    add_diffusion_pair(ids[:, :-1, :], ids[:, 1:, :], volume[:, :-1, :], volume[:, 1:, :], k_3d[:, :-1, :], k_3d[:, 1:, :], dy)
    add_diffusion_pair(ids[:, :, :-1], ids[:, :, 1:], volume[:, :, :-1], volume[:, :, 1:], k_3d[:, :, :-1], k_3d[:, :, 1:], dz)

    # Strictly mass-conserving 3D fluid-only upwind advection
    rho_cp = WATER_RHO_KG_M3 * WATER_CP_J_KG_K
    qx_f, qy_f, qz_f, q_in, q_out = _compute_divergence_free_face_flows(
        volume, dx, dy, dz, flow["flow_rate_m3_s"]
    )

    def add_adv_faces(id_lo: np.ndarray, id_hi: np.ndarray, q_face: np.ndarray) -> None:
        pos = q_face > 0.0
        if np.any(pos):
            u = id_lo[pos]
            w = id_hi[pos]
            c = (rho_cp / cell_vol) * q_face[pos]
            np.add.at(diag, u, c)
            rows.append(w)
            cols.append(u)
            vals.append(-c)
        neg = q_face < 0.0
        if np.any(neg):
            u = id_lo[neg]
            w = id_hi[neg]
            c = (rho_cp / cell_vol) * (-q_face[neg])
            np.add.at(diag, w, c)
            rows.append(u)
            cols.append(w)
            vals.append(-c)

    add_adv_faces(ids[:-1, :, :], ids[1:, :, :], qx_f)
    add_adv_faces(ids[:, :-1, :], ids[:, 1:, :], qy_f)
    add_adv_faces(ids[:, :, :-1], ids[:, :, 1:], qz_f)

    # Inlet fluid cells (i == 0): convective inflow at T = T_inlet
    in_pos = q_in > 0.0
    if np.any(in_pos):
        inlet_ids = ids[0, :, :][in_pos]
        c_in = (rho_cp / cell_vol) * q_in[in_pos]
        np.add.at(base_rhs, inlet_ids, c_in * inlet_temp_c)

    # Outlet fluid cells (i == nx - 1): convective outflow at cell temperature
    out_pos = q_out > 0.0
    if np.any(out_pos):
        outlet_ids = ids[-1, :, :][out_pos]
        c_out = (rho_cp / cell_vol) * q_out[out_pos]
        np.add.at(diag, outlet_ids, c_out)

    # Bottom face (k == 0) flat cell indices for applying chip heat flux q''(x, y) / dz
    bottom_ids = ids[:, :, 0].ravel()

    rows.append(np.arange(n, dtype=np.int64))
    cols.append(np.arange(n, dtype=np.int64))
    vals.append(diag)

    coo_data = (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols)))

    if n <= DIRECT_LU_MAX_CELLS:
        # Assemble sparse system A directly in CSC format for SuperLU factorization
        A = sparse.csc_matrix(coo_data, shape=(n, n))
        lu = splinalg.splu(A)
        return {
            "A": A,
            "solver_mode": "direct_lu",
            "lu": lu,
            "bottom_ids": bottom_ids,
            "dz": dz,
            "shape": (nx, ny, nz),
            "base_rhs": base_rhs,
            "inlet_temp_c": inlet_temp_c,
            "k_fluid_eff": k_fluid_eff,
            "h_conv_eff": h_conv_eff,
        }

    # Assemble sparse system A directly in CSR format for left-scaled BiCGSTAB
    A = sparse.csr_matrix(coo_data, shape=(n, n))
    a_diag = A.diagonal()
    safe_diag = np.where(np.abs(a_diag) > 1e-30, a_diag, 1.0)
    inv_diag = 1.0 / safe_diag
    A_scaled = sparse.diags(inv_diag, format="csr") @ A
    x0 = np.full(n, float(inlet_temp_c), dtype=np.float64)

    return {
        "A": A,
        "solver_mode": "iterative_bicgstab",
        "lu": None,
        "A_scaled": A_scaled,
        "inv_diag": inv_diag,
        "x0": x0,
        "bottom_ids": bottom_ids,
        "dz": dz,
        "shape": (nx, ny, nz),
        "base_rhs": base_rhs,
        "inlet_temp_c": inlet_temp_c,
        "k_fluid_eff": k_fluid_eff,
        "h_conv_eff": h_conv_eff,
    }


def _solve_cht_with_operator(
    operator: Dict[str, Any],
    heat_flux_2d: np.ndarray,
) -> Dict[str, Any]:
    """
    Solve the 3D CHT temperature field for a bottom-face heat-flux map using an
    operator from `_build_cht_linear_operator` (direct SuperLU or left-scaled
    CSR BiCGSTAB with lazy cached SuperLU fallback).
    """
    rhs = operator["base_rhs"].copy()
    np.add.at(rhs, operator["bottom_ids"], np.asarray(heat_flux_2d).ravel() / operator["dz"])
    rhs_norm = max(float(np.linalg.norm(rhs)), 1e-12)

    solver_mode = operator.get("solver_mode", "direct_lu")
    if solver_mode == "iterative_bicgstab":
        T_flat, info = splinalg.bicgstab(
            operator["A_scaled"],
            operator["inv_diag"] * rhs,
            x0=operator["x0"],
            rtol=1e-7,
            atol=0.0,
            maxiter=2000,
        )
        if info == 0 and np.all(np.isfinite(T_flat)):
            residual = float(np.linalg.norm(operator["A"] @ T_flat - rhs) / rhs_norm)
        else:
            residual = float("inf")

        if info != 0 or not np.all(np.isfinite(T_flat)) or residual >= 1e-6:
            lu = operator.get("lu")
            if lu is None:
                lu = splinalg.splu(operator["A"].tocsc())
                operator["lu"] = lu
            T_flat = lu.solve(rhs)
            residual = float(np.linalg.norm(operator["A"] @ T_flat - rhs) / rhs_norm)
    else:
        T_flat = operator["lu"].solve(rhs)
        residual = float(np.linalg.norm(operator["A"] @ T_flat - rhs) / rhs_norm)

    T_3d = T_flat.reshape(operator["shape"])

    T_peak_c = float(np.max(T_3d[:, :, 0]))
    T_mean_c = float(np.mean(T_3d[:, :, 0]))
    T_peak_k = T_peak_c + 273.15

    return {
        "T_peak_c": T_peak_c,
        "T_peak_k": T_peak_k,
        "T_mean_base_c": T_mean_c,
        "delta_T_max_k": T_peak_c - operator["inlet_temp_c"],
        "relative_residual": residual,
        "converged": bool(np.isfinite(T_peak_c) and residual < 1e-6),
    }


def solve_matched_power_cht_case(
    geom: Dict[str, Any],
    flow: Dict[str, Any],
    heat_flux_2d: np.ndarray,
    inlet_temp_c: float = INLET_TEMP_C,
) -> Dict[str, Any]:
    """
    Solve steady-state 3D coupled solid-conduction + fluid advection-diffusion
    conjugate heat transfer (CHT) equation on the voxel grid:

        div(-k grad T) + rho * cp * (u_x dT/dx) = 0

    with:
    - Upwind advection in fluid cells (coupled fluid energy equation!)
    - Harmonic-mean thermal conductivity across solid-fluid interfaces (CHT coupling)
    - Dirichlet T = T_inlet at x=0 fluid inlet cells
    - Spatially varying heat flux q''(x, y) on bottom solid face (z=0)
    - Adiabatic top and side walls, zero-gradient convective outlet at x=nx-1
    """
    operator = _build_cht_linear_operator(geom, flow, inlet_temp_c=inlet_temp_c)
    return _solve_cht_with_operator(operator, heat_flux_2d)


_WORKER_BLAS_ENV_VARS: Tuple[str, ...] = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def _set_runtime_blas_threads_to_one() -> List[Tuple[Any, int]]:
    """Set loaded OpenBLAS library thread counts to 1, returning (setter, prev) restorers."""
    restorers: List[Tuple[Any, int]] = []
    if not os.path.exists("/proc/self/maps"):
        return restorers
    seen_paths = set()
    try:
        with open("/proc/self/maps", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if "openblas" in line.lower() and ".so" in line:
                    path = line.strip().split()[-1]
                    if os.path.isfile(path):
                        seen_paths.add(path)
    except OSError:
        return restorers
    for path in seen_paths:
        try:
            lib = ctypes.CDLL(path)
            for prefix in ("scipy_openblas_", "openblas_"):
                for suffix in ("64_", ""):
                    get_n = getattr(lib, f"{prefix}get_num_threads{suffix}", None)
                    set_n = getattr(lib, f"{prefix}set_num_threads{suffix}", None)
                    if get_n is not None and set_n is not None:
                        get_n.restype = ctypes.c_int
                        set_n.argtypes = [ctypes.c_int]
                        prev = int(get_n())
                        if prev > 1:
                            set_n(1)
                            restorers.append((set_n, prev))
        except Exception:
            continue
    return restorers


@contextlib.contextmanager
def _single_thread_blas() -> Iterator[None]:
    """Temporarily limit BLAS threadpools to 1 thread for deterministic reductions."""
    try:
        from threadpoolctl import threadpool_limits  # type: ignore[import-not-found]
    except ImportError:
        threadpool_limits = None

    if threadpool_limits is not None:
        with threadpool_limits(limits=1):
            yield
        return

    restorers = _set_runtime_blas_threads_to_one()
    try:
        yield
    finally:
        for set_n, prev in restorers:
            try:
                set_n(prev)
            except Exception:
                pass


def _init_cht_gate_worker() -> None:
    """Limit BLAS/OpenMP threads per worker process to avoid oversubscription."""
    for env_var in _WORKER_BLAS_ENV_VARS:
        os.environ[env_var] = "1"

    try:
        from threadpoolctl import threadpool_limits  # type: ignore[import-not-found]
    except ImportError:
        threadpool_limits = None

    if threadpool_limits is not None:
        threadpool_limits(limits=1)
        return

    _set_runtime_blas_threads_to_one()


def _evaluate_cht_gate_candidate(
    task: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Evaluate a single CHT gate candidate across coarse and fine grids for all
    precomputed unseen heat-flux maps.

    Top-level picklable worker helper for `ProcessPoolExecutor.map`.
    Returns `(candidate_record, grid_independence_entry)`.
    """
    cid: str = task["candidate_id"]
    coarse_grid: Tuple[int, int, int] = task["coarse_grid"]
    fine_grid: Tuple[int, int, int] = task["fine_grid"]
    target_pumping_power_w: float = task["target_pumping_power_w"]
    max_pressure_drop_pa: float = task["max_pressure_drop_pa"]
    friction_model: str = task["friction_model"]
    k_minor: Optional[float] = task["k_minor"]
    map_names: Tuple[str, ...] = task["map_names"]
    fine_heat_maps: Dict[str, np.ndarray] = task["fine_heat_maps"]
    coarse_heat_maps: Dict[str, np.ndarray] = task["coarse_heat_maps"]

    geom_fine = build_matched_power_geometry(cid, *fine_grid)
    flow_fine = _solve_matched_power_flow(
        geom_fine,
        target_pumping_power_w=target_pumping_power_w,
        max_pressure_drop_pa=max_pressure_drop_pa,
        friction_model=friction_model,
        k_minor=k_minor,
    )

    geom_coarse = build_matched_power_geometry(cid, *coarse_grid)
    flow_coarse = _solve_matched_power_flow(
        geom_coarse,
        target_pumping_power_w=target_pumping_power_w,
        max_pressure_drop_pa=max_pressure_drop_pa,
        friction_model=friction_model,
        k_minor=k_minor,
    )

    op_fine = _build_cht_linear_operator(geom_fine, flow_fine)
    op_coarse = _build_cht_linear_operator(geom_coarse, flow_coarse)

    per_map_fine_k: Dict[str, float] = {}
    per_map_coarse_k: Dict[str, float] = {}
    per_map_fine_peak_c: Dict[str, float] = {}
    per_map_grid_err_pct: Dict[str, float] = {}

    for m in map_names:
        res_fine = _solve_cht_with_operator(op_fine, fine_heat_maps[m])
        res_coarse = _solve_cht_with_operator(op_coarse, coarse_heat_maps[m])

        # Store true temperature rise delta_T_max_k = T_peak_c - inlet_temp_c in kelvin
        dt_fine = round(res_fine["delta_T_max_k"], 4)
        dt_coarse = round(res_coarse["delta_T_max_k"], 4)
        per_map_fine_k[m] = dt_fine
        per_map_coarse_k[m] = dt_coarse
        per_map_fine_peak_c[m] = round(res_fine["T_peak_c"], 4)

        err_pct = abs(dt_fine - dt_coarse) / max(abs(dt_fine), 1e-9) * 100.0
        per_map_grid_err_pct[m] = round(err_pct, 4)

    max_grid_err_pct = max(per_map_grid_err_pct.values())
    p_err_pct = (
        abs(flow_fine["pumping_power_w"] - target_pumping_power_w)
        / target_pumping_power_w
        * 100.0
    )

    grid_independence_entry: Dict[str, Any] = {
        "coarse_grid": list(coarse_grid),
        "fine_grid": list(fine_grid),
        "per_map_coarse_delta_t_k": per_map_coarse_k,
        "per_map_fine_delta_t_k": per_map_fine_k,
        "per_map_fine_peak_c": per_map_fine_peak_c,
        "per_map_grid_error_pct": per_map_grid_err_pct,
        "max_grid_independence_error_pct": round(max_grid_err_pct, 4),
        "pumping_power_error_pct": round(p_err_pct, 6),
    }

    conditions = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
    conditions["pumping_power_w"] = float(target_pumping_power_w)
    conditions["max_pressure_drop_pa"] = float(max_pressure_drop_pa)

    candidate_record: Dict[str, Any] = {
        "candidate_id": cid,
        "family": geom_fine["family"],
        "W_unseen_k": round(max(per_map_fine_k.values()), 4),
        "pressure_drop_pa": round(flow_fine["pressure_drop_pa"], 4),
        "flow_rate_lpm": round(flow_fine["flow_rate_lpm"], 4),
        "flow_rate_m3_s": flow_fine["flow_rate_m3_s"],
        "pumping_power_w": round(flow_fine["pumping_power_w"], 6),
        "wetted_area_cm2": round(geom_fine["wetted_area_cm2"], 4),
        "per_map_temperatures_k": per_map_fine_k,
        "per_map_peak_temperatures_c": per_map_fine_peak_c,
        "grid_independence_error_pct": round(max_grid_err_pct, 4),
        "evidence_tier": stage5_compare.EVIDENCE_TIER_HEURISTIC,
        "solver_model": "1d_plug_flow_3d_advection_conduction_heuristic",
        "conditions": conditions,
    }

    return candidate_record, grid_independence_entry


def run_matched_power_cht_gate_benchmark(
    candidates: Optional[Tuple[str, ...]] = None,
    coarse_grid: Tuple[int, int, int] = (40, 40, 8),
    fine_grid: Tuple[int, int, int] = (40, 80, 8),
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    reference_candidate_id: Optional[str] = None,
    min_flow_rate_lpm: Optional[float] = None,
    allow_high_power_override: bool = False,
    allow_high_drag_tpms_override: bool = False,
    friction_model: str = stage4_bc.DEFAULT_FRICTION_MODEL,
    k_minor: Optional[float] = None,
    command: Optional[str] = None,
    commit: Optional[str] = None,
    max_workers: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Run the fast built-in matched-power exploratory heuristic sanity check
    across all six locked unseen shifting heat maps, recording two-grid
    sensitivity and pumping-power matching.

    Runs the pre-CHT regime and low-drag screen first: uniform TPMS candidates
    exceeding `E_f <= 3.0` relative to `straight_ch_20_d50` are blocked by default
    without launching the heuristic solver unless `allow_high_drag_tpms_override=True`.

    When `max_workers` is `None`, small direct-LU grids (`<= DIRECT_LU_MAX_CELLS`)
    run sequentially in-process, while refined grids exceeding `DIRECT_LU_MAX_CELLS`
    dispatch independent candidates across a bounded `ProcessPoolExecutor`.

    This built-in 1D plug-flow + 3D advection-conduction heuristic always emits
    `EXPLORATORY_HEURISTIC` and can NEVER grant manufacturing approval or
    populate Section B (`CALIBRATED_NAVIER_STOKES_CHT`).
    """
    if max_workers is not None:
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
            raise ValueError(
                f"max_workers must be a positive integer or None, got {max_workers!r}"
            )

    regime = get_cht_regime_config(target_pumping_power_w)
    resolved_candidates: Tuple[str, ...] = (
        tuple(candidates)
        if candidates is not None
        else (
            regime["default_reference_candidate"],
            regime.get("default_primary_candidate") or "manifold_straight_ch_20_d50",
        )
    )

    regime_screen = screen_cht_regime(
        target_pumping_power_w=target_pumping_power_w,
        candidates=resolved_candidates,
        allow_high_power_override=allow_high_power_override,
        allow_high_drag_tpms_override=allow_high_drag_tpms_override,
    )
    if not regime_screen["allowed"]:
        return {
            "status": "BLOCKED",
            "evidence_tier": None,
            "regime_id": regime["regime_id"],
            "regime_screen": regime_screen,
            "candidates": [],
            "grid_independence": {},
            "pumping_power_check": None,
            "decision": None,
        }

    resolved_ref = _resolve_reference_candidate_id(
        resolved_candidates,
        target_pumping_power_w=target_pumping_power_w,
        explicit_reference_candidate_id=reference_candidate_id,
    )
    resolved_min_flow = (
        float(min_flow_rate_lpm)
        if min_flow_rate_lpm is not None
        else float(regime["min_flow_rate_lpm"])
    )

    map_names = tuple(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES)
    total_heat_load_w = _PHYSICAL_ENVELOPE["total_heat_load_w"]
    fine_heat_maps = {
        m: load_cases.generate_unseen_heat_map_flux(
            m,
            nx=fine_grid[0],
            ny=fine_grid[1],
            total_heat_load_w=total_heat_load_w,
        )
        for m in map_names
    }
    coarse_heat_maps = {
        m: load_cases.generate_unseen_heat_map_flux(
            m,
            nx=coarse_grid[0],
            ny=coarse_grid[1],
            total_heat_load_w=total_heat_load_w,
        )
        for m in map_names
    }

    tasks = [
        {
            "candidate_id": cid,
            "coarse_grid": coarse_grid,
            "fine_grid": fine_grid,
            "target_pumping_power_w": target_pumping_power_w,
            "max_pressure_drop_pa": max_pressure_drop_pa,
            "friction_model": friction_model,
            "k_minor": k_minor,
            "map_names": map_names,
            "fine_heat_maps": fine_heat_maps,
            "coarse_heat_maps": coarse_heat_maps,
        }
        for cid in resolved_candidates
    ]

    fine_cells = int(fine_grid[0]) * int(fine_grid[1]) * int(fine_grid[2])
    coarse_cells = int(coarse_grid[0]) * int(coarse_grid[1]) * int(coarse_grid[2])
    exceeds_direct_lu = (fine_cells > DIRECT_LU_MAX_CELLS) or (coarse_cells > DIRECT_LU_MAX_CELLS)

    run_sequential = (
        max_workers == 1
        or len(resolved_candidates) <= 1
        or (max_workers is None and not exceeds_direct_lu)
    )

    if run_sequential:
        with _single_thread_blas():
            evaluated = [_evaluate_cht_gate_candidate(task) for task in tasks]
    else:
        cpu_count = os.cpu_count() or 1
        requested_workers = cpu_count if max_workers is None else max_workers
        worker_count = min(requested_workers, len(resolved_candidates), cpu_count)
        if worker_count <= 1:
            with _single_thread_blas():
                evaluated = [_evaluate_cht_gate_candidate(task) for task in tasks]
        else:
            try:
                with ProcessPoolExecutor(
                    max_workers=worker_count,
                    initializer=_init_cht_gate_worker,
                ) as executor:
                    evaluated = list(executor.map(_evaluate_cht_gate_candidate, tasks))
            except (PermissionError, OSError):
                with _single_thread_blas():
                    evaluated = [_evaluate_cht_gate_candidate(task) for task in tasks]

    cht_records: List[Dict[str, Any]] = []
    grid_independence_summary: Dict[str, Any] = {}
    for candidate_record, grid_entry in evaluated:
        cht_records.append(candidate_record)
        grid_independence_summary[candidate_record["candidate_id"]] = grid_entry

    decision = stage5_compare.evaluate_two_regime_selection(
        cht_records,
        reference_candidate_id=resolved_ref,
        target_pumping_power_w=target_pumping_power_w,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        min_flow_rate_lpm=resolved_min_flow,
        command=command or "stage4_cfd.cht_gate.run_matched_power_cht_gate_benchmark",
        commit=commit,
    )

    return {
        "status": "COMPLETED",
        "evidence_tier": stage5_compare.EVIDENCE_TIER_HEURISTIC,
        "regime_id": regime["regime_id"],
        "regime_screen": regime_screen,
        "candidates": cht_records,
        "grid_independence": grid_independence_summary,
        "pumping_power_check": decision["hydraulic_screen"]["matched_pumping_power"],
        "decision": decision,
    }


def _infer_regime_pumping_power(
    regime_label: Optional[str],
    candidates: List[Dict[str, Any]],
) -> float:
    """Infer target pumping power (W) from regime label or candidate metadata."""
    for c in candidates:
        if c.get("target_pumping_power_w") is not None:
            return float(c["target_pumping_power_w"])
        cond = c.get("conditions", {})
        if isinstance(cond, dict) and cond.get("pumping_power_w") is not None:
            return float(cond["pumping_power_w"])

    if regime_label:
        lbl = str(regime_label).lower().replace("p", ".").replace("_", "")
        for p_val in (0.03, 0.15, 0.50):
            if f"{p_val:.2f}" in lbl:
                return p_val

    return stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W


def _is_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def validate_external_cht_candidate(
    candidate: Dict[str, Any],
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    max_grid_independence_error_pct: float = EXTERNAL_CHT_MAX_GRID_INDEPENDENCE_ERROR_PCT,
    max_continuity_residual: float = EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL,
    max_energy_residual: float = EXTERNAL_CHT_MAX_ENERGY_RESIDUAL,
    max_energy_balance_error_pct: float = EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT,
    max_wall_y_plus: float = EXTERNAL_CHT_MAX_WALL_Y_PLUS,
) -> Dict[str, Any]:
    """
    Strictly validate an external 3D Navier-Stokes CHT candidate record and its
    solver provenance before it can receive `CALIBRATED_NAVIER_STOKES_CHT`.

    Enforces Reynolds-regime turbulence modeling (`Re < 2100` laminar,
    `2100 <= Re < 4000` kOmegaSST or laminar with valid transitional sensitivity
    delta, `Re >= 4000` kOmegaSST required) and `max_wall_y_plus <= 1.0` for all
    `kOmegaSST` runs.

    Raises ValueError loudly if any provenance, convergence, energy balance,
    pumping-power, pressure-drop, turbulence/y+, per-map temperature, or
    grid-independence check fails.
    """
    if not isinstance(candidate, dict):
        raise ValueError("External CHT candidate record must be a dictionary")

    cid = candidate.get("candidate_id") or "unknown"
    prov_raw = candidate.get("provenance")
    prov = prov_raw if isinstance(prov_raw, dict) else {}

    def _get_prov(key: str) -> Any:
        if key in prov and prov[key] is not None:
            return prov[key]
        return candidate.get(key)

    errors: List[str] = []

    solver_name = _get_prov("solver_name")
    if not isinstance(solver_name, str) or not solver_name.strip():
        errors.append("missing or empty 'solver_name'")
    else:
        lower_solver = solver_name.strip().lower()
        if any(tok in lower_solver for tok in _DISALLOWED_EXTERNAL_SOLVER_TOKENS):
            errors.append(f"disallowed non-NS solver_name '{solver_name}'")

    solver_version = _get_prov("solver_version")
    if not isinstance(solver_version, str) or not solver_version.strip():
        errors.append("missing or empty 'solver_version'")

    coarse_cells = _get_prov("coarse_cell_count")
    fine_cells = _get_prov("fine_cell_count")
    if not _is_positive_int(coarse_cells):
        errors.append("missing or invalid 'coarse_cell_count' (must be positive int)")
    if not _is_positive_int(fine_cells):
        errors.append("missing or invalid 'fine_cell_count' (must be positive int)")
    if _is_positive_int(coarse_cells) and _is_positive_int(fine_cells) and fine_cells <= coarse_cells:
        errors.append(
            f"'fine_cell_count' ({fine_cells}) must be strictly greater than 'coarse_cell_count' ({coarse_cells})"
        )

    cont_res = _get_prov("continuity_residual")
    if not stage4_compare.is_finite_number(cont_res) or float(cont_res) < 0.0:
        errors.append("missing or invalid 'continuity_residual'")
    elif float(cont_res) > max_continuity_residual:
        errors.append(
            f"continuity_residual ({float(cont_res):.2e}) exceeds limit ({max_continuity_residual:.2e})"
        )

    energy_res = _get_prov("energy_residual")
    if not stage4_compare.is_finite_number(energy_res) or float(energy_res) < 0.0:
        errors.append("missing or invalid 'energy_residual'")
    elif float(energy_res) > max_energy_residual:
        errors.append(
            f"energy_residual ({float(energy_res):.2e}) exceeds limit ({max_energy_residual:.2e})"
        )

    eb_err = _get_prov("energy_balance_error_pct")
    if not stage4_compare.is_finite_number(eb_err) or float(eb_err) < 0.0:
        errors.append("missing or invalid 'energy_balance_error_pct'")
    elif float(eb_err) > max_energy_balance_error_pct:
        errors.append(
            f"energy_balance_error_pct ({float(eb_err):.2f}%) exceeds limit ({max_energy_balance_error_pct:.2f}%)"
        )

    grid_err = _get_prov("grid_independence_error_pct")
    if not stage4_compare.is_finite_number(grid_err) or float(grid_err) < 0.0:
        errors.append("missing or invalid 'grid_independence_error_pct'")
    elif float(grid_err) > max_grid_independence_error_pct:
        errors.append(
            f"grid_independence_error_pct ({float(grid_err):.2f}%) exceeds limit ({max_grid_independence_error_pct:.2f}%)"
        )

    # Validate hydraulic quantities, matched pumping power (<= 2%), and dP_max (<= 30 kPa)
    hyd = stage4_compare._extract_hydraulic_record(candidate)
    dp_pa = hyd["pressure_drop_pa"]
    p_pump_w = hyd["pumping_power_w"]
    max_p_err_pct = pumping_power_tolerance * 100.0
    computed_p_err_pct: Optional[float] = None
    if (
        dp_pa is None
        or p_pump_w is None
        or not stage4_compare.is_finite_number(dp_pa)
        or not stage4_compare.is_finite_number(p_pump_w)
    ):
        errors.append("missing or invalid hydraulic quantities ('pressure_drop_pa' and flow rate)")
    else:
        computed_p_err_pct = abs(p_pump_w - target_pumping_power_w) / max(target_pumping_power_w, 1e-12) * 100.0
        if computed_p_err_pct > max_p_err_pct:
            errors.append(
                f"pumping_power_error_pct ({computed_p_err_pct:.2f}%) exceeds limit ({max_p_err_pct:.2f}%)"
            )
        if dp_pa > max_pressure_drop_pa:
            errors.append(
                f"pressure_drop_pa ({dp_pa:.2f} Pa) exceeds dP_max ceiling ({max_pressure_drop_pa:.2f} Pa)"
            )

    reported_p_err = _get_prov("pumping_power_error_pct")
    if reported_p_err is not None:
        if not stage4_compare.is_finite_number(reported_p_err) or float(reported_p_err) < 0.0:
            errors.append("invalid 'pumping_power_error_pct'")
        elif float(reported_p_err) > max_p_err_pct:
            errors.append(
                f"reported pumping_power_error_pct ({float(reported_p_err):.2f}%) exceeds limit ({max_p_err_pct:.2f}%)"
            )

    # Validate measured Nusselt enhancement (E_Nu) and drag multiplier (E_f) relative to Darcy baseline
    e_nu = _get_prov("E_Nu")
    if not stage4_compare.is_finite_number(e_nu) or float(e_nu) <= 0.0:
        errors.append("missing or invalid 'E_Nu' (measured Nusselt enhancement relative to Darcy baseline must be > 0)")

    e_f = _get_prov("E_f")
    if not stage4_compare.is_finite_number(e_f) or float(e_f) <= 0.0:
        errors.append("missing or invalid 'E_f' (measured drag multiplier relative to Darcy baseline must be > 0)")

    # Validate Reynolds-regime turbulence model, wall y+, and transitional sensitivity audit
    turb_model_raw = _get_prov("turbulence_model")
    turb_model: Optional[str] = None
    if not isinstance(turb_model_raw, str) or not turb_model_raw.strip():
        errors.append(
            f"missing or empty 'turbulence_model' (must be one of {EXTERNAL_CHT_VALID_TURBULENCE_MODELS})"
        )
    else:
        turb_model_stripped = turb_model_raw.strip()
        if turb_model_stripped not in EXTERNAL_CHT_VALID_TURBULENCE_MODELS:
            errors.append(
                f"invalid 'turbulence_model' '{turb_model_stripped}' "
                f"(must be one of {EXTERNAL_CHT_VALID_TURBULENCE_MODELS})"
            )
        else:
            turb_model = turb_model_stripped

    re_raw = _get_prov("reynolds_number")
    re_val: Optional[float] = None
    if not stage4_compare.is_finite_number(re_raw) or float(re_raw) <= 0.0:
        errors.append("missing or invalid 'reynolds_number' (must be a finite number > 0)")
    else:
        re_val = float(re_raw)

    y_plus_raw = _get_prov("max_wall_y_plus")
    y_plus_val: Optional[float] = None
    if turb_model == "kOmegaSST":
        if not stage4_compare.is_finite_number(y_plus_raw) or float(y_plus_raw) < 0.0:
            errors.append(
                "missing or invalid 'max_wall_y_plus' (required finite value >= 0 for kOmegaSST runs)"
            )
        else:
            y_plus_val = float(y_plus_raw)
            if y_plus_val > float(max_wall_y_plus):
                errors.append(
                    f"max_wall_y_plus ({y_plus_val:.3f}) exceeds limit ({float(max_wall_y_plus):.2f}) for kOmegaSST"
                )
    elif y_plus_raw is not None:
        if not stage4_compare.is_finite_number(y_plus_raw) or float(y_plus_raw) < 0.0:
            errors.append("invalid 'max_wall_y_plus' (must be a finite number >= 0)")
        else:
            y_plus_val = float(y_plus_raw)

    trans_delta_raw = _get_prov("transitional_sensitivity_delta")
    normalized_trans_delta: Optional[Dict[str, Any]] = None
    if turb_model == "laminar" and re_val is not None:
        if re_val >= EXTERNAL_CHT_RE_TURBULENT_MIN:
            errors.append(
                f"turbulence_model='laminar' is rejected for turbulent flow "
                f"(reynolds_number={re_val:.1f} >= {EXTERNAL_CHT_RE_TURBULENT_MIN:.0f}); "
                f"use 'kOmegaSST' with max_wall_y_plus <= {float(max_wall_y_plus):.1f}"
            )
        elif re_val >= EXTERNAL_CHT_RE_TRANSITIONAL_MIN:
            if not isinstance(trans_delta_raw, dict):
                errors.append(
                    f"turbulence_model='laminar' in transitional regime "
                    f"({EXTERNAL_CHT_RE_TRANSITIONAL_MIN:.0f} <= reynolds_number={re_val:.1f} < "
                    f"{EXTERNAL_CHT_RE_TURBULENT_MIN:.0f}) requires a valid 'transitional_sensitivity_delta' "
                    f"audit comparing against 'kOmegaSST'"
                )
            else:
                comp_model = trans_delta_raw.get("comparison_turbulence_model")
                delta_w = trans_delta_raw.get("delta_W_unseen_k")
                delta_dp = trans_delta_raw.get("delta_dp_pct")
                comp_y_plus = trans_delta_raw.get("max_wall_y_plus")
                delta_errors: List[str] = []
                if not isinstance(comp_model, str) or comp_model.strip() != "kOmegaSST":
                    delta_errors.append("comparison_turbulence_model must be 'kOmegaSST'")
                if not stage4_compare.is_finite_number(delta_w):
                    delta_errors.append("missing or non-finite 'delta_W_unseen_k'")
                elif abs(float(delta_w)) > EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_W_K:
                    delta_errors.append(
                        f"|delta_W_unseen_k| ({abs(float(delta_w)):.3f} K) exceeds limit "
                        f"({EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_W_K:.2f} K)"
                    )
                if not stage4_compare.is_finite_number(delta_dp):
                    delta_errors.append("missing or non-finite 'delta_dp_pct'")
                elif abs(float(delta_dp)) > EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_DP_PCT:
                    delta_errors.append(
                        f"|delta_dp_pct| ({abs(float(delta_dp)):.2f}%) exceeds limit "
                        f"({EXTERNAL_CHT_MAX_TRANSITIONAL_DELTA_DP_PCT:.2f}%)"
                    )
                if comp_y_plus is not None:
                    if not stage4_compare.is_finite_number(comp_y_plus) or float(comp_y_plus) < 0.0:
                        delta_errors.append("invalid 'max_wall_y_plus' in transitional_sensitivity_delta")
                    elif float(comp_y_plus) > float(max_wall_y_plus):
                        delta_errors.append(
                            f"transitional_sensitivity_delta max_wall_y_plus ({float(comp_y_plus):.3f}) "
                            f"exceeds limit ({float(max_wall_y_plus):.2f})"
                        )
                if delta_errors:
                    errors.append(
                        "invalid 'transitional_sensitivity_delta': " + ", ".join(delta_errors)
                    )
                else:
                    normalized_trans_delta = {
                        "comparison_turbulence_model": "kOmegaSST",
                        "delta_W_unseen_k": float(delta_w),
                        "delta_dp_pct": float(delta_dp),
                    }
                    if comp_y_plus is not None:
                        normalized_trans_delta["max_wall_y_plus"] = float(comp_y_plus)

    # Validate all 6 locked unseen shifting heat maps are present and finite
    per_map_valid = False
    try:
        per_map = load_cases.extract_per_map_temperatures(candidate)
        all_per_map_finite = True
        for m, val in per_map.items():
            if not stage4_compare.is_finite_number(val):
                errors.append(f"non-finite temperature for unseen map '{m}'")
                all_per_map_finite = False
        per_map_valid = bool(per_map) and all_per_map_finite
    except ValueError as exc:
        errors.append(str(exc))
        per_map = {}

    if "W_unseen_k" in candidate and candidate["W_unseen_k"] is not None:
        raw_w = candidate["W_unseen_k"]
        if not stage4_compare.is_finite_number(raw_w):
            errors.append(f"non-finite or invalid 'W_unseen_k': {raw_w!r}")
        elif per_map_valid:
            computed_w = float(max(per_map.values()))
            if abs(float(raw_w) - computed_w) > load_cases.W_UNSEEN_CONSISTENCY_TOL_K:
                errors.append(
                    f"W_unseen_k ({float(raw_w):.4f}) does not match "
                    f"max(per_map_temperatures_k) ({computed_w:.4f})"
                )

    # Optionally validate sequestered fresh confirmation maps if present
    fresh_map_raw = (
        candidate.get("fresh_map_temperatures_k")
        or candidate.get("per_map_fresh_temperatures_k")
    )
    fresh_map_validated: Optional[Dict[str, float]] = None
    if fresh_map_raw is not None:
        if not isinstance(fresh_map_raw, dict):
            errors.append("invalid 'fresh_map_temperatures_k' (must be a dict)")
        else:
            missing_fresh = [
                m for m in load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES
                if m not in fresh_map_raw
            ]
            if missing_fresh:
                errors.append(f"missing fresh confirmation heat maps: {missing_fresh}")
            else:
                fresh_map_validated = {}
                for m in load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES:
                    val = fresh_map_raw[m]
                    if not stage4_compare.is_finite_number(val):
                        errors.append(f"non-finite temperature for fresh confirmation map '{m}'")
                    else:
                        fresh_map_validated[m] = float(val)

    if errors:
        raise ValueError(
            f"External CHT provenance validation failed for candidate '{cid}': "
            + "; ".join(errors)
        )

    is_tpms = stage5_compare.is_tpms_candidate(cid, candidate.get("family"))
    crossover_eval = evaluate_crossover_threshold(
        e_nu=float(e_nu),
        e_f=float(e_f),
        target_pumping_power_w=target_pumping_power_w,
        is_tpms=is_tpms,
        candidate_id=cid,
        family=candidate.get("family"),
    )

    computed_w = float(max(per_map.values()))
    rec = dict(candidate)
    rec["per_map_temperatures_k"] = per_map
    rec["W_unseen_k"] = computed_w
    if fresh_map_validated is not None:
        rec["fresh_map_temperatures_k"] = fresh_map_validated
        rec["W_fresh_k"] = float(max(fresh_map_validated.values()))
    rec["grid_independence_error_pct"] = float(grid_err)
    rec["E_Nu"] = float(e_nu)
    rec["E_f"] = float(e_f)
    rec["crossover_evaluation"] = crossover_eval
    provenance_out: Dict[str, Any] = {
        "solver_name": solver_name.strip(),
        "solver_version": solver_version.strip(),
        "coarse_cell_count": int(coarse_cells),
        "fine_cell_count": int(fine_cells),
        "continuity_residual": float(cont_res),
        "energy_residual": float(energy_res),
        "energy_balance_error_pct": float(eb_err),
        "pumping_power_error_pct": round(float(computed_p_err_pct), 6),
        "grid_independence_error_pct": float(grid_err),
        "E_Nu": float(e_nu),
        "E_f": float(e_f),
        "turbulence_model": turb_model,
        "reynolds_number": re_val,
        "max_wall_y_plus": y_plus_val,
    }
    if normalized_trans_delta is not None:
        provenance_out["transitional_sensitivity_delta"] = normalized_trans_delta
    rec["provenance"] = provenance_out
    return rec


def evaluate_external_cht_results(
    cht_candidates: Union[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]],
    target_pumping_power_w: Optional[float] = None,
    reference_candidate_id: Optional[str] = None,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    max_grid_independence_error_pct: float = EXTERNAL_CHT_MAX_GRID_INDEPENDENCE_ERROR_PCT,
    max_cht_grid_error_pct: Optional[float] = None,
    max_continuity_residual: float = EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL,
    max_energy_residual: float = EXTERNAL_CHT_MAX_ENERGY_RESIDUAL,
    max_energy_balance_error_pct: float = EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT,
    min_flow_rate_lpm: Optional[float] = None,
    allow_high_power_override: bool = False,
    allow_high_drag_tpms_override: bool = False,
    max_tpms_drag_ratio_ef: float = CHT_TPMS_MAX_DRAG_RATIO_EF,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validate externally run 3D Navier-Stokes CHT CFD results (e.g. OpenFOAM
    ``chtMultiRegionFoam`` / ``chtMultiRegionSimpleFoam``) against the strict
    provenance schema, ``E_f <= 3.0`` uniform-TPMS drag gate, regime crossover
    policy, and two-regime matched-power CHT verification gate.

    Runs the pre-CHT regime and drag screen first: uniform TPMS candidates with
    ``E_f > 3.0`` relative to ``straight_ch_20_d50`` are blocked by default
    (without promoting to ``CALIBRATED_NAVIER_STOKES_CHT``) unless
    ``allow_high_drag_tpms_override=True``.

    This is the ONLY entry point permitted to assign ``CALIBRATED_NAVIER_STOKES_CHT``,
    and only after every candidate passes all provenance, convergence, energy
    balance, pumping-power, pressure-drop, E_Nu/E_f, and grid-independence checks.

    Accepts either:
    - A single-regime list of candidate records (e.g., straight-channel or
      low-drag candidates at 0.03 W or 0.15 W), OR
    - A 2-regime (or 3-regime with optional 0.50 W) dictionary mapping regime
      names (e.g. ``{"low_power_0p03w": [...], "nominal_0p15w": [...]}``) to
      candidate lists.

    Strictly rejects any record tagged non-CHT (e.g. ``EXPLORATORY_DARCY`` or
    ``EXPLORATORY_HEURISTIC``) to prevent tier mixing.
    """
    resolved_grid_limit = (
        float(max_cht_grid_error_pct)
        if max_cht_grid_error_pct is not None
        else float(max_grid_independence_error_pct)
    )

    if isinstance(cht_candidates, dict):
        return evaluate_two_regime_external_cht_study(
            cht_candidates,
            pumping_power_tolerance=pumping_power_tolerance,
            max_pressure_drop_pa=max_pressure_drop_pa,
            max_cht_grid_error_pct=resolved_grid_limit,
            max_continuity_residual=max_continuity_residual,
            max_energy_residual=max_energy_residual,
            max_energy_balance_error_pct=max_energy_balance_error_pct,
            allow_high_power_override=allow_high_power_override,
            allow_high_drag_tpms_override=allow_high_drag_tpms_override,
            max_tpms_drag_ratio_ef=max_tpms_drag_ratio_ef,
            command=command or "stage4_cfd.cht_gate.evaluate_external_cht_results",
            commit=commit,
        )

    if not cht_candidates:
        raise ValueError("At least one external CHT candidate record is required")

    resolved_power = (
        float(target_pumping_power_w)
        if target_pumping_power_w is not None
        else _infer_regime_pumping_power(None, cht_candidates)
    )

    regime = get_cht_regime_config(resolved_power)
    regime_screen = screen_cht_regime(
        target_pumping_power_w=resolved_power,
        candidates=cht_candidates,
        allow_high_power_override=allow_high_power_override,
        allow_high_drag_tpms_override=allow_high_drag_tpms_override,
        max_tpms_drag_ratio_ef=max_tpms_drag_ratio_ef,
    )
    if not regime_screen["allowed"]:
        blocked_drag_candidates = [
            {
                "candidate_id": cid,
                "is_tpms": det["is_tpms"],
                "E_f": det["E_f"],
                "E_f_source": det["E_f_source"],
                "drag_screen_verdict": det["verdict"],
                "baseline_candidate_id": regime["default_reference_candidate"],
            }
            for cid, det in regime_screen["drag_screen_details"].items()
        ]
        return {
            "status": "BLOCKED",
            "evidence_tier": None,
            "regime_id": regime["regime_id"],
            "regime_screen": regime_screen,
            "reference_candidate_id": regime["default_reference_candidate"],
            "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
            "n_candidates_total": len(cht_candidates),
            "n_surviving_finalists": 0,
            "n_rejected": 0,
            "surviving_finalists": [],
            "rejected_candidates": [],
            "drag_screen_summary": {
                "drag_screen_verdict": regime_screen["drag_screen_verdict"],
                "max_tpms_drag_ratio_ef": regime_screen["max_tpms_drag_ratio_ef"],
                "reference_candidate_id": regime["default_reference_candidate"],
                "override_applied": regime_screen["override_applied"],
                "blocked_candidates": list(regime_screen["blocked_candidates"]),
                "reason": regime_screen["reason"],
                "candidates": blocked_drag_candidates,
            },
            "crossover_summary": {
                "regime_id": regime["regime_id"],
                "crossover_policy": regime["crossover_policy"],
                "crossover_verdict": "BLOCKED",
                "reason": regime_screen["reason"],
                "candidates": [],
            },
            "two_regime_verdict": "BLOCKED",
        }

    normalized: List[Dict[str, Any]] = []
    for c in cht_candidates:
        if isinstance(c, dict):
            tier = c.get("evidence_tier")
            if tier is not None and tier != stage5_compare.EVIDENCE_TIER_CHT:
                raise ValueError(
                    f"Cannot ingest non-CHT record '{c.get('candidate_id', 'unknown')}' "
                    f"with evidence_tier='{tier}' into CALIBRATED_NAVIER_STOKES_CHT gate."
                )
        validated = validate_external_cht_candidate(
            c,
            target_pumping_power_w=resolved_power,
            pumping_power_tolerance=pumping_power_tolerance,
            max_pressure_drop_pa=max_pressure_drop_pa,
            max_grid_independence_error_pct=resolved_grid_limit,
            max_continuity_residual=max_continuity_residual,
            max_energy_residual=max_energy_residual,
            max_energy_balance_error_pct=max_energy_balance_error_pct,
        )
        validated["evidence_tier"] = stage5_compare.EVIDENCE_TIER_CHT
        if "conditions" not in validated or not validated["conditions"]:
            cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
            cond["pumping_power_w"] = resolved_power
            cond["max_pressure_drop_pa"] = float(max_pressure_drop_pa)
            validated["conditions"] = cond
        normalized.append(validated)

    resolved_ref = _resolve_reference_candidate_id(
        [c["candidate_id"] for c in normalized],
        target_pumping_power_w=resolved_power,
        explicit_reference_candidate_id=reference_candidate_id,
    )
    resolved_min_flow = (
        float(min_flow_rate_lpm)
        if min_flow_rate_lpm is not None
        else float(regime["min_flow_rate_lpm"])
    )

    decision = stage5_compare.evaluate_two_regime_selection(
        normalized,
        reference_candidate_id=resolved_ref,
        target_pumping_power_w=resolved_power,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        min_flow_rate_lpm=resolved_min_flow,
        max_cht_grid_error_pct=resolved_grid_limit,
        command=command or "stage4_cfd.cht_gate.evaluate_external_cht_results",
        commit=commit,
    )

    normalized_by_id = {c["candidate_id"]: c for c in normalized}
    ref_norm = normalized_by_id.get(resolved_ref, {})
    ref_w_fresh = ref_norm.get("W_fresh_k")

    crossover_candidates: List[Dict[str, Any]] = []
    drag_screen_candidates: List[Dict[str, Any]] = []
    fresh_candidates: List[Dict[str, Any]] = []
    any_tpms_crossed = False

    for finalist in decision["surviving_finalists"]:
        cid = finalist["candidate_id"]
        ce = finalist.get("crossover_evaluation") or {}
        det = regime_screen["drag_screen_details"].get(cid, {})
        norm_rec = normalized_by_id.get(cid, {})
        w_fresh = norm_rec.get("W_fresh_k")
        g_fresh = (
            round(float(ref_w_fresh) - float(w_fresh), 4)
            if (ref_w_fresh is not None and w_fresh is not None)
            else None
        )

        drag_entry = {
            "candidate_id": cid,
            "family": finalist["family"],
            "is_tpms": stage5_compare.is_tpms_candidate(cid, finalist["family"]),
            "E_f": finalist.get("E_f"),
            "max_E_f": regime_screen["max_tpms_drag_ratio_ef"],
            "drag_screen_verdict": det.get("verdict", "PASS"),
            "baseline_candidate_id": resolved_ref,
            "W_unseen_k": finalist["W_unseen_k"],
            "W_reference_minus_candidate_k": finalist["W_reference_minus_candidate_k"],
            "beats_reference_on_W_unseen": finalist["W_reference_minus_candidate_k"] > 0.0,
        }
        if w_fresh is not None:
            drag_entry["W_fresh_k"] = float(w_fresh)
            drag_entry["W_fresh_reference_minus_candidate_k"] = g_fresh
            fresh_candidates.append({
                "candidate_id": cid,
                "family": finalist["family"],
                "W_fresh_k": float(w_fresh),
                "W_fresh_reference_minus_candidate_k": g_fresh,
                "fresh_map_temperatures_k": norm_rec.get("fresh_map_temperatures_k"),
            })
        drag_screen_candidates.append(drag_entry)

        if cid != resolved_ref:
            beats_ref = finalist["W_reference_minus_candidate_k"] > 0.0
            meets_thresh = bool(ce.get("meets_crossover_threshold", False))
            if beats_ref and meets_thresh:
                any_tpms_crossed = True
            crossover_candidates.append({
                "candidate_id": cid,
                "family": finalist["family"],
                "E_Nu": finalist.get("E_Nu"),
                "E_f": finalist.get("E_f"),
                "W_unseen_k": finalist["W_unseen_k"],
                "W_reference_minus_candidate_k": finalist["W_reference_minus_candidate_k"],
                "worst_map_regression_k": finalist["worst_map_regression_k"],
                "worst_counterexample_map": finalist["worst_counterexample_map"],
                "meets_crossover_threshold": meets_thresh,
                "matched_threshold_tier": ce.get("matched_threshold_tier"),
                "crossover_status": ce.get("crossover_status"),
                "beats_reference_on_W_unseen": beats_ref,
            })

    decision["status"] = "COMPLETED"
    decision["regime_id"] = regime["regime_id"]
    decision["regime_screen"] = regime_screen
    decision["drag_screen_summary"] = {
        "drag_screen_verdict": regime_screen["drag_screen_verdict"],
        "max_tpms_drag_ratio_ef": regime_screen["max_tpms_drag_ratio_ef"],
        "reference_candidate_id": resolved_ref,
        "override_applied": regime_screen["override_applied"],
        "blocked_candidates": list(regime_screen["blocked_candidates"]),
        "candidates": drag_screen_candidates,
    }
    if fresh_candidates:
        decision["fresh_confirmation_summary"] = {
            "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
            "reference_candidate_id": resolved_ref,
            "reference_W_fresh_k": float(ref_w_fresh) if ref_w_fresh is not None else None,
            "candidates": fresh_candidates,
        }
    decision["crossover_summary"] = {
        "regime_id": regime["regime_id"],
        "reference_candidate_id": resolved_ref,
        "crossover_policy": regime["crossover_policy"],
        "required_thresholds": [t["label"] for t in regime["crossover_thresholds"]],
        "crossover_verdict": "PASS" if any_tpms_crossed else "FAIL",
        "candidates": crossover_candidates,
    }
    return decision


def evaluate_two_regime_external_cht_study(
    regime_batches: Dict[str, List[Dict[str, Any]]],
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    max_cht_grid_error_pct: float = stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
    max_continuity_residual: float = EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL,
    max_energy_residual: float = EXTERNAL_CHT_MAX_ENERGY_RESIDUAL,
    max_energy_balance_error_pct: float = EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT,
    allow_high_power_override: bool = False,
    allow_high_drag_tpms_override: bool = False,
    max_tpms_drag_ratio_ef: float = CHT_TPMS_MAX_DRAG_RATIO_EF,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Evaluate a multi-regime (0.03 W and 0.15 W, plus optional 0.50 W) external
    3D Navier-Stokes CHT falsification study across all 6 locked unseen heat maps.

    Returns per-regime decisions, envelope/pumping-power/grid-independence checks,
    drag-screen summaries, and per-map keep-or-overturn verdicts for every regime.
    """
    if not regime_batches:
        raise ValueError("regime_batches must contain at least one pumping-power regime")

    regime_decisions: Dict[str, Dict[str, Any]] = {}
    regime_summaries: Dict[str, Dict[str, Any]] = {}
    all_envelopes_passed = True
    all_gates_passed = True

    for regime_name, candidates in regime_batches.items():
        inferred_power = _infer_regime_pumping_power(regime_name, candidates)
        decision = evaluate_external_cht_results(
            candidates,
            target_pumping_power_w=inferred_power,
            pumping_power_tolerance=pumping_power_tolerance,
            max_pressure_drop_pa=max_pressure_drop_pa,
            max_cht_grid_error_pct=max_cht_grid_error_pct,
            max_continuity_residual=max_continuity_residual,
            max_energy_residual=max_energy_residual,
            max_energy_balance_error_pct=max_energy_balance_error_pct,
            allow_high_power_override=allow_high_power_override,
            allow_high_drag_tpms_override=allow_high_drag_tpms_override,
            max_tpms_drag_ratio_ef=max_tpms_drag_ratio_ef,
            command=command or "stage4_cfd.cht_gate.evaluate_two_regime_external_cht_study",
            commit=commit,
        )
        regime_decisions[regime_name] = decision
        if decision.get("status") == "BLOCKED":
            all_gates_passed = False
            regime_summaries[regime_name] = {
                "power_regime": regime_name,
                "target_pumping_power_w": inferred_power,
                "reference_candidate_id": decision["reference_candidate_id"],
                "selected_candidate_id": decision["reference_candidate_id"],
                "cht_falsification_verdict": "BLOCKED",
                "two_regime_verdict": "BLOCKED",
                "envelope_passed": False,
                "per_map_decisions": {},
                "candidates_evaluated": [],
            }
            continue

        env_ok = bool(decision["envelope_verification"]["matched"])
        gate_ok = decision["two_regime_verdict"] != "FAIL"
        all_envelopes_passed = all_envelopes_passed and env_ok
        all_gates_passed = all_gates_passed and gate_ok

        regime_summaries[regime_name] = {
            "power_regime": decision["power_regime"],
            "target_pumping_power_w": decision["target_pumping_power_w"],
            "reference_candidate_id": decision["reference_candidate_id"],
            "selected_candidate_id": decision["selected_candidate_id"],
            "cht_falsification_verdict": decision["cht_falsification_verdict"],
            "two_regime_verdict": decision["two_regime_verdict"],
            "envelope_passed": env_ok,
            "per_map_decisions": decision["per_map_decisions"],
            "candidates_evaluated": [f["candidate_id"] for f in decision["surviving_finalists"]],
        }

    if not all_gates_passed or not all_envelopes_passed:
        overall_verdict = "INCONCLUSIVE_GATE_FAILED"
    elif any(
        s["cht_falsification_verdict"] == "OVERTURN_DARCY_RANKING"
        for s in regime_summaries.values()
    ):
        overall_verdict = "OVERTURN_DARCY_RANKING"
    else:
        overall_verdict = "KEEP_STRAIGHT_CHANNEL"

    return {
        "evidence_tier": stage5_compare.EVIDENCE_TIER_CHT,
        "n_regimes": len(regime_decisions),
        "regimes": regime_decisions,
        "regime_summaries": regime_summaries,
        "all_envelopes_passed": all_envelopes_passed,
        "all_quality_gates_passed": all_gates_passed,
        "overall_cht_falsification_verdict": overall_verdict,
        "expected_candidates": list(CHT_FALSIFICATION_CANDIDATES),
        "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
    }
