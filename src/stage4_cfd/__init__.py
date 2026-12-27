"""
Stage 4 CFD: Matched-power Conjugate Heat Transfer (CHT) verification gate.

Provides a reproducible matched-power CHT verification harness comparing
`diamond_p3_t00` and `straight_ch_12_d50` across all six locked unseen
shifting heat maps with pumping-power matching (0.15 W +/- 2%) and
two-grid (coarse vs fine) grid-independence error reporting.
"""

from .cht_gate import (
    CHT_FALSIFICATION_CANDIDATES,
    CHT_HIGH_POWER_BLOCK_THRESHOLD_W,
    CHT_PRIMARY_CANDIDATES,
    CHT_REGIME_CONFIGS,
    CHT_TPMS_MAX_DRAG_RATIO_EF,
    PRIOR_MEASURED_TPMS_DRAG_RATIOS,
    SUPPORTED_CHT_CANDIDATES,
    SUPPORTED_CHT_GEOMETRIES,
    TRANSITIONAL_OVERLAP_STATUS,
    get_cht_regime_config,
    screen_cht_regime,
    evaluate_crossover_threshold,
    build_matched_power_geometry,
    solve_matched_power_cht_case,
    run_matched_power_cht_gate_benchmark,
    validate_external_cht_candidate,
    evaluate_external_cht_results,
    evaluate_two_regime_external_cht_study,
)
from .openfoam_protocol import (
    MAX_WALL_INFLATION_EXPANSION_RATIO,
    MAX_WALL_Y_PLUS_TURBULENT,
    OPENFOAM_SOLVER,
    RE_TRANSITIONAL_MIN,
    RE_TURBULENT_MIN,
    build_openfoam_cht_protocol,
    compute_candidate_wall_inflation,
    compute_wall_inflation_sizing,
    estimate_candidate_reynolds_number,
    generate_openfoam_case_spec,
    select_turbulence_model,
    write_openfoam_protocol_manifest,
)

__all__ = [
    "CHT_FALSIFICATION_CANDIDATES",
    "CHT_HIGH_POWER_BLOCK_THRESHOLD_W",
    "CHT_PRIMARY_CANDIDATES",
    "CHT_REGIME_CONFIGS",
    "CHT_TPMS_MAX_DRAG_RATIO_EF",
    "MAX_WALL_INFLATION_EXPANSION_RATIO",
    "MAX_WALL_Y_PLUS_TURBULENT",
    "OPENFOAM_SOLVER",
    "PRIOR_MEASURED_TPMS_DRAG_RATIOS",
    "RE_TRANSITIONAL_MIN",
    "RE_TURBULENT_MIN",
    "SUPPORTED_CHT_CANDIDATES",
    "SUPPORTED_CHT_GEOMETRIES",
    "TRANSITIONAL_OVERLAP_STATUS",
    "build_matched_power_geometry",
    "build_openfoam_cht_protocol",
    "compute_candidate_wall_inflation",
    "compute_wall_inflation_sizing",
    "estimate_candidate_reynolds_number",
    "evaluate_crossover_threshold",
    "evaluate_external_cht_results",
    "evaluate_two_regime_external_cht_study",
    "generate_openfoam_case_spec",
    "get_cht_regime_config",
    "run_matched_power_cht_gate_benchmark",
    "screen_cht_regime",
    "select_turbulence_model",
    "solve_matched_power_cht_case",
    "validate_external_cht_candidate",
    "write_openfoam_protocol_manifest",
]
