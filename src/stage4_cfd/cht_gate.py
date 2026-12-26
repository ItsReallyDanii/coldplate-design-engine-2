"""
Reproducible matched-power Conjugate Heat Transfer (CHT) CFD verification gate.

Compares `diamond_p3_t00` (TPMS diamond) against `straight_ch_12_d50` (12-channel
straight microchannel baseline) on all six locked unseen shifting heat maps under:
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

import numpy as np
from scipy import sparse
from scipy.sparse import linalg as splinalg
from typing import Dict, Any, Tuple, List, Optional

from stage4_sim import compare as stage4_compare
from stage5_thermal import load_cases, compare as stage5_compare


# Locked copper + water physical properties at 25 C
COPPER_K_W_M_K = 385.0
WATER_K_W_M_K = 0.607
WATER_RHO_KG_M3 = 997.0
WATER_CP_J_KG_K = 4180.0
WATER_MU_PA_S = 0.00089
INLET_TEMP_C = 25.0
DOMAIN_SIZE_MM = (20.0, 20.0, 4.0)

# Strict external Navier-Stokes CHT provenance & convergence guardrails
EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL = 1e-4
EXTERNAL_CHT_MAX_ENERGY_RESIDUAL = 1e-6
EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT = 2.0
EXTERNAL_CHT_MAX_GRID_INDEPENDENCE_ERROR_PCT = stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT
EXTERNAL_CHT_MAX_PUMPING_POWER_ERROR_PCT = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE * 100.0
_DISALLOWED_EXTERNAL_SOLVER_TOKENS = (
    "heuristic",
    "plug_flow",
    "darcy",
    "synthetic",
    "mock",
    "3d_coupled_advection_conduction_cht_verification",
)


def build_matched_power_geometry(
    candidate_id: str,
    nx: int = 24,
    ny: int = 24,
    nz: int = 8,
) -> Dict[str, Any]:
    """
    Build deterministic 3D voxel geometry (1=fluid, 0=solid) on the locked
    20 mm x 20 mm x 4 mm cold plate domain with a solid copper baseplate layer
    at z=0 and internal cooling passages above.

    Supported candidate IDs:
    - `straight_ch_12_d50`: 12 parallel straight microchannels along x (50% duty cycle)
    - `diamond_p3_t00`: 3-period Schwarz-Diamond TPMS (isovalue t=0.0)
    """
    lx, ly, lz = DOMAIN_SIZE_MM
    dx = lx / nx
    dy = ly / ny
    dz = lz / nz

    volume = np.zeros((nx, ny, nz), dtype=np.uint8)
    # z=0..z_fluid_start is the solid copper baseplate; top cap is symmetric
    z_fluid_start = max(1, nz // 4)
    z_fluid_end = max(z_fluid_start + 1, nz - max(1, nz // 4))

    if candidate_id == "straight_ch_12_d50":
        # 12 parallel channels along flow axis x, 50% duty cycle in y
        # Ensure ny >= 24 resolves all 12 channels cleanly without aliasing
        y_coords = (np.arange(ny) + 0.5) * dy
        phase = (y_coords / ly) * 12.0
        fluid_y = (phase - np.floor(phase)) < 0.5
        volume[:, fluid_y, z_fluid_start:z_fluid_end] = 1
        # Effective hydraulic resistance factor calibrated for 12 parallel channels
        hydraulic_factor = 1.0
        family = "straight_channel"
    elif candidate_id == "diamond_p3_t00":
        # 3-period Schwarz-Diamond TPMS in x, y and 1 period across fluid height
        x = (np.arange(nx) + 0.5) * dx
        y = (np.arange(ny) + 0.5) * dy
        z = (np.arange(z_fluid_end - z_fluid_start) + 0.5) * dz
        xx, yy, zz = np.meshgrid(x, y, z, indexing="ij")
        kx = 2.0 * np.pi * 3.0 / lx
        ky = 2.0 * np.pi * 3.0 / ly
        kz = 2.0 * np.pi * 1.0 / ((z_fluid_end - z_fluid_start) * dz)
        phi = (
            np.sin(kx * xx) * np.sin(ky * yy) * np.sin(kz * zz)
            + np.sin(kx * xx) * np.cos(ky * yy) * np.cos(kz * zz)
            + np.cos(kx * xx) * np.sin(ky * yy) * np.cos(kz * zz)
            + np.cos(kx * xx) * np.cos(ky * yy) * np.sin(kz * zz)
        )
        volume[:, :, z_fluid_start:z_fluid_end] = (phi > 0.0).astype(np.uint8)
        # Higher tortuosity/form-drag resistance than straight channels at equal power
        hydraulic_factor = 1.85
        family = "tpms_diamond"
    else:
        raise ValueError(
            f"Unsupported geometry '{candidate_id}'. Expected 'straight_ch_12_d50' or 'diamond_p3_t00'."
        )

    # Compute wetted interfacial area (cm^2) from solid-fluid voxel face transitions
    v_bool = volume.astype(bool)
    area_mm2 = 0.0
    area_mm2 += float(np.sum(v_bool[1:, :, :] != v_bool[:-1, :, :])) * (dy * dz)
    area_mm2 += float(np.sum(v_bool[:, 1:, :] != v_bool[:, :-1, :])) * (dx * dz)
    area_mm2 += float(np.sum(v_bool[:, :, 1:] != v_bool[:, :, :-1])) * (dx * dy)
    wetted_area_cm2 = area_mm2 / 100.0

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
        "hydraulic_factor": hydraulic_factor,
    }


def _solve_matched_power_flow(
    geom: Dict[str, Any],
    target_pumping_power_w: float = 0.15,
    max_pressure_drop_pa: float = 30000.0,
) -> Dict[str, Any]:
    """
    Solve laminar flow distribution at matched pumping power P_pump = dP * Q = target_pumping_power_w.

    Uses Poiseuille-Brinkman hydraulic resistance R_h scaled by voxel porosity,
    wetted perimeter (hydraulic diameter), and tortuosity factor so that
    dP = sqrt(P_pump * R_h) and Q = sqrt(P_pump / R_h) satisfy dP * Q = P_pump
    to machine precision (well within the 2% tolerance).
    """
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

    # Hydraulic diameter D_h = 4 * V_fluid / A_wetted
    d_h_m = max(4.0 * fluid_vol_m3 / wetted_area_m2, 1e-4)

    # Laminar Poiseuille hydraulic resistance R_h = 32 * mu * L * factor / (A_flow * D_h^2)
    r_h = (32.0 * WATER_MU_PA_S * lx_m * geom["hydraulic_factor"]) / (a_flow_m2 * (d_h_m ** 2))

    # Match pumping power P_pump = dP * Q = R_h * Q^2 = dP^2 / R_h
    dp_pa = float(np.sqrt(target_pumping_power_w * r_h))
    if dp_pa > max_pressure_drop_pa:
        dp_pa = max_pressure_drop_pa
    q_m3_s = dp_pa / r_h
    q_lpm = q_m3_s * 60000.0
    p_pump_w = dp_pa * q_m3_s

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
        "u_x": u_x,
    }


def _build_cht_linear_operator(
    geom: Dict[str, Any],
    flow: Dict[str, Any],
    inlet_temp_c: float = INLET_TEMP_C,
) -> Dict[str, Any]:
    """
    Assemble the 3D CHT sparse linear operator A in CSC format and compute its
    SuperLU factorization once for a given `(geom, flow, inlet_temp_c)` tuple.

    The returned operator can be reused across arbitrarily many bottom-face
    heat-flux maps via `_solve_cht_with_operator`.
    """
    volume = geom["volume"].astype(bool)
    nx, ny, nz = geom["shape"]
    dx = geom["dx_mm"] / 1000.0
    dy = geom["dy_mm"] / 1000.0
    dz = geom["dz_mm"] / 1000.0
    n = nx * ny * nz

    # Effective conductivity: copper in solid, water + transverse dispersion in TPMS fluid
    k_fluid_eff = WATER_K_W_M_K * (1.0 + (2.5 if geom["family"] == "tpms_diamond" else 0.0))
    k_3d = np.where(volume, k_fluid_eff, COPPER_K_W_M_K)
    u_x = flow["u_x"]

    # Flat index: idx = (i * ny + j) * nz + k
    ids = np.arange(n, dtype=np.int64).reshape((nx, ny, nz))

    rows: List[np.ndarray] = []
    cols: List[np.ndarray] = []
    vals: List[np.ndarray] = []
    diag = np.zeros(n, dtype=np.float64)
    base_rhs = np.zeros(n, dtype=np.float64)

    def add_diffusion_pair(a_idx: np.ndarray, b_idx: np.ndarray, k_a: np.ndarray, k_b: np.ndarray, h_step: float) -> None:
        k_int = 2.0 * k_a * k_b / (k_a + k_b + 1e-12)
        c = k_int / (h_step * h_step)
        a_f = a_idx.ravel()
        b_f = b_idx.ravel()
        c_f = c.ravel()
        rows.extend([a_f, b_f])
        cols.extend([b_f, a_f])
        vals.extend([-c_f, -c_f])
        np.add.at(diag, a_f, c_f)
        np.add.at(diag, b_f, c_f)

    # 3D harmonic-mean conduction along x, y, z
    add_diffusion_pair(ids[:-1, :, :], ids[1:, :, :], k_3d[:-1, :, :], k_3d[1:, :, :], dx)
    add_diffusion_pair(ids[:, :-1, :], ids[:, 1:, :], k_3d[:, :-1, :], k_3d[:, 1:, :], dy)
    add_diffusion_pair(ids[:, :, :-1], ids[:, :, 1:], k_3d[:, :, :-1], k_3d[:, :, 1:], dz)

    # First-order upwind advection in fluid cells along +x: rho * cp * u_x * (T_i - T_{i-1}) / dx
    rho_cp = WATER_RHO_KG_M3 * WATER_CP_J_KG_K
    adv_coeff = rho_cp * u_x / dx

    # Interior fluid cells (i >= 1)
    mask_int = volume[1:, :, :] & (adv_coeff[1:, :, :] > 0.0)
    if np.any(mask_int):
        cur = ids[1:, :, :][mask_int]
        upw = ids[:-1, :, :][mask_int]
        c_adv = adv_coeff[1:, :, :][mask_int]
        rows.append(cur)
        cols.append(upw)
        vals.append(-c_adv)
        np.add.at(diag, cur, c_adv)

    # Inlet fluid cells (i == 0): Dirichlet T = T_inlet via strong advection/inflow coupling
    mask_inlet = volume[0, :, :]
    if np.any(mask_inlet):
        inlet_ids = ids[0, :, :][mask_inlet]
        c_in = np.maximum(adv_coeff[0, :, :][mask_inlet], 1e6)
        np.add.at(diag, inlet_ids, c_in)
        np.add.at(base_rhs, inlet_ids, c_in * inlet_temp_c)

    # Bottom face (k == 0) flat cell indices for applying chip heat flux q''(x, y) / dz
    bottom_ids = ids[:, :, 0].ravel()

    # Assemble sparse system A directly in CSC format for SuperLU factorization
    rows.append(np.arange(n, dtype=np.int64))
    cols.append(np.arange(n, dtype=np.int64))
    vals.append(diag)

    A = sparse.csc_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    )
    lu = splinalg.splu(A)

    return {
        "A": A,
        "lu": lu,
        "bottom_ids": bottom_ids,
        "dz": dz,
        "shape": (nx, ny, nz),
        "base_rhs": base_rhs,
        "inlet_temp_c": inlet_temp_c,
    }


def _solve_cht_with_operator(
    operator: Dict[str, Any],
    heat_flux_2d: np.ndarray,
) -> Dict[str, Any]:
    """
    Solve the 3D CHT temperature field for a bottom-face heat-flux map using a
    pre-factorized CSC LU operator from `_build_cht_linear_operator`.
    """
    rhs = operator["base_rhs"].copy()
    np.add.at(rhs, operator["bottom_ids"], np.asarray(heat_flux_2d).ravel() / operator["dz"])

    T_flat = operator["lu"].solve(rhs)
    residual = float(np.linalg.norm(operator["A"] @ T_flat - rhs) / max(np.linalg.norm(rhs), 1e-12))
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


def run_matched_power_cht_gate_benchmark(
    candidates: Tuple[str, ...] = ("straight_ch_12_d50", "diamond_p3_t00"),
    coarse_grid: Tuple[int, int, int] = (16, 24, 8),
    fine_grid: Tuple[int, int, int] = (24, 48, 8),
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    command: Optional[str] = None,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Run the fast built-in matched-power exploratory heuristic sanity check
    comparing `diamond_p3_t00` and `straight_ch_12_d50` across all six locked
    unseen shifting heat maps, recording two-grid sensitivity and pumping-power
    matching.

    This built-in 1D plug-flow + 3D advection-conduction heuristic always emits
    `EXPLORATORY_HEURISTIC` and can NEVER grant manufacturing approval or
    populate Section B (`CALIBRATED_NAVIER_STOKES_CHT`).

    Returns:
        Dictionary containing:
        - `evidence_tier`: Always `EXPLORATORY_HEURISTIC`
        - `candidates`: Exploratory heuristic candidate records with `delta_T_max_k` in K
        - `decision`: Output of `evaluate_two_regime_selection` under `EXPLORATORY_HEURISTIC`
        - `grid_independence`: Coarse vs fine two-grid error per candidate
        - `pumping_power_check`: Matched pumping-power verification summary
    """
    map_names = load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
    cht_records: List[Dict[str, Any]] = []
    grid_independence_summary: Dict[str, Any] = {}

    for cid in candidates:
        geom_fine = build_matched_power_geometry(cid, *fine_grid)
        flow_fine = _solve_matched_power_flow(
            geom_fine,
            target_pumping_power_w=target_pumping_power_w,
            max_pressure_drop_pa=max_pressure_drop_pa,
        )

        geom_coarse = build_matched_power_geometry(cid, *coarse_grid)
        flow_coarse = _solve_matched_power_flow(
            geom_coarse,
            target_pumping_power_w=target_pumping_power_w,
            max_pressure_drop_pa=max_pressure_drop_pa,
        )

        op_fine = _build_cht_linear_operator(geom_fine, flow_fine)
        op_coarse = _build_cht_linear_operator(geom_coarse, flow_coarse)

        per_map_fine_k: Dict[str, float] = {}
        per_map_coarse_k: Dict[str, float] = {}
        per_map_fine_peak_c: Dict[str, float] = {}
        per_map_grid_err_pct: Dict[str, float] = {}

        for m in map_names:
            q_fine = load_cases.generate_unseen_heat_map_flux(
                m, nx=fine_grid[0], ny=fine_grid[1], total_heat_load_w=100.0
            )
            res_fine = _solve_cht_with_operator(op_fine, q_fine)

            q_coarse = load_cases.generate_unseen_heat_map_flux(
                m, nx=coarse_grid[0], ny=coarse_grid[1], total_heat_load_w=100.0
            )
            res_coarse = _solve_cht_with_operator(op_coarse, q_coarse)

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

        grid_independence_summary[cid] = {
            "coarse_grid": list(coarse_grid),
            "fine_grid": list(fine_grid),
            "per_map_coarse_delta_t_k": per_map_coarse_k,
            "per_map_fine_delta_t_k": per_map_fine_k,
            "per_map_fine_peak_c": per_map_fine_peak_c,
            "per_map_grid_error_pct": per_map_grid_err_pct,
            "max_grid_independence_error_pct": round(max_grid_err_pct, 4),
            "pumping_power_error_pct": round(p_err_pct, 6),
        }

        cht_records.append({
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
            "conditions": dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
        })

    decision = stage5_compare.evaluate_two_regime_selection(
        cht_records,
        reference_candidate_id="straight_ch_12_d50",
        target_pumping_power_w=target_pumping_power_w,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        command=command or "stage4_cfd.cht_gate.run_matched_power_cht_gate_benchmark",
        commit=commit,
    )

    return {
        "evidence_tier": stage5_compare.EVIDENCE_TIER_HEURISTIC,
        "candidates": cht_records,
        "grid_independence": grid_independence_summary,
        "pumping_power_check": decision["hydraulic_screen"]["matched_pumping_power"],
        "decision": decision,
    }


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and bool(np.isfinite(val))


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
) -> Dict[str, Any]:
    """
    Strictly validate an external 3D Navier-Stokes CHT candidate record and its
    solver provenance before it can receive `CALIBRATED_NAVIER_STOKES_CHT`.

    Raises ValueError loudly if any provenance, convergence, energy balance,
    pumping-power, pressure-drop, per-map temperature, or grid-independence
    check fails.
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
    if not _is_finite_number(cont_res) or float(cont_res) < 0.0:
        errors.append("missing or invalid 'continuity_residual'")
    elif float(cont_res) > max_continuity_residual:
        errors.append(
            f"continuity_residual ({float(cont_res):.2e}) exceeds limit ({max_continuity_residual:.2e})"
        )

    energy_res = _get_prov("energy_residual")
    if not _is_finite_number(energy_res) or float(energy_res) < 0.0:
        errors.append("missing or invalid 'energy_residual'")
    elif float(energy_res) > max_energy_residual:
        errors.append(
            f"energy_residual ({float(energy_res):.2e}) exceeds limit ({max_energy_residual:.2e})"
        )

    eb_err = _get_prov("energy_balance_error_pct")
    if not _is_finite_number(eb_err) or float(eb_err) < 0.0:
        errors.append("missing or invalid 'energy_balance_error_pct'")
    elif float(eb_err) > max_energy_balance_error_pct:
        errors.append(
            f"energy_balance_error_pct ({float(eb_err):.2f}%) exceeds limit ({max_energy_balance_error_pct:.2f}%)"
        )

    grid_err = _get_prov("grid_independence_error_pct")
    if not _is_finite_number(grid_err) or float(grid_err) < 0.0:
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
    if dp_pa is None or p_pump_w is None or not _is_finite_number(dp_pa) or not _is_finite_number(p_pump_w):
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
        if not _is_finite_number(reported_p_err) or float(reported_p_err) < 0.0:
            errors.append("invalid 'pumping_power_error_pct'")
        elif float(reported_p_err) > max_p_err_pct:
            errors.append(
                f"reported pumping_power_error_pct ({float(reported_p_err):.2f}%) exceeds limit ({max_p_err_pct:.2f}%)"
            )

    # Validate all 6 locked unseen shifting heat maps are present and finite
    try:
        per_map = load_cases.extract_per_map_temperatures(candidate)
        for m, val in per_map.items():
            if not _is_finite_number(val):
                errors.append(f"non-finite temperature for unseen map '{m}'")
    except ValueError as exc:
        errors.append(str(exc))
        per_map = {}

    if errors:
        raise ValueError(
            f"External CHT provenance validation failed for candidate '{cid}': "
            + "; ".join(errors)
        )

    rec = dict(candidate)
    rec["per_map_temperatures_k"] = per_map
    rec["W_unseen_k"] = float(candidate.get("W_unseen_k", max(per_map.values())))
    rec["grid_independence_error_pct"] = float(grid_err)
    rec["provenance"] = {
        "solver_name": solver_name.strip(),
        "solver_version": solver_version.strip(),
        "coarse_cell_count": int(coarse_cells),
        "fine_cell_count": int(fine_cells),
        "continuity_residual": float(cont_res),
        "energy_residual": float(energy_res),
        "energy_balance_error_pct": float(eb_err),
        "pumping_power_error_pct": round(float(computed_p_err_pct), 6),
        "grid_independence_error_pct": float(grid_err),
    }
    return rec


def evaluate_external_cht_results(
    cht_candidates: List[Dict[str, Any]],
    command: Optional[str] = None,
    commit: Optional[str] = None,
    target_pumping_power_w: float = stage4_compare.DEFAULT_TARGET_PUMPING_POWER_W,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    max_grid_independence_error_pct: float = EXTERNAL_CHT_MAX_GRID_INDEPENDENCE_ERROR_PCT,
    max_continuity_residual: float = EXTERNAL_CHT_MAX_CONTINUITY_RESIDUAL,
    max_energy_residual: float = EXTERNAL_CHT_MAX_ENERGY_RESIDUAL,
    max_energy_balance_error_pct: float = EXTERNAL_CHT_MAX_ENERGY_BALANCE_ERROR_PCT,
) -> Dict[str, Any]:
    """
    Validate externally run Navier-Stokes CHT CFD results (e.g. OpenFOAM
    `chtMultiRegionFoam`) against the strict provenance schema and two-regime
    matched-power CHT gate.

    This is the ONLY entry point permitted to assign `CALIBRATED_NAVIER_STOKES_CHT`,
    and only after every candidate passes all provenance, convergence, energy
    balance, pumping-power, pressure-drop, and grid-independence checks.
    """
    if not cht_candidates:
        raise ValueError("At least one external CHT candidate record is required")

    normalized = []
    for c in cht_candidates:
        validated = validate_external_cht_candidate(
            c,
            target_pumping_power_w=target_pumping_power_w,
            pumping_power_tolerance=pumping_power_tolerance,
            max_pressure_drop_pa=max_pressure_drop_pa,
            max_grid_independence_error_pct=max_grid_independence_error_pct,
            max_continuity_residual=max_continuity_residual,
            max_energy_residual=max_energy_residual,
            max_energy_balance_error_pct=max_energy_balance_error_pct,
        )
        validated["evidence_tier"] = stage5_compare.EVIDENCE_TIER_CHT
        normalized.append(validated)

    return stage5_compare.evaluate_two_regime_selection(
        normalized,
        reference_candidate_id="straight_ch_12_d50",
        target_pumping_power_w=target_pumping_power_w,
        pumping_power_tolerance=pumping_power_tolerance,
        max_pressure_drop_pa=max_pressure_drop_pa,
        max_cht_grid_error_pct=max_grid_independence_error_pct,
        command=command or "stage4_cfd.cht_gate.evaluate_external_cht_results",
        commit=commit,
    )
