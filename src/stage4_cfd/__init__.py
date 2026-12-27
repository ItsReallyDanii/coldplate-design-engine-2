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
    OPENFOAM_SOLVER,
    build_openfoam_cht_protocol,
    generate_openfoam_case_spec,
    write_openfoam_protocol_manifest,
)

__all__ = [
    "CHT_FALSIFICATION_CANDIDATES",
    "CHT_HIGH_POWER_BLOCK_THRESHOLD_W",
    "CHT_PRIMARY_CANDIDATES",
    "CHT_REGIME_CONFIGS",
    "CHT_TPMS_MAX_DRAG_RATIO_EF",
    "OPENFOAM_SOLVER",
    "PRIOR_MEASURED_TPMS_DRAG_RATIOS",
    "SUPPORTED_CHT_CANDIDATES",
    "SUPPORTED_CHT_GEOMETRIES",
    "build_matched_power_geometry",
    "build_openfoam_cht_protocol",
    "evaluate_crossover_threshold",
    "evaluate_external_cht_results",
    "evaluate_two_regime_external_cht_study",
    "generate_openfoam_case_spec",
    "get_cht_regime_config",
    "run_matched_power_cht_gate_benchmark",
    "screen_cht_regime",
    "solve_matched_power_cht_case",
    "validate_external_cht_candidate",
    "write_openfoam_protocol_manifest",
]
