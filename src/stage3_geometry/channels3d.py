"""3D channel geometry generators.

Promotes 2D channel families to 3D extruded geometry.

Flow axis convention (from stage4_sim.mesh_or_grid.get_inlet_outlet_faces):
  Inlet = [:, :, 0]  (axis-2 index 0)
  Outlet = [:, :, -1] (axis-2 index -1)
  Flow direction: axis 2 (x-direction), from index 0 to index -1.
"""

import numpy as np
from typing import Tuple, Dict, Any


def generate_straight_channel_3d(
    params: Dict[str, Any],
    grid_config: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D straight channel geometry aligned with the flow axis.

    Channels are parallel slabs defined by their position along axis 0 (z),
    spanning the full extent of axis 1 (y) and axis 2 (x / flow direction).
    This ensures fluid connectivity from inlet (x=0) to outlet (x=-1).
    
    FIX (2026-04-29): Previously channels were created as slabs at specific
    axis-2 (x) positions, which placed them PERPENDICULAR to the flow axis
    defined in mesh_or_grid.get_inlet_outlet_faces. Channels had zero flow.
    
    Args:
        params: Parameters dict (must have 'num_channels', 'channel_width_fraction')
        grid_config: Grid configuration
        height_mm: Height of extrusion in mm
        resolution: Grid resolution (nx=ny=nz=resolution)
        
    Returns:
        3D binary volume (nz, ny, nx) where 1=fluid, 0=solid
        Metadata dictionary
    """
    nx = ny = nz = resolution
    
    # Get parameters
    num_channels = int(params.get('num_channels', 3))
    channel_width_fraction = params.get('channel_width_fraction', 0.3)
    
    # Create 3D volume
    volume = np.zeros((nz, ny, nx), dtype=np.uint8)
    
    # Calculate channel pitch
    pitch = nz / num_channels
    channel_width_px = int(pitch * channel_width_fraction)
    
    # Generate channels as slabs in axis 0 (z), spanning all y and all x (flow axis)
    for i in range(num_channels):
        center = int((i + 0.5) * pitch)
        half_width = channel_width_px // 2
        z_start = max(0, center - half_width)
        z_end = min(nz, center + half_width + 1)
        
        # Slab spans all y (axis 1) and all x (axis 2 = flow direction)
        volume[z_start:z_end, :, :] = 1
    
    metadata = {
        'type': '3d_straight_channel',
        'num_channels': num_channels,
        'channel_width_fraction': channel_width_fraction,
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz}
    }
    
    return volume, metadata


def generate_serpentine_channel_3d(
    params: Dict[str, Any],
    grid_config: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D serpentine channel geometry with alternating U-turn bends.

    Carves a single continuous serpentine channel along the flow axis (axis 2 / x)
    with ``num_passes`` transverse passes along axis 1 (y), connected by alternating
    top and bottom U-turn bends, extruded through axis 0 (z).

    Flow enters at the inlet face (x=0) into pass 0, traverses back and forth
    across y through alternating U-turns, and exits at the outlet face (x=nx-1)
    from the final pass.

    Args:
        params: Parameters dict (channel_width_px, num_passes)
        grid_config: Grid configuration
        height_mm: Height of extrusion in mm
        resolution: Grid resolution

    Returns:
        3D binary volume (nz, ny, nx) where 1=fluid, 0=solid
        Metadata dictionary
    """
    nx = ny = nz = resolution

    # Get parameters
    requested_width_px = max(1, int(params.get('channel_width_px', 10)))
    num_passes = max(1, int(params.get('num_passes', 3)))

    # Clamp effective channel width so solid walls separate adjacent passes
    # and top/bottom U-turn channels never short-circuit across y.
    max_width_x = max(1, int(nx / (num_passes * 1.5))) if num_passes > 1 else max(1, nx // 3)
    max_width_y = max(1, (ny - 2) // 3)
    eff_width = max(1, min(requested_width_px, max_width_x, max_width_y))

    # Create 3D volume (0=solid, 1=fluid)
    volume = np.zeros((nz, ny, nx), dtype=np.uint8)

    # Transverse (y) bounds for passes and U-turn channels
    y_margin = 1 if ny >= 6 else 0
    y_lo = y_margin
    y_hi = ny - y_margin
    if y_hi - y_lo < 2 * eff_width + 1:
        y_lo = 0
        y_hi = ny

    # Compute x-centers and x-spans for each pass along the flow axis (axis 2)
    pass_pitch = nx / num_passes
    pass_spans = []
    for i in range(num_passes):
        x_center = int((i + 0.5) * pass_pitch)
        x_start = max(0, x_center - eff_width // 2)
        x_end = min(nx, x_start + eff_width)
        # Ensure at least 1 voxel of solid wall between adjacent passes when possible
        if i > 0 and x_start <= pass_spans[-1][1] and pass_spans[-1][1] + 1 < nx:
            shift = pass_spans[-1][1] + 1 - x_start
            x_start = min(nx - 1, x_start + shift)
            x_end = min(nx, x_start + eff_width)
        pass_spans.append((x_start, x_end))

    # Carve each transverse pass (spanning y_lo:y_hi at its x span)
    for x_start, x_end in pass_spans:
        volume[:, y_lo:y_hi, x_start:x_end] = 1

    # Carve inlet entry stub from x=0 to pass 0 at bottom y band
    first_x_end = pass_spans[0][1]
    volume[:, y_lo:min(y_hi, y_lo + eff_width), 0:first_x_end] = 1

    # Carve alternating U-turns connecting pass i to pass i+1
    # Even i: top U-turn (near y_hi); Odd i: bottom U-turn (near y_lo)
    for i in range(num_passes - 1):
        u_x_start = pass_spans[i][0]
        u_x_end = pass_spans[i + 1][1]
        if i % 2 == 0:
            # Top U-turn
            u_y_start = max(y_lo, y_hi - eff_width)
            u_y_end = y_hi
        else:
            # Bottom U-turn
            u_y_start = y_lo
            u_y_end = min(y_hi, y_lo + eff_width)
        volume[:, u_y_start:u_y_end, u_x_start:u_x_end] = 1

    # Carve outlet exit stub from last pass to x=nx-1
    # After (num_passes - 1) U-turns, flow ends at top if num_passes is odd,
    # or at bottom if num_passes is even.
    last_x_start = pass_spans[-1][0]
    if num_passes % 2 == 1:
        out_y_start = max(y_lo, y_hi - eff_width)
        out_y_end = y_hi
    else:
        out_y_start = y_lo
        out_y_end = min(y_hi, y_lo + eff_width)
    volume[:, out_y_start:out_y_end, last_x_start:nx] = 1

    metadata = {
        'type': '3d_serpentine_channel',
        'channel_width_px': requested_width_px,
        'effective_channel_width_px': eff_width,
        'num_passes': num_passes,
        'num_u_turns': max(0, num_passes - 1),
        'has_u_turns': num_passes > 1,
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz}
    }

    return volume, metadata


def generate_pin_fin_3d(
    params: Dict[str, Any],
    grid_config: Dict[str, Any],
    height_mm: float = 2.0,
    resolution: int = 100
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D pin-fin array geometry.
    
    Creates cylindrical obstacles in a regular array.
    
    Args:
        params: Parameters dict (must have pin_diameter, spacing)
        grid_config: Grid configuration
        height_mm: Height of pins in mm
        resolution: Grid resolution
        
    Returns:
        3D binary volume (nz, ny, nx) where 1=fluid, 0=solid
        Metadata dictionary
    """
    nx = ny = nz = resolution
    
    # Get parameters
    pin_diameter_px = int(params.get('pin_diameter_px', 8))
    nx_pins = int(params.get('nx_pins', 5))
    ny_pins = int(params.get('ny_pins', 5))
    
    # Create 2D cross-section mask (start with all fluid)
    mask_2d = np.ones((ny, nx), dtype=np.uint8)
    
    # Calculate pin spacing
    x_pitch = nx / (nx_pins + 1)
    y_pitch = ny / (ny_pins + 1)
    radius_sq = (pin_diameter_px / 2.0) ** 2
    
    # Place cylindrical pin cross-sections onto the 2D mask
    for i in range(nx_pins):
        pin_x = int((i + 1) * x_pitch)
        x0 = max(0, pin_x - pin_diameter_px)
        x1 = min(nx, pin_x + pin_diameter_px)
        if x0 >= x1:
            continue
        dx = np.arange(x0, x1) - pin_x
        dx_sq = dx * dx

        for j in range(ny_pins):
            pin_y = int((j + 1) * y_pitch)
            y0 = max(0, pin_y - pin_diameter_px)
            y1 = min(ny, pin_y + pin_diameter_px)
            if y0 >= y1:
                continue
            dy = np.arange(y0, y1) - pin_y
            dy_sq = dy * dy
            circle = (dy_sq[:, None] + dx_sq[None, :]) <= radius_sq
            mask_2d[y0:y1, x0:x1][circle] = 0  # Solid

    # Broadcast 2D cross-section across all Z slices as a writable, contiguous 3D array
    volume = np.broadcast_to(mask_2d[None, :, :], (nz, ny, nx)).copy()
    
    metadata = {
        'type': '3d_pin_fin',
        'pin_diameter_px': pin_diameter_px,
        'nx_pins': nx_pins,
        'ny_pins': ny_pins,
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz}
    }
    
    return volume, metadata
