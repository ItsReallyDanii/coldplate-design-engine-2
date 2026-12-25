"""
Thermal boundary conditions for Stage 5.

Defines matched thermal boundary conditions for fair candidate comparison.
"""

import math
import numpy as np
from typing import Dict, Any, Optional

H_MIN_W_M2_K = 10.0
H_MAX_W_M2_K = 50000.0


def get_matched_thermal_boundary_conditions() -> Dict[str, Any]:
    """
    Get standard matched thermal boundary conditions for fair comparison.
    
    All candidates must be simulated with these BCs for valid comparison.
    
    Boundary conditions:
    - Heat source: Uniform heat flux applied to heated chip face (x=0, parallel to z-flow)
    - Coolant inlet temperature: Fixed temperature at inlet (z=0)
    - Adiabatic walls: Non-heated exterior walls assumed adiabatic
    - Outlet: Convective outflow (zero gradient for temperature at z=-1)
    
    Returns:
        Dictionary with thermal BC parameters
    """
    return {
        'heat_flux_w_m2': 1e6,  # 1 MW/m² typical for high-performance chips
        'heated_face': 'x_min',  # Heated chip face parallel to z-flow axis
        'inlet_temperature_c': 25.0,  # 25°C coolant inlet
        'ambient_temperature_c': 25.0,  # Reference temperature
        'wall_bc_type': 'adiabatic',  # Side walls adiabatic
        'bottom_bc_type': 'heat_flux',  # Heat source at chip side
        'top_bc_type': 'adiabatic',  # Opposite face adiabatic
        'outlet_bc_type': 'convective',  # Outlet convective zero-gradient
        
        # Material properties (simplified, uniform)
        'k_solid_w_m_k': 200.0,  # Aluminum thermal conductivity
        'k_fluid_w_m_k': 0.6,  # Water thermal conductivity
        'rho_fluid_kg_m3': 1000.0,  # Water density
        'cp_fluid_j_kg_k': 4180.0,  # Water specific heat
        'mu_fluid_pa_s': 0.001,  # Water viscosity
        
        # Convective heat transfer
        'use_flow_informed_h': True,  # Use Stage 4 velocity for h estimation
        'h_base_w_m2_k': 1000.0,  # Base heat transfer coefficient if flow not available
        'h_min_w_m2_k': H_MIN_W_M2_K,
        'h_max_w_m2_k': H_MAX_W_M2_K,
        
        # Label
        'bc_label': 'MATCHED_THERMAL_BC_V1',
        'description': 'Matched thermal boundary conditions for Stage 5'
    }


def _nusselt_laminar_hausen(Re: np.ndarray, Pr: float, dh_over_l: float) -> np.ndarray:
    """Hausen correlation for thermally developing laminar internal flow."""
    gz = np.maximum(Re, 0.0) * Pr * dh_over_l
    return 3.66 + (0.0668 * gz) / (1.0 + 0.04 * np.power(gz, 2.0 / 3.0))


def _nusselt_turbulent_gnielinski(Re: np.ndarray, Pr: float) -> np.ndarray:
    """Gnielinski correlation for turbulent internal flow (Re >= 4000)."""
    re_safe = np.maximum(Re, 3000.0)
    f = np.power(0.79 * np.log(re_safe) - 1.64, -2.0)
    f_8 = f / 8.0
    num = f_8 * (re_safe - 1000.0) * Pr
    den = 1.0 + 12.7 * np.sqrt(f_8) * (Pr ** (2.0 / 3.0) - 1.0)
    return num / den


def estimate_convective_coefficient_array(
    velocity_magnitude: np.ndarray,
    fluid_props: Dict[str, float],
    length_scale_m: float,
    channel_length_m: Optional[float] = None
) -> np.ndarray:
    """
    Vectorized convective heat transfer coefficient estimation across laminar,
    transitional, and turbulent regimes.

    - Laminar (Re <= 2300): Hausen developing laminar correlation
    - Transitional (2300 < Re < 4000): linear blend from laminar to turbulent
    - Turbulent (Re >= 4000): Gnielinski correlation

    Args:
        velocity_magnitude: Array of local velocity magnitudes (m/s)
        fluid_props: Fluid properties dictionary
        length_scale_m: Characteristic hydraulic diameter D_h (m)
        channel_length_m: Optional flow passage length L (m); defaults to 10 * D_h

    Returns:
        Array of convective heat transfer coefficients h (W/m²·K)
    """
    rho = fluid_props.get('rho_fluid_kg_m3', 1000.0)
    mu = fluid_props.get('mu_fluid_pa_s', 0.001)
    cp = fluid_props.get('cp_fluid_j_kg_k', 4180.0)
    k = fluid_props.get('k_fluid_w_m_k', 0.6)
    h_min = fluid_props.get('h_min_w_m2_k', H_MIN_W_M2_K)
    h_max = fluid_props.get('h_max_w_m2_k', H_MAX_W_M2_K)

    v = np.asarray(velocity_magnitude, dtype=np.float64)
    Re = rho * np.maximum(v, 0.0) * length_scale_m / mu
    Pr = mu * cp / k

    if channel_length_m is not None and channel_length_m > 0.0:
        dh_over_l = min(length_scale_m / channel_length_m, 0.5)
    else:
        dh_over_l = 0.1

    nu_lam = _nusselt_laminar_hausen(Re, Pr, dh_over_l)
    nu_turb = _nusselt_turbulent_gnielinski(Re, Pr)

    # Transitional blend values at Re = 2300 and Re = 4000
    nu_2300 = float(_nusselt_laminar_hausen(np.array([2300.0]), Pr, dh_over_l)[0])
    nu_4000 = float(_nusselt_turbulent_gnielinski(np.array([4000.0]), Pr)[0])
    gamma = np.clip((Re - 2300.0) / (4000.0 - 2300.0), 0.0, 1.0)
    nu_trans = (1.0 - gamma) * nu_2300 + gamma * max(nu_4000, nu_2300)

    Nu = np.where(
        Re <= 2300.0,
        nu_lam,
        np.where(Re >= 4000.0, np.maximum(nu_turb, nu_2300), nu_trans)
    )

    h = Nu * k / length_scale_m
    return np.clip(h, h_min, h_max)


def estimate_convective_coefficient(
    velocity_magnitude: float,
    fluid_props: Dict[str, float],
    length_scale_m: float,
    channel_length_m: Optional[float] = None
) -> float:
    """
    Estimate convective heat transfer coefficient from velocity using a
    laminar-to-turbulent Nusselt correlation (Hausen -> transitional -> Gnielinski).
    
    Args:
        velocity_magnitude: Local velocity magnitude (m/s)
        fluid_props: Fluid properties dict
        length_scale_m: Characteristic length scale D_h (m)
        channel_length_m: Optional channel length L (m)
        
    Returns:
        Convective heat transfer coefficient (W/m²·K)
    """
    h_arr = estimate_convective_coefficient_array(
        np.array([velocity_magnitude], dtype=np.float64),
        fluid_props,
        length_scale_m,
        channel_length_m=channel_length_m
    )
    return float(h_arr[0])


def verify_matched_thermal_conditions(bc1: Dict[str, Any], bc2: Dict[str, Any]) -> bool:
    """
    Verify that two candidates use matched thermal boundary conditions.
    
    Args:
        bc1: Boundary conditions dict for candidate 1
        bc2: Boundary conditions dict for candidate 2
        
    Returns:
        True if conditions match within tolerance
    """
    # Check critical parameters
    critical_params = [
        'heat_flux_w_m2',
        'inlet_temperature_c',
        'k_solid_w_m_k',
        'k_fluid_w_m_k'
    ]
    
    for param in critical_params:
        val1 = bc1.get(param)
        val2 = bc2.get(param)
        
        if val1 is None or val2 is None:
            return False
        
        # Check relative difference
        if abs(val1 - val2) / max(abs(val1), abs(val2), 1e-10) > 0.01:
            return False
    
    return True
