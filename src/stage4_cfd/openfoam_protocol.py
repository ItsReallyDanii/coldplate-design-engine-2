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
from typing import Any, Dict, Tuple

from stage4_cfd import cht_gate
from stage4_sim import compare as stage4_compare
from stage5_thermal import compare as stage5_compare, load_cases


OPENFOAM_SOLVER = "chtMultiRegionFoam"
DEFAULT_COARSE_GRID_MM = 0.50
DEFAULT_FINE_GRID_MM = 0.40
DEFAULT_COARSE_CELLS: Tuple[int, int, int] = (40, 40, 8)
DEFAULT_FINE_CELLS: Tuple[int, int, int] = (50, 50, 10)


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
        regimes[key] = {
            "regime_id": key,
            "target_pumping_power_w": float(cfg["target_pumping_power_w"]),
            "pumping_power_tolerance": float(cfg["pumping_power_tolerance"]),
            "max_pressure_drop_pa": float(cfg["max_pressure_drop_pa"]),
            "reference_candidate_id": str(cfg["reference_candidate_id"]),
            "candidates": list(candidates),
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
                "turbulence_model": "laminar_or_kOmegaSST_lowRe",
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
            "per_map_decisions",
            "cht_falsification_verdict",
        ],
    }


def generate_openfoam_case_spec(
    candidate_id: str,
    target_pumping_power_w: float,
    heat_map_name: str,
    grid_level: str = "fine",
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
