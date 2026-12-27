"""
Thermal metrics computation for Stage 5.

Computes and labels thermal performance metrics HONESTLY.
"""

import numpy as np
from typing import Dict, Any, Optional


def _compute_total_heat_input_w(
    volume_shape: tuple,
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any]
) -> float:
    """Compute total heat input (W) on the heated boundary face."""
    dx = voxel_size_mm / 1000.0
    dA = dx * dx
    nx, ny, nz = volume_shape

    if 'heat_flux_map_w_m2' in boundary_conditions and boundary_conditions['heat_flux_map_w_m2'] is not None:
        q_map = np.asarray(boundary_conditions['heat_flux_map_w_m2'], dtype=np.float64)
        return float(np.sum(q_map) * dA)

    if 'heat_flux_map' in boundary_conditions and boundary_conditions['heat_flux_map'] is not None:
        q_map = np.asarray(boundary_conditions['heat_flux_map'], dtype=np.float64)
        return float(np.sum(q_map) * dA)

    heat_flux_raw = boundary_conditions.get('heat_flux_w_m2', 1e6)
    if isinstance(heat_flux_raw, np.ndarray) and heat_flux_raw.ndim == 2:
        return float(np.sum(heat_flux_raw) * dA)
    heat_flux = float(heat_flux_raw)
    heated_face = boundary_conditions.get('heated_face', 'x_min')
    if heated_face in ('x_min', 'x_max'):
        area_m2 = ny * nz * dA
    elif heated_face in ('y_min', 'y_max'):
        area_m2 = nx * nz * dA
    else:
        area_m2 = nx * ny * dA
    return float(heat_flux * area_m2)


def compute_temperature_statistics(
    temperature: np.ndarray,
    volume: np.ndarray
) -> Dict[str, Any]:
    """
    Compute temperature field statistics.
    
    LABEL: SIMULATED (from thermal solver)
    
    Args:
        temperature: Temperature field (°C)
        volume: Boolean array (True=fluid, False=solid)
        
    Returns:
        Dictionary with temperature statistics
    """
    # Ensure volume is boolean
    volume = volume.astype(bool)
    
    # Overall statistics
    T_mean = np.mean(temperature)
    T_max = np.max(temperature)
    T_min = np.min(temperature)
    T_std = np.std(temperature)
    
    # Solid region statistics (more relevant for cooling performance)
    if np.any(~volume):
        T_solid_mean = np.mean(temperature[~volume])
        T_solid_max = np.max(temperature[~volume])
        T_solid_min = np.min(temperature[~volume])
    else:
        T_solid_mean = T_mean
        T_solid_max = T_max
        T_solid_min = T_min
    
    # Fluid region statistics
    if np.any(volume):
        T_fluid_mean = np.mean(temperature[volume])
        T_fluid_max = np.max(temperature[volume])
        T_fluid_min = np.min(temperature[volume])
    else:
        T_fluid_mean = T_mean
        T_fluid_max = T_max
        T_fluid_min = T_min
    
    return {
        'T_mean_c': float(T_mean),
        'T_max_c': float(T_max),
        'T_min_c': float(T_min),
        'T_std_c': float(T_std),
        'T_range_c': float(T_max - T_min),
        'T_solid_mean_c': float(T_solid_mean),
        'T_solid_max_c': float(T_solid_max),
        'T_solid_min_c': float(T_solid_min),
        'T_fluid_mean_c': float(T_fluid_mean),
        'T_fluid_max_c': float(T_fluid_max),
        'T_fluid_min_c': float(T_fluid_min),
        'label': 'SIMULATED',
        'method': 'thermal_field_statistics'
    }


def compute_thermal_resistance(
    temperature: np.ndarray,
    volume: np.ndarray,
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Compute effective thermal resistance.
    
    R_th = (T_max - T_inlet) / Q_total
    
    LABEL: SIMULATED (from thermal solver with defined BCs)
    
    Args:
        temperature: Temperature field (°C)
        volume: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Voxel size in mm
        boundary_conditions: BC dictionary
        
    Returns:
        Dictionary with thermal resistance metrics
    """

    T_inlet = boundary_conditions.get('inlet_temperature_c', 25.0)
    
    # Maximum temperature (typically in solid, near heat source)
    T_max = np.max(temperature)
    
    # Temperature rise
    delta_T = T_max - T_inlet
    
    # Total heat input on heated face
    Q_total_w = _compute_total_heat_input_w(
        volume.shape, voxel_size_mm, boundary_conditions
    )
    
    # Thermal resistance (K/W)
    if Q_total_w > 0:
        R_th = delta_T / Q_total_w
    else:
        R_th = float('inf')
    
    return {
        'thermal_resistance_k_w': float(R_th),
        'delta_T_max_c': float(delta_T),
        'heat_input_w': float(Q_total_w),
        'label': 'SIMULATED',
        'method': 'thermal_resistance_calculation'
    }


def compute_coupling_diagnostics(
    temperature: np.ndarray,
    volume: np.ndarray,
    velocity: Optional[Dict[str, np.ndarray]],
    h_field: Optional[np.ndarray],
    voxel_size_mm: float,
    boundary_conditions: Dict[str, Any],
    face_velocities: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Audit flow-thermal coupling health: bulk outlet temperature, global energy
    conservation residual, and h_max convective clamping fraction.

    LABEL: SIMULATED (from coupled advection-conduction thermal solver)

    Args:
        temperature: 3D temperature field (°C)
        volume: 3D boolean array (True=fluid, False=solid)
        velocity: Velocity field dict {'vx', 'vy', 'vz'} or None
        h_field: Convective coefficient field (W/m²·K) or None
        voxel_size_mm: Voxel size in mm
        boundary_conditions: Thermal BC dictionary
        face_velocities: Optional conservative face velocities from solver

    Returns:
        Dictionary with T_out_c, energy_balance_error_pct, h_clamped_fraction,
        and supporting audit quantities, labeled SIMULATED.
    """
    fluid = np.asarray(volume, dtype=bool)
    dx = voxel_size_mm / 1000.0
    dA = dx * dx

    T_in = float(boundary_conditions.get('inlet_temperature_c', 25.0))
    rho = float(boundary_conditions.get('rho_fluid_kg_m3', 1000.0))
    cp = float(boundary_conditions.get('cp_fluid_j_kg_k', 4180.0))
    h_max_limit = float(boundary_conditions.get('h_max_w_m2_k', 50000.0))

    Q_input_w = _compute_total_heat_input_w(
        fluid.shape, voxel_size_mm, boundary_conditions
    )

    # Determine outlet / inlet face velocities for bulk enthalpy calculation
    outlet_fluid = fluid[:, :, -1]
    T_outlet_slice = temperature[:, :, -1]
    T_inlet_slice = temperature[:, :, 0]

    if face_velocities is not None:
        vz_out = np.asarray(face_velocities['vz_out'], dtype=np.float64)
        vz_in = np.asarray(face_velocities['vz_in'], dtype=np.float64)
    elif velocity is not None:
        vz_out = np.where(outlet_fluid, velocity['vz'][:, :, -1], 0.0)
        vz_in = np.where(fluid[:, :, 0], velocity['vz'][:, :, 0], 0.0)
    else:
        vz_out = np.zeros(fluid.shape[:2], dtype=np.float64)
        vz_in = np.zeros(fluid.shape[:2], dtype=np.float64)

    # Net volumetric flow rate and advected enthalpy flux
    # Outflow at z=-1 carries T_outlet_slice (if vz_out > 0) or T_in (if vz_out < 0)
    # Inflow at z=0 carries T_in (if vz_in > 0) or T_inlet_slice (if vz_in < 0)
    q_vol_out = float(np.sum(vz_out) * dA)
    q_vol_in = float(np.sum(vz_in) * dA)

    out_pos_flux = np.sum(np.maximum(vz_out, 0.0) * T_outlet_slice)
    out_neg_flux = np.sum(np.minimum(vz_out, 0.0) * T_in)
    in_pos_flux = np.sum(np.maximum(vz_in, 0.0) * T_in)
    in_neg_flux = np.sum(np.minimum(vz_in, 0.0) * T_inlet_slice)

    Q_advected_w = float(rho * cp * dA * ((out_pos_flux + out_neg_flux) - (in_pos_flux + in_neg_flux)))

    # Flow-weighted bulk outlet temperature T_out
    vz_out_pos = np.maximum(vz_out, 0.0)
    denom_out = float(np.sum(vz_out_pos))
    if denom_out > 1e-15:
        T_out_c = float(np.sum(vz_out_pos * T_outlet_slice) / denom_out)
    elif np.any(outlet_fluid):
        T_out_c = float(np.mean(T_outlet_slice[outlet_fluid]))
    else:
        T_out_c = float(np.mean(T_outlet_slice))

    if abs(Q_input_w) > 1e-12:
        energy_balance_error_pct = float(abs(Q_advected_w - Q_input_w) / abs(Q_input_w) * 100.0)
    else:
        energy_balance_error_pct = 0.0

    # Convective clamping audit
    if h_field is not None and np.any(fluid):
        h_fluid = np.asarray(h_field, dtype=np.float64)[fluid]
        h_clamped_fraction = float(np.mean(h_fluid >= (h_max_limit - 1e-6)))
        h_mean = float(np.mean(h_fluid))
        h_max = float(np.max(h_fluid))
    else:
        h_clamped_fraction = 0.0
        h_mean = 0.0
        h_max = 0.0

    return {
        'T_in_c': T_in,
        'T_out_c': T_out_c,
        'bulk_temp_rise_c': float(T_out_c - T_in),
        'flow_rate_m3_s': q_vol_out,
        'inlet_flow_rate_m3_s': q_vol_in,
        'Q_input_w': Q_input_w,
        'Q_advected_w': Q_advected_w,
        'energy_balance_error_pct': energy_balance_error_pct,
        'h_clamped_fraction': h_clamped_fraction,
        'h_mean_w_m2_k': h_mean,
        'h_max_w_m2_k': h_max,
        'label': 'SIMULATED',
        'method': 'coupled_advection_conduction_audit'
    }


def compute_temperature_uniformity(
    temperature: np.ndarray,
    volume: np.ndarray
) -> Dict[str, Any]:
    """
    Compute temperature uniformity metrics.
    
    LABEL: SIMULATED (from thermal solver)
    
    Args:
        temperature: Temperature field (°C)
        volume: Boolean array (True=fluid, False=solid)
        
    Returns:
        Dictionary with uniformity metrics
    """
    # Ensure volume is boolean
    volume = volume.astype(bool)
    
    # Focus on solid regions
    if np.any(~volume):
        T_solid = temperature[~volume]
    else:
        T_solid = temperature.flatten()
    
    T_mean = np.mean(T_solid)
    T_std = np.std(T_solid)
    
    # Coefficient of variation
    if T_mean > 0:
        cv = T_std / T_mean
    else:
        cv = 0.0
    
    # Temperature spread
    T_spread = np.max(T_solid) - np.min(T_solid)
    
    return {
        'coefficient_of_variation': float(cv),
        'temperature_spread_c': float(T_spread),
        'label': 'SIMULATED',
        'method': 'temperature_uniformity_analysis'
    }


def compute_all_thermal_metrics(
    thermal_result: Dict[str, Any],
    candidate: Dict[str, Any],
    boundary_conditions: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Compute all thermal metrics for a candidate.
    
    Combines SIMULATED thermal quantities with FLOW_SIMULATED (from Stage 4)
    and GEOMETRIC quantities.
    
    Args:
        thermal_result: Result from thermal solver
        candidate: Candidate dictionary
        boundary_conditions: BC dictionary
        
    Returns:
        Comprehensive metrics dictionary with honest labeling
    """
    temperature = thermal_result['temperature']
    volume = thermal_result.get('volume', candidate['geometry'])
    velocity = thermal_result.get('velocity', candidate.get('velocity'))
    voxel_size_mm = candidate['grid_info']['voxel_size_mm']
    
    # Thermal quantities (SIMULATED)
    temp_stats = compute_temperature_statistics(temperature, volume)
    thermal_res = compute_thermal_resistance(temperature, volume, voxel_size_mm, boundary_conditions)
    uniformity = compute_temperature_uniformity(temperature, volume)
    coupling_diag = compute_coupling_diagnostics(
        temperature=temperature,
        volume=volume,
        velocity=velocity,
        h_field=thermal_result.get('h_field'),
        voxel_size_mm=voxel_size_mm,
        boundary_conditions=boundary_conditions,
        face_velocities=thermal_result.get('face_velocities')
    )
    temp_stats['T_out_c'] = coupling_diag['T_out_c']
    
    # Carry forward Stage 4 flow quantities (FLOW_SIMULATED)
    stage4_metrics = candidate['metrics']
    flow_simulated = stage4_metrics.get('simulated_quantities', {})
    
    # Relabel Stage 4 quantities from SIMULATED to FLOW_SIMULATED
    for key, value in flow_simulated.items():
        if isinstance(value, dict) and 'label' in value:
            if value['label'] == 'SIMULATED':
                value['label'] = 'FLOW_SIMULATED'
    
    # Carry forward geometric quantities (GEOMETRIC)
    geometric = stage4_metrics.get('geometric_quantities', {})
    
    # Carry forward pressure-cap feasibility status from Stage 4
    s4_solver_info = candidate.get('solver_info', {})
    s4_scaling = s4_solver_info.get('pumping_power_scaling', {}) if isinstance(s4_solver_info, dict) else {}
    if not isinstance(s4_scaling, dict):
        s4_scaling = {}
    max_dp_pa = candidate.get('max_pressure_drop_pa', s4_scaling.get('max_pressure_drop_pa'))
    if max_dp_pa is None:
        max_dp_pa = flow_simulated.get('pressure_drop', {}).get('max_pressure_drop_pa')
    if max_dp_pa is not None:
        max_dp_pa = float(max_dp_pa)
    raw_exceeds = candidate.get(
        'exceeds_max_pressure_drop',
        s4_scaling.get(
            'exceeds_max_pressure_drop',
            flow_simulated.get('pressure_drop', {}).get('exceeds_max_pressure_drop'),
        ),
    )
    raw_feasible = candidate.get(
        'pressure_cap_feasible',
        s4_scaling.get(
            'pressure_cap_feasible',
            flow_simulated.get('pressure_drop', {}).get('pressure_cap_feasible'),
        ),
    )
    exceeds_max_dp = bool((raw_exceeds is True) or (raw_feasible is False))
    pressure_cap_feasible = not exceeds_max_dp

    return {
        'thermal_simulated_quantities': {
            'temperature_statistics': temp_stats,
            'thermal_resistance': thermal_res,
            'uniformity': uniformity,
            'coupling_diagnostics': coupling_diag
        },
        'flow_simulated_quantities': flow_simulated,
        'geometric_quantities': geometric,
        'solver_info': {
            'thermal_converged': thermal_result.get('converged', False),
            'thermal_solve_time_s': thermal_result.get('solve_time_s', 0.0),
            'thermal_residual': thermal_result.get('residual', float('inf')),
            'thermal_solver': thermal_result.get('solver', 'unknown'),
            'flow_converged': s4_solver_info.get('converged', False) if isinstance(s4_solver_info, dict) else False,
            'max_pressure_drop_pa': max_dp_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
            'heated_face_fluid_frac': thermal_result.get('heated_face_fluid_frac'),
            'existing_baseplate_voxels': thermal_result.get('existing_baseplate_voxels', 0),
            'baseplate_voxels_prepended': thermal_result.get('baseplate_voxels_prepended', 0),
            'baseplate_thickness_mm': thermal_result.get('baseplate_thickness_mm', 0.0),
            'total_baseplate_thickness_mm': thermal_result.get('total_baseplate_thickness_mm', 0.0),
            'total_package_height_mm': thermal_result.get('total_package_height_mm'),
            'envelope_mode': thermal_result.get('envelope_mode'),
            'allow_fluid_on_heated_face': thermal_result.get('allow_fluid_on_heated_face', False),
            'boundary_warning': thermal_result.get('boundary_warning'),
        }
    }
