"""
Reproducible OpenFOAM `chtMultiRegionFoam` 2-regime 3D Navier-Stokes CHT
falsification protocol specification and manifest generator.

Defines the locked physical domain, thermophysical properties, 2-regime
(0.03 W and 0.15 W, plus optional 0.50 W) pumping-power matching protocol,
two-grid mesh-independence criteria, and external JSON ingestion contract
for `stage4_cfd.cht_gate.evaluate_external_cht_results`.
"""

from __future__ import annotations

from fractions import Fraction
import json
import math
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from stage4_cfd import cht_gate
from stage4_sim import compare as stage4_compare
from stage5_thermal import compare as stage5_compare, load_cases


OPENFOAM_SOLVER = "chtMultiRegionFoam"
DEFAULT_COARSE_CELLS: Tuple[int, int, int] = (160, 160, 32)
DEFAULT_FINE_CELLS: Tuple[int, int, int] = (240, 240, 48)
DEFAULT_COARSE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_COARSE_CELLS[0]
DEFAULT_FINE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_FINE_CELLS[0]
MIN_CELLS_PER_FEATURE: int = 4
MIN_REFINEMENT_RATIO: float = 1.5

def validate_candidate_registry(
    registry: Optional[Mapping[str, Mapping[str, Any]]] = None,
    supported_candidates: Optional[Sequence[str]] = None,
) -> None:
    """Enforce completeness of the canonical CHT candidate metadata registry.

    Verifies that every candidate ID in ``supported_candidates`` has both a
    valid feature-resolution specification (straight/manifold channel counts or
    TPMS period counts) and a finite positive calibrated reference Reynolds
    number at 0.15 W.
    """
    reg = cht_gate.CHT_CANDIDATE_REGISTRY if registry is None else registry
    supported = cht_gate.SUPPORTED_CHT_CANDIDATES if supported_candidates is None else supported_candidates

    missing = [cid for cid in supported if cid not in reg]
    if missing:
        raise ValueError(
            f"CHT candidate registry is missing entries for supported candidates: {missing}."
        )

    for cid in supported:
        spec = reg[cid]
        family = spec.get("family")
        if not isinstance(family, str) or not family.strip():
            raise ValueError(f"CHT candidate '{cid}' has invalid or missing 'family': {family!r}.")

        re_ref = spec.get("reference_re_at_0p15w")
        if not stage4_compare.is_finite_number(re_ref) or float(re_ref) <= 0.0:
            raise ValueError(
                f"CHT candidate '{cid}' has invalid 'reference_re_at_0p15w': {re_ref!r}."
            )

        has_channel = spec.get("n_channels") is not None
        has_tpms = spec.get("periods_xy") is not None
        if has_channel == has_tpms:
            raise ValueError(
                f"CHT candidate '{cid}' must define exactly one of channel specs "
                f"('n_channels'/'duty_cycle') or TPMS specs ('periods_xy'/'periods_z')."
            )
        if has_channel:
            n_ch = spec.get("n_channels")
            duty = spec.get("duty_cycle")
            if isinstance(n_ch, bool) or not isinstance(n_ch, int) or n_ch <= 0:
                raise ValueError(f"CHT candidate '{cid}' has invalid 'n_channels': {n_ch!r}.")
            if not stage4_compare.is_finite_number(duty) or not (0.0 < float(duty) < 1.0):
                raise ValueError(f"CHT candidate '{cid}' has invalid 'duty_cycle': {duty!r}.")
        else:
            pxy = spec.get("periods_xy")
            pz = spec.get("periods_z")
            if isinstance(pxy, bool) or not isinstance(pxy, int) or pxy <= 0:
                raise ValueError(f"CHT candidate '{cid}' has invalid 'periods_xy': {pxy!r}.")
            if isinstance(pz, bool) or not isinstance(pz, int) or pz <= 0:
                raise ValueError(f"CHT candidate '{cid}' has invalid 'periods_z': {pz!r}.")


validate_candidate_registry()

_STRAIGHT_CHANNEL_SPECS: Dict[str, Dict[str, Any]] = {
    cid: {
        "family": str(spec["family"]),
        "n_channels": int(spec["n_channels"]),
        "duty_cycle": float(spec["duty_cycle"]),
        "is_manifold": bool(spec["is_manifold"]),
        "manifold_zones": int(spec["manifold_zones"]),
    }
    for cid, spec in cht_gate.CHT_CANDIDATE_REGISTRY.items()
    if spec.get("n_channels") is not None
}

_TPMS_PERIOD_SPECS: Dict[str, Dict[str, Any]] = {
    cid: {
        "family": str(spec["family"]),
        "periods_xy": int(spec["periods_xy"]),
        "periods_z": int(spec["periods_z"]),
    }
    for cid, spec in cht_gate.CHT_CANDIDATE_REGISTRY.items()
    if spec.get("periods_xy") is not None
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
            "family": str(spec["family"]),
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


def _domain_aspect_ratio_ints(domain_size_mm: Sequence[float]) -> Tuple[int, int, int]:
    """Return lowest positive integer ratios (rx, ry, rz) proportional to domain_size_mm."""
    fracs = [Fraction(str(float(v))).limit_denominator(10000) for v in domain_size_mm]
    if any(f <= 0 for f in fracs):
        raise ValueError(f"domain_size_mm entries must be positive, got {domain_size_mm!r}.")
    lcm_den = math.lcm(fracs[0].denominator, fracs[1].denominator, fracs[2].denominator)
    ints = [int(f * lcm_den) for f in fracs]
    gcd_num = math.gcd(ints[0], ints[1], ints[2])
    return (ints[0] // gcd_num, ints[1] // gcd_num, ints[2] // gcd_num)


def select_openfoam_grid_pair(
    candidates: Sequence[str],
    *,
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
    min_refinement_ratio: float = MIN_REFINEMENT_RATIO,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    """Deterministically select an isotropic, LCM-aligned coarse/fine OpenFOAM grid pair.

    Computes the LCM of channel half-periods (``2 * n_channels`` for 50% duty cycle)
    strictly over the active ``candidates`` set, combined with isotropic domain aspect
    ratio, minimum ``min_cells_per_feature`` resolution across channels, fins, TPMS
    half-periods, and baseplate thickness, and ``>= min_refinement_ratio`` between
    coarse and fine grids.
    """
    if not candidates:
        raise ValueError("At least one CHT protocol candidate must be provided.")
    if isinstance(min_cells_per_feature, bool) or not isinstance(min_cells_per_feature, int) or min_cells_per_feature <= 0:
        raise ValueError(f"min_cells_per_feature must be a positive integer, got {min_cells_per_feature!r}.")
    if not stage4_compare.is_finite_number(min_refinement_ratio) or float(min_refinement_ratio) < 1.0:
        raise ValueError(f"min_refinement_ratio must be >= 1.0, got {min_refinement_ratio!r}.")

    for cid in candidates:
        if cid not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
            raise ValueError(
                f"Unsupported CHT protocol candidate '{cid}'. "
                f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
            )

    rx, ry, rz = _domain_aspect_ratio_ints(domain_size_mm)

    k_step = 1
    min_k = max(
        math.ceil(min_cells_per_feature / rx),
        math.ceil(4 * min_cells_per_feature / rz),
    )

    for cid in candidates:
        if cid in _STRAIGHT_CHANNEL_SPECS:
            spec = _STRAIGHT_CHANNEL_SPECS[cid]
            n_channels = int(spec["n_channels"])
            duty_cycle = float(spec["duty_cycle"])
            half_periods = int(round(n_channels / duty_cycle))
            k_step = math.lcm(k_step, half_periods // math.gcd(half_periods, ry))

            min_frac = min(duty_cycle, 1.0 - duty_cycle)
            min_ny = math.ceil((min_cells_per_feature * n_channels) / min_frac - 1e-12)
            min_k = max(min_k, math.ceil(min_ny / ry))
        elif cid in _TPMS_PERIOD_SPECS:
            spec = _TPMS_PERIOD_SPECS[cid]
            periods_xy = int(spec["periods_xy"])
            periods_z = int(spec["periods_z"])
            min_k = max(
                min_k,
                math.ceil((2 * periods_xy * min_cells_per_feature) / rx),
                math.ceil((2 * periods_xy * min_cells_per_feature) / ry),
                math.ceil((4 * periods_z * min_cells_per_feature) / rz),
            )
        else:
            raise ValueError(f"No feature-resolution specification registered for candidate '{cid}'.")

    # Prefer DEFAULT_COARSE_CELLS when it is already isotropic, aligned, and resolved
    k_c: Optional[int] = None
    if (
        DEFAULT_COARSE_CELLS[0] % rx == 0
        and DEFAULT_COARSE_CELLS[1] % ry == 0
        and DEFAULT_COARSE_CELLS[2] % rz == 0
    ):
        k_default = DEFAULT_COARSE_CELLS[0] // rx
        if (
            k_default * ry == DEFAULT_COARSE_CELLS[1]
            and k_default * rz == DEFAULT_COARSE_CELLS[2]
            and k_default >= min_k
            and k_default % k_step == 0
        ):
            k_c = k_default

    if k_c is None:
        k_c = ((min_k + k_step - 1) // k_step) * k_step

    min_k_f = math.ceil(k_c * float(min_refinement_ratio) - 1e-12)
    k_f = ((min_k_f + k_step - 1) // k_step) * k_step

    coarse_grid = (k_c * rx, k_c * ry, k_c * rz)
    fine_grid = (k_f * rx, k_f * ry, k_f * rz)

    # Confirm the selected pair satisfies all validation guards
    validate_openfoam_grid_pair(
        coarse_grid=coarse_grid,
        fine_grid=fine_grid,
        candidates=candidates,
        min_cells_per_feature=min_cells_per_feature,
        min_refinement_ratio=min_refinement_ratio,
        domain_size_mm=domain_size_mm,
    )
    return coarse_grid, fine_grid

# Reynolds-regime turbulence selection constants (canonical thresholds shared with cht_gate)
RE_TRANSITIONAL_MIN = cht_gate.EXTERNAL_CHT_RE_TRANSITIONAL_MIN  # 2100.0
RE_TURBULENT_MIN = cht_gate.EXTERNAL_CHT_RE_TURBULENT_MIN        # 4000.0
TURBULENCE_MODEL_LAMINAR = "laminar"
TURBULENCE_MODEL_KOMEGA_SST = "kOmegaSST"
VALID_TURBULENCE_MODELS = cht_gate.EXTERNAL_CHT_VALID_TURBULENCE_MODELS
MAX_WALL_Y_PLUS_TURBULENT = cht_gate.EXTERNAL_CHT_MAX_WALL_Y_PLUS  # 1.0

# Calibrated bulk Reynolds numbers at P_pump = 0.15 W grounded in OpenFOAM CHT audits
# (derived directly from cht_gate.CHT_CANDIDATE_REGISTRY).
_REFERENCE_RE_AT_0P15W: Dict[str, float] = {
    cid: float(spec["reference_re_at_0p15w"])
    for cid, spec in cht_gate.CHT_CANDIDATE_REGISTRY.items()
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
    coarse_grid: Optional[Tuple[int, int, int]] = None,
    fine_grid: Optional[Tuple[int, int, int]] = None,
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

    if coarse_grid is None or fine_grid is None:
        auto_coarse, auto_fine = select_openfoam_grid_pair(candidates)
        if coarse_grid is None and fine_grid is None:
            resolved_coarse: Sequence[int] = auto_coarse
            resolved_fine: Sequence[int] = auto_fine
        elif coarse_grid is None:
            resolved_coarse = auto_coarse
            resolved_fine = fine_grid  # type: ignore[assignment]
        else:
            norm_coarse = _normalize_grid(coarse_grid, "coarse_grid")
            resolved_coarse = norm_coarse
            if all(
                auto_fine[idx] / norm_coarse[idx] + 1e-12 >= MIN_REFINEMENT_RATIO
                for idx in range(3)
            ):
                resolved_fine = auto_fine
            else:
                scale = math.ceil(MIN_REFINEMENT_RATIO)
                resolved_fine = (
                    norm_coarse[0] * scale,
                    norm_coarse[1] * scale,
                    norm_coarse[2] * scale,
                )
    else:
        resolved_coarse = coarse_grid
        resolved_fine = fine_grid

    grid_validation = validate_openfoam_grid_pair(
        coarse_grid=resolved_coarse,
        fine_grid=resolved_fine,
        candidates=candidates,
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
    if grid_cells is not None:
        selected_grid: Sequence[int] = grid_cells
    else:
        auto_coarse, auto_fine = select_openfoam_grid_pair((candidate_id,))
        selected_grid = auto_fine if grid_level == "fine" else auto_coarse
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
        "grid_cells": list(grid_info["grid"]),
        "voxel_mm": grid_info["voxel_mm"],
        "cell_spacing_mm": grid_info["cell_spacing_mm"],
        "feature_resolution": grid_info["candidates"][candidate_id],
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
    candidates: Tuple[str, ...] = cht_gate.CHT_FALSIFICATION_CANDIDATES,
    coarse_grid: Optional[Tuple[int, int, int]] = None,
    fine_grid: Optional[Tuple[int, int, int]] = None,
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
