"""
Comparison framework for Stage 5 thermal validation.

Compares candidates under matched thermal boundary conditions.
"""

import numpy as np
from typing import Dict, List, Any, Optional, Tuple


def _extract_target_pumping_power(result: Dict[str, Any]) -> Optional[float]:
    """Extract target hydraulic pumping power (W) from a Stage 5 result."""
    if result.get('target_pumping_power_w') is not None:
        return float(result['target_pumping_power_w'])
    bc = result.get('boundary_conditions', {})
    if bc.get('target_pumping_power_w') is not None:
        return float(bc['target_pumping_power_w'])
    stage4_prov = (
        result.get('provenance', {})
        .get('stage4_source', {})
        .get('provenance', {})
    )
    sim_bc = stage4_prov.get('simulation', {}).get('boundary_conditions', {})
    if sim_bc.get('target_pumping_power_w') is not None:
        return float(sim_bc['target_pumping_power_w'])
    scaling = stage4_prov.get('simulation', {}).get('pumping_power_scaling', {})
    if scaling.get('target_pumping_power_w') is not None:
        return float(scaling['target_pumping_power_w'])
    return None


def _extract_measured_pumping_power(result: Dict[str, Any]) -> Optional[float]:
    """Extract simulated Stage 4 pumping power (W) carried into Stage 5."""
    flow_q = result.get('metrics', {}).get('flow_simulated_quantities', {})
    pp = flow_q.get('pumping_power')
    if isinstance(pp, dict) and pp.get('pumping_power_w') is not None:
        return float(pp['pumping_power_w'])
    dp = flow_q.get('pressure_drop', {}).get('pressure_drop_pa')
    q = flow_q.get('flow_rate', {}).get('flow_rate_m3_s')
    if dp is not None and q is not None:
        return float(dp) * float(q)
    return None


def _extract_heatmap_suite_signature(result: Dict[str, Any]) -> Optional[Tuple[Any, ...]]:
    """Extract canonical heat map suite signature (suite_id, suite_hash, splits)."""
    hs = result.get('hotspot_evaluation')
    if isinstance(hs, dict):
        return (
            hs.get('suite_id'),
            hs.get('suite_hash'),
            tuple(sorted(hs.get('splits', {}).keys())),
        )
    bc = result.get('boundary_conditions', {})
    if bc.get('heatmap_suite_id') is not None or bc.get('heatmap_suite_hash') is not None:
        return (
            bc.get('heatmap_suite_id'),
            bc.get('heatmap_suite_hash'),
            (),
        )
    return None


def verify_comparison_preconditions(
    results: List[Dict[str, Any]],
    pumping_power_rel_tol: float = 0.005
) -> Dict[str, Any]:
    """Verify all Stage 5 comparison preconditions (fail-closed guard).

    Checks:
    1. Matched thermal boundary conditions across all candidates.
    2. Matching target hydraulic pumping power across candidates (and that
       measured pumping power matches target within ``pumping_power_rel_tol``
       when equal-pumping-power mode is active).
    3. Matching locked heat map suite ID, checksum hash, and evaluated splits.

    Returns:
        Dictionary with ``passed`` (bool) and ``errors`` (list of strings)
    """
    if len(results) < 2:
        return {'passed': True, 'errors': []}

    from . import boundary_conditions

    errors: List[str] = []

    # 1. Thermal boundary conditions match
    bc_ref = results[0].get('boundary_conditions', {})
    for idx, result in enumerate(results[1:], start=1):
        bc = result.get('boundary_conditions', {})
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
        else:
            ref_target = target_powers[0]
            for r, tp in zip(results, target_powers):
                if abs(tp - ref_target) > pumping_power_rel_tol * max(abs(ref_target), 1e-15):
                    errors.append(
                        f"Target pumping power mismatch: "
                        f"{results[0].get('candidate_id')}={ref_target} W vs "
                        f"{r.get('candidate_id')}={tp} W"
                    )
                    break

            # Also verify measured pumping power matches target when present
            measured_powers = [_extract_measured_pumping_power(r) for r in results]
            if all(p is not None for p in measured_powers):
                for r, mp in zip(results, measured_powers):
                    rel_err = abs(mp - ref_target) / max(abs(ref_target), 1e-15)
                    if rel_err > pumping_power_rel_tol:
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

    return {
        'passed': len(errors) == 0,
        'errors': errors,
    }


def verify_matched_thermal_conditions(
    results: List[Dict[str, Any]],
    pumping_power_rel_tol: float = 0.005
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
    return check['passed']


def _get_split_W(result: Dict[str, Any], split: str) -> float:
    """Extract W = max_m (T_peak(m) - T_inlet) for a given split."""
    hs = result.get('hotspot_evaluation', {})
    split_data = hs.get('splits', {}).get(split, {})
    if 'W_c' in split_data:
        return float(split_data['W_c'])
    if 'worst_case_peak_temp_rise_c' in split_data:
        return float(split_data['worst_case_peak_temp_rise_c'])
    return float('inf')


def rank_candidates_by_thermal_performance(
    results: List[Dict[str, Any]],
    split: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Rank candidates by thermal performance.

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

    has_hotspot = bool(results) and all(
        isinstance(r.get('hotspot_evaluation'), dict)
        and bool(r['hotspot_evaluation'].get('splits'))
        for r in results
    )

    active_split = split
    if active_split is None and has_hotspot:
        # Default to 'dev' split for candidate selection to avoid overfitting to held_out
        if all('dev' in r['hotspot_evaluation']['splits'] for r in results):
            active_split = 'dev'
        else:
            first_splits = list(results[0]['hotspot_evaluation']['splits'].keys())
            active_split = first_splits[0] if first_splits else None

    if active_split is not None:
        return sorted(
            results,
            key=lambda r: (
                _get_split_W(r, active_split),
                get_thermal_resistance(r),
                get_peak_temperature(r),
            )
        )

    # Legacy single-case ranking: sort by thermal resistance, then peak temperature
    return sorted(
        results,
        key=lambda r: (get_thermal_resistance(r), get_peak_temperature(r))
    )


def rank_candidates_by_split(
    results: List[Dict[str, Any]],
    splits: Tuple[str, ...] = ('dev', 'held_out')
) -> Dict[str, List[Dict[str, Any]]]:
    """Rank candidates separately for each requested hotspot split by W."""
    rankings: Dict[str, List[Dict[str, Any]]] = {}
    for split_name in splits:
        if all(
            isinstance(r.get('hotspot_evaluation'), dict)
            and split_name in r['hotspot_evaluation'].get('splits', {})
            for r in results
        ):
            rankings[split_name] = rank_candidates_by_thermal_performance(
                results, split=split_name
            )
    return rankings


def compute_comparison_metrics(
    results: List[Dict[str, Any]],
    fail_closed: bool = True,
    pumping_power_rel_tol: float = 0.005
) -> Dict[str, Any]:
    """
    Compute comparison metrics across candidates.

    Fails closed (raises ``ValueError``) when ``fail_closed=True`` and compared
    candidates differ in target pumping power, thermal BCs, or heat map suites.
    
    Args:
        results: List of candidate result dictionaries
        fail_closed: Whether to raise ValueError on precondition mismatch
        pumping_power_rel_tol: Relative tolerance for pumping power verification
        
    Returns:
        Comparison metrics dictionary
    """
    if not results:
        return {}

    preconditions = verify_comparison_preconditions(
        results, pumping_power_rel_tol=pumping_power_rel_tol
    )
    if fail_closed and not preconditions['passed']:
        raise ValueError(
            "Stage 5 comparison failed closed due to mismatched conditions: "
            + "; ".join(preconditions['errors'])
        )
    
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
    comparison: Dict[str, Any] = {
        'n_candidates': len(results),
        'candidate_ids': candidate_ids,
        'preconditions_verified': preconditions['passed'],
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

    # Include per-split worst-case peak temperature rise W if hotspot evaluations present
    if all(isinstance(r.get('hotspot_evaluation'), dict) for r in results):
        hs_ref = results[0]['hotspot_evaluation']
        split_names = list(hs_ref.get('splits', {}).keys())
        hotspot_splits: Dict[str, Any] = {}
        for split_name in split_names:
            W_vals = [_get_split_W(r, split_name) for r in results]
            W_arr = np.array(W_vals, dtype=float)
            ranked_split = rank_candidates_by_thermal_performance(results, split=split_name)
            hotspot_splits[split_name] = {
                'metric': 'W = max_m (T_peak(m) - T_inlet)',
                'values_c': W_vals,
                'best_W_c': float(np.min(W_arr)),
                'worst_W_c': float(np.max(W_arr)),
                'mean_W_c': float(np.mean(W_arr)),
                'std_W_c': float(np.std(W_arr)),
                'best_candidate': ranked_split[0]['candidate_id'],
                'ranking': [r['candidate_id'] for r in ranked_split],
                'label': 'SIMULATED',
            }

        comparison['hotspot_suite'] = {
            'suite_id': hs_ref.get('suite_id'),
            'suite_hash': hs_ref.get('suite_hash'),
            'locked': hs_ref.get('locked', True),
            'splits': hotspot_splits,
        }
    
    return comparison


def generate_comparison_summary(
    results: List[Dict[str, Any]],
    comparison: Dict[str, Any],
    fail_closed: bool = True,
    pumping_power_rel_tol: float = 0.005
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
        if not preconditions['passed']:
            raise ValueError(
                "Stage 5 comparison report failed closed: "
                + "; ".join(preconditions['errors'])
            )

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

    # Per-split shifting-hotspot worst-case temperature rise W tables
    if 'hotspot_suite' in comparison:
        hs_comp = comparison['hotspot_suite']
        lines.append("## Shifting-Hotspot Benchmark Splits (W = max_m (T_peak(m) - T_inlet))\n")
        lines.append(f"- **Suite ID:** `{hs_comp['suite_id']}` (locked={hs_comp['locked']})")
        lines.append(f"- **Suite Hash:** `{hs_comp['suite_hash'][:16]}...`")
        lines.append("")

        for split_name, split_stats in hs_comp['splits'].items():
            ranked_split = rank_candidates_by_thermal_performance(results, split=split_name)
            lines.append(f"### Split: `{split_name}` (Best: {split_stats['best_candidate']}, W = {split_stats['best_W_c']:.2f} °C)\n")
            lines.append("| Rank | Candidate | W (°C) | Worst Map | T_peak_worst (°C) |")
            lines.append("|------|-----------|--------|-----------|-------------------|")
            for idx, res in enumerate(ranked_split, 1):
                split_info = res['hotspot_evaluation']['splits'][split_name]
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
