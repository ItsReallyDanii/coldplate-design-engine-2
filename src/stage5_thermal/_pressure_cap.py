"""Package-private pressure-cap normalization and infeasible-record helpers for Stage 5.

Centralizes Stage 5 pressure-cap feasibility extraction and infeasible-candidate
record formatting so ``load_cases.py``, ``compare.py``, ``metrics.py``, and
``provenance.py`` share one canonical source of truth with consistent finite-number
coercion via ``stage4_sim.compare._coerce_float`` and ``is_finite_number``.
"""

from typing import Any, Dict, Iterable, Optional

from stage4_sim.compare import _coerce_float, is_finite_number


def _as_dict(value: Any) -> Dict[str, Any]:
    """Return ``value`` if it is a dict, otherwise an empty dict."""
    return value if isinstance(value, dict) else {}


def _first_non_none(values: Iterable[Any]) -> Any:
    """Return the first element in ``values`` that is not ``None``."""
    for value in values:
        if value is not None:
            return value
    return None


def normalize_pressure_cap_status(
    *,
    pressure_drop_candidates: Iterable[Any] = (),
    max_pressure_drop_candidates: Iterable[Any] = (),
    exceeds_candidates: Iterable[Any] = (),
    feasible_candidates: Iterable[Any] = (),
) -> Dict[str, Any]:
    """Normalize pressure-cap status from ordered fallback candidate sequences.

    Numeric fields (``pressure_drop_pa`` and ``max_pressure_drop_pa``) are coerced
    via ``_coerce_float`` and guarded with ``is_finite_number``. Boolean flags
    (``exceeds_max_pressure_drop`` and ``pressure_cap_feasible``) default to
    feasible (``exceeds_max_pressure_drop=False``, ``pressure_cap_feasible=True``,
    ``max_pressure_drop_pa=None``) when no pressure cap is configured.
    """
    raw_dp = _first_non_none(pressure_drop_candidates)
    dp_pa = _coerce_float(raw_dp) if raw_dp is not None else None

    raw_max_dp = _first_non_none(max_pressure_drop_candidates)
    max_dp = _coerce_float(raw_max_dp) if raw_max_dp is not None else None

    raw_exceeds_val = _first_non_none(exceeds_candidates)
    raw_exceeds = bool(raw_exceeds_val) if raw_exceeds_val is not None else None

    raw_feasible_val = _first_non_none(feasible_candidates)
    raw_feasible = bool(raw_feasible_val) if raw_feasible_val is not None else None

    computed_exceeds = (
        is_finite_number(max_dp)
        and is_finite_number(dp_pa)
        and float(dp_pa) > float(max_dp)
    )
    exceeds = bool(
        (raw_exceeds is True)
        or (raw_feasible is False)
        or computed_exceeds
    )
    feasible = not exceeds

    return {
        'pressure_drop_pa': dp_pa,
        'max_pressure_drop_pa': max_dp,
        'exceeds_max_pressure_drop': exceeds,
        'pressure_cap_feasible': feasible,
    }


def extract_stage4_pressure_cap_status(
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
    si = _as_dict(solver_info)
    met = _as_dict(metrics)
    prov = _as_dict(provenance)
    entry = _as_dict(summary_entry)

    prov_sim = _as_dict(prov.get('simulation'))
    scaling = si.get('pumping_power_scaling')
    if not isinstance(scaling, dict):
        scaling = prov_sim.get('pumping_power_scaling')
    scaling = _as_dict(scaling)

    sim_q = _as_dict(met.get('simulated_quantities'))
    dp_dict = _as_dict(sim_q.get('pressure_drop'))
    met_si = _as_dict(met.get('solver_info'))
    prov_bc = _as_dict(prov_sim.get('boundary_conditions'))

    return normalize_pressure_cap_status(
        pressure_drop_candidates=(
            dp_dict.get('pressure_drop_pa'),
            scaling.get('scaled_pressure_drop_pa'),
            entry.get('pressure_drop_pa'),
        ),
        max_pressure_drop_candidates=(
            scaling.get('max_pressure_drop_pa'),
            si.get('max_pressure_drop_pa'),
            dp_dict.get('max_pressure_drop_pa'),
            met_si.get('max_pressure_drop_pa'),
            entry.get('max_pressure_drop_pa'),
            prov_bc.get('max_pressure_drop_pa'),
        ),
        exceeds_candidates=(
            scaling.get('exceeds_max_pressure_drop'),
            si.get('exceeds_max_pressure_drop'),
            dp_dict.get('exceeds_max_pressure_drop'),
            met_si.get('exceeds_max_pressure_drop'),
            entry.get('exceeds_max_pressure_drop'),
        ),
        feasible_candidates=(
            scaling.get('pressure_cap_feasible'),
            si.get('pressure_cap_feasible'),
            dp_dict.get('pressure_cap_feasible'),
            met_si.get('pressure_cap_feasible'),
            entry.get('pressure_cap_feasible'),
        ),
    )


def extract_stage5_result_pressure_cap_status(
    result: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Extract normalized pressure-cap feasibility status from a Stage 5 result dict."""
    res = _as_dict(result)
    prov = _as_dict(res.get('provenance'))
    s4_src = _as_dict(prov.get('stage4_source'))
    s4_prov = _as_dict(s4_src.get('provenance'))
    s4_sim = _as_dict(s4_prov.get('simulation'))
    s4_scaling = _as_dict(s4_sim.get('pumping_power_scaling'))
    s4_bc = _as_dict(s4_sim.get('boundary_conditions'))

    metrics = _as_dict(res.get('metrics'))
    met_si = _as_dict(metrics.get('solver_info'))
    flow_q = _as_dict(metrics.get('flow_simulated_quantities'))
    dp_dict = _as_dict(flow_q.get('pressure_drop'))
    bc = _as_dict(res.get('boundary_conditions'))

    return normalize_pressure_cap_status(
        pressure_drop_candidates=(
            res.get('pressure_drop_pa'),
            dp_dict.get('pressure_drop_pa'),
            s4_scaling.get('scaled_pressure_drop_pa'),
        ),
        max_pressure_drop_candidates=(
            res.get('max_pressure_drop_pa'),
            s4_src.get('max_pressure_drop_pa'),
            met_si.get('max_pressure_drop_pa'),
            dp_dict.get('max_pressure_drop_pa'),
            s4_scaling.get('max_pressure_drop_pa'),
            s4_bc.get('max_pressure_drop_pa'),
            bc.get('max_pressure_drop_pa'),
        ),
        exceeds_candidates=(
            res.get('exceeds_max_pressure_drop'),
            s4_src.get('exceeds_max_pressure_drop'),
            met_si.get('exceeds_max_pressure_drop'),
            dp_dict.get('exceeds_max_pressure_drop'),
            s4_scaling.get('exceeds_max_pressure_drop'),
        ),
        feasible_candidates=(
            res.get('pressure_cap_feasible'),
            s4_src.get('pressure_cap_feasible'),
            met_si.get('pressure_cap_feasible'),
            dp_dict.get('pressure_cap_feasible'),
            s4_scaling.get('pressure_cap_feasible'),
        ),
    )


def extract_candidate_pressure_cap_status(
    candidate: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Extract normalized pressure-cap feasibility status from a loaded Stage 4 candidate dict."""
    cand = _as_dict(candidate)
    s4_solver_info = _as_dict(cand.get('solver_info'))
    s4_scaling = _as_dict(s4_solver_info.get('pumping_power_scaling'))
    s4_metrics = _as_dict(cand.get('metrics'))
    sim_q = _as_dict(s4_metrics.get('simulated_quantities'))
    dp_dict = _as_dict(sim_q.get('pressure_drop'))

    return normalize_pressure_cap_status(
        pressure_drop_candidates=(
            cand.get('pressure_drop_pa'),
            dp_dict.get('pressure_drop_pa'),
            s4_scaling.get('scaled_pressure_drop_pa'),
        ),
        max_pressure_drop_candidates=(
            cand.get('max_pressure_drop_pa'),
            s4_scaling.get('max_pressure_drop_pa'),
            dp_dict.get('max_pressure_drop_pa'),
        ),
        exceeds_candidates=(
            cand.get('exceeds_max_pressure_drop'),
            s4_scaling.get('exceeds_max_pressure_drop'),
            dp_dict.get('exceeds_max_pressure_drop'),
        ),
        feasible_candidates=(
            cand.get('pressure_cap_feasible'),
            s4_scaling.get('pressure_cap_feasible'),
            dp_dict.get('pressure_cap_feasible'),
        ),
    )


def build_infeasible_record(
    candidate_id: str,
    cap_status: Dict[str, Any],
) -> Dict[str, Any]:
    """Create a normalized 6-key infeasible candidate report entry."""
    status = _as_dict(cap_status)
    dp_pa = status.get('pressure_drop_pa')
    max_dp = status.get('max_pressure_drop_pa')
    if is_finite_number(dp_pa) and is_finite_number(max_dp):
        reason = (
            f"Uncapped pressure drop {float(dp_pa):.2f} Pa exceeds "
            f"max_pressure_drop_pa ceiling {float(max_dp):.2f} Pa"
        )
    else:
        reason = "Flagged pressure_cap_feasible=False / exceeds_max_pressure_drop=True"
    return {
        'candidate_id': candidate_id,
        'pressure_drop_pa': float(dp_pa) if is_finite_number(dp_pa) else dp_pa,
        'max_pressure_drop_pa': float(max_dp) if is_finite_number(max_dp) else max_dp,
        'exceeds_max_pressure_drop': True,
        'pressure_cap_feasible': False,
        'reason': reason,
    }
