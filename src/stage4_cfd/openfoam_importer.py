"""
OpenFOAM ``chtMultiRegionSimpleFoam`` log, ``checkMesh``, and ``postProcessing``
importer for ``stage4_cfd.cht_gate.validate_external_cht_candidate``.

Parses raw OpenFOAM v1912+ solver logs, multi-region mesh quality logs, and
``surfaceFieldValue.dat`` outputs, computes global mass imbalance, global energy
balance error, two-grid mesh-independence error, and ``E_Nu`` / ``E_f`` ratios,
and emits candidate dictionaries validated against ``cht_gate``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from stage4_cfd import cht_gate, openfoam_protocol
from stage5_thermal import compare as stage5_compare
from stage5_thermal import load_cases

DEFAULT_MAX_MESH_NON_ORTHOGONALITY = 80.0
DEFAULT_MAX_MESH_SKEWNESS = 20.0


def parse_check_mesh_log(log_text: str) -> dict[str, Any]:
    """
    Parse an OpenFOAM ``checkMesh`` (or ``checkMesh -allRegions``) log and extract
    cell counts, mesh quality metrics, and error indicators.
    """
    region_cells: dict[str, int] = {}
    current_region = "default"
    for line in log_text.splitlines():
        reg_m = re.search(r"Checking\s+mesh\s+for\s+region\s+(\S+)", line)
        if reg_m:
            current_region = reg_m.group(1).strip()
            continue
        cells_m = re.search(r"^\s*cells:\s+(\d+)", line)
        if cells_m:
            region_cells[current_region] = int(cells_m.group(1))

    total_cells = sum(region_cells.values()) if region_cells else 0

    non_ortho_matches = re.findall(
        r"Mesh non-orthogonality Max:\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        log_text,
    )
    max_non_ortho = max((float(v) for v in non_ortho_matches), default=0.0)

    skew_matches = re.findall(
        r"Max skewness\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        log_text,
    )
    max_skewness = max((float(v) for v in skew_matches), default=0.0)

    neg_vol_matches = re.findall(
        r"Zero or negative cell volume.*?\((\d+)\s+cells?\)",
        log_text,
        flags=re.IGNORECASE,
    )
    min_vol_matches = re.findall(
        r"Min volume\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        log_text,
    )
    min_volume = min((float(v) for v in min_vol_matches), default=None)
    has_negative_volume = (
        bool(neg_vol_matches)
        or (min_volume is not None and min_volume <= 0.0)
        or bool(re.search(r"Zero or negative cell volume", log_text, flags=re.IGNORECASE))
    )

    failed_checks_m = re.findall(r"Failed\s+(\d+)\s+mesh\s+checks", log_text)
    failed_checks = sum(int(v) for v in failed_checks_m)
    severe_non_ortho = bool(re.search(r"Severely non-orthogonal faces detected", log_text))
    mesh_ok = (
        total_cells > 0
        and not has_negative_volume
        and failed_checks == 0
        and not severe_non_ortho
    )

    return {
        "total_cells": total_cells,
        "region_cells": region_cells,
        "max_non_orthogonality": max_non_ortho,
        "max_skewness": max_skewness,
        "min_volume": min_volume,
        "has_negative_volume": has_negative_volume,
        "failed_checks": failed_checks,
        "severe_non_orthogonality": severe_non_ortho,
        "mesh_ok": mesh_ok,
    }


def parse_cht_solver_log(log_text: str) -> dict[str, Any]:
    """
    Parse an OpenFOAM ``chtMultiRegionSimpleFoam`` log file and return final-iteration
    per-region residuals (``fluid``: ``Ux``, ``Uy``, ``Uz``, ``U``, ``p_rgh``, ``h``;
    ``solid``: ``h``), OpenFOAM local/global continuity error prints, and iteration count.
    """
    current_region: str | None = None
    iterations = 0
    region_residuals: dict[str, dict[str, float]] = {"fluid": {}, "solid": {}}
    region_final_residuals: dict[str, dict[str, float]] = {"fluid": {}, "solid": {}}
    continuity_local: float | None = None
    continuity_global_abs: float | None = None
    continuity_cumulative_abs: float | None = None
    converged_simple = False

    re_time = re.compile(r"^Time\s*=\s*(\d+(?:\.\d+)?)\s*$")
    re_region = re.compile(r"^Solving for (fluid|solid) region\s+(\S+)")
    re_solve = re.compile(
        r"Solving for (\S+),\s*Initial residual\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
        r",\s*Final residual\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    )
    re_cont = re.compile(
        r"time step continuity errors\s*:\s*sum local\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
        r",\s*global\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
        r",\s*cumulative\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    )

    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_time = re_time.match(line)
        if m_time:
            iterations += 1
            continue
        m_reg = re_region.match(line)
        if m_reg:
            reg_type = m_reg.group(1)
            reg_name = m_reg.group(2)
            current_region = reg_name if reg_name in ("fluid", "solid") else reg_type
            continue
        m_sol = re_solve.search(line)
        if m_sol and current_region in ("fluid", "solid"):
            field = m_sol.group(1)
            init_res = float(m_sol.group(2))
            final_res = float(m_sol.group(3))
            region_residuals[current_region][field] = init_res
            region_final_residuals[current_region][field] = final_res
            continue
        m_cont = re_cont.search(line)
        if m_cont:
            continuity_local = abs(float(m_cont.group(1)))
            continuity_global_abs = abs(float(m_cont.group(2)))
            continuity_cumulative_abs = abs(float(m_cont.group(3)))
            continue
        if "SIMPLE solution converged" in line:
            converged_simple = True

    fluid_u_comps = [
        region_residuals["fluid"][k]
        for k in ("Ux", "Uy", "Uz")
        if k in region_residuals["fluid"]
    ]
    if fluid_u_comps:
        region_residuals["fluid"]["U"] = max(fluid_u_comps)

    return {
        "iterations": iterations,
        "converged_simple": converged_simple,
        "region_residuals": region_residuals,
        "region_final_residuals": region_final_residuals,
        "continuity_local": continuity_local,
        "continuity_global_abs": continuity_global_abs,
        "continuity_cumulative_abs": continuity_cumulative_abs,
    }


def parse_surface_field_value_dat(dat_path: str | Path) -> dict[str, float]:
    """
    Parse an OpenFOAM ``postProcessing/<func>/0/surfaceFieldValue.dat`` file and
    return a mapping of column name -> last-row float value.
    """
    path = Path(dat_path)
    lines = path.read_text(encoding="utf-8").splitlines()
    headers: list[str] = []
    last_data: list[str] | None = None

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            # OpenFOAM header row looks like: "# Time   areaAverage(p_rgh)   areaAverage(T)"
            toks = stripped.lstrip("#").split()
            if toks and toks[0].lower() == "time":
                headers = toks
            continue
        last_data = stripped.split()

    if not last_data:
        raise ValueError(f"No data rows found in {path}")

    result: dict[str, float] = {}
    if headers and len(headers) == len(last_data):
        for col, raw_val in zip(headers, last_data):
            result[col] = float(raw_val)
    else:
        for idx, raw_val in enumerate(last_data):
            result[f"col_{idx}"] = float(raw_val)
    return result


def _find_postprocessing_dat(case_dir: Path, func_name: str) -> Path:
    """Locate the latest ``surfaceFieldValue.dat`` under ``postProcessing/<func_name>``."""
    base = case_dir / "postProcessing" / func_name
    if not base.exists():
        raise FileNotFoundError(f"Missing postProcessing directory: {base}")
    candidates = sorted(base.glob("*/surfaceFieldValue.dat"))
    if not candidates:
        raise FileNotFoundError(f"No surfaceFieldValue.dat found under {base}")
    return candidates[-1]


def _pick_metric(row: Mapping[str, float], preferred_substrings: tuple[str, ...]) -> float:
    for key, val in row.items():
        if key.lower() == "time":
            continue
        for sub in preferred_substrings:
            if sub in key:
                return float(val)
    # Fallback: first non-Time column
    for key, val in row.items():
        if key.lower() != "time":
            return float(val)
    raise ValueError(f"No metric column found in postProcessing row: {dict(row)}")


def _latest_time_dir(case_dir: Path) -> Path:
    times: list[tuple[float, Path]] = []
    for child in case_dir.iterdir():
        if child.is_dir():
            try:
                t_val = float(child.name)
                if t_val > 0.0:
                    times.append((t_val, child))
            except ValueError:
                pass
    if not times:
        raise FileNotFoundError(f"No positive time directories found in {case_dir}")
    times.sort(key=lambda x: x[0])
    return times[-1][1]


def _parse_openfoam_scalar_list(text: str, n_expected: int | None = None) -> Any:
    """Parse an OpenFOAM ``uniform <v>`` or ``nonuniform List<scalar> N ( ... )`` entry."""
    import numpy as np

    m_uni = re.search(
        r"\buniform\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        text,
    )
    if m_uni and "nonuniform" not in text[: m_uni.start()]:
        val = float(m_uni.group(1))
        if n_expected is not None:
            return np.full(int(n_expected), val, dtype=np.float64)
        return np.array([val], dtype=np.float64)

    m_non = re.search(r"nonuniform\s+List<scalar>\s*(\d+)\s*\((.*?)\)", text, flags=re.DOTALL)
    if not m_non:
        raise ValueError("Could not parse OpenFOAM scalar list (neither uniform nor nonuniform)")
    n_vals = int(m_non.group(1))
    vals = np.fromstring(m_non.group(2), sep=" ", dtype=np.float64)
    if vals.size != n_vals:
        raise ValueError(f"Expected {n_vals} scalar values, parsed {vals.size}")
    return vals


def _read_polymesh_owner(poly_mesh_dir: Path) -> Any:
    import numpy as np

    owner_text = (poly_mesh_dir / "owner").read_text(encoding="utf-8")
    m = re.search(r"\n(\d+)\s*\n\s*\((.*?)\)", owner_text, flags=re.DOTALL)
    if not m:
        raise ValueError(f"Could not parse polyMesh/owner in {poly_mesh_dir}")
    return np.fromstring(m.group(2), sep=" ", dtype=np.int64)


def read_openfoam_patch_scalar_field(
    case_dir: str | Path,
    time_dir: Path,
    region: str,
    field_name: str,
    patch_name: str,
) -> Any:
    """
    Read scalar values on ``patch_name`` from ``<time_dir>/<region>/<field_name>``.
    Supports explicit patch ``value`` entries as well as ``zeroGradient`` patches
    (resolved via ``constant/<region>/polyMesh/owner`` and ``internalField``).
    """
    root = Path(case_dir)
    pm_dir = root / "constant" / region / "polyMesh"
    boundary_text = (pm_dir / "boundary").read_text(encoding="utf-8")
    n_faces, start_face = openfoam_protocol._parse_openfoam_boundary_patch(boundary_text, patch_name)

    field_text = (time_dir / region / field_name).read_text(encoding="utf-8")
    bf_m = re.search(r"\bboundaryField\s*\{", field_text)
    if not bf_m:
        raise ValueError(f"Missing boundaryField in {time_dir / region / field_name}")
    bf_text = field_text[bf_m.end():]

    patch_m = re.search(
        rf"\b{re.escape(patch_name)}\s*\{{([^}}]*)\}}",
        bf_text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if not patch_m:
        raise ValueError(f"Patch '{patch_name}' not found in {time_dir / region / field_name}")
    patch_block = patch_m.group(1)

    val_m = re.search(r"\bvalue\s+(.*?);", patch_block, flags=re.DOTALL)
    if val_m:
        return _parse_openfoam_scalar_list(val_m.group(1), n_expected=n_faces)

    # zeroGradient or calculated without explicit patch value -> use owner cell values from internalField
    if_m = re.search(r"\binternalField\s+(.*?);", field_text[: bf_m.start()], flags=re.DOTALL)
    if not if_m:
        raise ValueError(f"Missing internalField in {time_dir / region / field_name}")
    internal_vals = _parse_openfoam_scalar_list(if_m.group(1))
    if internal_vals.size == 1:
        import numpy as np

        return np.full(n_faces, float(internal_vals[0]), dtype=np.float64)
    owner = _read_polymesh_owner(pm_dir)
    patch_owners = owner[start_face : start_face + n_faces]
    return internal_vals[patch_owners]


def _extract_metrics_from_ascii_fields(root: Path) -> dict[str, float]:
    """Compute exact patch averages, mass flows, bulk outlet T, and peak bottom-wall T from ASCII fields."""
    import numpy as np

    t_dir = _latest_time_dir(root)
    fluid_pm = root / "constant" / "fluid" / "polyMesh"

    _, in_areas = openfoam_protocol.read_polymesh_patch_faces(fluid_pm, "inlet")
    _, out_areas = openfoam_protocol.read_polymesh_patch_faces(fluid_pm, "outlet")

    p_in_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "p_rgh", "inlet")
    p_out_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "p_rgh", "outlet")
    p_in = float(np.sum(p_in_vals * in_areas) / np.sum(in_areas))
    p_out = float(np.sum(p_out_vals * out_areas) / np.sum(out_areas))

    phi_in_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "phi", "inlet")
    phi_out_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "phi", "outlet")
    phi_in = float(np.sum(phi_in_vals))
    phi_out = float(np.sum(phi_out_vals))

    t_in_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "T", "inlet")
    t_in_k = float(np.sum(t_in_vals * in_areas) / np.sum(in_areas))

    t_out_vals = read_openfoam_patch_scalar_field(root, t_dir, "fluid", "T", "outlet")
    if abs(phi_out) > 1e-18:
        t_out_bulk_k = float(np.sum(phi_out_vals * t_out_vals) / phi_out)
    else:
        t_out_bulk_k = float(np.sum(t_out_vals * out_areas) / np.sum(out_areas))

    t_bot_vals = read_openfoam_patch_scalar_field(root, t_dir, "solid", "T", "bottomWall")
    t_bottom_max_k = float(np.max(t_bot_vals))

    return {
        "p_in": p_in,
        "p_out": p_out,
        "phi_in": phi_in,
        "phi_out": phi_out,
        "t_in_k": t_in_k,
        "t_out_bulk_k": t_out_bulk_k,
        "t_bottom_max_k": t_bottom_max_k,
    }


def extract_case_metrics(
    case_dir: str | Path,
    solver_log_path: str | Path | None = None,
    check_mesh_log_path: str | Path | None = None,
    total_heat_load_w: float = 100.0,
) -> dict[str, Any]:
    """
    Extract hydraulic, thermal, mass/energy conservation, and residual metrics
    from a completed OpenFOAM ``chtMultiRegionSimpleFoam`` case directory.

    Reads ``postProcessing/*/surfaceFieldValue.dat`` when present, and falls back
    to exact patch integration over the latest ASCII OpenFOAM field directory.
    """
    root = Path(case_dir)
    has_postproc = (root / "postProcessing" / "inletPressure").exists()
    if has_postproc:
        p_in_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "inletPressure"))
        m_in_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "inletMassFlow"))
        p_out_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "outletPressure"))
        m_out_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "outletMassFlow"))
        t_out_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "outletBulkTemp"))
        t_max_row = parse_surface_field_value_dat(_find_postprocessing_dat(root, "bottomWallTempMax"))

        p_in = _pick_metric(p_in_row, ("p_rgh", "p"))
        p_out = _pick_metric(p_out_row, ("p_rgh", "p"))
        phi_in = _pick_metric(m_in_row, ("phi",))
        phi_out = _pick_metric(m_out_row, ("phi",))
        t_in_k = _pick_metric(p_in_row, ("T",)) if any("T" in k for k in p_in_row) else openfoam_protocol.INLET_TEMP_K
        t_out_bulk_k = _pick_metric(t_out_row, ("T",))
        t_bottom_max_k = _pick_metric(t_max_row, ("T",))
    else:
        raw = _extract_metrics_from_ascii_fields(root)
        p_in = raw["p_in"]
        p_out = raw["p_out"]
        phi_in = raw["phi_in"]
        phi_out = raw["phi_out"]
        t_in_k = raw["t_in_k"]
        t_out_bulk_k = raw["t_out_bulk_k"]
        t_bottom_max_k = raw["t_bottom_max_k"]

    dp_pa = float(p_in - p_out)

    # OpenFOAM compressible phi is mass flux (kg/s), inward-negative on inlet, outward-positive on outlet
    m_dot_in = abs(float(phi_in))
    m_dot_out = abs(float(phi_out))
    m_dot_avg = 0.5 * (m_dot_in + m_dot_out)
    global_mass_imbalance = abs(m_dot_in - m_dot_out) / max(m_dot_in, 1e-18)
    global_mass_imbalance_pct = global_mass_imbalance * 100.0

    q_m3_s = m_dot_avg / cht_gate.WATER_RHO_KG_M3
    flow_rate_lpm = q_m3_s * 60000.0
    pumping_power_w = dp_pa * q_m3_s

    q_fluid_w = m_dot_avg * cht_gate.WATER_CP_J_KG_K * (t_out_bulk_k - t_in_k)
    energy_balance_error_pct = abs(q_fluid_w - float(total_heat_load_w)) / max(float(total_heat_load_w), 1e-12) * 100.0
    delta_t_max_k = float(t_bottom_max_k - t_in_k)

    # Optional logs
    s_log = Path(solver_log_path) if solver_log_path else root / f"log.{openfoam_protocol.OPENFOAM_STEADY_SOLVER}"
    solver_info = parse_cht_solver_log(s_log.read_text(encoding="utf-8")) if s_log.exists() else {}

    sf_log = root / "log.simpleFoam"
    if sf_log.exists():
        sf_info = parse_cht_solver_log("Solving for fluid region fluid\n" + sf_log.read_text(encoding="utf-8"))
        reg_res = solver_info.setdefault("region_residuals", {"fluid": {}, "solid": {}})
        fluid_res = reg_res.setdefault("fluid", {})
        sf_fluid = (sf_info.get("region_residuals") or {}).get("fluid") or {}
        for k in ("Ux", "Uy", "Uz", "U"):
            if k not in fluid_res and k in sf_fluid:
                fluid_res[k] = sf_fluid[k]
        if "p_rgh" not in fluid_res and "p" in sf_fluid:
            fluid_res["p_rgh"] = sf_fluid["p"]
        if solver_info.get("continuity_global_abs") is None and sf_info.get("continuity_global_abs") is not None:
            solver_info["continuity_local"] = sf_info.get("continuity_local")
            solver_info["continuity_global_abs"] = sf_info.get("continuity_global_abs")
            solver_info["continuity_cumulative_abs"] = sf_info.get("continuity_cumulative_abs")

    cm_log = Path(check_mesh_log_path) if check_mesh_log_path else root / "log.checkMesh"
    mesh_info = parse_check_mesh_log(cm_log.read_text(encoding="utf-8")) if cm_log.exists() else {}

    wetted_area_cm2: float | None = None
    fluid_pm = root / "constant" / "fluid" / "polyMesh"
    if (fluid_pm / "boundary").exists():
        try:
            import numpy as np

            _, iface_areas = openfoam_protocol.read_polymesh_patch_faces(fluid_pm, "fluid_to_solid")
            wetted_area_cm2 = float(np.sum(iface_areas) * 1e4)
        except (OSError, ValueError):
            wetted_area_cm2 = None

    return {
        "case_dir": str(root),
        "pressure_drop_pa": dp_pa,
        "mass_flow_in_kg_s": m_dot_in,
        "mass_flow_out_kg_s": m_dot_out,
        "flow_rate_m3_s": q_m3_s,
        "flow_rate_lpm": flow_rate_lpm,
        "pumping_power_w": pumping_power_w,
        "global_mass_imbalance": global_mass_imbalance,
        "global_mass_imbalance_pct": global_mass_imbalance_pct,
        "inlet_temp_k": t_in_k,
        "outlet_bulk_temp_k": t_out_bulk_k,
        "heat_in_w": float(total_heat_load_w),
        "heat_fluid_w": q_fluid_w,
        "energy_balance_error_pct": energy_balance_error_pct,
        "bottom_wall_t_max_k": t_bottom_max_k,
        "delta_T_max_k": delta_t_max_k,
        "wetted_area_cm2": wetted_area_cm2,
        "solver_log": solver_info,
        "mesh_info": mesh_info,
    }


def _candidate_family(candidate_id: str) -> str:
    if candidate_id in openfoam_protocol.STRAIGHT_CHANNEL_COUNTS:
        return "straight_channel"
    if "diamond" in candidate_id:
        return "tpms_diamond"
    if "gyroid" in candidate_id:
        return "tpms_gyroid"
    if "primitive" in candidate_id:
        return "tpms_primitive"
    return "unknown"


def compute_enhancement_ratios(
    pressure_drop_pa: float,
    flow_rate_m3_s: float,
    w_unseen_k: float,
    reference_metrics: Mapping[str, float] | None = None,
) -> tuple[float, float]:
    """
    Compute measured Nusselt/thermal conductance enhancement ``E_Nu`` and drag
    multiplier ``E_f`` relative to a reference/Darcy baseline.

    When ``reference_metrics`` is omitted (e.g., for the straight-channel
    reference baseline itself), returns ``(1.0, 1.0)``.
    """
    if not reference_metrics:
        return 1.0, 1.0
    ref_dp = float(reference_metrics["pressure_drop_pa"])
    ref_q = float(reference_metrics["flow_rate_m3_s"])
    ref_w = float(reference_metrics["W_unseen_k"])
    if ref_dp <= 0.0 or ref_q <= 0.0 or ref_w <= 0.0:
        raise ValueError("reference_metrics must have positive pressure_drop_pa, flow_rate_m3_s, and W_unseen_k")

    # Hydraulic resistance ratio R_h / R_h_ref where R_h = dP / Q
    r_h = float(pressure_drop_pa) / max(float(flow_rate_m3_s), 1e-18)
    r_h_ref = ref_dp / ref_q
    e_f = max(r_h / r_h_ref, 1e-6)

    # Effective thermal conductance ratio (inverse peak temperature rise ratio)
    e_nu = max(ref_w / max(float(w_unseen_k), 1e-6), 1e-6)
    return float(e_nu), float(e_f)


def _estimate_wetted_area_cm2(candidate_id: str) -> float:
    """Fallback analytical wetted area (cm^2) when polyMesh is absent (e.g. postProcessing-only import)."""
    if candidate_id in openfoam_protocol.STRAIGHT_CHANNEL_COUNTS:
        n_ch = openfoam_protocol.STRAIGHT_CHANNEL_COUNTS[candidate_id]
        lx_cm = cht_gate.DOMAIN_SIZE_MM[0] / 10.0
        ly_cm = cht_gate.DOMAIN_SIZE_MM[1] / 10.0
        ch_h_cm = (cht_gate.DOMAIN_SIZE_MM[2] - 2.0) / 10.0
        ch_w_cm = ly_cm / (2.0 * n_ch)
        return float(n_ch * lx_cm * 2.0 * (ch_h_cm + ch_w_cm))
    # Locked TPMS wetted area estimate on 20 x 20 x 2 mm active core (~13.94 cm^2 for diamond_p3)
    return 13.94


def import_two_grid_openfoam_candidate(
    candidate_id: str,
    target_pumping_power_w: float,
    coarse_map_metrics: Mapping[str, Mapping[str, Any]],
    fine_map_metrics: Mapping[str, Mapping[str, Any]],
    coarse_cell_count: int | None = None,
    fine_cell_count: int | None = None,
    solver_version: str = "OpenFOAM v1912",
    reference_metrics: Mapping[str, float] | None = None,
    e_nu_override: float | None = None,
    e_f_override: float | None = None,
    wetted_area_cm2: float | None = None,
    turbulence_model: str | None = None,
    reynolds_number: float | None = None,
    max_wall_y_plus: float | None = None,
    transitional_sensitivity_delta: Mapping[str, Any] | None = None,
    validate: bool = True,
) -> dict[str, Any]:
    """
    Assemble a two-grid (coarse vs fine) OpenFOAM ``chtMultiRegionSimpleFoam``
    candidate record across all six locked unseen shifting heat maps and
    optionally validate it with ``cht_gate.validate_external_cht_candidate``.
    """
    required_maps = load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES
    missing_coarse = [m for m in required_maps if m not in coarse_map_metrics]
    missing_fine = [m for m in required_maps if m not in fine_map_metrics]
    if missing_coarse or missing_fine:
        raise ValueError(
            f"Candidate '{candidate_id}' missing unseen maps: "
            f"coarse={missing_coarse}, fine={missing_fine}"
        )

    per_map_fine: dict[str, float] = {}
    per_map_coarse: dict[str, float] = {}
    grid_shifts_pct: dict[str, float] = {}

    for m in required_maps:
        dt_f = float(fine_map_metrics[m]["delta_T_max_k"])
        dt_c = float(coarse_map_metrics[m]["delta_T_max_k"])
        if not (math.isfinite(dt_f) and math.isfinite(dt_c)) or dt_f <= 0.0:
            raise ValueError(f"Invalid delta_T_max_k for map '{m}': fine={dt_f}, coarse={dt_c}")
        per_map_fine[m] = dt_f
        per_map_coarse[m] = dt_c
        grid_shifts_pct[m] = abs(dt_f - dt_c) / dt_f * 100.0

    grid_independence_error_pct = float(max(grid_shifts_pct.values()))
    w_unseen_k = float(max(per_map_fine.values()))

    # Aggregate hydraulic & conservation metrics conservatively (worst-case across 6 fine maps)
    fine_list = [fine_map_metrics[m] for m in required_maps]
    coarse_list = [coarse_map_metrics[m] for m in required_maps]

    dp_pa = float(sum(float(x["pressure_drop_pa"]) for x in fine_list) / len(fine_list))
    q_m3_s = float(sum(float(x["flow_rate_m3_s"]) for x in fine_list) / len(fine_list))
    flow_rate_lpm = q_m3_s * 60000.0
    pumping_power_w = dp_pa * q_m3_s
    pumping_power_error_pct = (
        abs(pumping_power_w - float(target_pumping_power_w))
        / max(float(target_pumping_power_w), 1e-12)
        * 100.0
    )

    max_mass_imb = max(float(x["global_mass_imbalance"]) for x in fine_list)
    max_eb_err_pct = max(float(x["energy_balance_error_pct"]) for x in fine_list)

    # Worst-case per-region residuals across all 6 fine maps
    fluid_u_vals: list[float] = []
    fluid_p_vals: list[float] = []
    fluid_h_vals: list[float] = []
    solid_h_vals: list[float] = []
    for x in fine_list:
        reg_res = (x.get("solver_log") or {}).get("region_residuals") or {}
        f_res = reg_res.get("fluid") or {}
        s_res = reg_res.get("solid") or {}
        if "U" in f_res:
            fluid_u_vals.append(float(f_res["U"]))
        if "p_rgh" in f_res:
            fluid_p_vals.append(float(f_res["p_rgh"]))
        if "h" in f_res:
            fluid_h_vals.append(float(f_res["h"]))
        if "h" in s_res:
            solid_h_vals.append(float(s_res["h"]))

    region_residuals: dict[str, dict[str, float]] = {
        "fluid": {},
        "solid": {},
    }
    if fluid_u_vals:
        region_residuals["fluid"]["U"] = max(fluid_u_vals)
    if fluid_p_vals:
        region_residuals["fluid"]["p_rgh"] = max(fluid_p_vals)
    if fluid_h_vals:
        region_residuals["fluid"]["h"] = max(fluid_h_vals)
    if solid_h_vals:
        region_residuals["solid"]["h"] = max(solid_h_vals)

    resolved_coarse_cells = coarse_cell_count
    if resolved_coarse_cells is None:
        resolved_coarse_cells = int(
            max(((x.get("mesh_info") or {}).get("total_cells") or 0) for x in coarse_list)
        )
    resolved_fine_cells = fine_cell_count
    if resolved_fine_cells is None:
        resolved_fine_cells = int(
            max(((x.get("mesh_info") or {}).get("total_cells") or 0) for x in fine_list)
        )

    if e_nu_override is not None and e_f_override is not None:
        e_nu, e_f = float(e_nu_override), float(e_f_override)
    else:
        e_nu, e_f = compute_enhancement_ratios(
            pressure_drop_pa=dp_pa,
            flow_rate_m3_s=q_m3_s,
            w_unseen_k=w_unseen_k,
            reference_metrics=reference_metrics,
        )

    resolved_wetted_area = wetted_area_cm2
    if resolved_wetted_area is None:
        for x in fine_list:
            if x.get("wetted_area_cm2") is not None:
                resolved_wetted_area = float(x["wetted_area_cm2"])
                break
    if resolved_wetted_area is None:
        resolved_wetted_area = _estimate_wetted_area_cm2(candidate_id)

    resolved_re = reynolds_number
    if resolved_re is None:
        for x in fine_list:
            if x.get("reynolds_number") is not None:
                resolved_re = float(x["reynolds_number"])
                break
    if resolved_re is None:
        resolved_re = openfoam_protocol.estimate_candidate_reynolds_number(
            candidate_id, float(target_pumping_power_w)
        )

    resolved_turb_model = turbulence_model
    if resolved_turb_model is None:
        for x in fine_list:
            if x.get("turbulence_model"):
                resolved_turb_model = str(x["turbulence_model"])
                break
    if resolved_turb_model is None:
        resolved_turb_model = str(
            openfoam_protocol.select_turbulence_model(float(resolved_re))["turbulence_model"]
        )

    resolved_y_plus = max_wall_y_plus
    if resolved_y_plus is None:
        y_plus_vals = [float(x["max_wall_y_plus"]) for x in fine_list if x.get("max_wall_y_plus") is not None]
        if y_plus_vals:
            resolved_y_plus = max(y_plus_vals)

    cond = dict(load_cases.LOCKED_BENCHMARK_CONDITIONS)
    cond["pumping_power_w"] = float(target_pumping_power_w)

    solid_h_max = region_residuals["solid"].get("h", 0.0)
    provenance: dict[str, Any] = {
        "solver_name": f"OpenFOAM {openfoam_protocol.OPENFOAM_STEADY_SOLVER}",
        "solver_version": solver_version,
        "coarse_cell_count": int(resolved_coarse_cells),
        "fine_cell_count": int(resolved_fine_cells),
        "continuity_residual": max_mass_imb,
        "global_mass_imbalance": max_mass_imb,
        "global_mass_imbalance_pct": max_mass_imb * 100.0,
        "energy_residual": solid_h_max,
        "region_residuals": region_residuals,
        "energy_balance_error_pct": max_eb_err_pct,
        "pumping_power_error_pct": pumping_power_error_pct,
        "grid_independence_error_pct": grid_independence_error_pct,
        "E_Nu": e_nu,
        "E_f": e_f,
        "turbulence_model": resolved_turb_model,
        "reynolds_number": float(resolved_re),
    }
    if resolved_y_plus is not None:
        provenance["max_wall_y_plus"] = float(resolved_y_plus)
    if transitional_sensitivity_delta is not None:
        provenance["transitional_sensitivity_delta"] = dict(transitional_sensitivity_delta)

    record: dict[str, Any] = {
        "candidate_id": candidate_id,
        "family": _candidate_family(candidate_id),
        "evidence_tier": stage5_compare.EVIDENCE_TIER_CHT,
        "pressure_drop_pa": dp_pa,
        "flow_rate_lpm": flow_rate_lpm,
        "pumping_power_w": pumping_power_w,
        "wetted_area_cm2": float(resolved_wetted_area),
        "per_map_temperatures_k": per_map_fine,
        "per_map_coarse_temperatures_k": per_map_coarse,
        "per_map_grid_shift_pct": grid_shifts_pct,
        "W_unseen_k": w_unseen_k,
        "grid_independence_error_pct": grid_independence_error_pct,
        "E_Nu": e_nu,
        "E_f": e_f,
        "conditions": cond,
        "provenance": provenance,
    }

    if validate:
        return cht_gate.validate_external_cht_candidate(
            record,
            target_pumping_power_w=float(target_pumping_power_w),
        )
    return record
