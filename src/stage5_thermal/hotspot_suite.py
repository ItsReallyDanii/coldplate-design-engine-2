"""
Locked shifting-hotspot benchmark suite for Stage 5 thermal validation.

Defines deterministic, read-only 2D bottom heat flux maps partitioned into
disjoint development (``dev``) and held-out unseen (``held_out``) splits.

Guardrail:
- Held-out maps remain locked and read-only during candidate selection so
  optimization loops cannot overfit to unseen test maps.
- Every map in both splits is normalized to the same spatial-mean heat flux
  (``base_heat_flux_w_m2``), ensuring matched total heat input across maps.
"""

import hashlib
import json
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Dict, Tuple

import numpy as np

SUITE_ID = "shifting_hotspot_suite_v1"
DEFAULT_BASE_HEAT_FLUX_W_M2 = 1e6


@dataclass(frozen=True)
class HotspotSpec:
    """Immutable specification of a single 2D bottom heat flux map."""

    map_id: str
    split: str
    background_fraction: float
    # Tuple of (u_center, v_center, sigma, weight) in normalized [0, 1]^2 coords
    peaks: Tuple[Tuple[float, float, float, float], ...]
    description: str


_DEV_SPECS: Tuple[HotspotSpec, ...] = (
    HotspotSpec(
        map_id="dev_uniform_baseline",
        split="dev",
        background_fraction=1.0,
        peaks=(),
        description="Uniform baseline heat flux",
    ),
    HotspotSpec(
        map_id="dev_center_hotspot",
        split="dev",
        background_fraction=0.45,
        peaks=((0.50, 0.50, 0.16, 1.0),),
        description="Centered Gaussian hotspot",
    ),
    HotspotSpec(
        map_id="dev_inlet_left_hotspot",
        split="dev",
        background_fraction=0.45,
        peaks=((0.25, 0.30, 0.15, 1.0),),
        description="Lower-left quadrant shifting hotspot",
    ),
    HotspotSpec(
        map_id="dev_outlet_right_hotspot",
        split="dev",
        background_fraction=0.45,
        peaks=((0.75, 0.70, 0.15, 1.0),),
        description="Upper-right quadrant shifting hotspot",
    ),
)

_HELD_OUT_SPECS: Tuple[HotspotSpec, ...] = (
    HotspotSpec(
        map_id="heldout_corner_nw_hotspot",
        split="held_out",
        background_fraction=0.40,
        peaks=((0.20, 0.80, 0.14, 1.0),),
        description="Unseen north-west corner hotspot",
    ),
    HotspotSpec(
        map_id="heldout_corner_se_hotspot",
        split="held_out",
        background_fraction=0.40,
        peaks=((0.80, 0.20, 0.14, 1.0),),
        description="Unseen south-east corner hotspot",
    ),
    HotspotSpec(
        map_id="heldout_dual_diagonal_hotspots",
        split="held_out",
        background_fraction=0.35,
        peaks=((0.30, 0.75, 0.13, 0.6), (0.70, 0.25, 0.13, 0.4)),
        description="Unseen dual diagonal hotspots",
    ),
    HotspotSpec(
        map_id="heldout_edge_band_hotspot",
        split="held_out",
        background_fraction=0.40,
        peaks=((0.85, 0.55, 0.12, 1.0),),
        description="Unseen asymmetric high-flux edge hotspot",
    ),
)

LOCKED_SPECS = MappingProxyType(
    {
        "dev": _DEV_SPECS,
        "held_out": _HELD_OUT_SPECS,
    }
)


def _compute_suite_hash() -> str:
    """Compute canonical SHA-256 hash of the locked suite specification."""
    canonical = {
        "suite_id": SUITE_ID,
        "splits": {
            split: [
                {
                    "map_id": spec.map_id,
                    "split": spec.split,
                    "background_fraction": spec.background_fraction,
                    "peaks": [list(p) for p in spec.peaks],
                }
                for spec in specs
            ]
            for split, specs in LOCKED_SPECS.items()
        },
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


SUITE_HASH = _compute_suite_hash()


def _render_hotspot_map(
    spec: HotspotSpec,
    shape_2d: Tuple[int, int],
    base_heat_flux_w_m2: float = DEFAULT_BASE_HEAT_FLUX_W_M2,
) -> np.ndarray:
    """Render a deterministic, read-only 2D bottom heat flux map (W/m^2).

    Normalized so ``np.mean(heat_map) == base_heat_flux_w_m2``.
    """
    nx, ny = shape_2d
    if nx <= 0 or ny <= 0:
        raise ValueError(f"shape_2d must have positive dimensions, got {shape_2d}")
    if base_heat_flux_w_m2 <= 0:
        raise ValueError(
            f"base_heat_flux_w_m2 must be positive, got {base_heat_flux_w_m2}"
        )

    u = np.linspace(0.0, 1.0, nx)
    v = np.linspace(0.0, 1.0, ny)
    uu, vv = np.meshgrid(u, v, indexing="ij")

    if not spec.peaks:
        field = np.ones((nx, ny), dtype=np.float64) * float(base_heat_flux_w_m2)
    else:
        hotspot = np.zeros((nx, ny), dtype=np.float64)
        for u0, v0, sigma, weight in spec.peaks:
            r2 = (uu - u0) ** 2 + (vv - v0) ** 2
            hotspot += weight * np.exp(-r2 / (2.0 * sigma * sigma))

        hotspot_mean = float(np.mean(hotspot))
        if hotspot_mean > 0.0:
            hotspot_norm = hotspot / hotspot_mean
        else:
            hotspot_norm = np.ones((nx, ny), dtype=np.float64)

        bg = float(spec.background_fraction)
        field = float(base_heat_flux_w_m2) * (bg + (1.0 - bg) * hotspot_norm)

    # Lock array as read-only so callers cannot mutate benchmark heat maps
    field.flags.writeable = False
    return field


def get_suite_metadata(
    base_heat_flux_w_m2: float = DEFAULT_BASE_HEAT_FLUX_W_M2,
) -> Dict[str, Any]:
    """Return immutable metadata describing the locked hotspot benchmark suite."""
    return {
        "suite_id": SUITE_ID,
        "suite_hash": SUITE_HASH,
        "locked": True,
        "base_heat_flux_w_m2": float(base_heat_flux_w_m2),
        "dev_map_ids": [s.map_id for s in _DEV_SPECS],
        "held_out_map_ids": [s.map_id for s in _HELD_OUT_SPECS],
    }


def verify_suite_integrity(suite_meta: Dict[str, Any]) -> bool:
    """Verify that suite metadata matches the locked benchmark suite checksum."""
    if not isinstance(suite_meta, dict):
        return False
    return (
        suite_meta.get("suite_id") == SUITE_ID
        and suite_meta.get("suite_hash") == SUITE_HASH
        and suite_meta.get("locked") is True
    )


def get_split_heat_maps(
    split: str,
    shape_2d: Tuple[int, int],
    base_heat_flux_w_m2: float = DEFAULT_BASE_HEAT_FLUX_W_M2,
) -> MappingProxyType:
    """Return read-only mapping of ``map_id -> read-only 2D heat flux ndarray`` for a split."""
    if split not in LOCKED_SPECS:
        raise ValueError(
            f"Unknown hotspot split {split!r}. Expected one of {tuple(LOCKED_SPECS.keys())}."
        )
    maps = {
        spec.map_id: _render_hotspot_map(spec, shape_2d, base_heat_flux_w_m2)
        for spec in LOCKED_SPECS[split]
    }
    return MappingProxyType(maps)


def get_locked_hotspot_suite(
    shape_2d: Tuple[int, int],
    base_heat_flux_w_m2: float = DEFAULT_BASE_HEAT_FLUX_W_M2,
    include_held_out: bool = False,
) -> Dict[str, Any]:
    """Return the locked shifting-hotspot benchmark suite for ``shape_2d``.

    By default ``include_held_out=False`` so candidate selection loops only
    access the ``dev`` split. Set ``include_held_out=True`` only for final
    unseen evaluation.
    """
    splits: Dict[str, MappingProxyType] = {
        "dev": get_split_heat_maps("dev", shape_2d, base_heat_flux_w_m2),
    }
    if include_held_out:
        splits["held_out"] = get_split_heat_maps(
            "held_out", shape_2d, base_heat_flux_w_m2
        )

    return {
        "suite_id": SUITE_ID,
        "suite_hash": SUITE_HASH,
        "locked": True,
        "base_heat_flux_w_m2": float(base_heat_flux_w_m2),
        "shape_2d": tuple(shape_2d),
        "splits": MappingProxyType(splits),
    }
