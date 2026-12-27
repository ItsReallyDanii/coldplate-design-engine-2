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
    height_mm: float = 2.0,
    resolution: int = 100
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D straight channel geometry aligned with the flow axis.

    By default (``orientation='vertical'``), channels are sliced along axis 1 (y),
    spanning the full extent of axis 0 (z / heated-wall normal) and axis 2 (x / flow
    direction). Every solid wall therefore forms a vertical microchannel fin spanning
    axis 0 from ``x_min`` (index 0) to ``x_max`` (index ``resolution - 1``) in direct
    contact with Stage 5's default heated wall at axis 0 index 0.

    Setting ``orientation='horizontal'`` reproduces the legacy axis-0 slab layout for
    controlled orientation ablations. Setting ``baseplate_voxels > 0`` adds a solid
    conduction baseplate at axis 0 indices ``0..baseplate_voxels-1``.

    Args:
        params: Parameters dict (must have 'num_channels', 'channel_width_fraction';
            optional 'orientation' in {'vertical', 'horizontal'} defaulting to
            'vertical', and optional 'baseplate_voxels' defaulting to 0)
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

    orientation_raw = params.get('orientation', 'vertical')
    orientation = 'vertical' if orientation_raw is None else str(orientation_raw).strip().lower()
    if orientation not in ('vertical', 'horizontal'):
        raise ValueError(
            f"Unsupported orientation: {orientation_raw!r}. Expected 'vertical' or 'horizontal'."
        )

    baseplate_raw = params.get('baseplate_voxels', 0)
    baseplate_voxels = 0 if baseplate_raw is None else int(baseplate_raw)
    if baseplate_voxels < 0 or baseplate_voxels >= nz:
        raise ValueError(
            f"Invalid baseplate_voxels={baseplate_voxels}; must satisfy 0 <= baseplate_voxels < {nz}."
        )

    # Create 3D volume
    volume = np.zeros((nz, ny, nx), dtype=np.uint8)

    def _allocate_channel_bounds(n_voxels: int) -> list:
        if num_channels <= 0 or channel_width_fraction <= 0.0:
            return []
        if channel_width_fraction >= 1.0:
            return [(0, n_voxels)]

        target_fluid = int(np.floor(n_voxels * float(channel_width_fraction) + 0.5))
        if target_fluid < num_channels and num_channels <= n_voxels:
            target_fluid = num_channels
        target_fluid = min(n_voxels, max(0, target_fluid))
        total_solid = n_voxels - target_fluid

        # Cumulative integer fluid widths summing exactly to target_fluid
        cum_fluid = [
            int(np.floor(k * target_fluid / num_channels + 0.5))
            for k in range(num_channels + 1)
        ]
        fluid_widths = [cum_fluid[k + 1] - cum_fluid[k] for k in range(num_channels)]

        # Cumulative integer solid widths summing exactly to total_solid
        if total_solid == num_channels - 1:
            # Exactly enough solid for 1-voxel interior walls between adjacent channels
            solid_widths = [0] + [1] * (num_channels - 1)
        else:
            # Anti-correlated floor rounding keeps (w_i + s_i) aligned with pitch
            cum_solid = [
                int(np.floor(k * total_solid / num_channels))
                for k in range(num_channels + 1)
            ]
            solid_widths = [cum_solid[k + 1] - cum_solid[k] for k in range(num_channels)]

        bounds = []
        offset = 0
        for i in range(num_channels):
            w_i = fluid_widths[i]
            s_i = solid_widths[i]
            if total_solid == num_channels - 1:
                left_pad = s_i
            else:
                left_pad = (s_i + 1) // 2
            start = offset + left_pad
            end = min(n_voxels, start + w_i)
            if end > start:
                bounds.append((start, end))
            offset += w_i + s_i
        return bounds

    if orientation == 'vertical':
        # Calculate channel bounds along axis 1 (y) so solid walls form vertical fins spanning axis 0
        for y_start, y_end in _allocate_channel_bounds(ny):
            # Channel spans all axis 0 (fin height) and all axis 2 (flow direction)
            volume[:, y_start:y_end, :] = 1
    else:
        # Legacy ablation layout: slabs along axis 0, spanning all axis 1 and axis 2
        for z_start, z_end in _allocate_channel_bounds(nz):
            volume[z_start:z_end, :, :] = 1

    # Optional solid conduction baseplate at x=0 (axis 0 indices 0..baseplate_voxels-1)
    if baseplate_voxels > 0:
        volume[:baseplate_voxels, :, :] = 0

    metadata = {
        'type': '3d_straight_channel',
        'num_channels': num_channels,
        'channel_width_fraction': channel_width_fraction,
        'orientation': orientation,
        'baseplate_voxels': baseplate_voxels,
        'heated_face_normal_axis': 0,
        'height_mm': height_mm,
        'resolution': resolution,
        'dimensions': {'nx': nx, 'ny': ny, 'nz': nz}
    }

    return volume, metadata


def generate_serpentine_channel_3d(
    params: Dict[str, Any],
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
    height_mm: float = 2.0,
    resolution: int = 100
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Generate 3D pin-fin array geometry.
    
    Creates cylindrical obstacles in a regular array.
    
    Args:
        params: Parameters dict (must have pin_diameter, spacing)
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
