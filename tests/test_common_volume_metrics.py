"""Unit tests for shared 3D volume metrics in src/common/volume_metrics.py."""

from unittest.mock import patch

import numpy as np
import pytest
from scipy import ndimage

import common
from common.volume_metrics import compute_connectivity_stats, compute_mask_edt_stats
from stage3_geometry import validate
from stage6_structural import manufacturability


class TestVolumeMetricsExports:
    """Verify top-level exports from common."""

    def test_top_level_common_exports(self):
        assert common.compute_mask_edt_stats is compute_mask_edt_stats
        assert common.compute_connectivity_stats is compute_connectivity_stats


class TestComputeMaskEdtStats:
    """Direct tests for compute_mask_edt_stats."""

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_empty_mask_returns_zeros(self, dtype):
        mask = np.zeros((10, 10, 10), dtype=dtype)
        stats = compute_mask_edt_stats(mask, voxel_size_mm=0.25)

        assert stats == {
            "min_diameter_voxels": 0.0,
            "min_diameter_mm": 0.0,
            "mean_diameter_mm": 0.0,
        }
        assert all(isinstance(v, float) for v in stats.values())

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_single_channel_known_geometry(self, dtype):
        mask = np.zeros((12, 12, 12), dtype=dtype)
        mask[3:9, 3:9, :] = 1 if dtype is np.uint8 else True

        voxel_size_mm = 0.25
        stats = compute_mask_edt_stats(mask, voxel_size_mm=voxel_size_mm)

        # Surface voxels of the channel are 1 voxel from background -> min diameter = 2.0 voxels
        assert stats["min_diameter_voxels"] == pytest.approx(2.0)
        assert stats["min_diameter_mm"] == pytest.approx(2.0 * voxel_size_mm)
        assert stats["mean_diameter_mm"] > stats["min_diameter_mm"]

    def test_uint8_and_bool_masks_produce_identical_stats(self):
        mask_u8 = np.zeros((16, 16, 16), dtype=np.uint8)
        mask_u8[4:12, 4:12, 2:14] = 1
        mask_bool = mask_u8.astype(bool)

        stats_u8 = compute_mask_edt_stats(mask_u8, voxel_size_mm=0.2)
        stats_bool = compute_mask_edt_stats(mask_bool, voxel_size_mm=0.2)

        assert stats_u8 == stats_bool

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_all_foreground_mask(self, dtype):
        mask = np.ones((8, 8, 8), dtype=dtype)
        stats = compute_mask_edt_stats(mask, voxel_size_mm=0.25)

        assert stats["min_diameter_voxels"] > 0.0
        assert stats["min_diameter_mm"] == pytest.approx(
            stats["min_diameter_voxels"] * 0.25
        )
        assert stats["mean_diameter_mm"] >= stats["min_diameter_mm"]


class TestComputeConnectivityStats:
    """Direct tests for compute_connectivity_stats."""

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_empty_mask_returns_zeros(self, dtype):
        mask = np.zeros((10, 10, 10), dtype=dtype)
        stats = compute_connectivity_stats(mask)

        assert stats == {
            "num_components": 0,
            "largest_component_size": 0,
            "largest_component_fraction": 0.0,
        }
        assert isinstance(stats["num_components"], int)
        assert isinstance(stats["largest_component_size"], int)
        assert isinstance(stats["largest_component_fraction"], float)

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_all_foreground_mask_single_component(self, dtype):
        mask = np.ones((8, 8, 8), dtype=dtype)
        stats = compute_connectivity_stats(mask)

        assert stats == {
            "num_components": 1,
            "largest_component_size": 8 * 8 * 8,
            "largest_component_fraction": 1.0,
        }

    @pytest.mark.parametrize("dtype", [np.uint8, bool])
    def test_multi_component_volume(self, dtype):
        mask = np.zeros((20, 20, 20), dtype=dtype)
        val = 1 if dtype is np.uint8 else True
        mask[1:5, 1:5, 1:5] = val  # 64 voxels
        mask[10:12, 10:12, 10:12] = val  # 8 voxels
        mask[15:17, 15:17, 15:17] = val  # 8 voxels

        stats = compute_connectivity_stats(mask)

        assert stats["num_components"] == 3
        assert stats["largest_component_size"] == 64
        assert stats["largest_component_fraction"] == pytest.approx(64 / 80)

    def test_reuses_precomputed_labeled_mask(self):
        mask = np.zeros((12, 12, 12), dtype=bool)
        mask[2:6, 2:6, 2:6] = True
        precomputed = ndimage.label(mask)

        with patch("common.volume_metrics.ndimage.label") as mock_label:
            stats = compute_connectivity_stats(mask, labeled_mask=precomputed)

        mock_label.assert_not_called()
        assert stats == {
            "num_components": 1,
            "largest_component_size": 64,
            "largest_component_fraction": 1.0,
        }


class TestStage3AndStage6Parity:
    """Verify Stage 3 and Stage 6 edge cases and cross-stage parity."""

    def test_stage3_and_stage6_edt_parity(self):
        vol_u8 = np.zeros((20, 20, 20), dtype=np.uint8)
        vol_u8[5:15, 5:15, :] = 1
        vol_bool = vol_u8.astype(bool)
        voxel_size = 0.25

        s3 = validate.estimate_minimum_feature_size(vol_u8, voxel_size=voxel_size)
        s6_wall = manufacturability.check_minimum_wall_thickness(vol_bool, voxel_size)
        s6_feat = manufacturability.check_minimum_feature_size(vol_bool, voxel_size)

        assert s3["min_wall_thickness_mm"] == pytest.approx(
            s6_wall["min_wall_thickness_mm"]
        )
        assert s3["min_channel_diameter_mm"] == pytest.approx(
            s6_feat["min_channel_diameter_mm"]
        )

    def test_stage6_empty_volume_edge_cases(self):
        empty_bool = np.zeros((10, 10, 10), dtype=bool)

        trapped = manufacturability.check_trapped_volumes(
            empty_bool, voxel_size_mm=0.25
        )
        assert trapped == {
            "num_fluid_components": 0,
            "largest_component_fraction": 0.0,
            "has_trapped_volumes": False,
            "passes": True,
            "failure_mode": None,
            "label": "GEOMETRIC",
            "method": "connected_component_analysis",
        }

        feat = manufacturability.check_minimum_feature_size(
            empty_bool, voxel_size_mm=0.25, min_feature_mm=0.5
        )
        assert feat["min_channel_diameter_mm"] == 0.0
        assert feat["mean_channel_diameter_mm"] == 0.0
        assert feat["passes"] is False
        assert feat["failure_mode"] == "feature_too_small"

    def test_stage6_all_fluid_wall_thickness_empty_solid(self):
        all_fluid = np.ones((10, 10, 10), dtype=bool)

        wall = manufacturability.check_minimum_wall_thickness(
            all_fluid, voxel_size_mm=0.25, min_thickness_mm=0.5
        )
        assert wall["min_wall_thickness_mm"] == 0.0
        assert wall["mean_wall_thickness_mm"] == 0.0
        assert wall["passes"] is False
        assert wall["failure_mode"] == "wall_too_thin"

    def test_stage6_trapped_volumes_multiple_components(self):
        vol = np.zeros((20, 20, 20), dtype=bool)
        vol[1:5, 1:5, 1:5] = True  # 64 voxels
        vol[10:14, 10:14, 10:14] = True  # 64 voxels

        trapped = manufacturability.check_trapped_volumes(vol, voxel_size_mm=0.25)
        assert trapped["num_fluid_components"] == 2
        assert trapped["largest_component_fraction"] == pytest.approx(0.5)
        assert trapped["has_trapped_volumes"] is True
        assert trapped["passes"] is False
        assert trapped["failure_mode"] == "trapped_internal_volumes"
