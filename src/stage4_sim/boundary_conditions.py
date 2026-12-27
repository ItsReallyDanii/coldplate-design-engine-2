"""
Boundary conditions for Stage 4 flow simulation.
"""

import numpy as np
from typing import Dict, Any, Tuple, Optional

from .compare import DEFAULT_MAX_PRESSURE_DROP_PA


def apply_pressure_boundary_conditions(
    shape: Tuple[int, int, int],
    inlet_pressure_pa: float = 101325.0 + 1000.0,  # 1 kPa above ambient
    outlet_pressure_pa: float = 101325.0  # Ambient
) -> Dict[str, Any]:
    """
    Setup pressure boundary conditions for flow simulation.
    
    Uses Dirichlet boundary conditions:
    - Inlet (z=0): Fixed pressure at inlet_pressure_pa
    - Outlet (z=-1): Fixed pressure at outlet_pressure_pa
    - Walls (x, y boundaries): Zero gradient (Neumann)
    
    Args:
        shape: Grid dimensions (nx, ny, nz)
        inlet_pressure_pa: Inlet pressure in Pa
        outlet_pressure_pa: Outlet pressure in Pa
        
    Returns:
        Dictionary with boundary condition information
    """
    return {
        'inlet_pressure_pa': inlet_pressure_pa,
        'outlet_pressure_pa': outlet_pressure_pa,
        'pressure_drop_pa': inlet_pressure_pa - outlet_pressure_pa,
        'bc_type': 'dirichlet_inlet_outlet',
        'wall_bc': 'zero_gradient'
    }


def get_matched_boundary_conditions(
    mode: str = 'fixed_pressure_drop',
    target_pumping_power_w: Optional[float] = None,
    reference_pressure_drop_pa: float = 1000.0,
    outlet_pressure_pa: float = 101325.0,
    max_pressure_drop_pa: Optional[float] = DEFAULT_MAX_PRESSURE_DROP_PA,
) -> Dict[str, Any]:
    """
    Get matched boundary conditions for fair comparison across candidates.

    Supports two modes:
    - ``fixed_pressure_drop`` (legacy default): All candidates use the same
      imposed inlet/outlet pressure drop.
    - ``equal_pumping_power``: All candidates are solved at the reference
      pressure drop and linearly scaled to match ``target_pumping_power_w``
      (P_pump = dP * Q).

    Args:
        mode: Boundary condition mode ('fixed_pressure_drop' or 'equal_pumping_power')
        target_pumping_power_w: Target hydraulic pumping power in Watts (required/used
            for 'equal_pumping_power' mode; defaults to 1.0 W if omitted in that mode)
        reference_pressure_drop_pa: Reference pressure drop in Pa for linear solve
        outlet_pressure_pa: Outlet reference pressure in Pa
        max_pressure_drop_pa: Maximum allowable pressure drop ceiling in Pa for
            'equal_pumping_power' mode (default: 30000.0 Pa; pass None to disable cap)

    Returns:
        Dictionary with matched boundary conditions
    """
    if mode not in ('fixed_pressure_drop', 'equal_pumping_power'):
        raise ValueError(
            f"Unsupported boundary condition mode: {mode!r}. "
            "Expected 'fixed_pressure_drop' or 'equal_pumping_power'."
        )

    if reference_pressure_drop_pa <= 0:
        raise ValueError(
            f"reference_pressure_drop_pa must be positive, got {reference_pressure_drop_pa}"
        )

    validated_max_dp: Optional[float] = None
    if max_pressure_drop_pa is not None:
        validated_max_dp = float(max_pressure_drop_pa)
        if validated_max_dp <= 0:
            raise ValueError(
                f"max_pressure_drop_pa must be positive, got {validated_max_dp}"
            )

    bc: Dict[str, Any] = {
        'inlet_pressure_pa': outlet_pressure_pa + reference_pressure_drop_pa,
        'outlet_pressure_pa': outlet_pressure_pa,
        'pressure_drop_pa': float(reference_pressure_drop_pa),
        'reference_pressure_drop_pa': float(reference_pressure_drop_pa),
        'fluid_density_kg_m3': 1000.0,  # Water
        'fluid_viscosity_pa_s': 0.001,  # Water at 20°C
        'flow_direction': 'z',  # Flow in z-direction
        'matched_conditions': True,
        'bc_mode': mode,
    }

    if mode == 'equal_pumping_power':
        power_w = 1.0 if target_pumping_power_w is None else float(target_pumping_power_w)
        if power_w <= 0:
            raise ValueError(
                f"target_pumping_power_w must be positive, got {power_w}"
            )
        bc['target_pumping_power_w'] = power_w
        bc['max_pressure_drop_pa'] = validated_max_dp

    return bc


def get_equal_pumping_power_boundary_conditions(
    target_pumping_power_w: float = 1.0,
    reference_pressure_drop_pa: float = 1000.0,
    outlet_pressure_pa: float = 101325.0,
    max_pressure_drop_pa: Optional[float] = DEFAULT_MAX_PRESSURE_DROP_PA,
) -> Dict[str, Any]:
    """Convenience helper for equal-pumping-power matched boundary conditions."""
    return get_matched_boundary_conditions(
        mode='equal_pumping_power',
        target_pumping_power_w=target_pumping_power_w,
        reference_pressure_drop_pa=reference_pressure_drop_pa,
        outlet_pressure_pa=outlet_pressure_pa,
        max_pressure_drop_pa=max_pressure_drop_pa,
    )
