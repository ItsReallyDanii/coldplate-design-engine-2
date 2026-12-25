"""
Thermal boundary conditions for Stage 5.

Defines matched thermal boundary conditions for fair candidate comparison.
"""

from typing import Dict, Any, Optional, Tuple, Union
import numpy as np


def resolve_bottom_heat_flux(
    boundary_conditions: Optional[Dict[str, Any]],
    shape_2d: Tuple[int, int]
) -> np.ndarray:
    """Resolve bottom boundary heat flux into a 2D array of shape ``shape_2d`` (W/m^2).

    Accepts either:
    - ``heat_flux_map_w_m2`` (2D array-like of shape ``shape_2d``), or
    - ``heat_flux_w_m2`` (uniform scalar float/int OR 2D array-like of shape ``shape_2d``).

    Args:
        boundary_conditions: Thermal BC dictionary (or None)
        shape_2d: Expected 2D bottom surface shape ``(nx, ny)``

    Returns:
        2D float64 numpy array of shape ``shape_2d``
    """
    bc = boundary_conditions or {}
    flux_spec = bc.get('heat_flux_map_w_m2')
    if flux_spec is None:
        flux_spec = bc.get('heat_flux_w_m2', 1e6)

    arr = np.asarray(flux_spec, dtype=np.float64)
    if arr.ndim == 0:
        val = float(arr)
        if not np.isfinite(val) or val < 0.0:
            raise ValueError(f"heat_flux_w_m2 must be finite and non-negative, got {val}")
        return np.full(shape_2d, val, dtype=np.float64)

    if arr.ndim != 2:
        raise ValueError(
            f"Bottom heat flux must be a scalar or 2D array, got {arr.ndim}D array with shape {arr.shape}"
        )
    if arr.shape != tuple(shape_2d):
        raise ValueError(
            f"2D bottom heat flux shape {arr.shape} does not match bottom surface shape {tuple(shape_2d)}"
        )
    if not np.all(np.isfinite(arr)) or np.any(arr < 0.0):
        raise ValueError("2D bottom heat flux array must contain finite, non-negative values")

    return arr


def get_matched_thermal_boundary_conditions(
    heat_flux_w_m2: Union[float, np.ndarray] = 1e6,
    heat_flux_map_w_m2: Optional[np.ndarray] = None,
    inlet_temperature_c: float = 25.0,
    heatmap_suite_id: Optional[str] = None,
    heatmap_suite_hash: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Get standard matched thermal boundary conditions for fair comparison.
    
    All candidates must be simulated with these BCs for valid comparison.
    
    Boundary conditions:
    - Heat source: Uniform scalar heat flux or 2D spatially varying heat flux
      map applied to bottom surface (chip side)
    - Coolant inlet temperature: Fixed temperature at inlet
    - Adiabatic walls: Side walls assumed adiabatic
    - Outlet: Pressure outlet (zero gradient for temperature)
    
    Args:
        heat_flux_w_m2: Uniform heat flux (W/m^2) or 2D array
        heat_flux_map_w_m2: Optional explicit 2D spatially varying bottom heat flux map (W/m^2)
        inlet_temperature_c: Coolant inlet temperature (°C)
        heatmap_suite_id: Optional locked benchmark suite identifier
        heatmap_suite_hash: Optional locked benchmark suite SHA-256 hash
        
    Returns:
        Dictionary with thermal BC parameters
    """
    bc: Dict[str, Any] = {
        'heat_flux_w_m2': heat_flux_w_m2,  # 1 MW/m² typical for high-performance chips
        'inlet_temperature_c': float(inlet_temperature_c),  # 25°C coolant inlet
        'ambient_temperature_c': float(inlet_temperature_c),  # Reference temperature
        'wall_bc_type': 'adiabatic',  # Side walls adiabatic
        'bottom_bc_type': 'heat_flux',  # Heat source at bottom
        'top_bc_type': 'adiabatic',  # Top adiabatic
        'outlet_bc_type': 'convective',  # Outlet convective
        
        # Material properties (simplified, uniform)
        'k_solid_w_m_k': 200.0,  # Aluminum thermal conductivity
        'k_fluid_w_m_k': 0.6,  # Water thermal conductivity
        'rho_fluid_kg_m3': 1000.0,  # Water density
        'cp_fluid_j_kg_k': 4180.0,  # Water specific heat
        'mu_fluid_pa_s': 0.001,  # Water viscosity
        
        # Convective heat transfer
        'use_flow_informed_h': True,  # Use Stage 4 velocity for h estimation
        'h_base_w_m2_k': 1000.0,  # Base heat transfer coefficient if flow not available
        
        # Label
        'bc_label': 'MATCHED_THERMAL_BC_V1',
        'description': 'Matched thermal boundary conditions for Stage 5'
    }

    if heat_flux_map_w_m2 is not None:
        flux_arr = np.asarray(heat_flux_map_w_m2, dtype=np.float64)
        if flux_arr.ndim != 2:
            raise ValueError(
                f"heat_flux_map_w_m2 must be 2D, got {flux_arr.ndim}D with shape {flux_arr.shape}"
            )
        bc['heat_flux_map_w_m2'] = flux_arr
        bc['heat_flux_w_m2'] = float(np.mean(flux_arr))
        bc['bottom_bc_type'] = 'heat_flux_2d_map'
    elif isinstance(heat_flux_w_m2, np.ndarray) and heat_flux_w_m2.ndim == 2:
        bc['heat_flux_map_w_m2'] = np.asarray(heat_flux_w_m2, dtype=np.float64)
        bc['heat_flux_w_m2'] = float(np.mean(heat_flux_w_m2))
        bc['bottom_bc_type'] = 'heat_flux_2d_map'

    if heatmap_suite_id is not None:
        bc['heatmap_suite_id'] = heatmap_suite_id
    if heatmap_suite_hash is not None:
        bc['heatmap_suite_hash'] = heatmap_suite_hash

    return bc


def estimate_convective_coefficient(
    velocity_magnitude: float,
    fluid_props: Dict[str, float],
    length_scale_m: float
) -> float:
    """
    Estimate convective heat transfer coefficient from velocity.
    
    Uses simplified correlation: h ~ (k/L) * Re^0.8 * Pr^0.4
    where Re = ρVL/μ, Pr = μcp/k
    
    Args:
        velocity_magnitude: Local velocity magnitude (m/s)
        fluid_props: Fluid properties dict
        length_scale_m: Characteristic length scale (m)
        
    Returns:
        Convective heat transfer coefficient (W/m²·K)
    """
    rho = fluid_props.get('rho_fluid_kg_m3', 1000.0)
    mu = fluid_props.get('mu_fluid_pa_s', 0.001)
    cp = fluid_props.get('cp_fluid_j_kg_k', 4180.0)
    k = fluid_props.get('k_fluid_w_m_k', 0.6)
    
    # Reynolds number
    Re = rho * velocity_magnitude * length_scale_m / mu
    
    # Prandtl number
    Pr = mu * cp / k
    
    # Simplified Nusselt correlation (turbulent flow assumption)
    # Nu = 0.023 * Re^0.8 * Pr^0.4 (Dittus-Boelter correlation)
    if Re < 1.0:
        # Laminar/very low flow - use minimum h
        Nu = 3.66  # Fully developed laminar flow in circular tube
    else:
        Nu = 0.023 * (Re ** 0.8) * (Pr ** 0.4)
    
    # Convective coefficient
    h = Nu * k / length_scale_m
    
    # Clamp to reasonable range
    h_min = 10.0  # W/m²·K minimum
    h_max = 50000.0  # W/m²·K maximum
    h = max(h_min, min(h_max, h))
    
    return h


def verify_matched_thermal_conditions(bc1: Dict[str, Any], bc2: Dict[str, Any]) -> bool:
    """
    Verify that two candidates use matched thermal boundary conditions.
    
    Handles both scalar heat flux and 2D spatially varying bottom heat flux maps,
    as well as locked heat map suite identifiers/hashes.
    
    Args:
        bc1: Boundary conditions dict for candidate 1
        bc2: Boundary conditions dict for candidate 2
        
    Returns:
        True if conditions match within tolerance
    """
    # Check critical scalar parameters
    scalar_params = [
        'inlet_temperature_c',
        'k_solid_w_m_k',
        'k_fluid_w_m_k'
    ]
    
    for param in scalar_params:
        val1 = bc1.get(param)
        val2 = bc2.get(param)
        
        if val1 is None or val2 is None:
            return False
        
        if abs(float(val1) - float(val2)) / max(abs(float(val1)), abs(float(val2)), 1e-10) > 0.01:
            return False

    # Check heat flux (scalar or 2D map)
    map1 = bc1.get('heat_flux_map_w_m2')
    map2 = bc2.get('heat_flux_map_w_m2')
    if (map1 is None) != (map2 is None):
        return False
    if map1 is not None and map2 is not None:
        arr1 = np.asarray(map1, dtype=np.float64)
        arr2 = np.asarray(map2, dtype=np.float64)
        if arr1.shape != arr2.shape or not np.allclose(arr1, arr2, rtol=0.01, atol=1e-10):
            return False
    else:
        q1 = bc1.get('heat_flux_w_m2')
        q2 = bc2.get('heat_flux_w_m2')
        if q1 is None or q2 is None:
            return False
        arr1 = np.asarray(q1, dtype=np.float64)
        arr2 = np.asarray(q2, dtype=np.float64)
        if arr1.shape != arr2.shape or not np.allclose(arr1, arr2, rtol=0.01, atol=1e-10):
            return False

    # Check heat map suite metadata if present on either candidate
    for key in ('heatmap_suite_id', 'heatmap_suite_hash'):
        if bc1.get(key) != bc2.get(key):
            return False
    
    return True
