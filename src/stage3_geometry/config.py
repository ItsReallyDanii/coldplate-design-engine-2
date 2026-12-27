"""
Configuration constants for Stage 3 geometry generation.

Centralized parameters for voxel resolution and physical sizing.
Updated 2026-03-06 for manufacturability remediation.
"""

import math
from typing import Any, Dict, Optional, Tuple

# Voxel discretization parameters
# REMEDIATION v1: Changed from 0.1mm to 0.25mm to achieve 0.5mm minimum features
# Rationale: min_feature_mm = 2 voxels × voxel_size_mm
#            0.5mm = 2 × 0.25mm ✓
VOXEL_SIZE_MM = 0.25  # Physical size of each voxel (mm)

# Locked physical cold-plate envelope (aligned with stage4_sim.compare.LOCKED_PHYSICAL_ENVELOPE
# and stage4_cfd.cht_gate.build_matched_power_geometry)
LOCKED_ENVELOPE_SIZE_MM = (20.0, 20.0, 4.0)

# Physical height (heated-wall normal axis)
DEFAULT_HEIGHT_MM = 4.0  # Locked cold-plate package height (mm)
DEFAULT_BASEPLATE_THICKNESS_MM = (
    1.0  # Solid heated-face baseplate carved inside height_mm
)
DEFAULT_TOP_CAP_THICKNESS_MM = 0.0  # Optional symmetric top cap carved inside height_mm

# Resolution settings for different run modes
# Smoke test: Fast screening with minimal candidates
SMOKE_RESOLUTION = 20  # Grid resolution (nx=ny=nz) for smoke tests
SMOKE_VOXEL_SIZE_MM = DEFAULT_HEIGHT_MM / SMOKE_RESOLUTION  # 4.0mm / 20 = 0.20mm
SMOKE_DOMAIN_MM = SMOKE_RESOLUTION * SMOKE_VOXEL_SIZE_MM  # 20 × 0.20mm = 4.0mm
SMOKE_BASEPLATE_VOXELS = max(
    1, int(round(DEFAULT_BASEPLATE_THICKNESS_MM / SMOKE_VOXEL_SIZE_MM))
)  # 5 voxels = 1.0mm

# Full run: Higher resolution for production candidates
DEFAULT_RESOLUTION = 40  # Grid resolution for full runs
FULL_VOXEL_SIZE_MM = DEFAULT_HEIGHT_MM / DEFAULT_RESOLUTION  # 4.0mm / 40 = 0.10mm
DEFAULT_DOMAIN_MM = DEFAULT_RESOLUTION * FULL_VOXEL_SIZE_MM  # 40 × 0.10mm = 4.0mm
DEFAULT_BASEPLATE_VOXELS = max(
    1, int(round(DEFAULT_BASEPLATE_THICKNESS_MM / FULL_VOXEL_SIZE_MM))
)  # 10 voxels = 1.0mm

# Feature size expectations
# These are DERIVED from voxel size, not independently configurable
EXPECTED_MIN_FEATURE_MM = 2 * VOXEL_SIZE_MM  # 2 voxels minimum = 0.5mm

# Validation thresholds
# Match Stage 6 manufacturability requirements
MIN_FEATURE_SIZE_MM = 0.5  # Minimum acceptable feature (channel) size

# Remediation history
REMEDIATION_VERSION = "v1"
REMEDIATION_REASON = "manufacturability_feature_size"
PRIOR_VOXEL_SIZE_MM = 0.1  # Previous value (failed 0.5mm requirement)
PRIOR_SMOKE_RESOLUTION = 50  # Previous smoke test resolution


def _parse_optional_nonneg_int(val: Any, name: str) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool):
        raise ValueError(f"Invalid {name}={val!r}; expected non-negative integer.")
    if isinstance(val, int):
        out = val
    elif isinstance(val, float) and math.isfinite(val) and val.is_integer():
        out = int(val)
    else:
        try:
            fval = float(val)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid {name}={val!r}; expected non-negative integer."
            ) from exc
        if not math.isfinite(fval) or not fval.is_integer():
            raise ValueError(f"Invalid {name}={val!r}; expected non-negative integer.")
        out = int(fval)
    if out < 0:
        raise ValueError(f"Invalid {name}={out}; must be >= 0.")
    return out


def _parse_optional_nonneg_float(val: Any, name: str) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, bool):
        raise ValueError(
            f"Invalid {name}={val!r}; expected non-negative finite number."
        )
    try:
        out = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid {name}={val!r}; expected non-negative finite number."
        ) from exc
    if not math.isfinite(out) or out < 0.0:
        raise ValueError(f"Invalid {name}={val!r}; must be finite and >= 0.")
    return out


def resolve_stage3_envelope_voxels(
    params: Dict[str, Any],
    nz: int,
    height_mm: float,
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    top_cap_voxels: Optional[int] = None,
    top_cap_thickness_mm: Optional[float] = None,
    voxel_size_mm: Optional[float] = None,
) -> Tuple[int, int, float, bool]:
    """Resolve and validate internal baseplate and top-cap voxel counts along axis 0.

    Returns:
        (bp_voxels, cap_voxels, effective_voxel_size_mm, has_envelope_spec)
    """
    raw_bp_vox = (
        baseplate_voxels
        if baseplate_voxels is not None
        else params.get("baseplate_voxels")
    )
    raw_bp_mm = (
        baseplate_thickness_mm
        if baseplate_thickness_mm is not None
        else params.get("baseplate_thickness_mm")
    )
    raw_cap_vox = (
        top_cap_voxels if top_cap_voxels is not None else params.get("top_cap_voxels")
    )
    raw_cap_mm = (
        top_cap_thickness_mm
        if top_cap_thickness_mm is not None
        else params.get("top_cap_thickness_mm")
    )
    raw_dx_mm = (
        voxel_size_mm if voxel_size_mm is not None else params.get("voxel_size_mm")
    )

    has_envelope_spec = any(
        v is not None
        for v in (raw_bp_vox, raw_bp_mm, raw_cap_vox, raw_cap_mm, raw_dx_mm)
    )

    if raw_dx_mm is not None:
        dx_mm = _parse_optional_nonneg_float(raw_dx_mm, "voxel_size_mm")
        if dx_mm is None or dx_mm <= 0.0:
            raise ValueError(f"Invalid voxel_size_mm={raw_dx_mm!r}; must be > 0.")
    else:
        dx_mm = float(height_mm) / float(nz) if nz > 0 else VOXEL_SIZE_MM

    bp_from_vox = _parse_optional_nonneg_int(raw_bp_vox, "baseplate_voxels")
    bp_from_mm_val = _parse_optional_nonneg_float(raw_bp_mm, "baseplate_thickness_mm")
    bp_from_mm: Optional[int] = None
    if bp_from_mm_val is not None:
        bp_from_mm = (
            0 if bp_from_mm_val == 0.0 else max(1, int(round(bp_from_mm_val / dx_mm)))
        )

    if bp_from_vox is not None and bp_from_mm is not None and bp_from_vox != bp_from_mm:
        raise ValueError(
            f"Conflicting baseplate specification: baseplate_voxels={bp_from_vox} "
            f"vs baseplate_thickness_mm={bp_from_mm_val} (resolves to {bp_from_mm} voxels "
            f"at voxel_size_mm={dx_mm:.4f})."
        )
    bp_vox = (
        bp_from_vox
        if bp_from_vox is not None
        else (bp_from_mm if bp_from_mm is not None else 0)
    )

    cap_from_vox = _parse_optional_nonneg_int(raw_cap_vox, "top_cap_voxels")
    cap_from_mm_val = _parse_optional_nonneg_float(raw_cap_mm, "top_cap_thickness_mm")
    cap_from_mm: Optional[int] = None
    if cap_from_mm_val is not None:
        cap_from_mm = (
            0 if cap_from_mm_val == 0.0 else max(1, int(round(cap_from_mm_val / dx_mm)))
        )

    if (
        cap_from_vox is not None
        and cap_from_mm is not None
        and cap_from_vox != cap_from_mm
    ):
        raise ValueError(
            f"Conflicting top-cap specification: top_cap_voxels={cap_from_vox} "
            f"vs top_cap_thickness_mm={cap_from_mm_val} (resolves to {cap_from_mm} voxels "
            f"at voxel_size_mm={dx_mm:.4f})."
        )
    cap_vox = (
        cap_from_vox
        if cap_from_vox is not None
        else (cap_from_mm if cap_from_mm is not None else 0)
    )

    if bp_vox < 0 or bp_vox >= nz:
        raise ValueError(
            f"Invalid baseplate_voxels={bp_vox}; must satisfy 0 <= baseplate_voxels < {nz}."
        )
    if cap_vox < 0 or (bp_vox + cap_vox) >= nz:
        raise ValueError(
            f"Invalid baseplate_voxels={bp_vox} + top_cap_voxels={cap_vox}; "
            f"must leave at least 1 fluid voxel slice within nz={nz}."
        )

    return bp_vox, cap_vox, dx_mm, has_envelope_spec


def build_stage3_envelope_metadata(
    nz: int,
    bp_voxels: int,
    top_cap_voxels: int,
    voxel_size_mm: float,
) -> Dict[str, Any]:
    """Build standardized Stage 3 carved-envelope metadata fields."""
    total_height_mm = float(nz * voxel_size_mm)
    bp_mm = float(bp_voxels * voxel_size_mm)
    cap_mm = float(top_cap_voxels * voxel_size_mm)
    core_voxels = nz - bp_voxels - top_cap_voxels
    core_mm = float(core_voxels * voxel_size_mm)
    return {
        "baseplate_voxels": int(bp_voxels),
        "top_cap_voxels": int(top_cap_voxels),
        "heated_face_normal_axis": 0,
        "voxel_size_mm": float(voxel_size_mm),
        "baseplate_thickness_mm": bp_mm,
        "top_cap_thickness_mm": cap_mm,
        "fluid_core_voxels": int(core_voxels),
        "fluid_core_height_mm": core_mm,
        "total_package_height_mm": total_height_mm,
        "envelope_size_mm": list(LOCKED_ENVELOPE_SIZE_MM),
        "envelope_mode": "internal_carved"
        if bp_voxels > 0
        else "uncarved_no_baseplate",
    }


def get_smoke_config():
    """Get smoke test configuration dictionary."""
    return {
        "resolution": SMOKE_RESOLUTION,
        "voxel_size_mm": SMOKE_VOXEL_SIZE_MM,
        "height_mm": DEFAULT_HEIGHT_MM,
        "domain_mm": SMOKE_DOMAIN_MM,
        "baseplate_thickness_mm": DEFAULT_BASEPLATE_THICKNESS_MM,
        "baseplate_voxels": SMOKE_BASEPLATE_VOXELS,
        "top_cap_thickness_mm": DEFAULT_TOP_CAP_THICKNESS_MM,
        "top_cap_voxels": 0,
        "envelope_size_mm": list(LOCKED_ENVELOPE_SIZE_MM),
        "expected_min_feature_mm": EXPECTED_MIN_FEATURE_MM,
    }


def get_full_config():
    """Get full run configuration dictionary."""
    return {
        "resolution": DEFAULT_RESOLUTION,
        "voxel_size_mm": FULL_VOXEL_SIZE_MM,
        "height_mm": DEFAULT_HEIGHT_MM,
        "domain_mm": DEFAULT_DOMAIN_MM,
        "baseplate_thickness_mm": DEFAULT_BASEPLATE_THICKNESS_MM,
        "baseplate_voxels": DEFAULT_BASEPLATE_VOXELS,
        "top_cap_thickness_mm": DEFAULT_TOP_CAP_THICKNESS_MM,
        "top_cap_voxels": 0,
        "envelope_size_mm": list(LOCKED_ENVELOPE_SIZE_MM),
        "expected_min_feature_mm": EXPECTED_MIN_FEATURE_MM,
    }


def get_remediation_info():
    """Get remediation provenance information."""
    return {
        "version": REMEDIATION_VERSION,
        "reason": REMEDIATION_REASON,
        "prior_voxel_size_mm": PRIOR_VOXEL_SIZE_MM,
        "prior_smoke_resolution": PRIOR_SMOKE_RESOLUTION,
        "new_voxel_size_mm": VOXEL_SIZE_MM,
        "new_smoke_resolution": SMOKE_RESOLUTION,
        "expected_min_feature_mm": EXPECTED_MIN_FEATURE_MM,
    }


def validate_configuration():
    """
    Validate that configuration meets manufacturability requirements.

    Returns:
        Tuple of (is_valid, messages)
    """
    messages = []
    is_valid = True

    # Check minimum feature size achievable
    achievable_min_mm = 2 * VOXEL_SIZE_MM
    if achievable_min_mm < MIN_FEATURE_SIZE_MM:
        messages.append(
            f"WARNING: Achievable min feature ({achievable_min_mm:.3f}mm) "
            f"< required ({MIN_FEATURE_SIZE_MM}mm)"
        )
        is_valid = False
    elif achievable_min_mm == MIN_FEATURE_SIZE_MM:
        messages.append(
            f"OK: Achievable min feature ({achievable_min_mm:.3f}mm) "
            f"= required ({MIN_FEATURE_SIZE_MM}mm) (exactly at limit)"
        )
    else:
        messages.append(
            f"OK: Achievable min feature ({achievable_min_mm:.3f}mm) "
            f"> required ({MIN_FEATURE_SIZE_MM}mm) "
            f"(margin: {achievable_min_mm - MIN_FEATURE_SIZE_MM:.3f}mm)"
        )

    # Check domain size reasonable
    if SMOKE_DOMAIN_MM < 1.0:
        messages.append(f"WARNING: Smoke domain too small ({SMOKE_DOMAIN_MM:.1f}mm)")
        is_valid = False
    elif SMOKE_DOMAIN_MM > 20.0:
        messages.append(f"WARNING: Smoke domain too large ({SMOKE_DOMAIN_MM:.1f}mm)")
        is_valid = False
    else:
        messages.append(f"OK: Smoke domain size = {SMOKE_DOMAIN_MM:.1f}mm")

    # Check resolution not too coarse
    if SMOKE_RESOLUTION < 10:
        messages.append(f"WARNING: Resolution too coarse ({SMOKE_RESOLUTION})")
        is_valid = False
    else:
        messages.append(f"OK: Smoke resolution = {SMOKE_RESOLUTION}")

    return is_valid, messages


if __name__ == "__main__":
    """Configuration validation check."""
    print("=== Stage 3 Geometry Configuration ===")
    print(f"Voxel size: {VOXEL_SIZE_MM} mm")
    print(f"Smoke resolution: {SMOKE_RESOLUTION}")
    print(f"Smoke domain: {SMOKE_DOMAIN_MM:.1f} mm")
    print(f"Full resolution: {DEFAULT_RESOLUTION}")
    print(f"Full domain: {DEFAULT_DOMAIN_MM:.1f} mm")
    print(f"\nExpected min feature: {EXPECTED_MIN_FEATURE_MM} mm")
    print(f"Required min feature: {MIN_FEATURE_SIZE_MM} mm")

    print("\n=== Validation ===")
    is_valid, messages = validate_configuration()
    for msg in messages:
        print(f"  {msg}")

    if is_valid:
        print("\n[OK] Configuration valid")
    else:
        print("\n[WARN] Configuration has warnings")
        exit(1)
