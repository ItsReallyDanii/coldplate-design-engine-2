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
    CHT_REGIME_CONFIGS,
    SUPPORTED_CHT_CANDIDATES,
    SUPPORTED_CHT_GEOMETRIES,
    build_matched_power_geometry,
    evaluate_crossover_threshold,
    evaluate_external_cht_results,
    evaluate_two_regime_external_cht_study,
    get_cht_regime_config,
    run_matched_power_cht_gate_benchmark,
    screen_cht_regime,
    solve_matched_power_cht_case,
    validate_external_cht_candidate,
)
from .openfoam_importer import (
    extract_case_metrics,
    import_two_grid_openfoam_candidate,
    parse_check_mesh_log,
    parse_cht_solver_log,
    parse_surface_field_value_dat,
)
from .openfoam_protocol import (
    OPENFOAM_SOLVER,
    OPENFOAM_STEADY_SOLVER,
    apply_unseen_heat_map_to_case,
    build_openfoam_cht_protocol,
    generate_openfoam_case,
    generate_openfoam_case_spec,
    generate_straight_channel_blockmesh_dict,
    generate_tpms_stl,
    write_openfoam_protocol_manifest,
)
from .openfoam_runner import (
    MeshQualityError,
    PumpingPowerInfeasibleError,
    build_and_check_mesh,
    match_pumping_power_secant,
    run_openfoam_candidate_two_grid,
    run_openfoam_grid_level,
    verify_check_mesh_result,
)

__all__ = [
    "CHT_FALSIFICATION_CANDIDATES",
    "CHT_HIGH_POWER_BLOCK_THRESHOLD_W",
    "CHT_REGIME_CONFIGS",
    "OPENFOAM_SOLVER",
    "OPENFOAM_STEADY_SOLVER",
    "SUPPORTED_CHT_CANDIDATES",
    "SUPPORTED_CHT_GEOMETRIES",
    "MeshQualityError",
    "PumpingPowerInfeasibleError",
    "apply_unseen_heat_map_to_case",
    "build_and_check_mesh",
    "build_matched_power_geometry",
    "build_openfoam_cht_protocol",
    "evaluate_crossover_threshold",
    "evaluate_external_cht_results",
    "evaluate_two_regime_external_cht_study",
    "extract_case_metrics",
    "generate_openfoam_case",
    "generate_openfoam_case_spec",
    "generate_straight_channel_blockmesh_dict",
    "generate_tpms_stl",
    "get_cht_regime_config",
    "import_two_grid_openfoam_candidate",
    "match_pumping_power_secant",
    "parse_check_mesh_log",
    "parse_cht_solver_log",
    "parse_surface_field_value_dat",
    "run_matched_power_cht_gate_benchmark",
    "run_openfoam_candidate_two_grid",
    "run_openfoam_grid_level",
    "screen_cht_regime",
    "solve_matched_power_cht_case",
    "validate_external_cht_candidate",
    "verify_check_mesh_result",
    "write_openfoam_protocol_manifest",
]
