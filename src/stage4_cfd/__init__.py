"""
Stage 4 CFD: Matched-power Conjugate Heat Transfer (CHT) verification gate.

Provides a reproducible matched-power CHT verification harness comparing
`diamond_p3_t00` and `straight_ch_12_d50` across all six locked unseen
shifting heat maps with pumping-power matching (0.15 W +/- 2%) and
two-grid (coarse vs fine) grid-independence error reporting.
"""

from .cht_gate import (
    build_matched_power_geometry,
    solve_matched_power_cht_case,
    run_matched_power_cht_gate_benchmark,
    validate_external_cht_candidate,
    evaluate_external_cht_results,
)

__all__ = [
    "build_matched_power_geometry",
    "solve_matched_power_cht_case",
    "run_matched_power_cht_gate_benchmark",
    "validate_external_cht_candidate",
    "evaluate_external_cht_results",
]
