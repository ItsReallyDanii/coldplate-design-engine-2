"""
Grid setup for Stage 4 voxel-based flow simulation.
"""

import numpy as np
from typing import Dict, Any, Tuple, Optional, Union

RE_LAMINAR_MAX = 2300.0
RE_TURBULENT_MIN = 4000.0
DEFAULT_POISEUILLE_NUMBER = 64.0
DEFAULT_SERPENTINE_K_BEND = 2.0
VALID_AREA_METHODS = ("voxel", "marching_cubes", "smooth", "cauchy_crofton")


def _validate_poiseuille_number(poiseuille_number: float) -> float:
    """Validate that a Darcy Poiseuille number is positive and finite."""
    po = float(poiseuille_number)
    if not np.isfinite(po) or po <= 0.0:
        raise ValueError(
            f"poiseuille_number must be positive and finite, got {poiseuille_number}"
        )
    return po


def compute_shah_london_poiseuille_number(aspect_ratio: float) -> float:
    """
    Compute rectangular-duct Darcy Poiseuille number ``Po = f_Darcy * Re``
    using the Shah & London (1978) polynomial correlation:

        Po(alpha) = 96 * (1 - 1.3553*alpha + 1.9467*alpha^2
                          - 1.7012*alpha^3 + 0.9564*alpha^4 - 0.2537*alpha^5)

    where ``alpha = min(AR, 1 / AR)`` is the minor-to-major aspect ratio in
    ``(0, 1]`` (with ``alpha = 0`` for parallel plates as ``AR -> inf``).

    Args:
        aspect_ratio: Positive channel cross-section aspect ratio (H/W or W/H)

    Returns:
        Darcy Poiseuille number ``f_Darcy * Re``
    """
    ar = float(aspect_ratio)
    if np.isnan(ar) or ar <= 0.0:
        raise ValueError(f"aspect_ratio must be positive, got {aspect_ratio}")
    alpha = 0.0 if np.isinf(ar) else min(ar, 1.0 / ar)
    return float(
        96.0
        * (
            1.0
            - 1.3553 * alpha
            + 1.9467 * (alpha ** 2)
            - 1.7012 * (alpha ** 3)
            + 0.9564 * (alpha ** 4)
            - 0.2537 * (alpha ** 5)
        )
    )


def _mean_contiguous_run_length(mask_1d: np.ndarray) -> Optional[float]:
    """Return mean length of contiguous True runs in a 1D boolean array."""
    arr = np.asarray(mask_1d, dtype=bool)
    if not np.any(arr):
        return None
    padded = np.concatenate(([False], arr, [False]))
    diffs = np.diff(padded.astype(np.int8))
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0]
    lengths = ends - starts
    if lengths.size == 0:
        return None
    return float(np.mean(lengths))


def _estimate_straight_channel_aspect_ratio(
    fluid_mask: np.ndarray,
    metadata: Optional[Dict[str, Any]] = None,
) -> Optional[float]:
    """Estimate rectangular channel aspect ratio from metadata or mid-plane cross-section."""
    meta = metadata or {}
    if meta.get("aspect_ratio") is not None:
        ar = float(meta["aspect_ratio"])
        if ar > 0.0 and not np.isnan(ar):
            return ar

    if fluid_mask.ndim != 3 or not np.any(fluid_mask):
        return None

    cross = fluid_mask[:, :, fluid_mask.shape[2] // 2]
    if not np.any(cross):
        cross = np.any(fluid_mask, axis=2)

    orientation = str(meta.get("orientation", "vertical") or "vertical").strip().lower()
    if orientation == "horizontal":
        row_has_fluid = np.any(cross, axis=1)
        h_vox = _mean_contiguous_run_length(row_has_fluid)
        w_vox = (
            float(np.mean(np.sum(cross[row_has_fluid, :], axis=1)))
            if np.any(row_has_fluid)
            else None
        )
    else:
        col_has_fluid = np.any(cross, axis=0)
        w_vox = _mean_contiguous_run_length(col_has_fluid)
        h_vox = (
            float(np.mean(np.sum(cross[:, col_has_fluid], axis=0)))
            if np.any(col_has_fluid)
            else None
        )

    if h_vox is None or w_vox is None or h_vox <= 0.0 or w_vox <= 0.0:
        return None
    return float(max(h_vox, w_vox) / min(h_vox, w_vox))


def _estimate_serpentine_channel_geometry(
    fluid_mask: np.ndarray,
    metadata: Optional[Dict[str, Any]] = None,
    voxel_size_mm: Optional[float] = None,
) -> Dict[str, Any]:
    """Estimate rectangular serpentine channel aspect ratio, U-turn count, and path length."""
    meta = metadata or {}
    h_vox: Optional[float] = None
    w_vox: Optional[float] = None

    if fluid_mask.ndim == 3 and np.any(fluid_mask):
        # Channel height along axis 0 (extrusion / heated-wall normal axis)
        xy_has_fluid = np.any(fluid_mask, axis=0)
        if np.any(xy_has_fluid):
            h_vox = float(np.mean(np.sum(fluid_mask, axis=0)[xy_has_fluid]))

    eff_w = meta.get("effective_channel_width_px")
    if eff_w is None:
        eff_w = meta.get("channel_width_px")
    if eff_w is not None and float(eff_w) > 0.0:
        w_vox = float(eff_w)
    elif fluid_mask.ndim == 3 and np.any(fluid_mask):
        # Estimate pass width along flow axis (axis 2) at mid-y
        mid_z = fluid_mask.shape[0] // 2
        mid_y = fluid_mask.shape[1] // 2
        w_vox = _mean_contiguous_run_length(fluid_mask[mid_z, mid_y, :])

    aspect_ratio: Optional[float] = None
    if meta.get("aspect_ratio") is not None:
        ar_val = float(meta["aspect_ratio"])
        if ar_val > 0.0 and not np.isnan(ar_val):
            aspect_ratio = ar_val
    elif h_vox is not None and w_vox is not None and h_vox > 0.0 and w_vox > 0.0:
        aspect_ratio = float(max(h_vox, w_vox) / min(h_vox, w_vox))

    raw_u_turns = meta.get("num_u_turns")
    if raw_u_turns is not None:
        num_u_turns = max(0, int(raw_u_turns))
    elif meta.get("num_passes") is not None:
        num_u_turns = max(0, int(meta["num_passes"]) - 1)
    else:
        num_u_turns = 0

    k_bend = float(meta.get("k_bend", DEFAULT_SERPENTINE_K_BEND))
    k_minor = max(0.0, float(num_u_turns) * k_bend)

    effective_flow_length_m: Optional[float] = None
    if (
        voxel_size_mm is not None
        and fluid_mask.ndim == 3
        and h_vox is not None
        and w_vox is not None
        and h_vox > 0.0
        and w_vox > 0.0
    ):
        dx = float(voxel_size_mm) / 1000.0
        n_fluid = float(np.sum(fluid_mask))
        if n_fluid > 0.0:
            # L_path = V_fluid / A_channel = (n_fluid * dx^3) / (h_vox * w_vox * dx^2)
            effective_flow_length_m = float((n_fluid / (h_vox * w_vox)) * dx)

    return {
        "aspect_ratio": aspect_ratio,
        "h_vox": h_vox,
        "w_vox": w_vox,
        "num_u_turns": num_u_turns,
        "k_bend": k_bend,
        "k_minor": k_minor,
        "effective_flow_length_m": effective_flow_length_m,
    }


def _extract_pin_fin_geometry(
    fluid_mask: np.ndarray,
    metadata: Optional[Dict[str, Any]] = None,
    voxel_size_mm: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Extract inline cylinder-bank geometry parameters for Jakob drag correlation."""
    meta = metadata or {}
    pin_d_px = meta.get("pin_diameter_px")
    nx_pins = meta.get("nx_pins")
    ny_pins = meta.get("ny_pins")
    if pin_d_px is None or nx_pins is None or ny_pins is None:
        return None

    pin_d_px_f = float(pin_d_px)
    nx_pins_i = int(nx_pins)
    ny_pins_i = int(ny_pins)
    if pin_d_px_f <= 0.0 or nx_pins_i <= 0 or ny_pins_i <= 0:
        return None
    if fluid_mask.ndim != 3 or voxel_size_mm is None or float(voxel_size_mm) <= 0.0:
        return None

    dx = float(voxel_size_mm) / 1000.0
    # Height along axis 0 (active fluid height, accounting for any solid baseplate)
    active_x_slices = int(np.sum(np.any(fluid_mask, axis=(1, 2))))
    if active_x_slices <= 0:
        active_x_slices = fluid_mask.shape[0]
    height_m = float(active_x_slices) * dx
    width_m = float(fluid_mask.shape[1]) * dx
    length_m = float(fluid_mask.shape[2]) * dx

    pin_diameter_m = pin_d_px_f * dx
    s_t_m = width_m / float(ny_pins_i + 1)
    s_l_m = length_m / float(nx_pins_i + 1)
    x_t = s_t_m / pin_diameter_m
    x_l = s_l_m / pin_diameter_m

    return {
        "pin_diameter_px": pin_d_px_f,
        "pin_diameter_m": pin_diameter_m,
        "nx_pins": nx_pins_i,
        "ny_pins": ny_pins_i,
        "n_rows": nx_pins_i,
        "s_t_m": s_t_m,
        "s_l_m": s_l_m,
        "x_t": x_t,
        "x_l": x_l,
        "height_m": height_m,
        "width_m": width_m,
        "length_m": length_m,
        "frontal_area_m2": height_m * width_m,
    }


def compute_pin_fin_jakob_friction_factor(
    re_d: float,
    x_t: float,
    x_l: float,
) -> float:
    """Compute Jakob (1938) inline cylinder-bank friction factor f'.

    Correlation:
        f' = [0.044 + 0.08 * X_L / (X_T - 1)^(0.43 + 1.13 / X_L)] * Re_D^(-0.15)
    """
    re_safe = max(float(re_d), 1e-6)
    x_t_eff = max(float(x_t), 1.05)
    x_l_eff = max(float(x_l), 1.05)
    exponent = 0.43 + 1.13 / x_l_eff
    c_geom = 0.044 + (0.08 * x_l_eff) / ((x_t_eff - 1.0) ** exponent)
    return float(c_geom * (re_safe ** -0.15))


def compute_pin_fin_jakob_pressure_drop(
    flow_rate_m3_s: float,
    pin_fin_geometry: Dict[str, Any],
    rho: float,
    mu: float,
) -> float:
    """Compute inline pin-fin bank pressure drop via Jakob (1938) correlation.

        dP = 2 * N_L * f' * rho * V_max^2

    where V_max = V_approach * X_T / (X_T - 1) and Re_D = rho * V_max * D / mu.
    """
    q = float(flow_rate_m3_s)
    if q <= 0.0:
        return 0.0

    a_front = float(pin_fin_geometry["frontal_area_m2"])
    if a_front <= 0.0:
        return 0.0

    x_t = max(float(pin_fin_geometry["x_t"]), 1.05)
    x_l = max(float(pin_fin_geometry["x_l"]), 1.05)
    n_rows = int(pin_fin_geometry["n_rows"])
    pin_d_m = float(pin_fin_geometry["pin_diameter_m"])

    v_approach = q / a_front
    v_max = v_approach * x_t / (x_t - 1.0)
    re_d = (float(rho) * v_max * pin_d_m) / float(mu)
    f_prime = compute_pin_fin_jakob_friction_factor(re_d, x_t, x_l)
    return float(2.0 * n_rows * f_prime * float(rho) * (v_max ** 2))


def infer_geometry_calibration(
    fluid_mask: np.ndarray,
    geometry_metadata: Optional[Dict[str, Any]] = None,
    return_details: bool = False,
    voxel_size_mm: Optional[float] = None,
) -> Union[Tuple[str, float], Dict[str, Any]]:
    """
    Infer geometry-aware hydraulic calibration from Stage 3 metadata.

    By default (``return_details=False``), returns ``(area_method, poiseuille_number)``
    for backward compatibility. When ``return_details=True``, returns a dictionary
    containing ``area_method``, ``poiseuille_number``, ``k_minor``, ``drag_model``,
    ``is_extruded_2d``, ``effective_flow_length_m``, ``pin_fin_geometry``, and
    ``geom_type``.

    - TPMS families (gyroid/diamond/primitive) use ``area_method='marching_cubes'``
      and ``poiseuille_number=64.0``.
    - Pin-fin arrays (``3d_pin_fin``) use ``area_method='marching_cubes'`` with a
      2D ``pi/4`` extruded-cylinder perimeter factor and Jakob inline cylinder-bank
      drag when pin geometry parameters are present.
    - Straight rectangular channels use ``area_method='voxel'`` and Shah-London
      ``Po(AR)`` derived from channel aspect ratio.
    - Serpentine rectangular channels (``3d_serpentine_channel``) use
      ``area_method='voxel'``, Shah-London ``Po(AR)``, and U-turn bend minor loss
      ``k_minor = num_u_turns * K_bend``.
    - Other or unspecified geometries retain backward-compatible defaults
      (``area_method='voxel'``, ``poiseuille_number=64.0``, ``k_minor=0.0``).
    """
    details: Dict[str, Any] = {
        "area_method": "voxel",
        "poiseuille_number": DEFAULT_POISEUILLE_NUMBER,
        "k_minor": 0.0,
        "drag_model": "darcy_weisbach",
        "is_extruded_2d": False,
        "effective_flow_length_m": None,
        "pin_fin_geometry": None,
        "geom_type": "",
    }

    if not isinstance(geometry_metadata, dict):
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    meta = (
        geometry_metadata["metadata"]
        if isinstance(geometry_metadata.get("metadata"), dict)
        else geometry_metadata
    )
    geom_type = str(
        meta.get("type")
        or meta.get("geometry_type")
        or meta.get("family")
        or ""
    ).strip().lower()
    details["geom_type"] = geom_type

    if "pin_fin" in geom_type or "pinfin" in geom_type:
        details["area_method"] = "marching_cubes"
        details["poiseuille_number"] = DEFAULT_POISEUILLE_NUMBER
        details["is_extruded_2d"] = True
        pin_geom = _extract_pin_fin_geometry(fluid_mask, meta, voxel_size_mm=voxel_size_mm)
        if pin_geom is not None:
            details["drag_model"] = "pin_fin_jakob"
            details["pin_fin_geometry"] = pin_geom
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    if any(tok in geom_type for tok in ("tpms", "gyroid", "diamond", "primitive")):
        details["area_method"] = "marching_cubes"
        details["poiseuille_number"] = DEFAULT_POISEUILLE_NUMBER
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    if "serpentine" in geom_type:
        serp = _estimate_serpentine_channel_geometry(
            fluid_mask, meta, voxel_size_mm=voxel_size_mm
        )
        ar = serp["aspect_ratio"]
        po = (
            compute_shah_london_poiseuille_number(ar)
            if ar is not None
            else DEFAULT_POISEUILLE_NUMBER
        )
        details["area_method"] = "voxel"
        details["poiseuille_number"] = po
        details["k_minor"] = float(serp["k_minor"])
        details["effective_flow_length_m"] = serp["effective_flow_length_m"]
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    if "straight" in geom_type:
        ar = _estimate_straight_channel_aspect_ratio(fluid_mask, meta)
        po = (
            compute_shah_london_poiseuille_number(ar)
            if ar is not None
            else DEFAULT_POISEUILLE_NUMBER
        )
        details["area_method"] = "voxel"
        details["poiseuille_number"] = po
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    if meta.get("aspect_ratio") is not None:
        details["poiseuille_number"] = compute_shah_london_poiseuille_number(
            float(meta["aspect_ratio"])
        )
        return details if return_details else (details["area_method"], details["poiseuille_number"])

    return details if return_details else (details["area_method"], details["poiseuille_number"])


def compute_darcy_friction_factor(
    reynolds: Union[float, np.ndarray],
    poiseuille_number: float = DEFAULT_POISEUILLE_NUMBER,
) -> Union[float, np.ndarray]:
    """
    Compute Darcy friction factor f(Re) across laminar, transitional, and turbulent regimes.

    Matches the regime thresholds and Petukhov friction law used by Stage 5
    Gnielinski convection (``stage5_thermal.boundary_conditions``):
    - Laminar (``Re <= 2300``): ``f_lam = Po / Re``
    - Turbulent (``Re >= 4000``): Petukhov ``f_turb = (0.79 * ln(Re) - 1.64)^(-2)``
    - Transitional (``2300 < Re < 4000``): smooth linear blend between
      ``f_lam(2300)`` and ``f_turb(4000)`` preserving C0 continuity for any ``Po > 0``.

    Args:
        reynolds: Scalar or numpy array of Reynolds numbers (non-negative)
        poiseuille_number: Laminar Darcy Poiseuille number ``f * Re`` (default 64.0)

    Returns:
        Scalar float or numpy float64 array of Darcy friction factors
    """
    po = _validate_poiseuille_number(poiseuille_number)
    is_scalar = np.ndim(reynolds) == 0
    re_arr = np.asarray(reynolds, dtype=np.float64)
    re_pos = np.maximum(re_arr, 1e-12)

    f_lam = po / re_pos
    re_turb_safe = np.maximum(re_pos, 3000.0)
    f_turb = np.power(0.79 * np.log(re_turb_safe) - 1.64, -2.0)

    f_2300 = po / RE_LAMINAR_MAX
    f_4000 = float((0.79 * np.log(RE_TURBULENT_MIN) - 1.64) ** (-2.0))
    gamma = np.clip(
        (re_pos - RE_LAMINAR_MAX) / (RE_TURBULENT_MIN - RE_LAMINAR_MAX),
        0.0,
        1.0,
    )
    f_trans = (1.0 - gamma) * f_2300 + gamma * f_4000

    f_eff = np.where(
        re_arr <= RE_LAMINAR_MAX,
        f_lam,
        np.where(re_arr >= RE_TURBULENT_MIN, f_turb, f_trans),
    )

    if is_scalar:
        return float(f_eff)
    return f_eff


def compute_friction_factor_ratio(
    reynolds: Union[float, np.ndarray],
    poiseuille_number: float = DEFAULT_POISEUILLE_NUMBER,
) -> Union[float, np.ndarray]:
    """
    Compute effective-to-laminar Darcy friction factor ratio ``f_eff / f_lam``.

    Returns exactly ``1.0`` for ``Re <= 2300`` (including ``Re == 0``) to
    preserve exact laminar Poiseuille behavior, and ``f_eff(Re) * Re / Po``
    for ``Re > 2300``.

    Args:
        reynolds: Scalar or numpy array of Reynolds numbers
        poiseuille_number: Laminar Darcy Poiseuille number ``f * Re`` (default 64.0)

    Returns:
        Scalar float or numpy float64 array of ``f_eff / f_lam``
    """
    po = _validate_poiseuille_number(poiseuille_number)
    is_scalar = np.ndim(reynolds) == 0
    re_arr = np.asarray(reynolds, dtype=np.float64)
    f_eff = compute_darcy_friction_factor(re_arr, poiseuille_number=po)
    ratio = np.where(
        re_arr <= RE_LAMINAR_MAX,
        1.0,
        f_eff * np.maximum(re_arr, 0.0) / po,
    )
    if is_scalar:
        return float(ratio)
    return ratio


def classify_flow_regime(reynolds: float) -> str:
    """Classify flow regime from Reynolds number matching Stage 4/5 thresholds."""
    re_val = float(reynolds)
    if re_val <= RE_LAMINAR_MAX:
        return "laminar"
    if re_val < RE_TURBULENT_MIN:
        return "transitional"
    return "turbulent"


def summarize_flow_regime(
    re_mean: float,
    re_p95: float,
    re_max: float,
) -> Dict[str, Any]:
    """Summarize bulk/peak flow regimes and localized transition from Reynolds stats."""
    re_mean_val = float(re_mean)
    re_p95_val = float(re_p95)
    re_max_val = float(re_max)
    bulk_flow_regime = classify_flow_regime(re_mean_val)
    peak_flow_regime = classify_flow_regime(re_max_val)
    localized_transition = bool(
        re_mean_val <= RE_LAMINAR_MAX
        and (re_p95_val > RE_LAMINAR_MAX or re_max_val > RE_LAMINAR_MAX)
    )
    return {
        "flow_regime": bulk_flow_regime,
        "bulk_flow_regime": bulk_flow_regime,
        "peak_flow_regime": peak_flow_regime,
        "localized_transition": localized_transition,
    }


def compute_reynolds_diagnostics(
    velocity: Dict[str, np.ndarray],
    fluid_mask: np.ndarray,
    d_h: float,
    rho: float,
    mu: float,
) -> Dict[str, Any]:
    """
    Compute fluid-voxel Reynolds numbers, summary statistics, and flow-regime summary.

    Args:
        velocity: Dictionary with 'vx', 'vy', 'vz' 3D velocity arrays (m/s)
        fluid_mask: Boolean mask (True=fluid, False=solid)
        d_h: Hydraulic diameter (m)
        rho: Fluid density (kg/m^3)
        mu: Dynamic viscosity (Pa*s)

    Returns:
        Dictionary containing:
        - ``re_fluid``: 1D float64 numpy array of fluid-voxel Reynolds numbers
          (empty when ``fluid_mask`` has no fluid voxels)
        - ``re_mean``, ``re_p95``, ``re_max``: scalar float statistics (0.0 if no fluid)
        - ``flow_regime``, ``bulk_flow_regime``, ``peak_flow_regime``,
          ``localized_transition``
    """
    mask = np.asarray(fluid_mask, dtype=bool)
    if np.any(mask):
        vx_f = velocity["vx"][mask]
        vy_f = velocity["vy"][mask]
        vz_f = velocity["vz"][mask]
        v_mag_f = np.sqrt(vx_f * vx_f + vy_f * vy_f + vz_f * vz_f)
        re_fluid = (float(rho) * v_mag_f * float(d_h)) / float(mu)
        re_mean = float(np.mean(re_fluid))
        re_p95 = float(np.percentile(re_fluid, 95))
        re_max = float(np.max(re_fluid))
    else:
        re_fluid = np.empty(0, dtype=np.float64)
        re_mean = 0.0
        re_p95 = 0.0
        re_max = 0.0

    regime_summary = summarize_flow_regime(re_mean, re_p95, re_max)
    return {
        "re_fluid": re_fluid,
        "re_mean": re_mean,
        "re_p95": re_p95,
        "re_max": re_max,
        **regime_summary,
    }


def compute_effective_turbulent_permeability(
    k_lam: Union[float, np.ndarray],
    reynolds: Union[float, np.ndarray],
    d_h: float,
    channel_length_m: float,
    k_minor: float = 0.0,
    poiseuille_number: float = DEFAULT_POISEUILLE_NUMBER,
) -> Union[float, np.ndarray]:
    """
    Compute effective turbulent Darcy permeability with optional minor losses:

        k_eff = k_lam / ((f_eff / f_lam) * (1 + K_minor * D_h / (f_eff * L)))

    Algebraically equivalent (and division-by-zero safe at Re = 0) to:

        k_eff = k_lam / ((f_eff / f_lam) + K_minor * D_h * Re / (Po * L))

    When ``Re <= 2300`` and ``k_minor == 0.0``, returns ``k_lam`` identically.

    Args:
        k_lam: Laminar Poiseuille permeability ``2 * D_h^2 / Po`` (m^2)
        reynolds: Local or bulk Reynolds number(s)
        d_h: Hydraulic diameter D_h (m)
        channel_length_m: Flow passage length L (m)
        k_minor: Sum of entrance/exit/bend minor loss coefficients K_minor (>= 0)
        poiseuille_number: Laminar Darcy Poiseuille number ``f * Re`` (default 64.0)

    Returns:
        Effective permeability k_eff (m^2)
    """
    if k_minor < 0.0:
        raise ValueError(f"k_minor must be non-negative, got {k_minor}")
    po = _validate_poiseuille_number(poiseuille_number)
    is_scalar = np.ndim(reynolds) == 0 and np.ndim(k_lam) == 0
    re_arr = np.maximum(np.asarray(reynolds, dtype=np.float64), 0.0)
    k_lam_arr = np.asarray(k_lam, dtype=np.float64)

    ratio = compute_friction_factor_ratio(re_arr, poiseuille_number=po)
    if k_minor > 0.0 and channel_length_m > 0.0 and d_h > 0.0:
        # (f_eff / f_lam) * (1 + K_minor * D_h / (f_eff * L))
        # = (f_eff / f_lam) + K_minor * D_h * Re / (Po * L)
        total_ratio = ratio + (float(k_minor) * float(d_h) * re_arr) / (po * float(channel_length_m))
    else:
        total_ratio = ratio

    k_eff = k_lam_arr / np.maximum(total_ratio, 1.0)
    if is_scalar:
        return float(k_eff)
    return k_eff


def _compute_smooth_interior_wetted_area(
    fluid_mask: np.ndarray,
    dx: float,
    n_interior_faces: int,
    spacing_m: Optional[Tuple[float, float, float]] = None,
    raw_voxel_area_m2: Optional[float] = None,
    is_extruded_2d: Optional[bool] = None,
) -> float:
    """
    Compute smooth interior wetted area.

    - For 2D-extruded curved geometries (such as ``3d_pin_fin`` cylinders extruded
      along axis 0), applies the exact 2D Cauchy-Crofton ``pi/4`` perimeter factor
      (ratio of true circular perimeter ``pi*D`` to Manhattan voxel perimeter ``4*D``)
      instead of Gaussian erosion or the 3D ``2/3`` fallback.
    - For 3D curved surfaces (such as TPMS gyroid/diamond/primitive), runs marching
      cubes on a lightly smoothed indicator field, falling back to the isotropic
      ``2/3`` 3D Cauchy-Crofton estimate when marching cubes cannot extract a mesh.
    """
    if n_interior_faces <= 0:
        return 0.0

    sx, sy, sz = spacing_m if spacing_m is not None else (dx, dx, dx)
    voxel_area = (
        float(raw_voxel_area_m2)
        if raw_voxel_area_m2 is not None
        else float(n_interior_faces) * (dx ** 2)
    )
    if is_extruded_2d is True:
        return float((np.pi / 4.0) * voxel_area)

    fallback_area = (2.0 / 3.0) * voxel_area
    if fluid_mask.ndim != 3 or min(fluid_mask.shape) < 2:
        return fallback_area

    if is_extruded_2d is None:
        # Detect 2D-extruded geometry along axis 0 (identical cross-sections across z)
        if not np.any(fluid_mask[:-1, :, :] != fluid_mask[1:, :, :]):
            return float((np.pi / 4.0) * voxel_area)

    try:
        from scipy.ndimage import gaussian_filter
        from skimage.measure import marching_cubes, mesh_surface_area

        if spacing_m is None:
            sigma: Union[float, Tuple[float, float, float]] = 0.75
        else:
            # Keep physical smoothing scale invariant across coarse/fine refinements
            sigma_m = 0.00025
            sigma = (sigma_m / sx, sigma_m / sy, sigma_m / sz)

        smooth_field = gaussian_filter(fluid_mask.astype(np.float32), sigma=sigma)
        if float(np.min(smooth_field)) >= 0.5 or float(np.max(smooth_field)) <= 0.5:
            return fallback_area

        verts, faces, _, _ = marching_cubes(
            smooth_field,
            level=0.5,
            spacing=(sx, sy, sz),
        )
        if len(verts) == 0 or len(faces) == 0:
            return fallback_area

        area = float(mesh_surface_area(verts, faces))
        if not np.isfinite(area) or area <= 0.0:
            return fallback_area
        return area
    except (ValueError, RuntimeError, ImportError):
        return fallback_area


def _count_interior_solid_fluid_faces(fluid_mask: np.ndarray) -> int:
    """Count 6-connected interior solid-fluid voxel faces."""
    mask = np.asarray(fluid_mask, dtype=bool)
    faces_x = int(np.sum(mask[:-1, :, :] != mask[1:, :, :])) if mask.shape[0] > 1 else 0
    faces_y = int(np.sum(mask[:, :-1, :] != mask[:, 1:, :])) if mask.shape[1] > 1 else 0
    faces_z = int(np.sum(mask[:, :, :-1] != mask[:, :, 1:])) if mask.shape[2] > 1 else 0
    return faces_x + faces_y + faces_z


def _compute_interior_wetted_areas(
    fluid_mask: np.ndarray,
    dx: float,
    area_method: str,
    spacing_m: Optional[Tuple[float, float, float]] = None,
    is_extruded_2d: Optional[bool] = None,
) -> Tuple[float, float, int]:
    """
    Compute interior wetted area for the requested method alongside raw voxel
    interior face area and interior face count.

    Returns:
        (a_interior, a_voxel_interior, n_interior_faces)
    """
    method = str(area_method).strip().lower()
    if method not in VALID_AREA_METHODS:
        raise ValueError(
            f"Unsupported area_method: {area_method!r}. Expected one of {VALID_AREA_METHODS}."
        )

    mask = np.asarray(fluid_mask, dtype=bool)
    if spacing_m is not None:
        dx_m, dy_m, dz_m = spacing_m
        faces_x = int(np.sum(mask[:-1, :, :] != mask[1:, :, :])) if mask.shape[0] > 1 else 0
        faces_y = int(np.sum(mask[:, :-1, :] != mask[:, 1:, :])) if mask.shape[1] > 1 else 0
        faces_z = int(np.sum(mask[:, :, :-1] != mask[:, :, 1:])) if mask.shape[2] > 1 else 0
        n_interior_faces = faces_x + faces_y + faces_z
        a_voxel_interior = (
            float(faces_x) * (dy_m * dz_m)
            + float(faces_y) * (dx_m * dz_m)
            + float(faces_z) * (dx_m * dy_m)
        )
    else:
        n_interior_faces = _count_interior_solid_fluid_faces(mask)
        a_voxel_interior = float(n_interior_faces) * (dx ** 2)

    if n_interior_faces <= 0:
        return 0.0, 0.0, 0

    if method == "voxel":
        a_interior = a_voxel_interior
    elif method == "cauchy_crofton":
        a_interior = (2.0 / 3.0) * a_voxel_interior
    else:
        a_interior = _compute_smooth_interior_wetted_area(
            mask,
            dx,
            n_interior_faces,
            spacing_m=spacing_m,
            raw_voxel_area_m2=a_voxel_interior,
            is_extruded_2d=is_extruded_2d,
        )

    return float(a_interior), float(a_voxel_interior), n_interior_faces


def _interfacial_area_scale_from_areas(
    a_interior: float,
    a_voxel_interior: float,
    n_interior_faces: int,
    area_method: str,
) -> float:
    """Compute finite interfacial_area_scale clamped to (0.0, 1.0]."""
    method = str(area_method).strip().lower()
    if method == "voxel" or n_interior_faces <= 0 or a_voxel_interior <= 0.0:
        return 1.0
    scale = float(a_interior) / float(a_voxel_interior)
    if not np.isfinite(scale) or scale <= 0.0:
        return 1.0
    return float(min(scale, 1.0))


def compute_interfacial_area_scale(
    fluid_mask: np.ndarray,
    voxel_size_mm: float = 0.1,
    area_method: str = "voxel",
    is_extruded_2d: Optional[bool] = None,
) -> float:
    """
    Compute global smooth-to-voxel interior wetted-area scaling factor ``A_smooth / A_voxel``.

    Returns ``1.0`` whenever ``area_method == 'voxel'`` or when the geometry has
    zero interior solid-fluid faces. Otherwise computes the ratio of interior
    smooth wetted area to raw 6-connected interior voxel face area and clamps
    the result to ``(0.0, 1.0]`` so staircase correction never inflates
    convective conductance above the raw voxel face area.

    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical size of each voxel in mm
        area_method: Interior wetted-area estimator in
            ``{'voxel', 'marching_cubes', 'smooth', 'cauchy_crofton'}``.
        is_extruded_2d: Optional override indicating 2D-extruded geometry along axis 0.

    Returns:
        Finite scaling factor in ``(0.0, 1.0]``.
    """
    method = str(area_method).strip().lower()
    if method not in VALID_AREA_METHODS:
        raise ValueError(
            f"Unsupported area_method: {area_method!r}. Expected one of {VALID_AREA_METHODS}."
        )
    if method == "voxel":
        return 1.0

    dx = float(voxel_size_mm) / 1000.0
    a_interior, a_voxel_interior, n_interior_faces = _compute_interior_wetted_areas(
        fluid_mask, dx, method, is_extruded_2d=is_extruded_2d
    )
    return _interfacial_area_scale_from_areas(
        a_interior, a_voxel_interior, n_interior_faces, method
    )


def _compute_hydraulic_diameter_from_interior_area(
    fluid_mask: np.ndarray,
    dx: float,
    a_interior: float,
    include_outer_walls: bool = True,
    spacing_m: Optional[Tuple[float, float, float]] = None,
) -> float:
    """Compute hydraulic diameter D_h = 4 * V_fluid / A_wetted from precomputed a_interior."""
    mask = np.asarray(fluid_mask, dtype=bool)
    n_fluid = int(np.sum(mask))
    if n_fluid == 0:
        return dx

    dx_m, dy_m, dz_m = spacing_m if spacing_m is not None else (dx, dx, dx)

    a_outer = 0.0
    if include_outer_walls:
        # Count exterior fluid faces on the four lateral duct walls (x=0, x=-1, y=0, y=-1).
        # Inlet (z=0) and outlet (z=-1) are open flow boundaries and are not counted.
        outer_x = int(np.sum(mask[0, :, :])) + int(np.sum(mask[-1, :, :]))
        outer_y = int(np.sum(mask[:, 0, :])) + int(np.sum(mask[:, -1, :]))
        a_outer = float(outer_x) * (dy_m * dz_m) + float(outer_y) * (dx_m * dz_m)

    a_wetted = a_interior + a_outer
    if a_wetted > 0.0:
        v_fluid = n_fluid * (dx_m * dy_m * dz_m)
        return float(4.0 * v_fluid / a_wetted)

    # Fallback when wetted area == 0 (e.g., all-fluid duct with include_outer_walls=False)
    nx, ny, _ = mask.shape
    lx = nx * dx_m
    ly = ny * dy_m
    return float(2.0 * lx * ly / (lx + ly))


def compute_hydraulic_diameter(
    fluid_mask: np.ndarray,
    voxel_size_mm: float = 0.1,
    include_outer_walls: bool = True,
    area_method: str = "voxel",
    voxel_spacing_mm: Optional[Tuple[float, float, float]] = None,
    is_extruded_2d: Optional[bool] = None,
) -> float:
    """
    Compute candidate hydraulic diameter D_h = 4 * V_fluid / A_wetted in meters.

    Interior wetted surface area is measured either from 6-connected fluid-solid
    voxel faces (``area_method='voxel'``, exact for axis-aligned planar walls),
    via marching cubes with an isotropic ``2/3`` Cauchy-Crofton fallback
    (``area_method='marching_cubes'`` or ``'smooth'``, unbiased for curved TPMS
    walls), or directly via the ``2/3`` Cauchy-Crofton factor
    (``area_method='cauchy_crofton'``).

    When ``include_outer_walls=True`` (default), exterior fluid faces on the
    four lateral duct walls (``x=0``, ``x=-1``, ``y=0``, ``y=-1`` for
    ``z``-axis flow) are always counted exactly using 6-connected faces.
    Inlet (``z=0``) and outlet (``z=-1``) faces are open and are never counted.

    If total wetted area is zero (e.g., an all-fluid domain with
    ``include_outer_walls=False``), falls back to the cross-sectional hydraulic
    diameter ``2 * Lx * Ly / (Lx + Ly)``.

    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical size of each voxel in mm (used for isotropic grids)
        include_outer_walls: If True (default), include exterior fluid faces on
            the four lateral duct walls (x=0, x=-1, y=0, y=-1).
        area_method: Interior wetted-area estimator in
            ``{'voxel', 'marching_cubes', 'smooth', 'cauchy_crofton'}``.
        voxel_spacing_mm: Optional anisotropic voxel spacing ``(dx_mm, dy_mm, dz_mm)``.
            When None, uses isotropic ``(voxel_size_mm, voxel_size_mm, voxel_size_mm)``.

    Returns:
        Hydraulic diameter in meters
    """
    method = str(area_method).strip().lower()
    if method not in VALID_AREA_METHODS:
        raise ValueError(
            f"Unsupported area_method: {area_method!r}. Expected one of {VALID_AREA_METHODS}."
        )

    fluid_mask = np.asarray(fluid_mask, dtype=bool)
    if voxel_spacing_mm is not None:
        dx_m, dy_m, dz_m = (float(s) / 1000.0 for s in voxel_spacing_mm)
        dx = float((dx_m * dy_m * dz_m) ** (1.0 / 3.0))
        spacing_m: Optional[Tuple[float, float, float]] = (dx_m, dy_m, dz_m)
    else:
        dx = voxel_size_mm / 1000.0
        spacing_m = None

    if int(np.sum(fluid_mask)) == 0:
        return dx

    a_interior, _, _ = _compute_interior_wetted_areas(
        fluid_mask, dx, method, spacing_m=spacing_m, is_extruded_2d=is_extruded_2d
    )
    return _compute_hydraulic_diameter_from_interior_area(
        fluid_mask,
        dx,
        a_interior,
        include_outer_walls=include_outer_walls,
        spacing_m=spacing_m,
    )


def compute_calibrated_fluid_permeability(
    fluid_mask: np.ndarray,
    voxel_size_mm: float = 0.1,
    include_outer_walls: bool = True,
    area_method: str = "voxel",
    poiseuille_number: float = DEFAULT_POISEUILLE_NUMBER,
) -> float:
    """
    Compute physically calibrated laminar microchannel Darcy permeability.

    Uses the Poiseuille laminar relation ``k_fluid = 2 * D_h^2 / Po`` (which
    reduces to ``D_h^2 / 32`` for circular ducts at ``Po = 64``).

    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        voxel_size_mm: Physical size of each voxel in mm
        include_outer_walls: Forwarded to ``compute_hydraulic_diameter``
        area_method: Forwarded to ``compute_hydraulic_diameter``
        poiseuille_number: Laminar Darcy Poiseuille number ``f * Re`` (default 64.0)

    Returns:
        Effective fluid permeability in m^2
    """
    po = _validate_poiseuille_number(poiseuille_number)
    d_h = compute_hydraulic_diameter(
        fluid_mask,
        voxel_size_mm=voxel_size_mm,
        include_outer_walls=include_outer_walls,
        area_method=area_method,
    )
    return float(2.0 * (d_h ** 2) / po)


def setup_simulation_grid(
    volume: np.ndarray,
    voxel_size_mm: float = 0.1,
    geometry_metadata: Optional[Dict[str, Any]] = None,
    area_method: Optional[str] = None,
    poiseuille_number: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Setup simulation grid from Stage 3 volume data.
    
    Args:
        volume: 3D numpy array (uint8, 1=fluid, 0=solid) from Stage 3
        voxel_size_mm: Physical size of each voxel in mm
        geometry_metadata: Optional Stage 3 geometry metadata dict used to
            automatically select ``area_method`` and ``poiseuille_number``
        area_method: Optional explicit override for interior wetted-area method
        poiseuille_number: Optional explicit override for Darcy Poiseuille number
        
    Returns:
        Dictionary containing:
        - fluid_mask: Boolean array (True=fluid, False=solid)
        - shape: Grid dimensions (nx, ny, nz)
        - voxel_size_mm: Physical voxel size
        - domain_size_mm: Physical domain dimensions
        - porosity: Volume fraction of fluid
        - hydraulic_diameter_m: Candidate hydraulic diameter in meters
        - k_fluid_m2: Calibrated laminar Darcy permeability (2 * D_h^2 / Po) in m^2
        - area_method: Wetted-area method used for D_h
        - interfacial_area_scale: Ratio of interior smooth wetted area to interior voxel face area in (0, 1]
        - poiseuille_number: Darcy Poiseuille number used for laminar scaling
    """
    # Fluid mask (1=fluid in volume array)
    fluid_mask = (volume == 1).astype(bool)
    
    # Grid dimensions
    nx, ny, nz = volume.shape
    
    # Physical domain size
    domain_size_mm = (
        nx * voxel_size_mm,
        ny * voxel_size_mm,
        nz * voxel_size_mm
    )
    
    # Porosity
    porosity = np.sum(fluid_mask) / fluid_mask.size

    # Resolve geometry-aware wetted-area method, Poiseuille number, and family drag calibration
    cal = infer_geometry_calibration(
        fluid_mask,
        geometry_metadata,
        return_details=True,
        voxel_size_mm=voxel_size_mm,
    )
    resolved_area_method = (
        cal['area_method'] if area_method is None else str(area_method).strip().lower()
    )
    resolved_po = _validate_poiseuille_number(
        cal['poiseuille_number'] if poiseuille_number is None else poiseuille_number
    )
    is_extruded_2d = bool(cal['is_extruded_2d']) if area_method is None else None

    # Hydraulic diameter, smooth-to-voxel area scale, and calibrated Darcy permeability
    dx = voxel_size_mm / 1000.0
    a_interior, a_voxel_interior, n_interior_faces = _compute_interior_wetted_areas(
        fluid_mask, dx, resolved_area_method, is_extruded_2d=is_extruded_2d
    )
    d_h = _compute_hydraulic_diameter_from_interior_area(
        fluid_mask, dx, a_interior, include_outer_walls=True
    )
    interfacial_area_scale = _interfacial_area_scale_from_areas(
        a_interior, a_voxel_interior, n_interior_faces, resolved_area_method
    )
    k_fluid = float(2.0 * (d_h ** 2) / resolved_po)

    grid_dict: Dict[str, Any] = {
        'fluid_mask': fluid_mask,
        'shape': (nx, ny, nz),
        'voxel_size_mm': voxel_size_mm,
        'domain_size_mm': domain_size_mm,
        'porosity': porosity,
        'hydraulic_diameter_m': d_h,
        'k_fluid_m2': k_fluid,
        'area_method': resolved_area_method,
        'interfacial_area_scale': interfacial_area_scale,
        'poiseuille_number': resolved_po,
        'k_minor': float(cal['k_minor']),
        'drag_model': str(cal['drag_model']),
    }
    if cal.get('effective_flow_length_m') is not None:
        grid_dict['effective_flow_length_m'] = float(cal['effective_flow_length_m'])
    if cal.get('pin_fin_geometry') is not None:
        grid_dict['pin_fin_geometry'] = cal['pin_fin_geometry']
    if cal.get('geom_type'):
        grid_dict['geometry_type'] = cal['geom_type']

    return grid_dict


def get_inlet_outlet_faces(shape: Tuple[int, int, int]) -> Dict[str, np.ndarray]:
    """
    Define inlet and outlet faces for flow simulation.
    
    Uses z-direction flow convention:
    - Inlet: z=0 face (bottom)
    - Outlet: z=-1 face (top)
    
    Args:
        shape: Grid dimensions (nx, ny, nz)
        
    Returns:
        Dictionary with inlet_mask and outlet_mask (3D boolean arrays)
    """
    nx, ny, nz = shape
    
    # Initialize masks
    inlet_mask = np.zeros(shape, dtype=bool)
    outlet_mask = np.zeros(shape, dtype=bool)
    
    # Set inlet face (z=0)
    inlet_mask[:, :, 0] = True
    
    # Set outlet face (z=-1)
    outlet_mask[:, :, -1] = True
    
    return {
        'inlet_mask': inlet_mask,
        'outlet_mask': outlet_mask
    }


def compute_permeability_field(
    fluid_mask: np.ndarray,
    k_fluid: Optional[float] = None,
    k_solid: Optional[float] = None,
    voxel_size_mm: float = 0.1
) -> np.ndarray:
    """
    Compute permeability field for Darcy-like flow resistance.

    When k_fluid is None, calibrates k_fluid from the geometry's hydraulic
    diameter using the laminar Poiseuille relation k_fluid = D_h^2 / 32.
    
    Args:
        fluid_mask: Boolean array (True=fluid, False=solid)
        k_fluid: Permeability in fluid regions (m^2). If None, computed as D_h^2 / 32.
        k_solid: Permeability in solid regions (m^2, very small). If None, set to
            min(1e-14, 1e-6 * k_fluid) to maintain >= 1e6 fluid/solid contrast.
        voxel_size_mm: Physical voxel size in mm (used when k_fluid is None)
        
    Returns:
        Permeability field (same shape as fluid_mask)
    """
    if k_fluid is None:
        k_fluid = compute_calibrated_fluid_permeability(
            fluid_mask, voxel_size_mm=voxel_size_mm
        )
    if k_solid is None:
        k_solid = min(1e-14, 1e-6 * k_fluid)

    permeability = np.where(fluid_mask, k_fluid, k_solid)
    return permeability
