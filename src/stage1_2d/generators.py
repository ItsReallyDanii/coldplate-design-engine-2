"""Baseline geometry generators for Stage 1.

Generates 2D binary masks for baseline families:
- Straight channels
- Serpentine channels
- Pin-fin arrays
- TPMS-adjacent 2D proxy families (gyroid-like, diamond-like, primitive-like)

All generators produce binary masks where:
- 0 = solid material
- 1 = fluid/open region
"""

import math
import numpy as np
from collections.abc import Callable
from .schemas import BaselineFamily, GridConfig


def generate_straight_channel(
    grid: GridConfig,
    num_channels: int,
    channel_width_fraction: float,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate straight parallel channels.
    
    Args:
        grid: Grid configuration
        num_channels: Number of parallel channels
        channel_width_fraction: Channel width as fraction of pitch
        seed: Random seed for reproducibility
        
    Returns:
        Binary mask (ny, nx) and generation metadata
    """
    mask = np.zeros((grid.ny, grid.nx), dtype=np.uint8)
    
    # Calculate channel pitch
    pitch = grid.nx / num_channels
    channel_width_px = int(pitch * channel_width_fraction)
    
    # Generate channels
    for i in range(num_channels):
        center = int((i + 0.5) * pitch)
        half_width = channel_width_px // 2
        x_start = max(0, center - half_width)
        x_end = min(grid.nx, center + half_width)
        mask[:, x_start:x_end] = 1
    
    metadata = {
        "num_channels": num_channels,
        "channel_width_fraction": channel_width_fraction,
        "actual_channel_width_px": channel_width_px,
        "pitch_px": pitch,
    }
    
    return mask, metadata


def generate_serpentine_channel(
    grid: GridConfig,
    channel_width_px: int,
    turn_radius_px: int,
    num_passes: int,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate serpentine (meandering) channel.
    
    Args:
        grid: Grid configuration
        channel_width_px: Channel width in pixels
        turn_radius_px: Turning radius in pixels
        num_passes: Number of horizontal passes
        seed: Random seed
        
    Returns:
        Binary mask (ny, nx) and generation metadata
    """
    mask = np.zeros((grid.ny, grid.nx), dtype=np.uint8)
    
    # Calculate pass spacing
    pass_spacing = grid.ny // num_passes
    
    # Draw horizontal segments and turns
    for i in range(num_passes):
        y_center = int((i + 0.5) * pass_spacing)
        y_start = max(0, y_center - channel_width_px // 2)
        y_end = min(grid.ny, y_center + channel_width_px // 2)
        
        mask[y_start:y_end, :] = 1
        
        # Add turn if not last pass
        if i < num_passes - 1:
            # Simple vertical connector (real serpentine would have curved turns)
            y_next = int((i + 1.5) * pass_spacing)
            y_turn_start = min(y_end, y_next - channel_width_px // 2)
            y_turn_end = max(y_start, y_next + channel_width_px // 2)
            
            if i % 2 == 0:
                # Connect on right side
                x_turn = grid.nx - turn_radius_px
                mask[y_turn_start:y_turn_end, x_turn:] = 1
            else:
                # Connect on left side
                mask[y_turn_start:y_turn_end, :turn_radius_px] = 1
    
    metadata = {
        "channel_width_px": channel_width_px,
        "turn_radius_px": turn_radius_px,
        "num_passes": num_passes,
        "pass_spacing_px": pass_spacing,
    }
    
    return mask, metadata


def generate_pin_fin(
    grid: GridConfig,
    pin_diameter_px: int,
    pin_spacing_px: int,
    offset_rows: bool,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate pin-fin or obstacle array pattern.
    
    Args:
        grid: Grid configuration
        pin_diameter_px: Pin diameter in pixels
        pin_spacing_px: Center-to-center pin spacing
        offset_rows: Whether to offset alternate rows (staggered pattern)
        seed: Random seed
        
    Returns:
        Binary mask (ny, nx) and generation metadata
    """
    # Start with all fluid
    mask = np.ones((grid.ny, grid.nx), dtype=np.uint8)
    
    # Place pins using local clipped bounding boxes and squared distance
    pin_radius = pin_diameter_px / 2.0
    radius_sq = pin_radius * pin_radius
    r_bound = int(math.ceil(pin_radius))
    num_pins = 0

    for i, y_center in enumerate(range(pin_spacing_px // 2, grid.ny, pin_spacing_px)):
        x_offset = (pin_spacing_px // 2) if (offset_rows and i % 2 == 1) else 0
        if pin_radius >= 0:
            y0 = max(0, y_center - r_bound)
            y1 = min(grid.ny, y_center + r_bound + 1)
            dy = np.arange(y0, y1) - y_center
            dy_sq = dy * dy
        for x_center in range(pin_spacing_px // 2 + x_offset, grid.nx, pin_spacing_px):
            if pin_radius >= 0:
                x0 = max(0, x_center - r_bound)
                x1 = min(grid.nx, x_center + r_bound + 1)
                dx = np.arange(x0, x1) - x_center
                dx_sq = dx * dx
                circle = (dy_sq[:, None] + dx_sq[None, :]) <= radius_sq
                mask[y0:y1, x0:x1][circle] = 0
            num_pins += 1
    
    metadata = {
        "pin_diameter_px": pin_diameter_px,
        "pin_spacing_px": pin_spacing_px,
        "offset_rows": offset_rows,
        "num_pins": num_pins,
    }
    
    return mask, metadata


def _generate_tpms_2d_proxy(
    grid: GridConfig,
    wavelength_px: float,
    threshold: float,
    seed: int,
    field_fn: Callable[[np.ndarray, np.ndarray, float], np.ndarray],
    implicit_function: str,
    not_true_3d_key: str,
) -> tuple[np.ndarray, dict]:
    """Generate a 2D TPMS-like binary proxy mask and metadata."""
    y, x = np.ogrid[:grid.ny, :grid.nx]
    k = 2 * np.pi / wavelength_px

    field = field_fn(x, y, k)
    field_normalized = (field - field.min()) / (field.max() - field.min())
    mask = (field_normalized > (0.5 + threshold)).astype(np.uint8)

    metadata = {
        "wavelength_px": wavelength_px,
        "threshold": threshold,
        "implicit_function": implicit_function,
        "is_2d_proxy": True,
        not_true_3d_key: True,
    }
    return mask, metadata


def generate_gyroid_2d_proxy(
    grid: GridConfig,
    wavelength_px: float,
    threshold: float,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate 2D gyroid-like pattern (HONEST PROXY; not a true 3D gyroid cross-section)."""
    return _generate_tpms_2d_proxy(
        grid,
        wavelength_px,
        threshold,
        seed,
        lambda x, y, k: np.sin(k * x) * np.cos(k * y) + np.sin(k * y) * np.cos(k * x),
        "sin(kx)cos(ky) + sin(ky)cos(kx)",
        "not_true_3d_gyroid",
    )


def generate_diamond_2d_proxy(
    grid: GridConfig,
    wavelength_px: float,
    threshold: float,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate 2D diamond-like pattern (HONEST PROXY; not a true 3D diamond cross-section)."""
    return _generate_tpms_2d_proxy(
        grid,
        wavelength_px,
        threshold,
        seed,
        lambda x, y, k: (
            np.sin(k * x) * np.sin(k * y) * np.cos(k * (x + y) / 2)
            + np.cos(k * x) * np.cos(k * y)
        ),
        "sin(kx)sin(ky)cos(k(x+y)/2) + cos(kx)cos(ky)",
        "not_true_3d_diamond",
    )


def generate_primitive_2d_proxy(
    grid: GridConfig,
    wavelength_px: float,
    threshold: float,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate 2D primitive-like pattern (HONEST PROXY; not a true 3D primitive cross-section)."""
    return _generate_tpms_2d_proxy(
        grid,
        wavelength_px,
        threshold,
        seed,
        lambda x, y, k: np.cos(k * x) + np.cos(k * y),
        "cos(kx) + cos(ky)",
        "not_true_3d_primitive",
    )


def generate_baseline_mask(
    family: BaselineFamily,
    grid: GridConfig,
    params: dict,
    seed: int
) -> tuple[np.ndarray, dict]:
    """Generate baseline mask for given family and parameters.
    
    Args:
        family: Baseline family
        grid: Grid configuration
        params: Family-specific parameters
        seed: Random seed
        
    Returns:
        Binary mask (ny, nx) and generation metadata
        
    Raises:
        ValueError: If family is unknown or parameters are invalid
    """
    if family == BaselineFamily.STRAIGHT_CHANNEL:
        return generate_straight_channel(
            grid,
            params["num_channels"],
            params["channel_width_fraction"],
            seed
        )
    elif family == BaselineFamily.SERPENTINE_CHANNEL:
        return generate_serpentine_channel(
            grid,
            params["channel_width_px"],
            params["turn_radius_px"],
            params["num_passes"],
            seed
        )
    elif family == BaselineFamily.PIN_FIN:
        return generate_pin_fin(
            grid,
            params["pin_diameter_px"],
            params["pin_spacing_px"],
            params.get("offset_rows", False),
            seed
        )
    elif family == BaselineFamily.GYROID_2D:
        return generate_gyroid_2d_proxy(
            grid,
            params["wavelength_px"],
            params.get("threshold", 0.0),
            seed
        )
    elif family == BaselineFamily.DIAMOND_2D:
        return generate_diamond_2d_proxy(
            grid,
            params["wavelength_px"],
            params.get("threshold", 0.0),
            seed
        )
    elif family == BaselineFamily.PRIMITIVE_2D:
        return generate_primitive_2d_proxy(
            grid,
            params["wavelength_px"],
            params.get("threshold", 0.0),
            seed
        )
    else:
        raise ValueError(f"Unknown baseline family: {family}")
