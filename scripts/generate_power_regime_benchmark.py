#!/usr/bin/env python3
"""
Deterministic generator for the calibrated equal-power benchmark artifact
(`data/calibrated_power_regime_benchmark.json`).

Executes post-PR-#93/#94 Stage 4 `turbulent_dw` flow and Stage 5 coupled
3D advection-conduction thermal solvers across all six locked unseen shifting
heat maps at `0.03 W`, `0.15 W`, and `0.50 W` on the locked `20x20x4 mm`
copper/water envelope (`0.5 mm` voxels, `1.0 mm` copper baseplate,
`k_solid = 385 W/m-K`, `100 W`, `dP <= 30 kPa`).

Usage:
    python scripts/generate_power_regime_benchmark.py
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

from common.provenance import get_git_sha
from stage3_geometry import channels3d, tpms3d
from stage4_sim import (
    boundary_conditions as stage4_bc,
    compare as stage4_compare,
    mesh_or_grid as stage4_mesh,
    solver as stage4_solver,
)
from stage5_thermal import (
    boundary_conditions as stage5_bc,
    coupling as stage5_coupling,
    load_cases,
    solver as stage5_solver,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_PATH = REPO_ROOT / "data" / "calibrated_power_regime_benchmark.json"

BENCHMARK_POWER_REGIMES: Tuple[Tuple[str, float], ...] = (
    ("low_power_0p03w", 0.03),
    ("nominal_0p15w", 0.15),
    ("high_power_0p50w", 0.50),
)

VOXEL_SIZE_MM = 0.5
DOMAIN_SHAPE_ZYX = (8, 40, 40)  # 4 mm height x 20 mm width x 20 mm flow length
BASEPLATE_THICKNESS_MM = 1.0
WATER_RHO_KG_M3 = 997.0
WATER_MU_PA_S = 0.00089
WATER_CP_J_KG_K = 4180.0
WATER_K_W_M_K = 0.607
COPPER_K_W_M_K = 385.0
INLET_TEMP_C = 25.0
TOTAL_HEAT_LOAD_W = 100.0
MAX_PRESSURE_DROP_PA = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA


def _build_benchmark_geometries() -> List[Tuple[str, str, np.ndarray, Dict[str, Any]]]:
    """Construct the six locked benchmark geometries on 20x20x4 mm at 0.5 mm voxels."""
    nz_h, ny, nx_flow = DOMAIN_SHAPE_ZYX
    lx_mm = nx_flow * VOXEL_SIZE_MM
    ly_mm = ny * VOXEL_SIZE_MM
    lz_mm = nz_h * VOXEL_SIZE_MM

    geoms: List[Tuple[str, str, np.ndarray, Dict[str, Any]]] = []

    # Parallel straight channels (exact 50% duty cycle, phase < 0.5)
    for cid, n_channels in (("straight_ch_20_d50", 20), ("straight_ch_10_d50", 10)):
        vol = np.zeros((nz_h, ny, nx_flow), dtype=np.uint8)
        y_coords = (np.arange(ny) + 0.5) * VOXEL_SIZE_MM
        phase = (y_coords / ly_mm) * float(n_channels)
        fluid_y = (phase - np.floor(phase)) < 0.5
        vol[:, fluid_y, :] = 1
        meta = {
            "type": "3d_straight_channel",
            "num_channels": n_channels,
            "channel_width_fraction": 0.5,
            "orientation": "vertical",
            "height_mm": lz_mm,
        }
        geoms.append((cid, "straight_channel", vol, meta))

    # TPMS lattices (wavelength_px = 40 / periods -> 20 mm / periods)
    for cid, fam, gen_fn, periods in (
        ("primitive_p4_t00", "tpms_primitive", tpms3d.generate_primitive_3d, 4),
        ("gyroid_p3_t00", "tpms_gyroid", tpms3d.generate_gyroid_3d, 3),
        ("diamond_p3_t00", "tpms_diamond", tpms3d.generate_diamond_3d, 3),
    ):
        vol_full, meta = gen_fn(
            {"threshold": 0.0, "wavelength_px": float(nx_flow) / float(periods)},
            height_mm=lz_mm,
            resolution=nx_flow,
        )
        geoms.append((cid, fam, vol_full[:nz_h, :, :].copy(), meta))

    # 3-pass serpentine baseline (1.5 mm channel width, 3 passes -> flow-starved)
    vol_serp_full, meta_serp = channels3d.generate_serpentine_channel_3d(
        {"channel_width_px": 3, "num_passes": 3},
        height_mm=lz_mm,
        resolution=nx_flow,
    )
    geoms.append(("serpentine_3p_true", "serpentine", vol_serp_full[:nz_h, :, :].copy(), meta_serp))
    return geoms


def solve_single_benchmark_candidate(
    candidate_id: str,
    family: str,
    volume: np.ndarray,
    geometry_metadata: Dict[str, Any],
    target_pumping_power_w: float,
    unseen_heat_maps: Dict[str, np.ndarray],
) -> Dict[str, Any]:
    """Run live Stage 4 turbulent_dw + Stage 5 coupled thermal solve for one candidate."""
    grid = stage4_mesh.setup_simulation_grid(
        volume,
        voxel_size_mm=VOXEL_SIZE_MM,
        geometry_metadata=geometry_metadata,
    )

    bc4 = stage4_bc.get_equal_pumping_power_boundary_conditions(
        target_pumping_power_w=float(target_pumping_power_w),
        max_pressure_drop_pa=MAX_PRESSURE_DROP_PA,
        friction_model="turbulent_dw",
    )
    bc4["fluid_density_kg_m3"] = WATER_RHO_KG_M3
    bc4["fluid_viscosity_pa_s"] = WATER_MU_PA_S

    s4_res = stage4_solver.run_flow_simulation(grid, bc4)
    scaling = s4_res["pumping_power_scaling"]
    fdiag = s4_res["friction_diagnostics"]

    dp_pa = float(scaling["scaled_pressure_drop_pa"])
    q_m3_s = float(scaling["scaled_flow_rate_m3_s"])
    q_lpm = q_m3_s * 60000.0
    p_pump_w = float(scaling["scaled_pumping_power_w"])

    bc5 = stage5_bc.get_matched_thermal_boundary_conditions(
        inlet_temperature_c=INLET_TEMP_C,
        heated_face="x_min",
        baseplate_thickness_mm=BASEPLATE_THICKNESS_MM,
    )
    bc5["k_solid_w_m_k"] = COPPER_K_W_M_K
    bc5["k_fluid_w_m_k"] = WATER_K_W_M_K
    bc5["rho_fluid_kg_m3"] = WATER_RHO_KG_M3
    bc5["mu_fluid_pa_s"] = WATER_MU_PA_S
    bc5["cp_fluid_j_kg_k"] = WATER_CP_J_KG_K

    cand_input = {
        "geometry": volume,
        "velocity": s4_res["velocity"],
        "grid_info": {
            "voxel_size_mm": VOXEL_SIZE_MM,
            "hydraulic_diameter_m": float(grid["hydraulic_diameter_m"]),
            "area_method": str(grid["area_method"]),
            "interfacial_area_scale": float(grid["interfacial_area_scale"]),
        },
    }
    v_eff, vel_eff, vx_mm, k_eff, h_eff, interfacial_area_scale = (
        stage5_coupling._prepare_coupled_thermal_inputs(cand_input, bc5)
    )
    solver_bc = stage5_coupling._strip_baseplate_bc_keys(bc5)
    res_batch = stage5_solver.solve_thermal_fields_batch(
        v_eff,
        k_eff,
        vx_mm,
        solver_bc,
        unseen_heat_maps,
        convective_coefficient=h_eff,
        velocity=vel_eff,
        interfacial_area_scale=interfacial_area_scale,
    )

    per_map_k = {
        map_name: round(float(np.max(res_batch[map_name]["temperature"][0, :, :]) - INLET_TEMP_C), 4)
        for map_name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
    }
    w_unseen_k = float(max(per_map_k.values()))

    v_fluid_m3 = float(np.sum(volume == 1)) * ((VOXEL_SIZE_MM / 1000.0) ** 3)
    d_h_m = float(grid["hydraulic_diameter_m"])
    wetted_area_cm2 = round(float((4.0 * v_fluid_m3 / d_h_m) * 1e4), 4)

    conditions = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
    conditions["pumping_power_w"] = float(target_pumping_power_w)

    return {
        "candidate_id": candidate_id,
        "family": family,
        "W_unseen_k": round(w_unseen_k, 4),
        "pressure_drop_pa": round(dp_pa, 4),
        "flow_rate_lpm": round(q_lpm, 6),
        "flow_rate_m3_s": q_m3_s,
        "pumping_power_w": round(p_pump_w, 6),
        "wetted_area_cm2": wetted_area_cm2,
        "hydraulic_diameter_m": round(d_h_m, 8),
        "reynolds_number": round(float(fdiag["re_mean"]), 4),
        "re_p95": round(float(fdiag["re_p95"]), 4),
        "re_max": round(float(fdiag["re_max"]), 4),
        "poiseuille_number": round(float(grid["poiseuille_number"]), 4),
        "area_method": str(grid["area_method"]),
        "friction_model": str(fdiag["friction_model"]),
        "flow_regime": str(fdiag["flow_regime"]),
        "per_map_temperatures_k": per_map_k,
        "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
        "conditions": conditions,
    }


def compute_calibrated_power_regime_artifact(
    regimes: Sequence[Tuple[str, float]] = BENCHMARK_POWER_REGIMES,
    candidate_ids: Sequence[str] | None = None,
) -> Dict[str, Any]:
    """Compute the full solver-backed benchmark artifact across requested regimes."""
    geoms = _build_benchmark_geometries()
    if candidate_ids is not None:
        wanted = set(candidate_ids)
        geoms = [g for g in geoms if g[0] in wanted]

    _, ny, nx_flow = DOMAIN_SHAPE_ZYX
    unseen_heat_maps = {
        m: load_cases.generate_unseen_heat_map_flux(
            m,
            nx=nx_flow,
            ny=ny,
            total_heat_load_w=TOTAL_HEAT_LOAD_W,
        ).T
        for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
    }

    regimes_out: Dict[str, Any] = {}
    for regime_id, p_w in regimes:
        conditions = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
        conditions["pumping_power_w"] = float(p_w)
        candidates = [
            solve_single_benchmark_candidate(cid, fam, vol, meta, p_w, unseen_heat_maps)
            for cid, fam, vol, meta in geoms
        ]
        regimes_out[regime_id] = {
            "benchmark_name": f"calibrated_equal_power_{p_w:.2f}W",
            "regime_id": regime_id,
            "target_pumping_power_w": float(p_w),
            "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
            "conditions": conditions,
            "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_candidates": len(candidates),
            "candidates": candidates,
        }

    return {
        "schema_version": "1.0.0",
        "generator": "scripts/generate_power_regime_benchmark.py",
        "git_commit": get_git_sha(),
        "evidence_tier": stage4_compare.EVIDENCE_TIER_DARCY,
        "solver_configuration": {
            "stage4_friction_model": "turbulent_dw",
            "stage5_baseplate_thickness_mm": BASEPLATE_THICKNESS_MM,
            "domain_size_mm": list(load_cases.LOCKED_BENCHMARK_CONDITIONS["size_mm"]),
            "voxel_size_mm": VOXEL_SIZE_MM,
            "grid_shape_zyx": list(DOMAIN_SHAPE_ZYX),
            "k_solid_w_m_k": COPPER_K_W_M_K,
            "k_fluid_w_m_k": WATER_K_W_M_K,
            "rho_fluid_kg_m3": WATER_RHO_KG_M3,
            "mu_fluid_pa_s": WATER_MU_PA_S,
            "cp_fluid_j_kg_k": WATER_CP_J_KG_K,
            "inlet_temperature_c": INLET_TEMP_C,
            "total_heat_load_w": TOTAL_HEAT_LOAD_W,
            "max_pressure_drop_pa": MAX_PRESSURE_DROP_PA,
        },
        "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
        "regimes": regimes_out,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate solver-backed calibrated equal-power benchmark JSON artifact."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Output JSON path (default: {DEFAULT_OUTPUT_PATH})",
    )
    args = parser.parse_args()

    artifact = compute_calibrated_power_regime_artifact()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(artifact, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} ({len(artifact['regimes'])} regimes, commit={artifact['git_commit']})")


if __name__ == "__main__":
    main()
