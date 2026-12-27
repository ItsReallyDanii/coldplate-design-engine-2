"""
Metrics computation for Stage 4 simulation results.

All metrics are HONESTLY LABELED as:
- SIMULATED: Computed from actual flow solver
- GEOMETRIC: Derived from geometry only
- PROXY: Simplified estimate, not validated
"""

import numpy as np
from typing import Dict, Any


def compute_pressure_drop(
    pressure: np.ndarray,
    inlet_mask: np.ndarray,
    outlet_mask: np.ndarray
) -> Dict[str, Any]:
    """
    Compute pressure drop from simulated pressure field.
    
    LABEL: SIMULATED
    
    Args:
        pressure: Pressure field from solver (Pa)
        inlet_mask: Inlet boundary mask
        outlet_mask: Outlet boundary mask
        
    Returns:
        Dictionary with pressure drop metrics
    """
    # Average pressure at inlet and outlet
    p_inlet = np.mean(pressure[inlet_mask])
    p_outlet = np.mean(pressure[outlet_mask])
    
    # Pressure drop
    delta_p = p_inlet - p_outlet
    
    return {
        'pressure_drop_pa': float(delta_p),
        'inlet_pressure_pa': float(p_inlet),
        'outlet_pressure_pa': float(p_outlet),
        'label': 'SIMULATED',
        'method': 'pressure_poisson_solver'
    }


def compute_flow_rate(
    velocity: Dict[str, np.ndarray],
    fluid_mask: np.ndarray,
    outlet_mask: np.ndarray,
    voxel_size_mm: float
) -> Dict[str, Any]:
    """
    Compute volumetric flow rate from velocity field.
    
    LABEL: SIMULATED
    
    Args:
        velocity: Velocity components (vx, vy, vz) from solver
        fluid_mask: Boolean array (True=fluid)
        outlet_mask: Outlet boundary mask
        voxel_size_mm: Physical voxel size in mm
        
    Returns:
        Dictionary with flow rate metrics
    """
    # Convert voxel size to meters
    dx = voxel_size_mm / 1000.0
    dA = dx * dx  # Face area
    
    # Flow rate through outlet (z-direction)
    vz = velocity['vz']
    
    # Mask for outlet fluid cells
    outlet_fluid = outlet_mask & fluid_mask
    
    # Volumetric flow rate (m^3/s)
    Q = np.sum(np.abs(vz[outlet_fluid])) * dA
    
    # Convert to L/min
    Q_lpm = Q * 1000.0 * 60.0
    
    return {
        'flow_rate_m3_s': float(Q),
        'flow_rate_lpm': float(Q_lpm),
        'label': 'SIMULATED',
        'method': 'velocity_integration'
    }


def compute_velocity_statistics(
    velocity: Dict[str, np.ndarray],
    fluid_mask: np.ndarray
) -> Dict[str, Any]:
    """
    Compute velocity field statistics.
    
    LABEL: SIMULATED
    
    Args:
        velocity: Velocity components (vx, vy, vz)
        fluid_mask: Boolean array (True=fluid)
        
    Returns:
        Dictionary with velocity statistics
    """
    vx = velocity['vx'][fluid_mask]
    vy = velocity['vy'][fluid_mask]
    vz = velocity['vz'][fluid_mask]
    
    # Velocity magnitude
    v_mag = np.sqrt(vx**2 + vy**2 + vz**2)
    
    return {
        'v_mean_m_s': float(np.mean(v_mag)),
        'v_max_m_s': float(np.max(v_mag)),
        'v_min_m_s': float(np.min(v_mag)),
        'v_std_m_s': float(np.std(v_mag)),
        'vz_mean_m_s': float(np.mean(vz)),  # Primary flow direction
        'label': 'SIMULATED',
        'method': 'velocity_field_statistics'
    }


def compute_flow_uniformity(
    velocity: Dict[str, np.ndarray],
    fluid_mask: np.ndarray
) -> Dict[str, Any]:
    """
    Compute flow uniformity metrics.
    
    LABEL: SIMULATED
    
    Args:
        velocity: Velocity components (vx, vy, vz)
        fluid_mask: Boolean array (True=fluid)
        
    Returns:
        Dictionary with uniformity metrics
    """
    vz = velocity['vz'][fluid_mask]
    
    # Coefficient of variation (std/mean)
    vz_mean = np.mean(vz)
    vz_std = np.std(vz)
    
    if vz_mean > 0:
        cv = vz_std / vz_mean
    else:
        cv = 999.0  # Invalid flow
    
    # Maldistribution factor (max/min ratio in positive flow regions)
    vz_positive = vz[vz > 0]
    if len(vz_positive) > 0:
        maldist = np.max(vz_positive) / np.mean(vz_positive)
    else:
        maldist = 999.0
    
    return {
        'coefficient_of_variation': float(cv),
        'maldistribution_factor': float(maldist),
        'label': 'SIMULATED',
        'method': 'velocity_distribution_analysis'
    }


def compute_hydraulic_resistance(
    pressure_drop_pa: float,
    flow_rate_m3_s: float
) -> Dict[str, Any]:
    """
    Compute hydraulic resistance from pressure drop and flow rate.
    
    LABEL: SIMULATED
    
    R_h = ΔP / Q
    
    Args:
        pressure_drop_pa: Pressure drop (Pa)
        flow_rate_m3_s: Volumetric flow rate (m^3/s)
        
    Returns:
        Dictionary with hydraulic resistance
    """
    if flow_rate_m3_s > 0:
        R_h = pressure_drop_pa / flow_rate_m3_s
    else:
        R_h = 999999.0  # Very high resistance (blocked)
    
    return {
        'hydraulic_resistance_pa_s_m3': float(R_h),
        'label': 'SIMULATED',
        'method': 'resistance_from_dp_and_q'
    }


def compute_pumping_power(
    pressure_drop_pa: float,
    flow_rate_m3_s: float
) -> Dict[str, Any]:
    """
    Compute hydraulic pumping power from pressure drop and volumetric flow rate.

    LABEL: SIMULATED

    P_pump = ΔP * Q

    Args:
        pressure_drop_pa: Pressure drop (Pa)
        flow_rate_m3_s: Volumetric flow rate (m^3/s)

    Returns:
        Dictionary with hydraulic pumping power in Watts
    """
    pumping_power_w = float(pressure_drop_pa) * float(flow_rate_m3_s)
    return {
        'pumping_power_w': float(pumping_power_w),
        'pressure_drop_pa': float(pressure_drop_pa),
        'flow_rate_m3_s': float(flow_rate_m3_s),
        'label': 'SIMULATED',
        'method': 'dp_times_q'
    }


def compute_geometric_metrics(
    grid: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Compute geometric metrics from grid.
    
    LABEL: GEOMETRIC
    
    Args:
        grid: Grid dictionary from setup_simulation_grid
        
    Returns:
        Dictionary with geometric metrics
    """
    return {
        'porosity': float(grid['porosity']),
        'domain_volume_mm3': float(np.prod(grid['domain_size_mm'])),
        'fluid_volume_mm3': float(grid['porosity'] * np.prod(grid['domain_size_mm'])),
        'label': 'GEOMETRIC',
        'method': 'geometry_analysis'
    }


def compute_reynolds_and_friction_diagnostics(
    simulation_result: Dict[str, Any],
    grid: Dict[str, Any],
    boundary_conditions: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Compute or extract Reynolds number and Darcy-Weisbach friction diagnostics.

    LABEL: SIMULATED

    Args:
        simulation_result: Output from run_flow_simulation
        grid: Grid dictionary
        boundary_conditions: BC dictionary

    Returns:
        Dictionary with ``re_mean``, ``re_max``, ``f_eff_over_f_lam``,
        ``flow_regime``, ``friction_model``, ``outer_iterations``, and
        ``outer_residual``.
    """
    from . import mesh_or_grid
    from . import boundary_conditions as bc_module

    existing = simulation_result.get('friction_diagnostics')
    if isinstance(existing, dict) and 're_mean' in existing and 're_max' in existing:
        re_mean_val = float(existing['re_mean'])
        re_p95_val = float(existing.get('re_p95', re_mean_val))
        re_max_val = float(existing['re_max'])
        bulk_regime = str(
            existing.get('bulk_flow_regime', existing['flow_regime'])
        )
        peak_regime = str(
            existing.get('peak_flow_regime', mesh_or_grid.classify_flow_regime(re_max_val))
        )
        localized_trans = bool(
            existing.get(
                'localized_transition',
                re_mean_val <= mesh_or_grid.RE_LAMINAR_MAX
                and (
                    re_p95_val > mesh_or_grid.RE_LAMINAR_MAX
                    or re_max_val > mesh_or_grid.RE_LAMINAR_MAX
                ),
            )
        )
        return {
            're_mean': re_mean_val,
            're_p95': re_p95_val,
            're_max': re_max_val,
            'f_eff_over_f_lam': float(existing['f_eff_over_f_lam']),
            'flow_regime': str(existing['flow_regime']),
            'bulk_flow_regime': bulk_regime,
            'peak_flow_regime': peak_regime,
            'localized_transition': localized_trans,
            'poiseuille_number': float(
                existing.get(
                    'poiseuille_number',
                    grid.get('poiseuille_number', mesh_or_grid.DEFAULT_POISEUILLE_NUMBER),
                )
            ),
            'friction_model': str(existing['friction_model']),
            'k_minor': float(existing.get('k_minor', 0.0)),
            'outer_iterations': int(existing['outer_iterations']),
            'outer_residual': float(existing['outer_residual']),
            'label': 'SIMULATED',
            'method': 'darcy_weisbach_reynolds_diagnostics',
        }

    fluid_mask = np.asarray(grid['fluid_mask'], dtype=bool)
    voxel_size_mm = float(grid.get('voxel_size_mm', 0.1))
    d_h = float(
        grid.get('hydraulic_diameter_m')
        or mesh_or_grid.compute_hydraulic_diameter(
            fluid_mask, voxel_size_mm=voxel_size_mm
        )
    )
    poiseuille_number = float(
        grid.get('poiseuille_number', mesh_or_grid.DEFAULT_POISEUILLE_NUMBER)
    )
    rho = float(boundary_conditions.get('fluid_density_kg_m3', 1000.0))
    mu = float(boundary_conditions.get('fluid_viscosity_pa_s', 0.001))
    friction_model = str(
        simulation_result.get(
            'friction_model',
            boundary_conditions.get('friction_model', bc_module.DEFAULT_FRICTION_MODEL),
        )
    )
    k_minor = float(
        simulation_result.get('k_minor', boundary_conditions.get('k_minor', 0.0))
    )

    if np.any(fluid_mask):
        vel = simulation_result['velocity']
        vx = vel['vx'][fluid_mask]
        vy = vel['vy'][fluid_mask]
        vz = vel['vz'][fluid_mask]
        v_mag = np.sqrt(vx * vx + vy * vy + vz * vz)
        re_fluid = (rho * v_mag * d_h) / mu
        re_mean = float(np.mean(re_fluid))
        re_p95 = float(np.percentile(re_fluid, 95))
        re_max = float(np.max(re_fluid))
        if friction_model == 'laminar_darcy':
            f_eff_over_f_lam = 1.0
        else:
            channel_length_m = float(max(fluid_mask.shape[2] - 1, 1)) * (voxel_size_mm / 1000.0)
            k_lam = float(grid.get('k_fluid_m2') or (2.0 * (d_h ** 2) / poiseuille_number))
            k_eff = mesh_or_grid.compute_effective_turbulent_permeability(
                k_lam=k_lam,
                reynolds=re_fluid,
                d_h=d_h,
                channel_length_m=channel_length_m,
                k_minor=k_minor,
                poiseuille_number=poiseuille_number,
            )
            f_eff_over_f_lam = float(np.mean(k_lam / np.maximum(k_eff, 1e-30)))
    else:
        re_mean = 0.0
        re_p95 = 0.0
        re_max = 0.0
        f_eff_over_f_lam = 1.0

    bulk_flow_regime = mesh_or_grid.classify_flow_regime(re_mean)
    peak_flow_regime = mesh_or_grid.classify_flow_regime(re_max)
    localized_transition = bool(
        re_mean <= mesh_or_grid.RE_LAMINAR_MAX
        and (re_p95 > mesh_or_grid.RE_LAMINAR_MAX or re_max > mesh_or_grid.RE_LAMINAR_MAX)
    )
    flow_regime = bulk_flow_regime
    return {
        're_mean': re_mean,
        're_p95': re_p95,
        're_max': re_max,
        'f_eff_over_f_lam': f_eff_over_f_lam,
        'flow_regime': flow_regime,
        'bulk_flow_regime': bulk_flow_regime,
        'peak_flow_regime': peak_flow_regime,
        'localized_transition': localized_transition,
        'poiseuille_number': poiseuille_number,
        'friction_model': friction_model,
        'k_minor': k_minor,
        'outer_iterations': int(simulation_result.get('outer_iterations', 1)),
        'outer_residual': float(simulation_result.get('outer_residual', 0.0)),
        'label': 'SIMULATED',
        'method': 'darcy_weisbach_reynolds_diagnostics',
    }


def compute_all_metrics(
    simulation_result: Dict[str, Any],
    grid: Dict[str, Any],
    boundary_conditions: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Compute all metrics from simulation results.
    
    Args:
        simulation_result: Output from run_flow_simulation
        grid: Grid dictionary
        boundary_conditions: BC dictionary
        
    Returns:
        Dictionary with all metrics, each labeled appropriately
    """
    from . import mesh_or_grid
    
    # Get inlet/outlet masks
    faces = mesh_or_grid.get_inlet_outlet_faces(grid['shape'])
    inlet_mask = faces['inlet_mask']
    outlet_mask = faces['outlet_mask']
    
    # Pressure drop (SIMULATED)
    pressure_metrics = compute_pressure_drop(
        simulation_result['pressure'],
        inlet_mask,
        outlet_mask
    )
    
    # Flow rate (SIMULATED)
    flow_metrics = compute_flow_rate(
        simulation_result['velocity'],
        grid['fluid_mask'],
        outlet_mask,
        grid['voxel_size_mm']
    )
    
    # Velocity statistics (SIMULATED)
    velocity_stats = compute_velocity_statistics(
        simulation_result['velocity'],
        grid['fluid_mask']
    )
    
    # Flow uniformity (SIMULATED)
    uniformity = compute_flow_uniformity(
        simulation_result['velocity'],
        grid['fluid_mask']
    )
    
    # Hydraulic resistance (SIMULATED)
    resistance = compute_hydraulic_resistance(
        pressure_metrics['pressure_drop_pa'],
        flow_metrics['flow_rate_m3_s']
    )

    # Hydraulic pumping power (SIMULATED)
    pumping_power = compute_pumping_power(
        pressure_metrics['pressure_drop_pa'],
        flow_metrics['flow_rate_m3_s']
    )

    # Reynolds and friction diagnostics (SIMULATED)
    friction_diagnostics = compute_reynolds_and_friction_diagnostics(
        simulation_result,
        grid,
        boundary_conditions
    )
    
    # Geometric metrics (GEOMETRIC)
    geometric = compute_geometric_metrics(grid)
    
    # Pressure-cap feasibility metadata from equal-pumping-power scaling (preserving uncapped dP)
    scaling = simulation_result.get('pumping_power_scaling') or {}
    max_dp_pa = scaling.get('max_pressure_drop_pa', boundary_conditions.get('max_pressure_drop_pa'))
    if max_dp_pa is not None:
        max_dp_pa = float(max_dp_pa)
    exceeds_max_dp = bool(
        scaling.get(
            'exceeds_max_pressure_drop',
            max_dp_pa is not None and pressure_metrics['pressure_drop_pa'] > max_dp_pa,
        )
    )
    pressure_cap_feasible = bool(
        scaling.get('pressure_cap_feasible', not exceeds_max_dp)
    )
    pressure_metrics['max_pressure_drop_pa'] = max_dp_pa
    pressure_metrics['exceeds_max_pressure_drop'] = exceeds_max_dp
    pressure_metrics['pressure_cap_feasible'] = pressure_cap_feasible

    # Combine all metrics
    metrics = {
        'simulated_quantities': {
            'pressure_drop': pressure_metrics,
            'flow_rate': flow_metrics,
            'velocity_statistics': velocity_stats,
            'flow_uniformity': uniformity,
            'hydraulic_resistance': resistance,
            'pumping_power': pumping_power,
            'friction_diagnostics': friction_diagnostics
        },
        'geometric_quantities': geometric,
        'proxy_quantities': {
            # Note: We don't compute thermal metrics yet
            # This is explicitly empty to show honesty
            'note': 'Thermal simulation not yet implemented in Stage 4',
            'label': 'NOT_COMPUTED'
        },
        'solver_info': {
            'converged': simulation_result['converged'],
            'iterations': simulation_result['iterations'],
            'solve_time_s': simulation_result['solve_time_s'],
            'friction_model': friction_diagnostics['friction_model'],
            'outer_iterations': friction_diagnostics['outer_iterations'],
            'outer_residual': friction_diagnostics['outer_residual'],
            'max_pressure_drop_pa': max_dp_pa,
            'exceeds_max_pressure_drop': exceeds_max_dp,
            'pressure_cap_feasible': pressure_cap_feasible,
        }
    }
    
    return metrics
