"""
Boundary conditions for Stage 4 flow simulation.
"""

from typing import Any, Dict, Optional

from .compare import DEFAULT_MAX_PRESSURE_DROP_PA

VALID_FRICTION_MODELS = ("laminar_darcy", "turbulent_dw", "turbulent_dw_minor")
DEFAULT_FRICTION_MODEL = "turbulent_dw"
DEFAULT_K_MINOR = 1.5


def get_matched_boundary_conditions(
    mode: str = "fixed_pressure_drop",
    target_pumping_power_w: Optional[float] = None,
    reference_pressure_drop_pa: float = 1000.0,
    outlet_pressure_pa: float = 101325.0,
    max_pressure_drop_pa: Optional[float] = DEFAULT_MAX_PRESSURE_DROP_PA,
    friction_model: str = DEFAULT_FRICTION_MODEL,
    k_minor: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Get matched boundary conditions for fair comparison across candidates.

    Supports two modes:
    - ``fixed_pressure_drop`` (legacy default): All candidates use the same
      imposed inlet/outlet pressure drop.
    - ``equal_pumping_power``: All candidates are solved to match
      ``target_pumping_power_w`` (P_pump = dP * Q).

    Supports three hydraulic friction models:
    - ``turbulent_dw`` (default): Iterative turbulent Darcy-Weisbach friction
      matching Stage 5 Petukhov-Gnielinski regimes (exact laminar for Re <= 2300).
    - ``turbulent_dw_minor``: Turbulent Darcy-Weisbach plus entrance/exit minor
      losses ``K_minor`` (default ``1.5``).
    - ``laminar_darcy``: Legacy laminar Poiseuille Darcy permeability for
      regression reproducibility.

    Args:
        mode: Boundary condition mode ('fixed_pressure_drop' or 'equal_pumping_power')
        target_pumping_power_w: Target hydraulic pumping power in Watts (required/used
            for 'equal_pumping_power' mode; defaults to 1.0 W if omitted in that mode)
        reference_pressure_drop_pa: Reference pressure drop in Pa for initial solve
        outlet_pressure_pa: Outlet reference pressure in Pa
        max_pressure_drop_pa: Maximum allowable pressure drop ceiling in Pa for
            'equal_pumping_power' mode (default: 30000.0 Pa; pass None to disable cap)
        friction_model: Friction model ('laminar_darcy', 'turbulent_dw', 'turbulent_dw_minor')
        k_minor: Optional minor-loss coefficient K_minor (defaults to 1.5 for
            'turbulent_dw_minor', 0.0 otherwise)

    Returns:
        Dictionary with matched boundary conditions
    """
    if mode not in ("fixed_pressure_drop", "equal_pumping_power"):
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

    if friction_model not in VALID_FRICTION_MODELS:
        raise ValueError(
            f"Unsupported friction_model: {friction_model!r}. "
            f"Expected one of {VALID_FRICTION_MODELS}."
        )

    if k_minor is None:
        resolved_k_minor = (
            DEFAULT_K_MINOR if friction_model == "turbulent_dw_minor" else 0.0
        )
    else:
        resolved_k_minor = float(k_minor)
        if resolved_k_minor < 0.0:
            raise ValueError(f"k_minor must be non-negative, got {resolved_k_minor}")

    bc: Dict[str, Any] = {
        "inlet_pressure_pa": outlet_pressure_pa + reference_pressure_drop_pa,
        "outlet_pressure_pa": outlet_pressure_pa,
        "pressure_drop_pa": float(reference_pressure_drop_pa),
        "reference_pressure_drop_pa": float(reference_pressure_drop_pa),
        "fluid_density_kg_m3": 1000.0,  # Water
        "fluid_viscosity_pa_s": 0.001,  # Water at 20°C
        "flow_direction": "z",  # Flow in z-direction
        "matched_conditions": True,
        "bc_mode": mode,
        "friction_model": friction_model,
        "k_minor": float(resolved_k_minor),
    }

    if mode == "equal_pumping_power":
        power_w = (
            1.0 if target_pumping_power_w is None else float(target_pumping_power_w)
        )
        if power_w <= 0:
            raise ValueError(f"target_pumping_power_w must be positive, got {power_w}")
        bc["target_pumping_power_w"] = power_w
        bc["max_pressure_drop_pa"] = validated_max_dp

    return bc


def get_equal_pumping_power_boundary_conditions(
    target_pumping_power_w: float = 1.0,
    reference_pressure_drop_pa: float = 1000.0,
    outlet_pressure_pa: float = 101325.0,
    max_pressure_drop_pa: Optional[float] = DEFAULT_MAX_PRESSURE_DROP_PA,
    friction_model: str = DEFAULT_FRICTION_MODEL,
    k_minor: Optional[float] = None,
) -> Dict[str, Any]:
    """Convenience helper for equal-pumping-power matched boundary conditions."""
    return get_matched_boundary_conditions(
        mode="equal_pumping_power",
        target_pumping_power_w=target_pumping_power_w,
        reference_pressure_drop_pa=reference_pressure_drop_pa,
        outlet_pressure_pa=outlet_pressure_pa,
        max_pressure_drop_pa=max_pressure_drop_pa,
        friction_model=friction_model,
        k_minor=k_minor,
    )
