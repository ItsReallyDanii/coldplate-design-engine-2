"""
Flow-thermal coupling for Stage 5.

Couples Stage 4 flow field with thermal solver through convective heat transfer.
"""

import logging
import numpy as np
from typing import Dict, Any, Optional, Tuple
from . import boundary_conditions as bc_module

logger = logging.getLogger(__name__)


def prepare_thermal_conductivity_field(
    volume: np.ndarray,
    k_solid: float,
    k_fluid: float
) -> np.ndarray:
    """
    Prepare thermal conductivity field from geometry.
    
    Args:
        volume: Boolean array (True=fluid, False=solid)
        k_solid: Solid thermal conductivity (W/m·K)
        k_fluid: Fluid thermal conductivity (W/m·K)
        
    Returns:
        Thermal conductivity field (W/m·K)
    """
    # Ensure volume is boolean
    volume = volume.astype(bool)
    k = np.where(volume, k_fluid, k_solid)
    return k


def _is_valid_positive_finite(value: Any) -> bool:
    """Return True if value is a finite real number strictly greater than zero (excluding bool)."""
    if isinstance(value, (bool, np.bool_)) or value is None:
        return False
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return False
    return bool(np.isfinite(numeric) and numeric > 0.0)


def compute_convective_field(
    velocity: Dict[str, np.ndarray],
    volume: np.ndarray,
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any],
    hydraulic_diameter_m: Optional[float] = None,
    area_method: Optional[str] = None,
    geometry_metadata: Optional[Dict[str, Any]] = None,
) -> np.ndarray:
    """
    Compute convective heat transfer coefficient field from velocity.
    
    Uses Stage 4 velocity field and candidate hydraulic diameter D_h to
    estimate local convective coefficients with a laminar-to-turbulent
    Nusselt correlation.
    
    Args:
        velocity: Velocity field dict (vx, vy, vz)
        volume: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical voxel size in mm
        boundary_conditions: BC dictionary with fluid properties
        hydraulic_diameter_m: Optional precomputed Stage 4 hydraulic diameter D_h (m)
        area_method: Optional wetted-area method ('voxel', 'cauchy_crofton', 'marching_cubes')
        geometry_metadata: Optional Stage 3 geometry metadata used to infer area_method
            when hydraulic_diameter_m and area_method are omitted
        
    Returns:
        Convective coefficient field (W/m²·K)
    """
    from stage4_sim import mesh_or_grid

    # Ensure volume is boolean
    volume = np.asarray(volume, dtype=bool)
    
    # Compute velocity magnitude
    vx = velocity['vx']
    vy = velocity['vy']
    vz = velocity['vz']
    
    v_mag = np.sqrt(vx**2 + vy**2 + vz**2)
    
    # Hydraulic diameter and flow length in meters (aligned with Stage 4)
    dx = voxel_size_mm / 1000.0
    if hydraulic_diameter_m is not None:
        if not _is_valid_positive_finite(hydraulic_diameter_m):
            raise ValueError(
                f"hydraulic_diameter_m must be positive and finite, got {hydraulic_diameter_m!r}"
            )
        length_scale_m = float(hydraulic_diameter_m)
    else:
        cal = mesh_or_grid.infer_geometry_calibration(
            volume,
            geometry_metadata,
            return_details=True,
            voxel_size_mm=voxel_size_mm,
        )
        if area_method is not None and str(area_method).strip():
            resolved_area_method = str(area_method).strip().lower()
        else:
            resolved_area_method = cal['area_method']
        is_extruded_2d = bool(cal['is_extruded_2d']) if cal.get('geom_type') else None
        length_scale_m = mesh_or_grid.compute_hydraulic_diameter(
            volume,
            voxel_size_mm=voxel_size_mm,
            area_method=resolved_area_method,
            is_extruded_2d=is_extruded_2d,
        )
    channel_length_m = float(max(volume.shape[2] - 1, 1)) * dx
    
    # Get fluid properties
    fluid_props = {
        'rho_fluid_kg_m3': boundary_conditions.get('rho_fluid_kg_m3', 1000.0),
        'mu_fluid_pa_s': boundary_conditions.get('mu_fluid_pa_s', 0.001),
        'cp_fluid_j_kg_k': boundary_conditions.get('cp_fluid_j_kg_k', 4180.0),
        'k_fluid_w_m_k': boundary_conditions.get('k_fluid_w_m_k', 0.6),
        'h_min_w_m2_k': boundary_conditions.get('h_min_w_m2_k', bc_module.H_MIN_W_M2_K),
        'h_max_w_m2_k': boundary_conditions.get('h_max_w_m2_k', bc_module.H_MAX_W_M2_K),
    }
    
    # Vectorized convective coefficient estimation on fluid voxels
    h_field = np.zeros_like(v_mag, dtype=np.float64)
    if np.any(volume):
        h_field[volume] = bc_module.estimate_convective_coefficient_array(
            v_mag[volume],
            fluid_props,
            length_scale_m,
            channel_length_m=channel_length_m
        )
    
    return h_field


def _strip_baseplate_bc_keys(boundary_conditions: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return a shallow copy of BCs with baseplate prepend keys cleared to avoid double-padding."""
    bc_copy = dict(boundary_conditions or {})
    bc_copy.pop('baseplate_voxels', None)
    bc_copy.pop('baseplate_thickness_mm', None)
    return bc_copy


def resolve_interfacial_area_scale(candidate: Dict[str, Any]) -> float:
    """
    Resolve global smooth-to-voxel interfacial area scaling factor on the
    unpadded core geometry before any solid baseplate prepending.

    Returns ``1.0`` whenever ``area_method == 'voxel'`` or when the unpadded
    core geometry has zero interior solid-fluid faces. When Stage 4 provenance
    omits ``interfacial_area_scale``, falls back to ``infer_geometry_calibration``
    and ``compute_interfacial_area_scale`` (which uses
    ``_compute_smooth_interior_wetted_area``) and logs the applied factor.
    """
    from stage4_sim import mesh_or_grid

    volume = candidate['geometry']
    fluid_mask = np.asarray(volume, dtype=bool)
    grid_info = candidate.get('grid_info') or {}
    voxel_size_mm = float(grid_info.get('voxel_size_mm', 0.1))

    provenance = candidate.get('provenance') or {}
    sim_grid = (
        (provenance.get('simulation') or {}).get('grid') or {}
        if isinstance(provenance, dict)
        else {}
    )
    stage3_metadata = (
        (provenance.get('stage3_source') or {}).get('metadata')
        if isinstance(provenance, dict)
        else None
    )

    cal = mesh_or_grid.infer_geometry_calibration(
        fluid_mask,
        stage3_metadata,
        return_details=True,
        voxel_size_mm=voxel_size_mm,
    )
    is_extruded_2d = bool(cal['is_extruded_2d']) if cal.get('geom_type') else None

    raw_area_method = grid_info.get('area_method')
    if not (isinstance(raw_area_method, str) and raw_area_method.strip()):
        raw_area_method = sim_grid.get('area_method')
    if isinstance(raw_area_method, str) and raw_area_method.strip():
        area_method = raw_area_method.strip().lower()
    else:
        area_method = cal['area_method']

    if area_method == 'voxel' or mesh_or_grid._count_interior_solid_fluid_faces(fluid_mask) == 0:
        return 1.0

    raw_scale = grid_info.get('interfacial_area_scale')
    if not _is_valid_positive_finite(raw_scale):
        raw_scale = sim_grid.get('interfacial_area_scale')

    if _is_valid_positive_finite(raw_scale):
        return float(min(float(raw_scale), 1.0))

    scale = mesh_or_grid.compute_interfacial_area_scale(
        fluid_mask,
        voxel_size_mm=voxel_size_mm,
        area_method=area_method,
        is_extruded_2d=is_extruded_2d,
    )
    logger.info(
        "Stage 5 coupling resolved fallback interfacial_area_scale=%.6f for candidate '%s' "
        "(area_method='%s')",
        scale,
        candidate.get('candidate_id', '<unknown>'),
        area_method,
    )
    return float(scale)


def _prepare_coupled_thermal_fields(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
) -> Tuple[np.ndarray, Dict[str, np.ndarray], float, np.ndarray, Optional[np.ndarray]]:
    """
    Extract candidate geometry/velocity fields, construct conductivity and
    optional flow-informed convective coefficient fields on the core fluid mask,
    and optionally prepend uniform solid baseplate layers on heated_face.
    """
    from . import solver as thermal_solver

    volume = candidate['geometry']
    velocity = candidate['velocity']
    grid_info = candidate.get('grid_info') or {}
    voxel_size_mm = grid_info['voxel_size_mm']

    provenance = candidate.get('provenance') or {}
    sim_grid = (
        (provenance.get('simulation') or {}).get('grid') or {}
        if isinstance(provenance, dict)
        else {}
    )
    stage3_metadata = (
        (provenance.get('stage3_source') or {}).get('metadata')
        if isinstance(provenance, dict)
        else None
    )

    raw_dh = grid_info.get('hydraulic_diameter_m')
    if not _is_valid_positive_finite(raw_dh):
        raw_dh = sim_grid.get('hydraulic_diameter_m')
    hydraulic_diameter_m = float(raw_dh) if _is_valid_positive_finite(raw_dh) else None

    raw_area_method = grid_info.get('area_method')
    if not (isinstance(raw_area_method, str) and raw_area_method.strip()):
        raw_area_method = sim_grid.get('area_method')
    area_method = (
        raw_area_method.strip().lower()
        if isinstance(raw_area_method, str) and raw_area_method.strip()
        else None
    )

    k_solid = boundary_conditions.get('k_solid_w_m_k', 200.0)
    k_fluid = boundary_conditions.get('k_fluid_w_m_k', 0.6)
    k_field = prepare_thermal_conductivity_field(volume, k_solid, k_fluid)

    # Compute flow-informed h_field on the unpadded core geometry so D_h and h
    # estimates are completely unaffected by baseplate prepending.
    h_field = None
    if boundary_conditions.get('use_flow_informed_h', True):
        h_field = compute_convective_field(
            velocity,
            volume,
            voxel_size_mm,
            boundary_conditions,
            hydraulic_diameter_m=hydraulic_diameter_m,
            area_method=area_method,
            geometry_metadata=stage3_metadata,
        )

    volume, k_field, h_field, velocity, _, _ = thermal_solver.prepend_solid_baseplate(
        volume=volume,
        voxel_size_mm=voxel_size_mm,
        thermal_conductivity=k_field,
        convective_coefficient=h_field,
        velocity=velocity,
        boundary_conditions=boundary_conditions,
    )

    return volume, velocity, voxel_size_mm, k_field, h_field


def _prepare_coupled_thermal_inputs(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
) -> Tuple[np.ndarray, Dict[str, np.ndarray], float, np.ndarray, Optional[np.ndarray], float]:
    """
    Resolve ``interfacial_area_scale`` on the unpadded core fluid mask and
    delegate to ``_prepare_coupled_thermal_fields`` for conductivity,
    flow-informed convective coefficient, and optional baseplate prepending.
    """
    # Resolve smooth-to-voxel interfacial area scaling on unpadded core geometry
    # before any solid baseplate layers are prepended.
    interfacial_area_scale = resolve_interfacial_area_scale(candidate)
    volume, velocity, voxel_size_mm, k_field, h_field = _prepare_coupled_thermal_fields(
        candidate, boundary_conditions
    )
    return volume, velocity, voxel_size_mm, k_field, h_field, interfacial_area_scale


def run_coupled_thermal_simulation(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Run coupled flow-thermal simulation for a candidate.
    
    Passes the Stage 4 velocity vector field (vx, vy, vz) and convective
    coefficient field h_field directly into the 3D advection-conduction solver.
    
    Args:
        candidate: Candidate dictionary from load_cases
        boundary_conditions: Thermal BC dictionary
        solver_params: Solver parameters
        
    Returns:
        Dictionary with thermal results
    """
    from . import solver as thermal_solver
    
    if solver_params is None:
        solver_params = {}

    voxel_size_mm_in = candidate['grid_info']['voxel_size_mm']
    heated_face = (boundary_conditions or {}).get('heated_face', 'x_min')
    existing_bp_voxels = thermal_solver.count_existing_solid_baseplate_voxels(
        candidate['geometry'], heated_face
    )
    bp_voxels = thermal_solver.resolve_baseplate_voxels(boundary_conditions, voxel_size_mm_in)

    volume, velocity, voxel_size_mm, k_field, h_field, interfacial_area_scale = (
        _prepare_coupled_thermal_inputs(candidate, boundary_conditions)
    )
    envelope_meta = thermal_solver.compute_baseplate_envelope_metadata(
        volume_shape=volume.shape,
        voxel_size_mm=voxel_size_mm,
        heated_face=heated_face,
        existing_baseplate_voxels=existing_bp_voxels,
        baseplate_voxels_prepended=bp_voxels,
    )

    # Baseplate layers (if any) were already prepended by _prepare_coupled_thermal_inputs
    solver_bc = _strip_baseplate_bc_keys(boundary_conditions)

    # Solve coupled 3D advection-conduction thermal field
    thermal_result = thermal_solver.solve_thermal_field(
        volume,
        k_field,
        voxel_size_mm,
        solver_bc,
        h_field,
        solver_params,
        velocity=velocity,
        interfacial_area_scale=interfacial_area_scale,
    )

    thermal_result['h_field'] = h_field
    thermal_result.update(envelope_meta)
    if bp_voxels > 0:
        thermal_result['volume'] = volume
        thermal_result['velocity'] = velocity

    return thermal_result


def _run_hotspot_suite_batch(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Optional[Dict[str, Any]] = None,
    splits: tuple = ('dev', 'held_out'),
    base_heat_flux_w_m2: Optional[float] = None,
    include_uniform_result: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """Run coupled field preparation and a single batch solve for hotspot suite evaluation.

    When ``include_uniform_result`` is True, also extracts a complete baseline
    ``thermal_result`` matching ``run_coupled_thermal_simulation`` from the same
    batch solve, reusing ``dev_uniform_baseline`` when present and identical to
    the resolved boundary-condition heat flux map.
    """
    from . import solver as thermal_solver
    from . import hotspot_suite

    if solver_params is None:
        solver_params = {}

    bc_safe = boundary_conditions or {}
    voxel_size_mm_in = candidate['grid_info']['voxel_size_mm']
    heated_face = bc_safe.get('heated_face', 'x_min')
    existing_bp_voxels = thermal_solver.count_existing_solid_baseplate_voxels(
        candidate['geometry'], heated_face
    )
    bp_voxels = thermal_solver.resolve_baseplate_voxels(bc_safe, voxel_size_mm_in)

    # Prepare geometry, velocity, k_field, h_field, and interfacial_area_scale once for all maps
    volume, velocity, voxel_size_mm, k_field, h_field, interfacial_area_scale = (
        _prepare_coupled_thermal_inputs(candidate, bc_safe)
    )
    envelope_meta = thermal_solver.compute_baseplate_envelope_metadata(
        volume_shape=volume.shape,
        voxel_size_mm=voxel_size_mm,
        heated_face=heated_face,
        existing_baseplate_voxels=existing_bp_voxels,
        baseplate_voxels_prepended=bp_voxels,
    )
    _, face_shape = thermal_solver._get_heated_face_slice(volume.shape, heated_face)

    heated_face_fluid_frac, allow_fluid = thermal_solver.validate_heated_face_solid(
        volume, bc_safe
    )
    boundary_warning = (
        thermal_solver._format_non_physical_boundary_warning(heated_face, heated_face_fluid_frac)
        if (allow_fluid and heated_face_fluid_frac > 0.0)
        else None
    )

    T_inlet = float(bc_safe.get('inlet_temperature_c', 25.0))
    if base_heat_flux_w_m2 is None:
        q_bc = bc_safe.get('heat_flux_w_m2', hotspot_suite.DEFAULT_BASE_HEAT_FLUX_W_M2)
        base_heat_flux_w_m2 = float(np.mean(q_bc))

    include_held_out = 'held_out' in splits
    suite = hotspot_suite.get_locked_hotspot_suite(
        shape_2d=face_shape,
        base_heat_flux_w_m2=base_heat_flux_w_m2,
        include_held_out=include_held_out,
    )

    # Collect all requested maps to solve in a single factorized batch
    all_maps: Dict[str, np.ndarray] = {}
    for split_name in splits:
        if split_name not in suite['splits']:
            raise ValueError(f"Requested split {split_name!r} not available in suite")
        for map_id, flux_map in suite['splits'][split_name].items():
            all_maps[map_id] = flux_map

    solver_bc = _strip_baseplate_bc_keys(bc_safe)

    baseline_map_key: Optional[str] = None
    if include_uniform_result:
        baseline_flux_map = bc_module.resolve_bottom_heat_flux(solver_bc, face_shape)
        if (
            'dev_uniform_baseline' in all_maps
            and np.array_equal(all_maps['dev_uniform_baseline'], baseline_flux_map)
        ):
            baseline_map_key = 'dev_uniform_baseline'
        else:
            baseline_map_key = '__uniform_baseline__'
            while baseline_map_key in all_maps:
                baseline_map_key = f"_{baseline_map_key}"
            all_maps[baseline_map_key] = baseline_flux_map

    batch_results = thermal_solver.solve_thermal_fields_batch(
        volume=volume,
        thermal_conductivity=k_field,
        voxel_size_mm=voxel_size_mm,
        boundary_conditions=solver_bc,
        heat_flux_maps=all_maps,
        convective_coefficient=h_field,
        solver_params=solver_params,
        velocity=velocity,
        interfacial_area_scale=interfacial_area_scale,
    )

    split_summaries: Dict[str, Any] = {}
    for split_name in splits:
        per_map = {}
        worst_W = float('-inf')
        worst_map_id = None
        worst_T_peak = float('-inf')
        all_converged = True

        for map_id in suite['splits'][split_name].keys():
            res = batch_results[map_id]
            T_field = res['temperature']
            T_peak = float(np.max(T_field))
            T_mean = float(np.mean(T_field))
            delta_T_peak = T_peak - T_inlet
            converged = bool(res['converged'])
            all_converged = all_converged and converged

            per_map[map_id] = {
                'T_peak_c': T_peak,
                'delta_T_peak_c': delta_T_peak,
                'T_mean_c': T_mean,
                'converged': converged,
                'residual': float(res['residual']),
                'solve_time_s': float(res['solve_time_s']),
            }

            if delta_T_peak > worst_W:
                worst_W = delta_T_peak
                worst_map_id = map_id
                worst_T_peak = T_peak

        split_summaries[split_name] = {
            'W_c': float(worst_W),
            'worst_case_peak_temp_rise_c': float(worst_W),
            'worst_map_id': worst_map_id,
            'T_peak_worst_c': float(worst_T_peak),
            'n_maps': len(per_map),
            'all_converged': all_converged,
            'per_map': per_map,
            'label': 'SIMULATED',
        }

    hotspot_evaluation = {
        'suite_id': suite['suite_id'],
        'suite_hash': suite['suite_hash'],
        'locked': True,
        'base_heat_flux_w_m2': float(base_heat_flux_w_m2),
        'inlet_temperature_c': T_inlet,
        'heated_face_fluid_frac': heated_face_fluid_frac,
        'existing_baseplate_voxels': envelope_meta['existing_baseplate_voxels'],
        'baseplate_voxels_prepended': envelope_meta['baseplate_voxels_prepended'],
        'baseplate_thickness_mm': envelope_meta['baseplate_thickness_mm'],
        'total_baseplate_thickness_mm': envelope_meta['total_baseplate_thickness_mm'],
        'total_package_height_mm': envelope_meta['total_package_height_mm'],
        'envelope_mode': envelope_meta['envelope_mode'],
        'allow_fluid_on_heated_face': allow_fluid,
        'boundary_warning': boundary_warning,
        'interfacial_area_scale': float(interfacial_area_scale),
        'splits': split_summaries,
    }

    thermal_result: Optional[Dict[str, Any]] = None
    if include_uniform_result and baseline_map_key is not None:
        thermal_result = dict(batch_results[baseline_map_key])
        thermal_result['h_field'] = h_field
        thermal_result.update(envelope_meta)
        if bp_voxels > 0:
            thermal_result['volume'] = volume
            thermal_result['velocity'] = velocity

    return thermal_result, hotspot_evaluation


def run_coupled_thermal_with_hotspot_suite(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Optional[Dict[str, Any]] = None,
    splits: tuple = ('dev', 'held_out'),
    base_heat_flux_w_m2: Optional[float] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Run unified coupled thermal simulation and locked hotspot suite evaluation
    in a single field-preparation and batch-solve pass.

    Reuses ``dev_uniform_baseline`` when ``dev`` is in ``splits`` and the
    resolved uniform BC heat flux matches ``base_heat_flux_w_m2``; otherwise
    solves a dedicated baseline map in the same batch and excludes it from
    ``hotspot_evaluation['splits']``.

    Args:
        candidate: Candidate dictionary from load_cases
        boundary_conditions: Thermal BC dictionary
        solver_params: Optional solver parameters
        splits: Tuple of splits to evaluate (e.g., ('dev',) or ('dev', 'held_out'))
        base_heat_flux_w_m2: Optional base mean heat flux (defaults to BC heat_flux_w_m2)

    Returns:
        Tuple of ``(thermal_result, hotspot_evaluation)``
    """
    thermal_result, hotspot_evaluation = _run_hotspot_suite_batch(
        candidate=candidate,
        boundary_conditions=boundary_conditions,
        solver_params=solver_params,
        splits=splits,
        base_heat_flux_w_m2=base_heat_flux_w_m2,
        include_uniform_result=True,
    )
    assert thermal_result is not None
    return thermal_result, hotspot_evaluation


def run_hotspot_suite_evaluation(
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
    solver_params: Optional[Dict[str, Any]] = None,
    splits: tuple = ('dev', 'held_out'),
    base_heat_flux_w_m2: Optional[float] = None
) -> Dict[str, Any]:
    """
    Evaluate a candidate across the locked shifting-hotspot benchmark suite.

    Computes ``T_peak(m) - T_inlet`` for every map ``m`` in each requested split
    and summarizes each split by the worst-case peak temperature rise:
    ``W = max_m (T_peak(m) - T_inlet)``.

    Args:
        candidate: Candidate dictionary from load_cases
        boundary_conditions: Thermal BC dictionary
        solver_params: Optional solver parameters
        splits: Tuple of splits to evaluate (e.g., ('dev',) or ('dev', 'held_out'))
        base_heat_flux_w_m2: Optional base mean heat flux (defaults to BC heat_flux_w_m2)

    Returns:
        Dictionary with locked suite metadata and per-split W metrics
    """
    _, hotspot_evaluation = _run_hotspot_suite_batch(
        candidate=candidate,
        boundary_conditions=boundary_conditions,
        solver_params=solver_params,
        splits=splits,
        base_heat_flux_w_m2=base_heat_flux_w_m2,
        include_uniform_result=False,
    )
    return hotspot_evaluation
