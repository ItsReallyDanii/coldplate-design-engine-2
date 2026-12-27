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
import math
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from stage4_cfd import cht_gate
from stage4_sim import compare as stage4_compare
from stage5_thermal import compare as stage5_compare, load_cases


OPENFOAM_SOLVER = "chtMultiRegionFoam"
DEFAULT_COARSE_CELLS: Tuple[int, int, int] = (160, 160, 32)
DEFAULT_FINE_CELLS: Tuple[int, int, int] = (320, 320, 64)
DEFAULT_COARSE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_COARSE_CELLS[0]
DEFAULT_FINE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_FINE_CELLS[0]
MIN_CELLS_PER_FEATURE: int = 4
MIN_REFINEMENT_RATIO: float = 1.5
MAX_WALL_INFLATION_EXPANSION_RATIO: float = 1.2
WALL_INFLATION_ENTRANCE_PEAK_FACTOR: float = 4.0

_STRAIGHT_CHANNEL_SPECS: Dict[str, Dict[str, Any]] = {
    "straight_ch_10_d50": {"n_channels": 10, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_12_d50": {"n_channels": 12, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_16_d50": {"n_channels": 16, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_20_d50": {"n_channels": 20, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_24_d50": {"n_channels": 24, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_28_d50": {"n_channels": 28, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "straight_ch_32_d50": {"n_channels": 32, "duty_cycle": 0.5, "family": "straight_channel", "manifold_zones": 1},
    "manifold_straight_ch_16_d50": {
        "n_channels": 16,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "manifold_zones": 2,
    },
    "manifold_straight_ch_20_d50": {
        "n_channels": 20,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "manifold_zones": 2,
    },
    "manifold_straight_ch_24_d50": {
        "n_channels": 24,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "manifold_zones": 2,
    },
}

_TPMS_PERIOD_SPECS: Dict[str, Dict[str, Any]] = {
    "primitive_p4_t00": {"family": "tpms_primitive", "periods_xy": 4, "periods_z": 1},
    "gyroid_p3_t00": {"family": "tpms_gyroid", "periods_xy": 3, "periods_z": 1},
    "diamond_p3_t00": {"family": "tpms_diamond", "periods_xy": 3, "periods_z": 1},
    "diamond_p4_t00": {"family": "tpms_diamond", "periods_xy": 4, "periods_z": 1},
}


def _normalize_grid(grid: Sequence[int], label: str) -> Tuple[int, int, int]:
    """Validate and normalize a 3D cell-count tuple (nx, ny, nz)."""
    if not isinstance(grid, (tuple, list)) or len(grid) != 3:
        raise ValueError(f"{label} must be a 3-tuple of positive integers (nx, ny, nz), got {grid!r}.")
    normalized = []
    for axis, val in zip(("x", "y", "z"), grid):
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValueError(
                f"{label} axis '{axis}' must be a positive integer cell count, got {val!r}."
            )
        normalized.append(int(val))
    return (normalized[0], normalized[1], normalized[2])


def compute_grid_spacing_mm(
    grid: Sequence[int],
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, float]:
    """Compute per-axis uniform cell spacing (mm) from cell counts and domain size."""
    nx, ny, nz = _normalize_grid(grid, "grid")
    lx, ly, lz = (float(domain_size_mm[0]), float(domain_size_mm[1]), float(domain_size_mm[2]))
    return {
        "x": lx / nx,
        "y": ly / ny,
        "z": lz / nz,
    }


def _inspect_candidate_resolution(
    candidate_id: str,
    grid: Tuple[int, int, int],
    spacing_mm: Dict[str, float],
    domain_size_mm: Tuple[float, float, float],
    grid_label: str,
    min_cells_per_feature: int,
) -> Dict[str, Any]:
    """Inspect and validate feature resolution for a single candidate on a uniform grid."""
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported CHT protocol candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )

    nx, ny, nz = grid
    lx, ly, lz = domain_size_mm
    dx, dy, dz = spacing_mm["x"], spacing_mm["y"], spacing_mm["z"]

    # Baseplate (z = 0..Lz/4), fluid core (z = Lz/4..3*Lz/4), top cap (z = 3*Lz/4..Lz)
    baseplate_mm = lz / 4.0
    fluid_core_z_mm = lz / 2.0

    if candidate_id in _STRAIGHT_CHANNEL_SPECS:
        spec = _STRAIGHT_CHANNEL_SPECS[candidate_id]
        n_channels = int(spec["n_channels"])
        duty_cycle = float(spec["duty_cycle"])
        pitch_mm = ly / n_channels
        fluid_channel_y_mm = pitch_mm * duty_cycle
        solid_fin_y_mm = pitch_mm * (1.0 - duty_cycle)

        cells_per_channel_y = fluid_channel_y_mm / dy
        cells_per_fin_y = solid_fin_y_mm / dy
        cells_per_baseplate_z = baseplate_mm / dz
        cells_per_fluid_z = fluid_core_z_mm / dz

        # Check integer channel and fin alignment along y
        half_periods = int(round(n_channels / duty_cycle))
        is_exact_integer = (
            math.isclose(duty_cycle, 0.5, rel_tol=1e-12, abs_tol=1e-12)
            and (ny % half_periods == 0)
        ) or (
            math.isclose(cells_per_channel_y, round(cells_per_channel_y), rel_tol=1e-9, abs_tol=1e-9)
            and math.isclose(cells_per_fin_y, round(cells_per_fin_y), rel_tol=1e-9, abs_tol=1e-9)
        )
        if not is_exact_integer:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} violates integer channel "
                f"alignment on axis 'y': ny={ny} across {n_channels} channels (50% duty cycle) "
                f"yields {cells_per_channel_y:.4f} cells/channel and {cells_per_fin_y:.4f} cells/fin "
                f"(ny must be a multiple of {half_periods})."
            )

        if cells_per_channel_y + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves fluid channel "
                f"width ({fluid_channel_y_mm:.4f} mm) on axis 'y': {cells_per_channel_y:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if cells_per_fin_y + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves solid fin "
                f"width ({solid_fin_y_mm:.4f} mm) on axis 'y': {cells_per_fin_y:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if cells_per_baseplate_z + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves solid baseplate "
                f"thickness ({baseplate_mm:.4f} mm) on axis 'z': {cells_per_baseplate_z:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if nx < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves streamwise "
                f"domain length ({lx:.4f} mm) on axis 'x': {nx} cells "
                f"< required minimum {min_cells_per_feature}."
            )

        cells_by_axis = {
            "x": float(nx),
            "y": float(min(cells_per_channel_y, cells_per_fin_y)),
            "z": float(min(cells_per_baseplate_z, cells_per_fluid_z)),
        }
        return {
            "family": str(spec.get("family", "straight_channel")),
            "min_fluid_channel_mm": float(min(fluid_channel_y_mm, fluid_core_z_mm)),
            "min_solid_fin_mm": float(min(solid_fin_y_mm, baseplate_mm)),
            "cells_per_fluid_channel": float(cells_per_channel_y),
            "cells_per_solid_fin": float(cells_per_fin_y),
            "cells_per_feature_by_axis": cells_by_axis,
            "min_cells_per_feature": float(min(cells_by_axis.values())),
            "integer_channel_aligned": True,
        }

    if candidate_id in _TPMS_PERIOD_SPECS:
        spec = _TPMS_PERIOD_SPECS[candidate_id]
        periods_xy = int(spec["periods_xy"])
        periods_z = int(spec["periods_z"])
        half_period_x_mm = lx / (2.0 * periods_xy)
        half_period_y_mm = ly / (2.0 * periods_xy)
        half_period_z_mm = min(fluid_core_z_mm / (2.0 * periods_z), baseplate_mm)

        cells_x = half_period_x_mm / dx
        cells_y = half_period_y_mm / dy
        cells_z = half_period_z_mm / dz

        for axis, feature_mm, cells in (
            ("x", half_period_x_mm, cells_x),
            ("y", half_period_y_mm, cells_y),
            ("z", half_period_z_mm, cells_z),
        ):
            if cells + 1e-9 < min_cells_per_feature:
                raise ValueError(
                    f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves TPMS "
                    f"half-period feature ({feature_mm:.4f} mm) on axis '{axis}': {cells:.2f} cells "
                    f"< required minimum {min_cells_per_feature}."
                )

        min_feature_mm = float(min(half_period_x_mm, half_period_y_mm, half_period_z_mm))
        cells_by_axis = {
            "x": float(cells_x),
            "y": float(cells_y),
            "z": float(cells_z),
        }
        min_cells = float(min(cells_by_axis.values()))
        return {
            "family": str(spec["family"]),
            "min_fluid_channel_mm": min_feature_mm,
            "min_solid_fin_mm": min_feature_mm,
            "cells_per_fluid_channel": min_cells,
            "cells_per_solid_fin": min_cells,
            "cells_per_feature_by_axis": cells_by_axis,
            "min_cells_per_feature": min_cells,
            "integer_channel_aligned": None,
        }

    raise ValueError(f"No feature-resolution specification registered for candidate '{candidate_id}'.")


def validate_grid_for_candidates(
    grid: Sequence[int],
    candidates: Sequence[str],
    *,
    grid_label: str = "grid",
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, Any]:
    """
    Validate a uniform 3D grid against every candidate geometry in ``candidates``.

    Enforces:
    - Positive integer cell counts ``(nx, ny, nz)``
    - At least ``min_cells_per_feature`` cells across the smallest fluid channel
      and solid fin/wall on every candidate
    - Exact integer cells per fluid channel and solid fin along ``y`` for all
      straight-channel candidates (``straight_ch_20_d50``, ``straight_ch_10_d50``,
      ``straight_ch_12_d50``)
    """
    if not candidates:
        raise ValueError("At least one CHT protocol candidate must be provided.")
    norm_grid = _normalize_grid(grid, grid_label)
    domain = (float(domain_size_mm[0]), float(domain_size_mm[1]), float(domain_size_mm[2]))
    spacing_mm = compute_grid_spacing_mm(norm_grid, domain)

    candidate_resolutions: Dict[str, Dict[str, Any]] = {}
    for cid in candidates:
        candidate_resolutions[cid] = _inspect_candidate_resolution(
            candidate_id=cid,
            grid=norm_grid,
            spacing_mm=spacing_mm,
            domain_size_mm=domain,
            grid_label=grid_label,
            min_cells_per_feature=min_cells_per_feature,
        )

    dx, dy, dz = spacing_mm["x"], spacing_mm["y"], spacing_mm["z"]
    is_isotropic = math.isclose(dx, dy, rel_tol=1e-9, abs_tol=1e-12) and math.isclose(
        dx, dz, rel_tol=1e-9, abs_tol=1e-12
    )
    voxel_mm = dx if is_isotropic else max(dx, dy, dz)

    return {
        "grid": list(norm_grid),
        "cell_spacing_mm": spacing_mm,
        "voxel_mm": float(voxel_mm),
        "is_isotropic": bool(is_isotropic),
        "candidates": candidate_resolutions,
    }


def validate_openfoam_grid_pair(
    coarse_grid: Sequence[int],
    fine_grid: Sequence[int],
    candidates: Sequence[str],
    *,
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
    min_refinement_ratio: float = MIN_REFINEMENT_RATIO,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, Any]:
    """
    Validate a coarse/fine OpenFOAM grid pair against all candidates and enforce
    the minimum per-axis refinement ratio (default ``>= 1.5x`` on x, y, and z).
    """
    coarse_info = validate_grid_for_candidates(
        coarse_grid,
        candidates,
        grid_label="coarse_grid",
        min_cells_per_feature=min_cells_per_feature,
        domain_size_mm=domain_size_mm,
    )
    fine_info = validate_grid_for_candidates(
        fine_grid,
        candidates,
        grid_label="fine_grid",
        min_cells_per_feature=min_cells_per_feature,
        domain_size_mm=domain_size_mm,
    )

    refinement_ratio_by_axis: Dict[str, float] = {}
    for idx, axis in enumerate(("x", "y", "z")):
        c_n = coarse_info["grid"][idx]
        f_n = fine_info["grid"][idx]
        ratio = float(f_n) / float(c_n)
        if ratio + 1e-12 < min_refinement_ratio:
            raise ValueError(
                f"Grid refinement ratio on axis '{axis}' is too small: "
                f"fine_grid[{idx}]={f_n} / coarse_grid[{idx}]={c_n} = {ratio:.4f}x "
                f"< required minimum {min_refinement_ratio:.2f}x "
                f"(candidates={list(candidates)})."
            )
        refinement_ratio_by_axis[axis] = ratio

    return {
        "coarse": coarse_info,
        "fine": fine_info,
        "refinement_ratio_by_axis": refinement_ratio_by_axis,
        "min_cells_per_feature": int(min_cells_per_feature),
        "min_refinement_ratio": float(min_refinement_ratio),
    }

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


def _default_aligned_grid_for_candidate(
    candidate_id: str,
    grid_level: str,
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
) -> Tuple[int, int, int]:
    """Resolve a candidate-aligned default grid when the caller omits explicit grid_cells."""
    base_nx, base_ny, base_nz = DEFAULT_FINE_CELLS if grid_level == "fine" else DEFAULT_COARSE_CELLS
    if candidate_id not in _STRAIGHT_CHANNEL_SPECS:
        return (base_nx, base_ny, base_nz)
    spec = _STRAIGHT_CHANNEL_SPECS[candidate_id]
    n_channels = int(spec["n_channels"])
    duty_cycle = float(spec["duty_cycle"])
    half_periods = int(round(n_channels / duty_cycle))
    min_ny = max(base_ny, min_cells_per_feature * half_periods)
    aligned_ny = ((min_ny + half_periods - 1) // half_periods) * half_periods
    return (base_nx, aligned_ny, base_nz)


def compute_wall_inflation_sizing(
    hydraulic_diameter_m: float,
    reynolds_number: float,
    channel_half_width_m: float,
    *,
    rho_kg_m3: float = cht_gate.WATER_RHO_KG_M3,
    mu_pa_s: float = cht_gate.WATER_MU_PA_S,
    target_max_wall_y_plus: float = MAX_WALL_Y_PLUS_TURBULENT,
    max_expansion_ratio: float = MAX_WALL_INFLATION_EXPANSION_RATIO,
    entrance_peak_factor: float = WALL_INFLATION_ENTRANCE_PEAK_FACTOR,
) -> Dict[str, Any]:
    """
    Deterministically compute near-wall boundary-layer inflation parameters for
    wall-resolved ``kOmegaSST`` (``max_wall_y_plus <= 1.0``) with geometric
    wall-normal expansion ratio ``r <= 1.2``.

    Uses Blasius internal-duct skin friction ``C_f = 0.0791 * Re^(-0.25)`` with
    an entrance/corner wall-shear peaking factor so the maximum wall ``y+``
    remains strictly ``<= target_max_wall_y_plus`` across developing regions.
    """
    for name, val in (
        ("hydraulic_diameter_m", hydraulic_diameter_m),
        ("reynolds_number", reynolds_number),
        ("channel_half_width_m", channel_half_width_m),
        ("rho_kg_m3", rho_kg_m3),
        ("mu_pa_s", mu_pa_s),
        ("entrance_peak_factor", entrance_peak_factor),
    ):
        if not stage4_compare.is_finite_number(val) or float(val) <= 0.0:
            raise ValueError(f"{name} must be a finite positive number, got {val!r}")

    if (
        not stage4_compare.is_finite_number(target_max_wall_y_plus)
        or float(target_max_wall_y_plus) <= 0.0
        or float(target_max_wall_y_plus) > float(MAX_WALL_Y_PLUS_TURBULENT)
    ):
        raise ValueError(
            f"target_max_wall_y_plus must be in (0, {MAX_WALL_Y_PLUS_TURBULENT:.1f}], "
            f"got {target_max_wall_y_plus!r}"
        )

    if (
        not stage4_compare.is_finite_number(max_expansion_ratio)
        or float(max_expansion_ratio) <= 1.0
        or float(max_expansion_ratio) > float(MAX_WALL_INFLATION_EXPANSION_RATIO)
    ):
        raise ValueError(
            f"max_expansion_ratio must be in (1.0, {MAX_WALL_INFLATION_EXPANSION_RATIO:.2f}], "
            f"got {max_expansion_ratio!r}"
        )

    dh_m = float(hydraulic_diameter_m)
    re_val = float(reynolds_number)
    half_w_m = float(channel_half_width_m)
    rho = float(rho_kg_m3)
    mu = float(mu_pa_s)
    y_plus_limit = float(target_max_wall_y_plus)
    r_max = float(max_expansion_ratio)
    peak_factor = float(entrance_peak_factor)

    nu = mu / rho
    u_bulk = re_val * nu / dh_m
    cf_blasius = 0.0791 * (re_val ** -0.25)
    u_tau_fd = u_bulk * math.sqrt(cf_blasius / 2.0)
    u_tau_peak = peak_factor * u_tau_fd

    # Conservative full-cell height y1 = y+_target * nu / u_tau_peak so cell-center
    # y_c = y1 / 2 achieves predicted max_wall_y_plus <= 0.5 * y+_target <= 1.0 even
    # under peak entrance wall shear.
    y1_m = y_plus_limit * nu / u_tau_peak
    if y1_m >= half_w_m:
        y1_m = half_w_m
        n_half = 1
        expansion_ratio = 1.0
        total_grading_ratio = 1.0
    else:
        ratio_span = half_w_m / y1_m
        # Solve smallest integer n_half >= 2 with (r_max^n_half - 1) / (r_max - 1) >= half_w_m / y1_m
        n_half = max(2, int(math.ceil(math.log(1.0 + ratio_span * (r_max - 1.0)) / math.log(r_max))))
        if n_half * y1_m >= half_w_m:
            expansion_ratio = 1.0
        else:
            lo, hi = 1.0 + 1e-12, r_max
            for _ in range(80):
                mid = 0.5 * (lo + hi)
                geom_sum = (mid ** n_half - 1.0) / (mid - 1.0)
                if geom_sum < ratio_span:
                    lo = mid
                else:
                    hi = mid
            expansion_ratio = min(hi, r_max)
        total_grading_ratio = expansion_ratio ** (n_half - 1)

    predicted_max_wall_y_plus = (0.5 * y1_m) * u_tau_peak / nu
    predicted_fd_wall_y_plus = (0.5 * y1_m) * u_tau_fd / nu

    return {
        "hydraulic_diameter_mm": round(dh_m * 1e3, 6),
        "channel_half_width_mm": round(half_w_m * 1e3, 6),
        "reynolds_number": round(re_val, 2),
        "u_bulk_m_s": round(u_bulk, 6),
        "u_tau_fd_m_s": round(u_tau_fd, 6),
        "u_tau_peak_m_s": round(u_tau_peak, 6),
        "first_cell_height_m": y1_m,
        "first_cell_height_um": round(y1_m * 1e6, 4),
        "wall_normal_cells_per_half_channel": int(n_half),
        "wall_normal_cells_total": int(2 * n_half),
        "expansion_ratio": round(float(expansion_ratio), 6),
        "max_expansion_ratio_limit": float(r_max),
        "total_grading_ratio": round(float(total_grading_ratio), 4),
        "target_max_wall_y_plus": float(y_plus_limit),
        "predicted_max_wall_y_plus": round(float(predicted_max_wall_y_plus), 4),
        "predicted_fully_developed_y_plus": round(float(predicted_fd_wall_y_plus), 4),
    }


def compute_candidate_wall_inflation(
    candidate_id: str,
    reynolds_number: float,
    *,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
    target_max_wall_y_plus: float = MAX_WALL_Y_PLUS_TURBULENT,
    max_expansion_ratio: float = MAX_WALL_INFLATION_EXPANSION_RATIO,
) -> Dict[str, Any]:
    """
    Compute deterministic near-wall inflation-layer sizing for a supported CHT
    candidate on the locked physical domain (20 mm x 20 mm x 4 mm, copper/water).
    """
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported CHT protocol candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )
    lx_mm, ly_mm, lz_mm = (float(domain_size_mm[0]), float(domain_size_mm[1]), float(domain_size_mm[2]))
    fluid_core_z_mm = lz_mm / 2.0

    if candidate_id in _STRAIGHT_CHANNEL_SPECS:
        spec = _STRAIGHT_CHANNEL_SPECS[candidate_id]
        n_channels = int(spec["n_channels"])
        duty_cycle = float(spec["duty_cycle"])
        channel_width_mm = (ly_mm / n_channels) * duty_cycle
        dh_mm = 2.0 * channel_width_mm * fluid_core_z_mm / (channel_width_mm + fluid_core_z_mm)
        half_width_mm = min(channel_width_mm, fluid_core_z_mm) / 2.0
    elif candidate_id in _TPMS_PERIOD_SPECS:
        spec = _TPMS_PERIOD_SPECS[candidate_id]
        periods_xy = int(spec["periods_xy"])
        periods_z = int(spec["periods_z"])
        half_period_mm = min(
            lx_mm / (2.0 * periods_xy),
            ly_mm / (2.0 * periods_xy),
            fluid_core_z_mm / (2.0 * periods_z),
        )
        dh_mm = half_period_mm
        half_width_mm = half_period_mm / 2.0
    else:
        raise ValueError(f"No geometry specification registered for candidate '{candidate_id}'.")

    sizing = compute_wall_inflation_sizing(
        hydraulic_diameter_m=dh_mm * 1e-3,
        reynolds_number=reynolds_number,
        channel_half_width_m=half_width_mm * 1e-3,
        target_max_wall_y_plus=target_max_wall_y_plus,
        max_expansion_ratio=max_expansion_ratio,
    )
    sizing["candidate_id"] = candidate_id
    return sizing


def select_turbulence_model(reynolds_number: float) -> Dict[str, Any]:
    """
    Deterministic Reynolds-regime turbulence model selector for OpenFOAM CHT:
    - ``Re < 2100`` -> ``laminar``, ``transitional_sensitivity_required = False``, ``max_wall_y_plus_target = None``
    - ``2100 <= Re < 4000`` -> paired ``laminar`` + ``kOmegaSST`` (primary ``kOmegaSST``), ``transitional_sensitivity_required = True``, ``max_wall_y_plus_target = 1.0``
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
            "paired_closures_required": False,
            "required_turbulence_models": [TURBULENCE_MODEL_LAMINAR],
            "wall_inflation_required": False,
        }
    if re_val < RE_TURBULENT_MIN:
        return {
            "estimated_reynolds_number": re_val,
            "flow_regime": "transitional",
            "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
            "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
            "transitional_sensitivity_required": True,
            "paired_closures_required": True,
            "required_turbulence_models": [TURBULENCE_MODEL_LAMINAR, TURBULENCE_MODEL_KOMEGA_SST],
            "wall_inflation_required": True,
        }
    return {
        "estimated_reynolds_number": re_val,
        "flow_regime": "turbulent",
        "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
        "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
        "transitional_sensitivity_required": False,
        "paired_closures_required": False,
        "required_turbulence_models": [TURBULENCE_MODEL_KOMEGA_SST],
        "wall_inflation_required": True,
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

    grid_validation = validate_openfoam_grid_pair(
        coarse_grid=coarse_grid,
        fine_grid=fine_grid,
        candidates=candidates,
    )

    regime_keys = ["low_power_0p03w", "nominal_0p15w"]
    if include_high_power_0p50w:
        regime_keys.append("high_power_0p50w")

    regimes: Dict[str, Dict[str, Any]] = {}
    for key in regime_keys:
        cfg = stage5_compare.POWER_REGIME_DEFAULTS[key]
        target_p_w = float(cfg["target_pumping_power_w"])
        candidate_turbulence_specs: Dict[str, Dict[str, Any]] = {}
        for cid in candidates:
            re_est = estimate_candidate_reynolds_number(cid, target_p_w)
            spec_entry = select_turbulence_model(re_est)
            wall_inflation = (
                compute_candidate_wall_inflation(cid, re_est)
                if spec_entry["wall_inflation_required"]
                else None
            )
            spec_entry["wall_inflation"] = wall_inflation
            if spec_entry["paired_closures_required"]:
                spec_entry["paired_closure_runs"] = [
                    {
                        "turbulence_model": TURBULENCE_MODEL_LAMINAR,
                        "role": "transitional_laminar_bound",
                        "max_wall_y_plus_target": None,
                        "wall_inflation": None,
                    },
                    {
                        "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
                        "role": "transitional_turbulent_bound",
                        "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
                        "wall_inflation": wall_inflation,
                    },
                ]
            else:
                spec_entry["paired_closure_runs"] = []
            candidate_turbulence_specs[cid] = spec_entry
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
                    "paired_closures_for_transitional": [
                        TURBULENCE_MODEL_LAMINAR,
                        TURBULENCE_MODEL_KOMEGA_SST,
                    ],
                    "max_wall_y_plus_turbulent": float(MAX_WALL_Y_PLUS_TURBULENT),
                    "max_wall_inflation_expansion_ratio": float(MAX_WALL_INFLATION_EXPANSION_RATIO),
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
            "coarse_grid": list(grid_validation["coarse"]["grid"]),
            "fine_grid": list(grid_validation["fine"]["grid"]),
            "coarse_voxel_mm": grid_validation["coarse"]["voxel_mm"],
            "fine_voxel_mm": grid_validation["fine"]["voxel_mm"],
            "coarse_cell_spacing_mm": grid_validation["coarse"]["cell_spacing_mm"],
            "fine_cell_spacing_mm": grid_validation["fine"]["cell_spacing_mm"],
            "refinement_ratio": grid_validation["refinement_ratio_by_axis"],
            "min_refinement_ratio": MIN_REFINEMENT_RATIO,
            "min_cells_per_feature": MIN_CELLS_PER_FEATURE,
            "integer_channel_alignment_required": True,
            "wall_inflation_policy": {
                "max_wall_y_plus": float(MAX_WALL_Y_PLUS_TURBULENT),
                "max_expansion_ratio": float(MAX_WALL_INFLATION_EXPANSION_RATIO),
                "wall_function_fallback_allowed": False,
            },
            "candidate_resolution": {
                "coarse": grid_validation["coarse"]["candidates"],
                "fine": grid_validation["fine"]["candidates"],
            },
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
    grid_cells: Optional[Tuple[int, int, int]] = None,
) -> Dict[str, Any]:
    """Generate a single-case OpenFOAM ``chtMultiRegionFoam`` run specification."""
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(f"Unsupported candidate '{candidate_id}'")
    if heat_map_name not in load_cases.ALL_LOCKED_HEAT_MAP_NAMES:
        raise ValueError(f"Unsupported heat map '{heat_map_name}'")
    if grid_level not in ("coarse", "fine"):
        raise ValueError(f"grid_level must be 'coarse' or 'fine', got '{grid_level}'")

    regime_id, ref_id = stage5_compare.select_power_regime_reference(target_pumping_power_w)
    selected_grid = (
        grid_cells
        if grid_cells is not None
        else _default_aligned_grid_for_candidate(candidate_id, grid_level)
    )
    grid_info = validate_grid_for_candidates(
        selected_grid,
        (candidate_id,),
        grid_label=f"{grid_level}_grid",
    )
    re_est = (
        float(estimated_reynolds_number)
        if estimated_reynolds_number is not None
        else estimate_candidate_reynolds_number(candidate_id, float(target_pumping_power_w))
    )
    turb_spec = select_turbulence_model(re_est)
    wall_inflation = (
        compute_candidate_wall_inflation(candidate_id, re_est)
        if turb_spec["wall_inflation_required"]
        else None
    )
    base_case_id = f"{candidate_id}_{regime_id}_{heat_map_name}_{grid_level}"
    paired_closure_specs = (
        [
            {
                "case_id": f"{base_case_id}_{TURBULENCE_MODEL_LAMINAR}",
                "turbulence_model": TURBULENCE_MODEL_LAMINAR,
                "role": "transitional_laminar_bound",
                "max_wall_y_plus_target": None,
                "wall_inflation": None,
            },
            {
                "case_id": f"{base_case_id}_{TURBULENCE_MODEL_KOMEGA_SST}",
                "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
                "role": "transitional_turbulent_bound",
                "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
                "wall_inflation": wall_inflation,
            },
        ]
        if turb_spec["paired_closures_required"]
        else []
    )

    return {
        "case_id": base_case_id,
        "solver": OPENFOAM_SOLVER,
        "candidate_id": candidate_id,
        "regime_id": regime_id,
        "reference_candidate_id": ref_id,
        "target_pumping_power_w": float(target_pumping_power_w),
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
        "heat_map_name": heat_map_name,
        "grid_level": grid_level,
        "grid_cells": list(grid_info["grid"]),
        "voxel_mm": grid_info["voxel_mm"],
        "cell_spacing_mm": grid_info["cell_spacing_mm"],
        "feature_resolution": grid_info["candidates"][candidate_id],
        "estimated_reynolds_number": turb_spec["estimated_reynolds_number"],
        "flow_regime": turb_spec["flow_regime"],
        "turbulence_model": turb_spec["turbulence_model"],
        "max_wall_y_plus_target": turb_spec["max_wall_y_plus_target"],
        "transitional_sensitivity_required": turb_spec["transitional_sensitivity_required"],
        "paired_closures_required": turb_spec["paired_closures_required"],
        "required_turbulence_models": list(turb_spec["required_turbulence_models"]),
        "wall_inflation": wall_inflation,
        "paired_closure_specs": paired_closure_specs,
        "conditions": {
            **dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
            "pumping_power_w": float(target_pumping_power_w),
        },
    }


def write_openfoam_protocol_manifest(
    output_path: str,
    include_high_power_0p50w: bool = False,
    candidates: Tuple[str, ...] = cht_gate.CHT_FALSIFICATION_CANDIDATES,
    coarse_grid: Tuple[int, int, int] = DEFAULT_COARSE_CELLS,
    fine_grid: Tuple[int, int, int] = DEFAULT_FINE_CELLS,
) -> Path:
    """Write the OpenFOAM 2-regime CHT falsification protocol manifest to JSON."""
    protocol = build_openfoam_cht_protocol(
        include_high_power_0p50w=include_high_power_0p50w,
        candidates=candidates,
        coarse_grid=coarse_grid,
        fine_grid=fine_grid,
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(protocol, indent=2), encoding="utf-8")
    return path
