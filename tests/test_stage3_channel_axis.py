"""
Regression tests for channel-axis alignment (FIX_BASELINE_AXIS_001).

Verifies that all channel-family generators produce geometry with:
  1. Nonzero fluid voxels at the inlet face (axis-2 index 0)
  2. Nonzero fluid voxels at the outlet face (axis-2 index -1)
  3. Connected flow path from inlet to outlet

Flow axis convention (from stage4_sim.mesh_or_grid.get_inlet_outlet_faces):
  Inlet  = volume[:, :, 0]   (axis-2 index 0)
  Outlet = volume[:, :, -1]  (axis-2 index -1)

These tests exist because the original generate_straight_channel_3d placed
channels as cross-sections in axis 2, perpendicular to flow. Fixed 2026-04-29.
"""

import sys

import numpy as np
import pytest

from stage3_geometry.channels3d import (
    generate_pin_fin_3d,
    generate_serpentine_channel_3d,
    generate_straight_channel_3d,
)
from stage4_sim.mesh_or_grid import get_inlet_outlet_faces

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _check_inlet_outlet(volume: np.ndarray, label: str):
    """Assert nonzero fluid at inlet and outlet faces."""
    inlet_fluid = np.sum(volume[:, :, 0])
    outlet_fluid = np.sum(volume[:, :, -1])
    assert inlet_fluid > 0, f"{label}: zero fluid voxels at inlet face ([:, :, 0])"
    assert outlet_fluid > 0, f"{label}: zero fluid voxels at outlet face ([:, :, -1])"
    return int(inlet_fluid), int(outlet_fluid)


def _check_flow_connectivity(volume: np.ndarray, label: str):
    """
    Verify there exists at least one continuous fluid path from inlet to outlet.
    Uses flood-fill from inlet face along axis 2.
    """
    fluid = volume.astype(bool)
    nz, ny, nx = fluid.shape

    # Seed: all fluid voxels on inlet face (axis-2 index 0)
    visited = np.zeros_like(fluid, dtype=bool)
    stack = []
    for z in range(nz):
        for y in range(ny):
            if fluid[z, y, 0]:
                visited[z, y, 0] = True
                stack.append((z, y, 0))

    # Flood fill through 6-connected neighbors
    while stack:
        cz, cy, cx = stack.pop()
        for dz, dy, dx in [
            (-1, 0, 0),
            (1, 0, 0),
            (0, -1, 0),
            (0, 1, 0),
            (0, 0, -1),
            (0, 0, 1),
        ]:
            nz_, ny_, nx_ = cz + dz, cy + dy, cx + dx
            if 0 <= nz_ < nz and 0 <= ny_ < ny and 0 <= nx_ < nx:
                if fluid[nz_, ny_, nx_] and not visited[nz_, ny_, nx_]:
                    visited[nz_, ny_, nx_] = True
                    stack.append((nz_, ny_, nx_))

    # Check: did flood fill reach any outlet voxel?
    outlet_reached = np.any(visited[:, :, -1])
    assert outlet_reached, (
        f"{label}: no connected fluid path from inlet ([:,:,0]) to outlet ([:,:,-1]). "
        f"Flood fill from inlet reached {np.sum(visited)} of {np.sum(fluid)} fluid voxels."
    )


# ---------------------------------------------------------------------------
# Straight channel tests
# ---------------------------------------------------------------------------


class TestStraightChannelAxis:
    """Regression tests for straight channel flow-axis alignment."""

    @pytest.mark.parametrize("resolution", [10, 20, 40])
    def test_inlet_has_fluid(self, resolution):
        vol, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=resolution,
        )
        inlet_fluid = int(np.sum(vol[:, :, 0]))
        assert inlet_fluid > 0, f"res={resolution}: zero fluid at inlet"

    @pytest.mark.parametrize("resolution", [10, 20, 40])
    def test_outlet_has_fluid(self, resolution):
        vol, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=resolution,
        )
        outlet_fluid = int(np.sum(vol[:, :, -1]))
        assert outlet_fluid > 0, f"res={resolution}: zero fluid at outlet"

    @pytest.mark.parametrize("resolution", [10, 20, 40])
    def test_flow_connectivity(self, resolution):
        vol, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=resolution,
        )
        _check_flow_connectivity(vol, f"straight_channel res={resolution}")

    def test_channels_span_flow_axis(self):
        """Each channel slab should have fluid at EVERY axis-2 position."""
        vol, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=20,
        )
        # For each z-slice that has fluid, it should have fluid at every x
        for z in range(20):
            if np.any(vol[z, :, :]):
                for x in range(20):
                    assert np.any(vol[z, :, x]), (
                        f"Channel slab at z={z} missing fluid at x={x}"
                    )

    def test_porosity_reasonable(self):
        """Porosity should be roughly channel_width_fraction (within rounding)."""
        vol, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=20,
        )
        porosity = float(np.mean(vol))
        assert 0.2 < porosity < 0.6, f"Unexpected porosity: {porosity}"

    def test_consistent_with_mesh_or_grid_convention(self):
        """Volume shape and inlet/outlet masks should be compatible."""
        vol, meta = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.3},
            resolution=20,
        )
        faces = get_inlet_outlet_faces(vol.shape)
        inlet_mask = faces["inlet_mask"]
        outlet_mask = faces["outlet_mask"]

        # Inlet/outlet should overlap with fluid
        assert np.any(vol[inlet_mask]), (
            "No fluid at inlet face per mesh_or_grid convention"
        )
        assert np.any(vol[outlet_mask]), (
            "No fluid at outlet face per mesh_or_grid convention"
        )

    @pytest.mark.parametrize("resolution", [12, 20, 24])
    def test_default_vertical_fins_contact_x_min_and_x_max(self, resolution):
        """Default straight channels form vertical solid fins contacting x_min (axis 0 = 0) and x_max (axis 0 = -1)."""
        vol, meta = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.4},
            resolution=resolution,
        )
        assert meta["orientation"] == "vertical"
        assert meta["baseplate_voxels"] == 0
        assert meta["heated_face_normal_axis"] == 0

        # Volume must be uniform along axis 0 (each solid fin and fluid channel spans 0..resolution-1)
        for idx0 in range(resolution):
            assert np.array_equal(vol[idx0, :, :], vol[0, :, :]), (
                f"Vertical straight-channel slice at axis-0 index {idx0} differs from index 0"
            )

        # Solid fins must exist and contact both x_min (axis 0 index 0) and x_max (axis 0 index -1)
        solid_at_x_min = vol[0, :, :] == 0
        solid_at_x_max = vol[-1, :, :] == 0
        assert np.any(solid_at_x_min), "No solid fins contacting x_min (axis 0 index 0)"
        assert np.any(solid_at_x_max), (
            "No solid fins contacting x_max (axis 0 index -1)"
        )
        assert np.array_equal(solid_at_x_min, solid_at_x_max)

        # Every solid column at x_min must span continuously from axis 0 index 0 to resolution - 1
        assert np.all(vol[:, solid_at_x_min] == 0), (
            "Solid fin column does not span continuously through axis 0"
        )

    def test_horizontal_orientation_ablation_layout(self):
        """Explicit orientation='horizontal' reproduces the legacy axis-0 slab layout."""
        params_v = {
            "num_channels": 3,
            "channel_width_fraction": 0.4,
            "orientation": "vertical",
        }
        params_h = {
            "num_channels": 3,
            "channel_width_fraction": 0.4,
            "orientation": "horizontal",
        }

        vol_v, meta_v = generate_straight_channel_3d(params_v, resolution=24)
        vol_h, meta_h = generate_straight_channel_3d(params_h, resolution=24)

        assert meta_v["orientation"] == "vertical"
        assert meta_h["orientation"] == "horizontal"
        assert np.array_equal(vol_h, np.swapaxes(vol_v, 0, 1))
        # Horizontal slabs are uniform across axis 1
        for y in range(24):
            assert np.array_equal(vol_h[:, y, :], vol_h[:, 0, :])
        _check_flow_connectivity(vol_h, "straight_channel horizontal")

    def test_baseplate_voxels_adds_solid_layer_at_x_min(self):
        """baseplate_voxels > 0 adds a solid conduction baseplate at axis 0 indices 0..baseplate_voxels-1."""
        vol_no_bp, _ = generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.4},
            resolution=24,
        )
        vol_bp, meta_bp = generate_straight_channel_3d(
            params={
                "num_channels": 3,
                "channel_width_fraction": 0.4,
                "baseplate_voxels": 2,
            },
            resolution=24,
        )
        assert meta_bp["baseplate_voxels"] == 2
        assert meta_bp["orientation"] == "vertical"
        assert meta_bp["heated_face_normal_axis"] == 0
        # First 2 slices along axis 0 are completely solid
        assert np.all(vol_bp[:2, :, :] == 0)
        # Remaining slices match the no-baseplate vertical fin geometry
        assert np.array_equal(vol_bp[2:, :, :], vol_no_bp[2:, :, :])
        _check_inlet_outlet(vol_bp, "straight_channel baseplate=2")
        _check_flow_connectivity(vol_bp, "straight_channel baseplate=2")

    def test_invalid_orientation_and_baseplate_raise(self):
        """Invalid orientation or out-of-range baseplate_voxels raises ValueError."""
        with pytest.raises(ValueError, match="Unsupported orientation"):
            generate_straight_channel_3d(
                params={
                    "num_channels": 3,
                    "channel_width_fraction": 0.4,
                    "orientation": "diagonal",
                },
                resolution=16,
            )
        with pytest.raises(ValueError, match="Invalid baseplate_voxels"):
            generate_straight_channel_3d(
                params={
                    "num_channels": 3,
                    "channel_width_fraction": 0.4,
                    "baseplate_voxels": -1,
                },
                resolution=16,
            )
        with pytest.raises(ValueError, match="Invalid baseplate_voxels"):
            generate_straight_channel_3d(
                params={
                    "num_channels": 3,
                    "channel_width_fraction": 0.4,
                    "baseplate_voxels": 16,
                },
                resolution=16,
            )

    @pytest.mark.parametrize(
        "num_channels,expected_meets",
        [(20, True), (24, False), (28, False), (32, False)],
    )
    def test_finer_pitch_channels_report_and_enforce_min_feature_size(
        self, num_channels, expected_meets
    ):
        vol, meta = generate_straight_channel_3d(
            params={
                "num_channels": num_channels,
                "channel_width_fraction": 0.5,
                "domain_width_mm": 20.0,
            },
            resolution=64,
        )
        assert meta["meets_min_feature_size"] is expected_meets
        assert meta["min_feature_mm"] == pytest.approx(10.0 / num_channels, rel=1e-4)
        _check_inlet_outlet(vol, f"straight_ch_{num_channels}")
        _check_flow_connectivity(vol, f"straight_ch_{num_channels}")

        if not expected_meets:
            with pytest.raises(ValueError, match="MIN_FEATURE_SIZE_MM"):
                generate_straight_channel_3d(
                    params={
                        "num_channels": num_channels,
                        "channel_width_fraction": 0.5,
                        "domain_width_mm": 20.0,
                        "enforce_min_feature_size": True,
                    },
                    resolution=64,
                )
            vol_exc, meta_exc = generate_straight_channel_3d(
                params={
                    "num_channels": num_channels,
                    "channel_width_fraction": 0.5,
                    "domain_width_mm": 20.0,
                    "enforce_min_feature_size": True,
                    "allow_manufacturing_exception": True,
                },
                resolution=64,
            )
            assert meta_exc["manufacturing_exception_applied"] is True
            _check_flow_connectivity(vol_exc, f"straight_ch_{num_channels}_exc")

    def test_manifold_straight_channel_preserves_baseplate_and_connectivity(self):
        from stage3_geometry.channels3d import generate_manifold_straight_channel_3d

        vol, meta = generate_manifold_straight_channel_3d(
            params={
                "num_channels": 20,
                "channel_width_fraction": 0.5,
                "baseplate_voxels": 4,
            },
            resolution=40,
        )
        assert meta["type"] == "3d_manifold_straight_channel"
        assert meta["manifold_zones"] == 2
        assert meta["meets_min_feature_size"] is True
        assert meta["min_feature_mm"] == pytest.approx(0.5, abs=1e-6)
        assert np.all(vol[:4, :, :] == 0)
        _check_inlet_outlet(vol, "manifold_straight_ch_20")
        _check_flow_connectivity(vol, "manifold_straight_ch_20")


# ---------------------------------------------------------------------------
# Serpentine channel tests (axis alignment -- no bug, but verify)
# ---------------------------------------------------------------------------


class TestSerpentineChannelAxis:
    def test_inlet_outlet_have_fluid(self):
        vol, _ = generate_serpentine_channel_3d(
            params={"channel_width_px": 3, "num_passes": 3},
            resolution=20,
        )
        _check_inlet_outlet(vol, "serpentine")

    def test_flow_connectivity(self):
        vol, _ = generate_serpentine_channel_3d(
            params={"channel_width_px": 3, "num_passes": 3},
            resolution=20,
        )
        _check_flow_connectivity(vol, "serpentine")


# ---------------------------------------------------------------------------
# Pin-fin tests (axis alignment -- no bug, but verify)
# ---------------------------------------------------------------------------


class TestPinFinAxis:
    def test_inlet_outlet_have_fluid(self):
        vol, _ = generate_pin_fin_3d(
            params={"pin_diameter_px": 3, "nx_pins": 3, "ny_pins": 3},
            resolution=20,
        )
        _check_inlet_outlet(vol, "pin_fin")

    def test_flow_connectivity(self):
        vol, _ = generate_pin_fin_3d(
            params={"pin_diameter_px": 3, "nx_pins": 3, "ny_pins": 3},
            resolution=20,
        )
        _check_flow_connectivity(vol, "pin_fin")


# ---------------------------------------------------------------------------
# Run standalone
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("Running channel-axis regression tests...\n")

    # Quick inline runner for environments without pytest
    passed = 0
    failed = 0

    tests = [
        (
            "straight_10_inlet",
            lambda: TestStraightChannelAxis().test_inlet_has_fluid(10),
        ),
        (
            "straight_10_outlet",
            lambda: TestStraightChannelAxis().test_outlet_has_fluid(10),
        ),
        (
            "straight_10_connected",
            lambda: TestStraightChannelAxis().test_flow_connectivity(10),
        ),
        (
            "straight_20_inlet",
            lambda: TestStraightChannelAxis().test_inlet_has_fluid(20),
        ),
        (
            "straight_20_outlet",
            lambda: TestStraightChannelAxis().test_outlet_has_fluid(20),
        ),
        (
            "straight_20_connected",
            lambda: TestStraightChannelAxis().test_flow_connectivity(20),
        ),
        (
            "straight_40_inlet",
            lambda: TestStraightChannelAxis().test_inlet_has_fluid(40),
        ),
        (
            "straight_40_outlet",
            lambda: TestStraightChannelAxis().test_outlet_has_fluid(40),
        ),
        (
            "straight_40_connected",
            lambda: TestStraightChannelAxis().test_flow_connectivity(40),
        ),
        (
            "straight_span_flow_axis",
            lambda: TestStraightChannelAxis().test_channels_span_flow_axis(),
        ),
        (
            "straight_porosity",
            lambda: TestStraightChannelAxis().test_porosity_reasonable(),
        ),
        (
            "straight_mesh_convention",
            lambda: (
                TestStraightChannelAxis().test_consistent_with_mesh_or_grid_convention()
            ),
        ),
        (
            "straight_vertical_fins_12",
            lambda: (
                TestStraightChannelAxis().test_default_vertical_fins_contact_x_min_and_x_max(
                    12
                )
            ),
        ),
        (
            "straight_vertical_fins_20",
            lambda: (
                TestStraightChannelAxis().test_default_vertical_fins_contact_x_min_and_x_max(
                    20
                )
            ),
        ),
        (
            "straight_vertical_fins_24",
            lambda: (
                TestStraightChannelAxis().test_default_vertical_fins_contact_x_min_and_x_max(
                    24
                )
            ),
        ),
        (
            "straight_horizontal_ablation",
            lambda: (
                TestStraightChannelAxis().test_horizontal_orientation_ablation_layout()
            ),
        ),
        (
            "straight_baseplate_voxels",
            lambda: (
                TestStraightChannelAxis().test_baseplate_voxels_adds_solid_layer_at_x_min()
            ),
        ),
        (
            "straight_invalid_params",
            lambda: (
                TestStraightChannelAxis().test_invalid_orientation_and_baseplate_raise()
            ),
        ),
        (
            "serpentine_inlet_outlet",
            lambda: TestSerpentineChannelAxis().test_inlet_outlet_have_fluid(),
        ),
        (
            "serpentine_connected",
            lambda: TestSerpentineChannelAxis().test_flow_connectivity(),
        ),
        (
            "pin_fin_inlet_outlet",
            lambda: TestPinFinAxis().test_inlet_outlet_have_fluid(),
        ),
        ("pin_fin_connected", lambda: TestPinFinAxis().test_flow_connectivity()),
    ]

    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {name}: {e}")
            failed += 1
        except (
            OSError,
            ValueError,
            KeyError,
            RuntimeError,
            TypeError,
            ArithmeticError,
        ) as e:
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed out of {len(tests)} tests")
    sys.exit(1 if failed > 0 else 0)
