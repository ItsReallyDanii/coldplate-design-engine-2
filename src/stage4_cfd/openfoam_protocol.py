"""
Reproducible OpenFOAM `chtMultiRegionFoam` 2-regime 3D Navier-Stokes CHT
falsification protocol specification and manifest generator.

Defines the locked physical domain, thermophysical properties, 2-regime
(0.03 W and 0.15 W, plus optional 0.50 W) pumping-power matching protocol,
two-grid mesh-independence criteria, and external JSON ingestion contract
for `stage4_cfd.cht_gate.evaluate_external_cht_results`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from stage4_cfd import cht_gate
from stage4_sim import compare as stage4_compare
from stage5_thermal import compare as stage5_compare, load_cases


OPENFOAM_SOLVER = "chtMultiRegionFoam"
DEFAULT_COARSE_GRID_MM = 0.50
DEFAULT_FINE_GRID_MM = 0.40
DEFAULT_COARSE_CELLS: Tuple[int, int, int] = (40, 40, 8)
DEFAULT_FINE_CELLS: Tuple[int, int, int] = (50, 50, 10)

# Reynolds-regime turbulence selection constants (canonical thresholds shared with cht_gate)
RE_TRANSITIONAL_MIN = cht_gate.EXTERNAL_CHT_RE_TRANSITIONAL_MIN  # 2100.0
RE_TURBULENT_MIN = cht_gate.EXTERNAL_CHT_RE_TURBULENT_MIN        # 4000.0
TURBULENCE_MODEL_LAMINAR = "laminar"
TURBULENCE_MODEL_KOMEGA_SST = "kOmegaSST"
VALID_TURBULENCE_MODELS = cht_gate.EXTERNAL_CHT_VALID_TURBULENCE_MODELS
MAX_WALL_Y_PLUS_TURBULENT = cht_gate.EXTERNAL_CHT_MAX_WALL_Y_PLUS  # 1.0

# Calibrated bulk Reynolds numbers at P_pump = 0.15 W grounded in OpenFOAM CHT audits
# (straight_ch_10_d50: 4,551-5,317; straight_ch_20_d50: 1,941-2,197; diamond_p3_t00: 1,046-1,048).
_REFERENCE_RE_AT_0P15W: Dict[str, float] = {
    "straight_ch_10_d50": 4713.0,
    "straight_ch_12_d50": 3800.0,
    "straight_ch_16_d50": 2800.0,
    "straight_ch_20_d50": 2197.0,
    "straight_ch_24_d50": 1780.0,
    "straight_ch_28_d50": 1490.0,
    "straight_ch_32_d50": 1280.0,
    "manifold_straight_ch_16_d50": 3300.0,
    "manifold_straight_ch_20_d50": 2600.0,
    "manifold_straight_ch_24_d50": 2150.0,
    "primitive_p4_t00": 1480.0,
    "gyroid_p3_t00": 1250.0,
    "diamond_p3_t00": 1047.0,
    "diamond_p4_t00": 820.0,
}
_REFERENCE_POWER_W = 0.15
_RE_POWER_SCALING_EXPONENT = 0.42


def estimate_candidate_reynolds_number(
    candidate_id: str,
    target_pumping_power_w: float,
) -> float:
    """
    Deterministically estimate bulk Reynolds number for a supported CHT candidate
    at ``target_pumping_power_w`` (W) on the locked 20 mm x 20 mm x 4 mm domain.
    """
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported CHT protocol candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )
    if (
        not stage4_compare.is_finite_number(target_pumping_power_w)
        or float(target_pumping_power_w) <= 0.0
    ):
        raise ValueError(
            f"target_pumping_power_w must be a finite positive number, got {target_pumping_power_w!r}"
        )

    re_ref = _REFERENCE_RE_AT_0P15W[candidate_id]
    scale = (float(target_pumping_power_w) / _REFERENCE_POWER_W) ** _RE_POWER_SCALING_EXPONENT
    return round(float(re_ref * scale), 2)


def select_turbulence_model(reynolds_number: float) -> Dict[str, Any]:
    """
    Deterministic Reynolds-regime turbulence model selector for OpenFOAM CHT:
    - ``Re < 2100`` -> ``laminar``, ``transitional_sensitivity_required = False``, ``max_wall_y_plus_target = None``
    - ``2100 <= Re < 4000`` -> ``kOmegaSST``, ``transitional_sensitivity_required = True``, ``max_wall_y_plus_target = 1.0``
    - ``Re >= 4000`` -> ``kOmegaSST``, ``transitional_sensitivity_required = False``, ``max_wall_y_plus_target = 1.0``
    """
    if not stage4_compare.is_finite_number(reynolds_number) or float(reynolds_number) < 0.0:
        raise ValueError(
            f"reynolds_number must be a finite non-negative number, got {reynolds_number!r}"
        )

    re_val = float(reynolds_number)
    if re_val < RE_TRANSITIONAL_MIN:
        return {
            "estimated_reynolds_number": re_val,
            "flow_regime": "laminar",
            "turbulence_model": TURBULENCE_MODEL_LAMINAR,
            "max_wall_y_plus_target": None,
            "transitional_sensitivity_required": False,
        }
    if re_val < RE_TURBULENT_MIN:
        return {
            "estimated_reynolds_number": re_val,
            "flow_regime": "transitional",
            "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
            "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
            "transitional_sensitivity_required": True,
        }
    return {
        "estimated_reynolds_number": re_val,
        "flow_regime": "turbulent",
        "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
        "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
        "transitional_sensitivity_required": False,
    }


def build_openfoam_cht_protocol(
    include_high_power_0p50w: bool = False,
    candidates: Tuple[str, ...] = cht_gate.CHT_FALSIFICATION_CANDIDATES,
    coarse_grid: Tuple[int, int, int] = DEFAULT_COARSE_CELLS,
    fine_grid: Tuple[int, int, int] = DEFAULT_FINE_CELLS,
) -> Dict[str, Any]:
    """
    Build the reproducible OpenFOAM ``chtMultiRegionFoam`` 2-regime
    (0.03 W and 0.15 W, with optional 0.50 W check) falsification protocol
    on the locked 20 mm x 20 mm x 4 mm copper/water domain.
    """
    for cid in candidates:
        if cid not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
            raise ValueError(
                f"Unsupported CHT protocol candidate '{cid}'. "
                f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
            )

    regime_keys = ["low_power_0p03w", "nominal_0p15w"]
    if include_high_power_0p50w:
        regime_keys.append("high_power_0p50w")

    regimes: Dict[str, Dict[str, Any]] = {}
    for key in regime_keys:
        cfg = stage5_compare.POWER_REGIME_DEFAULTS[key]
        target_p_w = float(cfg["target_pumping_power_w"])
        candidate_turbulence_specs = {
            cid: select_turbulence_model(estimate_candidate_reynolds_number(cid, target_p_w))
            for cid in candidates
        }
        regimes[key] = {
            "regime_id": key,
            "target_pumping_power_w": target_p_w,
            "pumping_power_tolerance": float(cfg["pumping_power_tolerance"]),
            "max_pressure_drop_pa": float(cfg["max_pressure_drop_pa"]),
            "reference_candidate_id": str(cfg["reference_candidate_id"]),
            "candidates": list(candidates),
            "candidate_turbulence_specs": candidate_turbulence_specs,
            "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
            "n_simulations_per_grid": len(candidates) * len(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_simulations_two_grid": 2 * len(candidates) * len(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_simulations_with_fresh_two_grid": 2 * len(candidates) * len(load_cases.ALL_LOCKED_HEAT_MAP_NAMES),
        }

    return {
        "protocol_version": "1.1.0",
        "protocol_id": "openfoam_chtMultiRegionFoam_2regime_falsification",
        "solver": OPENFOAM_SOLVER,
        "evidence_tier": stage5_compare.EVIDENCE_TIER_CHT,
        "locked_envelope": {
            "size_mm": list(cht_gate.DOMAIN_SIZE_MM),
            "solid_material": "copper",
            "k_solid_w_m_k": cht_gate.COPPER_K_W_M_K,
            "fluid": "water",
            "inlet_temperature_c": cht_gate.INLET_TEMP_C,
            "fluid_rho_kg_m3": cht_gate.WATER_RHO_KG_M3,
            "fluid_cp_j_kg_k": cht_gate.WATER_CP_J_KG_K,
            "fluid_mu_pa_s": cht_gate.WATER_MU_PA_S,
            "fluid_k_w_m_k": cht_gate.WATER_K_W_M_K,
            "total_heat_load_w": 100.0,
            "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
            "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
            "max_grid_independence_error_pct": stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
        },
        "tpms_drag_gate": {
            "max_E_f": cht_gate.CHT_TPMS_MAX_DRAG_RATIO_EF,
            "reference_candidate_id": stage5_compare.DEFAULT_REFERENCE_CANDIDATE,
            "policy": "BLOCK_UNIFORM_TPMS_ABOVE_MAX_EF",
        },
        "regions": {
            "fluid": {
                "type": "fluid",
                "thermophysical_model": "heRhoThermo<pureMixture<constTransport<hConstThermo<rhoConst>>>>",
                "turbulence_model": "reynolds_regime_selected",
                "turbulence_selection_rule": {
                    "laminar_max_re_exclusive": float(RE_TRANSITIONAL_MIN),
                    "transitional_re_range": [float(RE_TRANSITIONAL_MIN), float(RE_TURBULENT_MIN)],
                    "turbulent_min_re_inclusive": float(RE_TURBULENT_MIN),
                    "laminar_model": TURBULENCE_MODEL_LAMINAR,
                    "transitional_model": TURBULENCE_MODEL_KOMEGA_SST,
                    "turbulent_model": TURBULENCE_MODEL_KOMEGA_SST,
                    "transitional_sensitivity_required": True,
                    "max_wall_y_plus_turbulent": float(MAX_WALL_Y_PLUS_TURBULENT),
                },
                "inlet_bc": {"U": "flowRateInletVelocity_or_fixedPressure", "T": "fixedValue 298.15 K"},
                "outlet_bc": {"p_rgh": "fixedValue 0 Pa", "U": "zeroGradient", "T": "zeroGradient"},
                "interface_bc": {"T": "compressible::turbulentTemperatureCoupledBaffleMixed"},
            },
            "solid": {
                "type": "solid",
                "thermophysical_model": "heSolidThermo<pureMixture<constIsoSolidTransport<hConstThermo<rhoConst>>>>",
                "bottom_wall_bc": {
                    "T": "externalWallHeatFluxTemperature (mapped 2D q''(x,y) integrating to 100.0 W)",
                },
                "top_and_side_walls_bc": {"T": "zeroGradient (adiabatic)"},
                "interface_bc": {"T": "compressible::turbulentTemperatureCoupledBaffleMixed"},
            },
        },
        "pumping_power_matching": {
            "method": "secant_iteration_on_inlet_pressure_or_flow_rate",
            "objective": "|dP * Q - P_target| / P_target <= 0.02",
            "pressure_ceiling": "dP <= 30000 Pa",
            "convergence_residuals": {"p_rgh": 1e-6, "U": 1e-6, "h": 1e-7},
        },
        "mesh_independence": {
            "coarse_grid": list(coarse_grid),
            "fine_grid": list(fine_grid),
            "coarse_voxel_mm": DEFAULT_COARSE_GRID_MM,
            "fine_voxel_mm": DEFAULT_FINE_GRID_MM,
            "max_allowed_error_pct": stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
            "metric": "max_m |DeltaT_peak_fine(m) - DeltaT_peak_coarse(m)| / DeltaT_peak_fine(m) * 100%",
        },
        "candidates": list(candidates),
        "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
        "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
        "regimes": regimes,
        "required_report_fields": [
            "per_map_peak_temp_rise_k",
            "W_reference_minus_candidate_k",
            "W_fresh_k",
            "E_f",
            "drag_screen_verdict",
            "pumping_power_error_pct",
            "grid_independence_error_pct",
            "turbulence_model",
            "reynolds_number",
            "max_wall_y_plus",
            "per_map_decisions",
            "cht_falsification_verdict",
        ],
    }


def generate_openfoam_case_spec(
    candidate_id: str,
    target_pumping_power_w: float,
    heat_map_name: str,
    grid_level: str = "fine",
    estimated_reynolds_number: Optional[float] = None,
) -> Dict[str, Any]:
    """Generate a single-case OpenFOAM ``chtMultiRegionFoam`` run specification."""
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(f"Unsupported candidate '{candidate_id}'")
    if heat_map_name not in load_cases.ALL_LOCKED_HEAT_MAP_NAMES:
        raise ValueError(f"Unsupported heat map '{heat_map_name}'")
    if grid_level not in ("coarse", "fine"):
        raise ValueError(f"grid_level must be 'coarse' or 'fine', got '{grid_level}'")

    regime_id, ref_id = stage5_compare.select_power_regime_reference(target_pumping_power_w)
    grid = DEFAULT_FINE_CELLS if grid_level == "fine" else DEFAULT_COARSE_CELLS
    re_est = (
        float(estimated_reynolds_number)
        if estimated_reynolds_number is not None
        else estimate_candidate_reynolds_number(candidate_id, float(target_pumping_power_w))
    )
    turb_spec = select_turbulence_model(re_est)

    return {
        "case_id": f"{candidate_id}_{regime_id}_{heat_map_name}_{grid_level}",
        "solver": OPENFOAM_SOLVER,
        "candidate_id": candidate_id,
        "regime_id": regime_id,
        "reference_candidate_id": ref_id,
        "target_pumping_power_w": float(target_pumping_power_w),
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
        "heat_map_name": heat_map_name,
        "grid_level": grid_level,
        "grid_cells": list(grid),
        "estimated_reynolds_number": turb_spec["estimated_reynolds_number"],
        "flow_regime": turb_spec["flow_regime"],
        "turbulence_model": turb_spec["turbulence_model"],
        "max_wall_y_plus_target": turb_spec["max_wall_y_plus_target"],
        "transitional_sensitivity_required": turb_spec["transitional_sensitivity_required"],
        "conditions": {
            **dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
            "pumping_power_w": float(target_pumping_power_w),
        },
    }


def write_openfoam_protocol_manifest(
    output_path: str,
    include_high_power_0p50w: bool = False,
) -> Path:
    """Write the OpenFOAM 2-regime CHT falsification protocol manifest to JSON."""
    protocol = build_openfoam_cht_protocol(include_high_power_0p50w=include_high_power_0p50w)
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(protocol, indent=2), encoding="utf-8")
    return path
