"""Tests for Stage 1 baseline generators."""

import sys
import time
from pathlib import Path

import numpy as np
import pytest

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from stage1_2d.generators import (
    generate_baseline_mask,
    generate_diamond_2d_proxy,
    generate_gyroid_2d_proxy,
    generate_pin_fin,
    generate_primitive_2d_proxy,
    generate_serpentine_channel,
    generate_straight_channel,
)
from stage1_2d.schemas import BaselineFamily, GridConfig


@pytest.fixture
def test_grid():
    """Standard test grid."""
    return GridConfig(nx=100, ny=100, dx=1e-4, dy=1e-4)


class TestStraightChannel:
    """Tests for straight channel generator."""

    def test_deterministic(self, test_grid):
        """Test deterministic generation with same seed."""
        mask1, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        mask2, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        assert np.array_equal(mask1, mask2), "Same seed should produce same mask"

    def test_different_seeds(self, test_grid):
        """Test different seeds can produce different masks."""
        mask1, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        mask2, _ = generate_straight_channel(test_grid, 4, 0.5, seed=43)
        # Masks might be identical for simple straight channels, so just check they're valid
        assert mask1.shape == mask2.shape

    def test_output_shape(self, test_grid):
        """Test output has correct shape."""
        mask, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        assert mask.shape == (test_grid.ny, test_grid.nx)

    def test_binary_values(self, test_grid):
        """Test mask contains only binary values."""
        mask, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        assert set(np.unique(mask)) <= {0, 1}, "Mask should be binary"

    def test_porosity_range(self, test_grid):
        """Test porosity is in reasonable range."""
        mask, _ = generate_straight_channel(test_grid, 4, 0.5, seed=42)
        porosity = mask.mean()
        assert 0.0 <= porosity <= 1.0, "Porosity should be in [0, 1]"
        assert porosity > 0.1, "Should have some open area"


class TestSerpentineChannel:
    """Tests for serpentine channel generator."""

    def test_deterministic(self, test_grid):
        """Test deterministic generation."""
        mask1, _ = generate_serpentine_channel(test_grid, 10, 15, 3, seed=42)
        mask2, _ = generate_serpentine_channel(test_grid, 10, 15, 3, seed=42)
        assert np.array_equal(mask1, mask2)

    def test_output_shape(self, test_grid):
        """Test output has correct shape."""
        mask, _ = generate_serpentine_channel(test_grid, 10, 15, 3, seed=42)
        assert mask.shape == (test_grid.ny, test_grid.nx)

    def test_binary_values(self, test_grid):
        """Test binary values."""
        mask, _ = generate_serpentine_channel(test_grid, 10, 15, 3, seed=42)
        assert set(np.unique(mask)) <= {0, 1}


class TestPinFin:
    """Tests for pin-fin generator."""

    def test_deterministic(self, test_grid):
        """Test deterministic generation."""
        mask1, _ = generate_pin_fin(test_grid, 8, 25, False, seed=42)
        mask2, _ = generate_pin_fin(test_grid, 8, 25, False, seed=42)
        assert np.array_equal(mask1, mask2)

    def test_output_shape(self, test_grid):
        """Test output has correct shape."""
        mask, _ = generate_pin_fin(test_grid, 8, 25, False, seed=42)
        assert mask.shape == (test_grid.ny, test_grid.nx)

    def test_binary_values(self, test_grid):
        """Test binary values."""
        mask, _ = generate_pin_fin(test_grid, 8, 25, False, seed=42)
        assert set(np.unique(mask)) <= {0, 1}

    def test_offset_vs_aligned(self, test_grid):
        """Test offset vs aligned patterns."""
        mask_aligned, meta_aligned = generate_pin_fin(test_grid, 8, 25, False, seed=42)
        mask_offset, meta_offset = generate_pin_fin(test_grid, 8, 25, True, seed=42)

        # Should produce different patterns
        assert not np.array_equal(mask_aligned, mask_offset)

    @staticmethod
    def _reference_pin_fin(
        grid: GridConfig,
        pin_diameter_px: int,
        pin_spacing_px: int,
        offset_rows: bool,
    ):
        """Full-grid sqrt reference implementation for parity testing."""
        mask = np.ones((grid.ny, grid.nx), dtype=np.uint8)
        y, x = np.ogrid[: grid.ny, : grid.nx]
        pin_radius = pin_diameter_px / 2.0
        num_pins = 0

        for i, y_center in enumerate(
            range(pin_spacing_px // 2, grid.ny, pin_spacing_px)
        ):
            x_offset = (pin_spacing_px // 2) if (offset_rows and i % 2 == 1) else 0
            for x_center in range(
                pin_spacing_px // 2 + x_offset, grid.nx, pin_spacing_px
            ):
                dist = np.sqrt((x - x_center) ** 2 + (y - y_center) ** 2)
                mask[dist <= pin_radius] = 0
                num_pins += 1

        metadata = {
            "pin_diameter_px": pin_diameter_px,
            "pin_spacing_px": pin_spacing_px,
            "offset_rows": offset_rows,
            "num_pins": num_pins,
        }
        return mask, metadata

    @pytest.mark.parametrize(
        "nx,ny,pin_diameter_px,pin_spacing_px,offset_rows",
        [
            # Even diameter, aligned
            (64, 64, 8, 16, False),
            # Even diameter, staggered
            (64, 64, 8, 16, True),
            # Odd diameter, aligned
            (64, 64, 7, 15, False),
            # Odd diameter, staggered
            (64, 64, 9, 15, True),
            # Overlapping pins (diameter > spacing)
            (64, 64, 20, 12, True),
            # Edge clipping (large diameter near borders)
            (40, 35, 30, 14, True),
            # Zero diameter (single-pixel center)
            (50, 50, 0, 10, False),
            # Negative diameter (no solid pixels, num_pins unchanged)
            (50, 50, -6, 10, True),
            # Non-square grid with odd spacing
            (73, 47, 11, 13, True),
        ],
    )
    def test_exact_parity_with_full_grid_reference(
        self, nx, ny, pin_diameter_px, pin_spacing_px, offset_rows
    ):
        """Local bbox + squared distance must match full-grid sqrt reference exactly."""
        grid = GridConfig(nx=nx, ny=ny, dx=1e-4, dy=1e-4)
        mask, meta = generate_pin_fin(
            grid, pin_diameter_px, pin_spacing_px, offset_rows, seed=42
        )
        ref_mask, ref_meta = self._reference_pin_fin(
            grid, pin_diameter_px, pin_spacing_px, offset_rows
        )

        assert mask.dtype == np.uint8
        assert np.array_equal(mask, ref_mask)
        assert meta == ref_meta

    def test_scaling_speedup_and_parity_256(self):
        """Verify 256x256 mask parity and significant speedup over full-grid scan."""
        grid = GridConfig(nx=256, ny=256, dx=1e-4, dy=1e-4)

        # Warmup
        generate_pin_fin(grid, 8, 16, True, seed=42)

        t0 = time.perf_counter()
        ref_mask, ref_meta = self._reference_pin_fin(grid, 8, 16, True)
        ref_elapsed = time.perf_counter() - t0

        t1 = time.perf_counter()
        mask, meta = generate_pin_fin(grid, 8, 16, True, seed=42)
        opt_elapsed = time.perf_counter() - t1

        assert np.array_equal(mask, ref_mask)
        assert meta == ref_meta
        assert opt_elapsed < ref_elapsed / 3.0, (
            f"Expected >=3x speedup on 256x256, got {ref_elapsed / opt_elapsed:.2f}x "
            f"(opt={opt_elapsed * 1000:.2f} ms, ref={ref_elapsed * 1000:.2f} ms)"
        )


class TestTPMSProxies:
    """Tests for TPMS-adjacent 2D proxy generators."""

    def test_gyroid_deterministic(self, test_grid):
        """Test gyroid proxy deterministic generation."""
        mask1, _ = generate_gyroid_2d_proxy(test_grid, 25, 0.0, seed=42)
        mask2, _ = generate_gyroid_2d_proxy(test_grid, 25, 0.0, seed=42)
        assert np.array_equal(mask1, mask2)

    def test_diamond_deterministic(self, test_grid):
        """Test diamond proxy deterministic generation."""
        mask1, _ = generate_diamond_2d_proxy(test_grid, 25, 0.0, seed=42)
        mask2, _ = generate_diamond_2d_proxy(test_grid, 25, 0.0, seed=42)
        assert np.array_equal(mask1, mask2)

    def test_primitive_deterministic(self, test_grid):
        """Test primitive proxy deterministic generation."""
        mask1, _ = generate_primitive_2d_proxy(test_grid, 25, 0.0, seed=42)
        mask2, _ = generate_primitive_2d_proxy(test_grid, 25, 0.0, seed=42)
        assert np.array_equal(mask1, mask2)

    def test_all_proxies_labeled(self, test_grid):
        """Test all TPMS proxies are honestly labeled."""
        _, meta_g = generate_gyroid_2d_proxy(test_grid, 25, 0.0, seed=42)
        _, meta_d = generate_diamond_2d_proxy(test_grid, 25, 0.0, seed=42)
        _, meta_p = generate_primitive_2d_proxy(test_grid, 25, 0.0, seed=42)

        assert meta_g["is_2d_proxy"] is True
        assert meta_g["not_true_3d_gyroid"] is True

        assert meta_d["is_2d_proxy"] is True
        assert meta_d["not_true_3d_diamond"] is True

        assert meta_p["is_2d_proxy"] is True
        assert meta_p["not_true_3d_primitive"] is True

    def test_threshold_effect(self, test_grid):
        """Test threshold changes porosity."""
        mask_low, _ = generate_gyroid_2d_proxy(test_grid, 25, -0.2, seed=42)
        mask_mid, _ = generate_gyroid_2d_proxy(test_grid, 25, 0.0, seed=42)
        mask_high, _ = generate_gyroid_2d_proxy(test_grid, 25, 0.2, seed=42)

        # Different thresholds should give different porosities
        assert mask_low.mean() != mask_mid.mean() or mask_mid.mean() != mask_high.mean()


class TestBaselineMaskInterface:
    """Tests for unified baseline mask interface."""

    def test_all_families_supported(self, test_grid):
        """Test all baseline families can be generated."""
        families_and_params = [
            (
                BaselineFamily.STRAIGHT_CHANNEL,
                {"num_channels": 4, "channel_width_fraction": 0.5},
            ),
            (
                BaselineFamily.SERPENTINE_CHANNEL,
                {"channel_width_px": 10, "turn_radius_px": 15, "num_passes": 3},
            ),
            (
                BaselineFamily.PIN_FIN,
                {"pin_diameter_px": 8, "pin_spacing_px": 25, "offset_rows": False},
            ),
            (BaselineFamily.GYROID_2D, {"wavelength_px": 25, "threshold": 0.0}),
            (BaselineFamily.DIAMOND_2D, {"wavelength_px": 25, "threshold": 0.0}),
            (BaselineFamily.PRIMITIVE_2D, {"wavelength_px": 25, "threshold": 0.0}),
        ]

        for family, params in families_and_params:
            mask, metadata = generate_baseline_mask(family, test_grid, params, seed=42)
            assert mask.shape == (test_grid.ny, test_grid.nx)
            assert set(np.unique(mask)) <= {0, 1}
            assert isinstance(metadata, dict)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
