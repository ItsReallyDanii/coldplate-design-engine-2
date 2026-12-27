"""
Load Stage 4 simulation cases for thermal validation.

Loads:
- Stage 4 flow results (pressure, velocity fields)
- Stage 3 geometry (reconstructed from metadata)
- Metadata and parameters
"""

import os
import csv
import json
import numpy as np
import sys
from pathlib import Path
from typing import Dict, List, Any, Tuple, Optional

# Import Stage 3 geometry generation for reconstruction
sys.path.insert(0, str(Path(__file__).parent.parent))
from common.path_safety import safe_child_dir
from stage3_geometry import tpms3d, channels3d


# Locked physical & operating conditions for equal-power shifting-hotspot evaluation
LOCKED_BENCHMARK_CONDITIONS: Dict[str, Any] = {
    "size_mm": (20.0, 20.0, 4.0),
    "k_solid_w_m_k": 385.0,          # Copper solid
    "fluid": "water",
    "inlet_temperature_c": 25.0,
    "total_heat_load_w": 100.0,
    "pumping_power_w": 0.15,
    "max_pressure_drop_pa": 30000.0,  # 30 kPa ceiling
    "pumping_power_tolerance": 0.02,  # 2% tolerance on dP * Q
}

# All six locked unseen shifting heat maps from benchmark_shifting_hotspots.json
UNSEEN_SHIFTING_HEAT_MAP_NAMES: Tuple[str, ...] = (
    "unseen_downstream_strip",
    "unseen_edge_mid_bot",
    "unseen_edge_mid_top",
    "unseen_corner_inlet_bot",
    "unseen_corner_outlet_top",
    "unseen_dual_diagonal",
)


def get_unseen_shifting_heat_maps() -> Dict[str, Dict[str, Any]]:
    """
    Return the six locked unseen shifting heat-map specifications.

    All six maps hold the domain footprint (20 mm x 20 mm) and total heat load
    (100 W) constant while shifting hotspot intensity across downstream-strip,
    edge-dominated, corner-dominated, and dual-diagonal workload regimes.
    """
    return {
        "unseen_downstream_strip": {
            "name": "unseen_downstream_strip",
            "regime": "downstream_strip",
            "description": "Downstream-weighted strip load concentrated near coolant outlet (x in [14, 19] mm).",
            "hotspots": [{"cx_mm": 16.5, "cy_mm": 10.0, "sx_mm": 2.2, "sy_mm": 7.5, "weight": 0.75}],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
        "unseen_edge_mid_bot": {
            "name": "unseen_edge_mid_bot",
            "regime": "edge_dominated",
            "description": "Edge-dominated hotspot centered along the bottom edge at mid-span (x=10 mm, y=2.5 mm).",
            "hotspots": [{"cx_mm": 10.0, "cy_mm": 2.5, "sx_mm": 2.8, "sy_mm": 2.0, "weight": 0.75}],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
        "unseen_edge_mid_top": {
            "name": "unseen_edge_mid_top",
            "regime": "edge_dominated",
            "description": "Edge-dominated hotspot centered along the top edge at mid-span (x=10 mm, y=17.5 mm).",
            "hotspots": [{"cx_mm": 10.0, "cy_mm": 17.5, "sx_mm": 2.8, "sy_mm": 2.0, "weight": 0.75}],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
        "unseen_corner_inlet_bot": {
            "name": "unseen_corner_inlet_bot",
            "regime": "corner_dominated",
            "description": "Corner-dominated hotspot near inlet bottom corner (x=3.5 mm, y=3.5 mm).",
            "hotspots": [{"cx_mm": 3.5, "cy_mm": 3.5, "sx_mm": 2.4, "sy_mm": 2.4, "weight": 0.75}],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
        "unseen_corner_outlet_top": {
            "name": "unseen_corner_outlet_top",
            "regime": "corner_dominated",
            "description": "Corner-dominated hotspot near outlet top corner (x=16.5 mm, y=16.5 mm).",
            "hotspots": [{"cx_mm": 16.5, "cy_mm": 16.5, "sx_mm": 2.4, "sy_mm": 2.4, "weight": 0.75}],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
        "unseen_dual_diagonal": {
            "name": "unseen_dual_diagonal",
            "regime": "corner_dominated",
            "description": "Dual diagonal hotspots shifting load across inlet-bottom and outlet-top quadrants.",
            "hotspots": [
                {"cx_mm": 5.0, "cy_mm": 5.0, "sx_mm": 2.5, "sy_mm": 2.5, "weight": 0.375},
                {"cx_mm": 15.0, "cy_mm": 15.0, "sx_mm": 2.5, "sy_mm": 2.5, "weight": 0.375},
            ],
            "background_fraction": 0.25,
            "total_heat_load_w": 100.0,
        },
    }


def generate_unseen_heat_map_flux(
    map_name: str,
    nx: int = 32,
    ny: int = 32,
    length_x_mm: float = 20.0,
    length_y_mm: float = 20.0,
    total_heat_load_w: float = 100.0,
) -> np.ndarray:
    """
    Generate a 2D bottom-surface heat flux map q''(x, y) in W/m^2 for one of
    the six locked unseen shifting heat maps.

    The integral of q'' over the 20 mm x 20 mm footprint equals total_heat_load_w
    (100 W) exactly.

    Args:
        map_name: One of UNSEEN_SHIFTING_HEAT_MAP_NAMES
        nx: Grid cells along flow direction x
        ny: Grid cells along transverse direction y
        length_x_mm: Cold-plate length in x (mm)
        length_y_mm: Cold-plate width in y (mm)
        total_heat_load_w: Total chip heat load in Watts (default 100.0 W)

    Returns:
        2D numpy array of shape (nx, ny) with heat flux in W/m^2
    """
    specs = get_unseen_shifting_heat_maps()
    if map_name not in specs:
        raise ValueError(
            f"Unknown unseen heat map '{map_name}'. Expected one of {list(specs.keys())}"
        )
    spec = specs[map_name]

    x = (np.arange(nx) + 0.5) * (length_x_mm / nx)
    y = (np.arange(ny) + 0.5) * (length_y_mm / ny)
    xx, yy = np.meshgrid(x, y, indexing="ij")

    bg_frac = float(spec["background_fraction"])
    hotspot_field = np.zeros((nx, ny), dtype=np.float64)
    for hs in spec["hotspots"]:
        g = np.exp(
            -0.5 * (((xx - hs["cx_mm"]) / hs["sx_mm"]) ** 2 + ((yy - hs["cy_mm"]) / hs["sy_mm"]) ** 2)
        )
        g_sum = float(np.sum(g))
        if g_sum > 0:
            hotspot_field += float(hs["weight"]) * (g / g_sum)

    bg_field = np.full((nx, ny), bg_frac / (nx * ny), dtype=np.float64)
    weight_field = bg_field + hotspot_field
    weight_field /= float(np.sum(weight_field))

    dx_m = (length_x_mm / nx) / 1000.0
    dy_m = (length_y_mm / ny) / 1000.0
    cell_area_m2 = dx_m * dy_m

    q_flux = (weight_field * float(total_heat_load_w)) / cell_area_m2
    return q_flux


def extract_per_map_temperatures(
    candidate: Dict[str, Any],
    required_maps: Tuple[str, ...] = UNSEEN_SHIFTING_HEAT_MAP_NAMES,
) -> Dict[str, float]:
    """
    Extract per-map peak temperatures without collapsing regressions into an average.

    Raises ValueError if any of the required unseen heat maps are missing.
    """
    per_map = (
        candidate.get("per_map_temperatures_k")
        or candidate.get("unseen_map_temperatures_k")
        or candidate.get("per_map_W_k")
    )
    if not isinstance(per_map, dict):
        raise ValueError(
            f"Candidate '{candidate.get('candidate_id', 'unknown')}' is missing per_map_temperatures_k"
        )

    missing = [m for m in required_maps if m not in per_map]
    if missing:
        raise ValueError(
            f"Candidate '{candidate.get('candidate_id', 'unknown')}' missing unseen heat maps: {missing}"
        )

    return {m: float(per_map[m]) for m in required_maps}


DEFAULT_REFERENCE_BENCHMARK_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "benchmark_shifting_hotspots.json"
)


def _make_benchmark_candidate(
    candidate_id: str,
    family: str,
    w_unseen_k: float,
    dp_pa: float,
    q_lpm: float,
    wetted_area_cm2: float,
    per_map_temperatures_k: Optional[Dict[str, float]] = None,
    evidence_tier: str = "EXPLORATORY_DARCY",
) -> Dict[str, Any]:
    """
    Build a normalized candidate record for the shifting-hotspot benchmark.

    Requires explicit `per_map_temperatures_k` covering all six locked unseen
    shifting heat maps; raises ValueError instead of fabricating synthetic offsets.
    """
    if per_map_temperatures_k is None or not isinstance(per_map_temperatures_k, dict):
        raise ValueError(
            f"Candidate '{candidate_id}' is missing explicit per_map_temperatures_k; "
            "synthetic per-map offset fabrication is forbidden"
        )

    missing = [m for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES if m not in per_map_temperatures_k]
    if missing:
        raise ValueError(
            f"Candidate '{candidate_id}' missing required unseen heat maps: {missing}"
        )

    q_m3_s = q_lpm / 60000.0
    return {
        "candidate_id": candidate_id,
        "family": family,
        "W_unseen_k": float(w_unseen_k),
        "pressure_drop_pa": float(dp_pa),
        "flow_rate_lpm": float(q_lpm),
        "flow_rate_m3_s": float(q_m3_s),
        "pumping_power_w": float(dp_pa * q_m3_s),
        "wetted_area_cm2": float(wetted_area_cm2),
        "per_map_temperatures_k": {
            m: float(per_map_temperatures_k[m]) for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES
        },
        "evidence_tier": evidence_tier,
        "conditions": dict(LOCKED_BENCHMARK_CONDITIONS),
    }


def get_reference_18_candidate_benchmark(
    benchmark_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Load a solver-generated shifting-hotspot benchmark dataset from disk.

    Hardcoded synthetic per-map temperature offsets are forbidden in production
    benchmark loaders. Provide a solver-generated JSON or CSV dataset via
    `benchmark_path` (or place it at `data/benchmark_shifting_hotspots.json`).
    """
    resolved = Path(benchmark_path) if benchmark_path is not None else DEFAULT_REFERENCE_BENCHMARK_PATH
    if not resolved.exists():
        raise FileNotFoundError(
            f"Solver-generated benchmark dataset not found at '{resolved}'. "
            "Provide a solver-generated benchmark JSON/CSV file via --benchmark / benchmark_path."
        )
    return load_shifting_hotspot_benchmark(str(resolved))


def load_shifting_hotspot_benchmark(benchmark_path: str) -> Dict[str, Any]:
    """
    Load a shifting-hotspot benchmark from JSON or CSV while preserving all
    per-map temperatures without hiding regressions inside an average.

    Args:
        benchmark_path: Path to benchmark_shifting_hotspots.json or .csv

    Returns:
        Normalized benchmark dictionary with candidates and unseen_heat_maps
    """
    path = Path(benchmark_path)
    if not path.exists():
        raise FileNotFoundError(f"Benchmark file not found: {benchmark_path}")

    if path.suffix.lower() == ".json":
        with open(path, "r") as f:
            data = json.load(f)
        candidates = data.get("candidates", data if isinstance(data, list) else [])
        for cand in candidates:
            extract_per_map_temperatures(cand)
        return {
            "benchmark_name": data.get("benchmark_name", path.stem) if isinstance(data, dict) else path.stem,
            "evidence_tier": data.get("evidence_tier", "EXPLORATORY_DARCY") if isinstance(data, dict) else "EXPLORATORY_DARCY",
            "conditions": data.get("conditions", dict(LOCKED_BENCHMARK_CONDITIONS)) if isinstance(data, dict) else dict(LOCKED_BENCHMARK_CONDITIONS),
            "unseen_heat_maps": list(UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_candidates": len(candidates),
            "candidates": candidates,
        }

    if path.suffix.lower() == ".csv":
        candidates = []
        tiers = set()
        with open(path, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                per_map = {}
                for m in UNSEEN_SHIFTING_HEAT_MAP_NAMES:
                    if m in row and row[m] != "":
                        per_map[m] = float(row[m])
                tier = row.get("evidence_tier") or "EXPLORATORY_DARCY"
                tiers.add(tier)
                w_unseen_raw = row.get("W_unseen_k") or row.get("W_unseen")
                w_unseen = float(w_unseen_raw) if w_unseen_raw else (max(per_map.values()) if per_map else 0.0)
                cand = _make_benchmark_candidate(
                    candidate_id=row.get("candidate_id") or row.get("name") or "unknown",
                    family=row.get("family", "unknown"),
                    w_unseen_k=w_unseen,
                    dp_pa=float(row.get("pressure_drop_pa") or row.get("dP_pa") or row.get("dP")),
                    q_lpm=float(row.get("flow_rate_lpm") or row.get("Q_lpm") or row.get("Q")),
                    wetted_area_cm2=float(row["wetted_area_cm2"]),
                    per_map_temperatures_k=per_map,
                    evidence_tier=tier,
                )
                candidates.append(cand)
        resolved_tier = next(iter(tiers)) if len(tiers) == 1 else "EXPLORATORY_DARCY"
        return {
            "benchmark_name": path.stem,
            "evidence_tier": resolved_tier,
            "conditions": dict(LOCKED_BENCHMARK_CONDITIONS),
            "unseen_heat_maps": list(UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_candidates": len(candidates),
            "candidates": candidates,
        }

    raise ValueError(f"Unsupported benchmark file format: {path.suffix}")


def _resolve_control_dimensions(
    metadata: Dict[str, Any],
    params: Dict[str, Any],
    default_resolution: int,
) -> Tuple[int, int, int]:
    """Resolve (nx, ny, nz) dimensions for synthetic control volumes from metadata."""
    dims = metadata.get('dimensions')
    if isinstance(dims, dict) and all(k in dims for k in ('nx', 'ny', 'nz')):
        return int(dims['nx']), int(dims['ny']), int(dims['nz'])
    if isinstance(dims, (list, tuple)) and len(dims) == 3:
        return int(dims[0]), int(dims[1]), int(dims[2])

    shape = metadata.get('shape')
    if isinstance(shape, (list, tuple)) and len(shape) == 3:
        return int(shape[0]), int(shape[1]), int(shape[2])

    if all(k in params for k in ('nx', 'ny', 'nz')):
        return int(params['nx']), int(params['ny']), int(params['nz'])

    return default_resolution, default_resolution, default_resolution


def reconstruct_geometry_from_metadata(metadata: Dict[str, Any]) -> np.ndarray:
    """
    Reconstruct 3D geometry from Stage 3 metadata.
    
    Supports TPMS families (diamond, gyroid, primitive), non-TPMS channel
    baselines (3d_straight_channel, 3d_serpentine_channel, 3d_pin_fin), and
    Stage 4 control geometries (uniform_channel, single_obstruction).
    Accepts both ``type`` and ``geometry_type`` keys.
    
    Args:
        metadata: Volume metadata from Stage 3 provenance
        
    Returns:
        Reconstructed volume array (uint8, 1=fluid, 0=solid)
    """
    raw_type = metadata.get('type') or metadata.get('geometry_type') or ''
    geom_type = str(raw_type).lower()
    # Merge top-level metadata with stage2_params so both raw channels3d/tpms3d
    # metadata and promoted metadata work seamlessly.
    stage2_params = metadata.get('stage2_params', {})
    params = {**metadata, **(stage2_params if isinstance(stage2_params, dict) else {})}
    height_mm = metadata.get('height_mm', 2.0)
    resolution = int(metadata.get('resolution', 50))
    
    grid_config = {}  # Not used by stage3_geometry generators
    
    if 'diamond' in geom_type:
        # Diamond TPMS
        volume, _ = tpms3d.generate_diamond_3d(
            params, grid_config, height_mm, resolution
        )
    elif 'gyroid' in geom_type:
        # Gyroid TPMS
        volume, _ = tpms3d.generate_gyroid_3d(
            params, grid_config, height_mm, resolution
        )
    elif 'primitive' in geom_type:
        # Primitive TPMS
        volume, _ = tpms3d.generate_primitive_3d(
            params, grid_config, height_mm, resolution
        )
    elif 'uniform_channel' in geom_type:
        # Stage 4 G5 negative control: all-fluid duct
        nx, ny, nz = _resolve_control_dimensions(metadata, params, resolution)
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
    elif 'single_obstruction' in geom_type:
        # Stage 4 G6 positive control: central solid block (x=[40%,60%], y=[40%,60%], z=[20%,80%])
        nx, ny, nz = _resolve_control_dimensions(metadata, params, resolution)
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
        x_start = int(nx * 0.40)
        x_end = int(nx * 0.60)
        y_start = int(ny * 0.40)
        y_end = int(ny * 0.60)
        z_start = int(nz * 0.20)
        z_end = int(nz * 0.80)
        volume[x_start:x_end, y_start:y_end, z_start:z_end] = 0
    elif 'straight' in geom_type:
        # 3D straight channel baseline
        volume, _ = channels3d.generate_straight_channel_3d(
            params, grid_config, height_mm, resolution
        )
    elif 'serpentine' in geom_type:
        # 3D serpentine channel baseline
        volume, _ = channels3d.generate_serpentine_channel_3d(
            params, grid_config, height_mm, resolution
        )
    elif 'pin_fin' in geom_type or 'pinfin' in geom_type:
        # 3D pin-fin baseline
        volume, _ = channels3d.generate_pin_fin_3d(
            params, grid_config, height_mm, resolution
        )
    else:
        raise ValueError(f"Unsupported geometry type: {raw_type}")
    
    return volume


def load_stage4_summary(stage4_dir: str) -> Dict[str, Any]:
    """
    Load Stage 4 summary file.
    
    Args:
        stage4_dir: Path to Stage 4 results directory
        
    Returns:
        Summary dictionary with candidate list and metadata
    """
    summary_path = os.path.join(stage4_dir, 'stage4_summary.json')
    
    if not os.path.exists(summary_path):
        raise FileNotFoundError(f"Stage 4 summary not found: {summary_path}")
    
    with open(summary_path, 'r') as f:
        summary = json.load(f)
    
    return summary


def load_stage4_candidate(stage4_dir: str, candidate_id: str) -> Dict[str, Any]:
    """
    Load a single Stage 4 candidate with flow results.
    
    Args:
        stage4_dir: Path to Stage 4 results directory
        candidate_id: Candidate identifier
        
    Returns:
        Dictionary with:
        - geometry: Volume array
        - pressure: Pressure field
        - velocity: Velocity field dict (vx, vy, vz)
        - metrics: Stage 4 metrics
        - provenance: Traceability chain
        - grid_info: Grid metadata
    """
    cand_dir = str(safe_child_dir(stage4_dir, candidate_id))
    
    if not os.path.exists(cand_dir):
        raise FileNotFoundError(f"Candidate directory not found: {cand_dir}")
    
    # Load provenance to get Stage 3 source
    prov_path = os.path.join(cand_dir, 'provenance.json')
    with open(prov_path, 'r') as f:
        provenance = json.load(f)
    
    # Reconstruct geometry from metadata (since Stage 4 doesn't save geometry)
    metadata = provenance.get('stage3_source', {}).get('metadata', {})
    volume = reconstruct_geometry_from_metadata(metadata)
    
    # Load Stage 4 flow results
    pressure = np.load(os.path.join(cand_dir, 'pressure_field.npy'))
    velocity = np.load(os.path.join(cand_dir, 'velocity_field.npz'))
    
    # Load metrics
    with open(os.path.join(cand_dir, 'metrics.json'), 'r') as f:
        metrics = json.load(f)
    
    # Load solver info
    with open(os.path.join(cand_dir, 'solver_info.json'), 'r') as f:
        solver_info = json.load(f)
    
    return {
        'candidate_id': candidate_id,
        'geometry': volume,
        'pressure': pressure,
        'velocity': {
            'vx': velocity['vx'],
            'vy': velocity['vy'],
            'vz': velocity['vz']
        },
        'metrics': metrics,
        'provenance': provenance,
        'solver_info': solver_info,
        'grid_info': {
            'shape': volume.shape,
            'voxel_size_mm': provenance.get('simulation', {}).get('grid', {}).get(
                'voxel_size_mm',
                provenance.get('stage3_source', {}).get('voxel_size_mm', 0.1)
            ),
            'porosity': metrics['geometric_quantities']['porosity']
        }
    }


def select_candidates_for_thermal(
    stage4_dir: str,
    top_k: Optional[int] = None,
    family_filter: Optional[str] = None
) -> List[str]:
    """
    Select candidates for thermal validation.
    
    Args:
        stage4_dir: Path to Stage 4 results directory
        top_k: Number of top candidates to select (None = all)
        family_filter: Filter by family name (e.g., 'diamond_2d')
        
    Returns:
        List of candidate IDs
    """
    summary = load_stage4_summary(stage4_dir)
    
    candidates = summary.get('candidates', [])
    
    # Filter by family if requested
    if family_filter:
        candidates = [
            c for c in candidates 
            if family_filter.lower() in c['candidate_id'].lower()
        ]
    
    # Filter by convergence status
    candidates = [c for c in candidates if c.get('converged', False)]
    
    # Sort by hydraulic resistance (lower is better)
    candidates.sort(key=lambda c: c.get('hydraulic_resistance', float('inf')))
    
    # Select top k
    if top_k is not None:
        candidates = candidates[:top_k]
    
    return [c['candidate_id'] for c in candidates]


def load_candidates_for_thermal(
    stage4_dir: str,
    top_k: Optional[int] = None,
    family_filter: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Load multiple candidates for thermal validation.
    
    Args:
        stage4_dir: Path to Stage 4 results directory
        top_k: Number of top candidates to select
        family_filter: Filter by family name
        
    Returns:
        List of candidate dictionaries
    """
    candidate_ids = select_candidates_for_thermal(stage4_dir, top_k, family_filter)
    
    candidates = []
    for cand_id in candidate_ids:
        safe_child_dir(stage4_dir, cand_id)
        try:
            cand = load_stage4_candidate(stage4_dir, cand_id)
            candidates.append(cand)
        except Exception as e:
            print(f"Warning: Failed to load {cand_id}: {e}")
    
    return candidates
