"""
Thermal boundary conditions for Stage 5.

Defines matched thermal boundary conditions for fair candidate comparison.
"""

import math
from typing import Dict, Any, Optional, Tuple, Union
import numpy as np

H_MIN_W_M2_K = 10.0
H_MAX_W_M2_K = 50000.0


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
        flux_spec = bc.get('heat_flux_map')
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
    heated_face: str = 'x_min',
    baseplate_voxels: Optional[int] = None,
    baseplate_thickness_mm: Optional[float] = None,
    allow_fluid_on_heated_face: bool = False,
) -> Dict[str, Any]:
    """
    Get standard matched thermal boundary conditions for fair comparison.
    
    All candidates must be simulated with these BCs for valid comparison.
    
    Boundary conditions:
    - Heat source: Uniform scalar heat flux or 2D spatially varying heat flux
      map applied to heated chip face (default x=0, parallel to z-flow)
    - Coolant inlet temperature: Fixed temperature at inlet (z=0)
    - Adiabatic walls: Non-heated exterior walls assumed adiabatic
    - Outlet: Convective outflow (zero gradient for temperature at z=-1)
    
    Args:
        heat_flux_w_m2: Uniform heat flux (W/m^2) or 2D array
        heat_flux_map_w_m2: Optional explicit 2D spatially varying heat flux map (W/m^2)
        inlet_temperature_c: Coolant inlet temperature (°C)
        heatmap_suite_id: Optional locked benchmark suite identifier
        heatmap_suite_hash: Optional locked benchmark suite SHA-256 hash
        heated_face: Heated wall face ('x_min', 'x_max', 'y_min', 'y_max')
        
    Returns:
        Dictionary with thermal BC parameters
    """
    bc: Dict[str, Any] = {
        'heat_flux_w_m2': heat_flux_w_m2,  # 1 MW/m² typical for high-performance chips
        'heated_face': heated_face,  # Heated chip face parallel to z-flow axis
        'inlet_temperature_c': float(inlet_temperature_c),  # 25°C coolant inlet
        'ambient_temperature_c': float(inlet_temperature_c),  # Reference temperature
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

        # Heated-face baseplate guard
        'allow_fluid_on_heated_face': bool(allow_fluid_on_heated_face),
        
        # Label
        'bc_label': 'MATCHED_THERMAL_BC_V1',
        'description': 'Matched thermal boundary conditions for Stage 5'
    }

    if baseplate_voxels is not None:
        bc['baseplate_voxels'] = int(baseplate_voxels)
    if baseplate_thickness_mm is not None:
        bc['baseplate_thickness_mm'] = float(baseplate_thickness_mm)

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
        if isinstance(val1, (bool, np.bool_)) or isinstance(val2, (bool, np.bool_)):
            return False
        try:
            f1 = float(val1)
            f2 = float(val2)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(f1) and math.isfinite(f2)):
            return False
        rel_diff = abs(f1 - f2) / max(abs(f1), abs(f2), 1e-10)
        if not (math.isfinite(rel_diff) and rel_diff <= 0.01):
            return False

    # Check heat flux (scalar or 2D map)
    map1 = bc1.get('heat_flux_map_w_m2')
    if map1 is None:
        map1 = bc1.get('heat_flux_map')
    map2 = bc2.get('heat_flux_map_w_m2')
    if map2 is None:
        map2 = bc2.get('heat_flux_map')
    if (map1 is None) != (map2 is None):
        return False
    if map1 is not None and map2 is not None:
        arr1 = np.asarray(map1, dtype=np.float64)
        arr2 = np.asarray(map2, dtype=np.float64)
        if (
            arr1.shape != arr2.shape
            or not (np.all(np.isfinite(arr1)) and np.all(np.isfinite(arr2)))
            or not np.allclose(arr1, arr2, rtol=0.01, atol=1e-10)
        ):
            return False
    else:
        q1 = bc1.get('heat_flux_w_m2')
        q2 = bc2.get('heat_flux_w_m2')
        if q1 is None or q2 is None:
            return False
        arr1 = np.asarray(q1, dtype=np.float64)
        arr2 = np.asarray(q2, dtype=np.float64)
        if (
            arr1.shape != arr2.shape
            or not (np.all(np.isfinite(arr1)) and np.all(np.isfinite(arr2)))
            or not np.allclose(arr1, arr2, rtol=0.01, atol=1e-10)
        ):
            return False

    # Check heat map suite metadata if present on either candidate
    for key in ('heatmap_suite_id', 'heatmap_suite_hash'):
        if bc1.get(key) != bc2.get(key):
            return False

    # Check heated-face baseplate and legacy opt-in settings
    if bc1.get('heated_face', 'x_min') != bc2.get('heated_face', 'x_min'):
        return False
    if bool(bc1.get('allow_fluid_on_heated_face', False)) != bool(bc2.get('allow_fluid_on_heated_face', False)):
        return False
    if bc1.get('baseplate_voxels') != bc2.get('baseplate_voxels'):
        return False
    bp_mm1 = bc1.get('baseplate_thickness_mm')
    bp_mm2 = bc2.get('baseplate_thickness_mm')
    if (bp_mm1 is None) != (bp_mm2 is None):
        return False
    if bp_mm1 is not None and bp_mm2 is not None:
        try:
            f1 = float(bp_mm1)
            f2 = float(bp_mm2)
        except (TypeError, ValueError):
            return False
        if not (math.isfinite(f1) and math.isfinite(f2)) or not math.isclose(f1, f2, rel_tol=0.01, abs_tol=1e-10):
            return False
    
    return True
