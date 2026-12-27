"""Tests for Stage 1 metrics engine."""

import sys
from pathlib import Path

import numpy as np
import pytest

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from stage1_2d.metrics import (
    compute_all_metrics,
    get_metric_definitions,
    get_metric_schema_version,
)
from stage1_2d.schemas import MetricCategory


@pytest.fixture
def simple_channel_mask():
    """Simple straight channel mask for testing."""
    mask = np.zeros((100, 100), dtype=np.uint8)
    mask[40:60, :] = 1  # Horizontal channel from left to right
    return mask


@pytest.fixture
def disconnected_mask():
    """Mask with disconnected regions."""
    mask = np.zeros((100, 100), dtype=np.uint8)
    mask[:, 20:30] = 1
    mask[:, 70:80] = 1  # Disconnected second channel
    return mask


class TestMetricDefinitions:
    """Tests for metric definitions."""

    def test_all_metrics_defined(self):
        """Test all metrics have definitions."""
        definitions = get_metric_definitions()
        assert len(definitions) > 0

        # Check all expected metrics are present
        expected_metrics = [
            "porosity",
            "wetted_perimeter_proxy",
            "flow_connectivity_score",
            "hydraulic_diameter_proxy",
            "heat_exchange_area_proxy",
        ]

        for metric in expected_metrics:
            assert metric in definitions

    def test_proxy_metrics_labeled(self):
        """Test all proxy metrics are honestly labeled."""
        definitions = get_metric_definitions()

        for name, definition in definitions.items():
            if "_proxy" in name:
                assert definition.is_proxy is True, f"{name} should be marked as proxy"
                assert len(definition.limitations) > 0, (
                    f"{name} should have limitations"
                )

    def test_non_proxy_metrics_not_labeled(self):
        """Test non-proxy metrics are not incorrectly labeled."""
        definitions = get_metric_definitions()

        # Porosity should not be a proxy
        assert definitions["porosity"].is_proxy is False

    def test_all_categories_valid(self):
        """Test all metrics have valid categories."""
        definitions = get_metric_definitions()

        for definition in definitions.values():
            assert isinstance(definition.category, MetricCategory)

    def test_schema_version_exists(self):
        """Test metric schema version is defined."""
        version = get_metric_schema_version()
        assert isinstance(version, str)
        assert len(version) > 0


class TestMetricComputation:
    """Tests for metric computation."""

    def test_porosity_calculation(self, simple_channel_mask):
        """Test porosity calculation."""
        metrics = compute_all_metrics(simple_channel_mask)

        porosity = metrics["porosity"].value
        expected_porosity = simple_channel_mask.mean()

        assert abs(porosity - expected_porosity) < 1e-10

    def test_all_metrics_computed(self, simple_channel_mask):
        """Test all metrics are computed."""
        metrics = compute_all_metrics(simple_channel_mask)
        definitions = get_metric_definitions()

        assert set(metrics.keys()) == set(definitions.keys())

    def test_connectivity_score_connected(self, simple_channel_mask):
        """Test connectivity score for connected mask."""
        metrics = compute_all_metrics(simple_channel_mask)

        connectivity = metrics["flow_connectivity_score"].value
        assert connectivity == 1.0, "Fully connected mask should have score 1.0"

    def test_connectivity_score_disconnected(self, disconnected_mask):
        """Test connectivity score for disconnected mask."""
        metrics = compute_all_metrics(disconnected_mask)

        connectivity = metrics["flow_connectivity_score"].value
        assert connectivity < 1.0, "Disconnected mask should have score < 1.0"

    def test_dead_zone_fraction(self, simple_channel_mask):
        """Test dead zone fraction for simple horizontal channel."""
        metrics = compute_all_metrics(simple_channel_mask, "left", "right")

        dead_zone = metrics["dead_zone_fraction"].value
        # Simple vertical channel should have low/no dead zones
        assert 0.0 <= dead_zone <= 0.1

    def test_metric_values_finite(self, simple_channel_mask):
        """Test all metric values are finite."""
        metrics = compute_all_metrics(simple_channel_mask)

        for name, result in metrics.items():
            assert np.isfinite(result.value), f"{name} should be finite"

    def test_metric_values_non_negative(self, simple_channel_mask):
        """Test appropriate metrics are non-negative."""
        metrics = compute_all_metrics(simple_channel_mask)

        non_negative_metrics = [
            "porosity",
            "wetted_perimeter_proxy",
            "min_fluid_feature_px",
            "min_solid_feature_px",
            "dead_zone_fraction",
            "heat_exchange_area_proxy",
        ]

        for metric_name in non_negative_metrics:
            assert metrics[metric_name].value >= 0.0, (
                f"{metric_name} should be non-negative"
            )

    def test_porosity_bounds(self, simple_channel_mask):
        """Test porosity is in [0, 1]."""
        metrics = compute_all_metrics(simple_channel_mask)

        porosity = metrics["porosity"].value
        assert 0.0 <= porosity <= 1.0

    def test_empty_mask_handling(self):
        """Test handling of empty (all solid) mask."""
        empty_mask = np.zeros((100, 100), dtype=np.uint8)

        # Should not crash
        metrics = compute_all_metrics(empty_mask)

        # Porosity should be 0
        assert metrics["porosity"].value == 0.0

    def test_full_mask_handling(self):
        """Test handling of full (all fluid) mask."""
        full_mask = np.ones((100, 100), dtype=np.uint8)

        # Should not crash
        metrics = compute_all_metrics(full_mask)

        # Porosity should be 1
        assert metrics["porosity"].value == 1.0


class TestMetricInvariants:
    """Tests for metric invariants and monotonicity."""

    def test_higher_porosity_means_more_open_area(self):
        """Test porosity correlates with open area."""
        mask_low = np.zeros((100, 100), dtype=np.uint8)
        mask_low[:, 45:55] = 1  # Narrow channel

        mask_high = np.zeros((100, 100), dtype=np.uint8)
        mask_high[:, 30:70] = 1  # Wide channel

        metrics_low = compute_all_metrics(mask_low)
        metrics_high = compute_all_metrics(mask_high)

        assert metrics_high["porosity"].value > metrics_low["porosity"].value


def _reference_dead_zone_fraction(
    mask: np.ndarray,
    inlet_side: str = "left",
    outlet_side: str = "right",
) -> float:
    """Reference dead-zone implementation using iterative binary_dilation."""
    from scipy import ndimage

    inlet_mask = np.zeros_like(mask)
    if inlet_side == "left":
        inlet_mask[:, 0] = mask[:, 0]
    elif inlet_side == "right":
        inlet_mask[:, -1] = mask[:, -1]
    elif inlet_side == "top":
        inlet_mask[0, :] = mask[0, :]
    elif inlet_side == "bottom":
        inlet_mask[-1, :] = mask[-1, :]

    structure = ndimage.generate_binary_structure(2, 2)
    flooded = ndimage.binary_dilation(
        inlet_mask, structure=structure, mask=mask, iterations=-1
    )

    reaches_outlet = False
    if outlet_side == "left":
        reaches_outlet = flooded[:, 0].any()
    elif outlet_side == "right":
        reaches_outlet = flooded[:, -1].any()
    elif outlet_side == "top":
        reaches_outlet = flooded[0, :].any()
    elif outlet_side == "bottom":
        reaches_outlet = flooded[-1, :].any()

    if not reaches_outlet:
        return 1.0

    dead_zones = mask & (~flooded)
    if mask.sum() == 0:
        return 0.0
    return float(dead_zones.sum() / mask.sum())


def _reference_spreading_proxy(mask: np.ndarray) -> float:
    """Reference spreading proxy using the original per-row np.average loop."""
    if mask.size == 0 or mask.sum() == 0:
        return 0.0

    ny, nx = mask.shape
    row_centers = []
    for i in range(ny):
        row = mask[i, :]
        if row.sum() > 0:
            center = np.average(np.arange(nx), weights=row)
            row_centers.append(center)

    if len(row_centers) == 0:
        return 0.0

    return float(1.0 / (1.0 + np.std(row_centers) / nx))


def _reference_all_metric_values(
    mask: np.ndarray,
    inlet_side: str = "left",
    outlet_side: str = "right",
) -> dict:
    """Reference implementation of all 15 Stage 1 metrics matching pre-optimization logic."""
    from scipy import ndimage

    from stage1_2d.masks import (
        check_connectivity,
        check_solid_continuity,
        compute_porosity,
        compute_wetted_perimeter_proxy,
    )
    from stage1_2d.metrics import _compute_tortuosity_proxy

    porosity_val = compute_porosity(mask)
    wetted_perimeter = compute_wetted_perimeter_proxy(mask)

    if mask.sum() == 0:
        min_fluid = 0
        maldist = 0.0
        thermal_uniformity = 0.0
    else:
        fluid_dist = ndimage.distance_transform_edt(mask)
        fluid_vals = fluid_dist[mask > 0]
        min_fluid = int(np.ceil(2 * fluid_vals.min()))
        if fluid_vals.mean() > 0:
            cv = fluid_vals.std() / fluid_vals.mean()
            maldist = float(cv)
            thermal_uniformity = float(1.0 / (1.0 + cv))
        else:
            maldist = 0.0
            thermal_uniformity = 0.0

    solid_mask = 1 - mask
    if solid_mask.sum() == 0:
        min_solid = 0
    else:
        solid_dist = ndimage.distance_transform_edt(solid_mask)
        min_solid = int(np.ceil(2 * solid_dist[solid_mask > 0].min()))

    _, num_islands = check_solid_continuity(mask)
    is_connected, num_components, _ = check_connectivity(mask)
    connectivity_score = (
        1.0 if is_connected else (1.0 / num_components if num_components > 0 else 0.0)
    )
    dead_zone_frac = _reference_dead_zone_fraction(mask, inlet_side, outlet_side)
    area = mask.sum()
    hydraulic_diam = (4.0 * area / wetted_perimeter) if wetted_perimeter > 0 else 0.0
    resistance_proxy = (
        (wetted_perimeter / area) / (porosity_val + 1e-10) if area > 0 else np.inf
    )
    tortuosity = _compute_tortuosity_proxy(mask)
    wall_contact_density = (wetted_perimeter / area) if area > 0 else 0.0
    spreading = _reference_spreading_proxy(mask)

    return {
        "porosity": porosity_val,
        "wetted_perimeter_proxy": wetted_perimeter,
        "min_fluid_feature_px": float(min_fluid),
        "min_solid_feature_px": float(min_solid),
        "solid_continuity_islands": float(num_islands),
        "flow_connectivity_score": connectivity_score,
        "dead_zone_fraction": dead_zone_frac,
        "hydraulic_diameter_proxy": hydraulic_diam,
        "hydraulic_resistance_proxy": resistance_proxy,
        "tortuosity_proxy": tortuosity,
        "maldistribution_proxy": maldist,
        "heat_exchange_area_proxy": wetted_perimeter,
        "wall_contact_density": wall_contact_density,
        "thermal_path_uniformity_proxy": thermal_uniformity,
        "spreading_proxy": spreading,
    }


def _build_baseline_family_masks(size: int = 64):
    """Generate one mask per baseline family for equivalence and regression tests."""
    from stage1_2d.generators import generate_baseline_mask
    from stage1_2d.schemas import BaselineFamily, GridConfig

    grid = GridConfig(nx=size, ny=size, dx=1.0, dy=1.0)
    specs = [
        (
            BaselineFamily.STRAIGHT_CHANNEL,
            {"num_channels": 4, "channel_width_fraction": 0.5},
        ),
        (
            BaselineFamily.SERPENTINE_CHANNEL,
            {"channel_width_px": 6, "turn_radius_px": 6, "num_passes": 4},
        ),
        (
            BaselineFamily.PIN_FIN,
            {"pin_diameter_px": 6, "pin_spacing_px": 14, "offset_rows": True},
        ),
        (BaselineFamily.GYROID_2D, {"wavelength_px": 16, "threshold": 0.0}),
        (BaselineFamily.DIAMOND_2D, {"wavelength_px": 16, "threshold": 0.0}),
        (BaselineFamily.PRIMITIVE_2D, {"wavelength_px": 16, "threshold": 0.0}),
    ]
    return [
        (fam.value, generate_baseline_mask(fam, grid, params, seed=42)[0])
        for fam, params in specs
    ]


def _build_edge_case_masks():
    """Construct edge-case masks covering empty, full, disconnected, stubs, and islands."""
    cases = {}

    # Empty (all solid) and full (all fluid)
    cases["empty"] = np.zeros((40, 40), dtype=np.uint8)
    cases["full"] = np.ones((40, 40), dtype=np.uint8)

    # Disconnected vertical channels (no left-right path, has top-bottom path)
    disc = np.zeros((40, 40), dtype=np.uint8)
    disc[:, 6:12] = 1
    disc[:, 26:32] = 1
    cases["disconnected_vertical"] = disc

    # Dead-end inlet stub only (reaches left/top, not right/bottom)
    stub_only = np.zeros((40, 40), dtype=np.uint8)
    stub_only[15:25, 0:18] = 1
    stub_only[0:15, 25:32] = 1
    cases["dead_end_inlet_stub_only"] = stub_only

    # Connected channel + separate dead-end inlet stub + isolated island + outlet-only stub
    mixed = np.zeros((48, 48), dtype=np.uint8)
    mixed[4:10, :] = 1  # Connects left <-> right
    mixed[16:22, 0:16] = 1  # Dead-end left inlet stub
    mixed[28:34, 32:48] = 1  # Outlet-only right stub
    mixed[38:44, 18:28] = 1  # Isolated interior fluid island
    cases["connected_plus_stub_and_islands"] = mixed

    # Vertical connected channel + top stub + bottom stub + isolated island
    mixed_v = mixed.T.copy()
    cases["vertical_connected_plus_stub_and_islands"] = mixed_v

    return cases


class TestSharedEDTAndLabelReuse:
    """Regression tests ensuring redundant EDT and iterative dilation do not return."""

    def test_compute_all_metrics_calls_edt_at_most_twice(self, monkeypatch):
        """compute_all_metrics calls distance_transform_edt at most twice per mask."""
        from scipy import ndimage

        real_edt = ndimage.distance_transform_edt
        call_count = 0

        def spy_edt(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return real_edt(*args, **kwargs)

        monkeypatch.setattr(ndimage, "distance_transform_edt", spy_edt)

        # Mixed masks across all 6 baseline families: 1 fluid EDT + 1 solid EDT = 2 calls
        for name, mask in _build_baseline_family_masks(size=64):
            call_count = 0
            compute_all_metrics(mask)
            assert call_count <= 2, (
                f"{name} invoked distance_transform_edt {call_count} times"
            )

        # Empty mask: solid only -> 1 call
        call_count = 0
        compute_all_metrics(np.zeros((32, 32), dtype=np.uint8))
        assert call_count == 1

        # Full mask: fluid only -> 1 call
        call_count = 0
        compute_all_metrics(np.ones((32, 32), dtype=np.uint8))
        assert call_count == 1

    def test_no_binary_dilation_in_metrics_or_validation(self, monkeypatch):
        """Neither compute_all_metrics nor load_and_validate_mask calls binary_dilation."""
        from scipy import ndimage

        from stage1_2d.masks import load_and_validate_mask
        from stage1_2d.schemas import GridConfig

        def forbid_binary_dilation(*args, **kwargs):
            raise AssertionError("ndimage.binary_dilation should not be called")

        monkeypatch.setattr(ndimage, "binary_dilation", forbid_binary_dilation)

        grid = GridConfig(nx=64, ny=64, dx=1.0, dy=1.0)
        for _, mask in _build_baseline_family_masks(size=64):
            compute_all_metrics(mask, "left", "right")
            compute_all_metrics(mask, "top", "bottom")
            load_and_validate_mask(mask, grid, check_connectivity_flag=True)
            load_and_validate_mask(mask, grid, check_connectivity_flag=False)

    def test_backward_compatible_helpers_with_optional_precomputed_arrays(
        self, monkeypatch
    ):
        """Helper functions remain directly callable with and without precomputed arrays."""
        from scipy import ndimage

        from stage1_2d.masks import (
            check_connectivity,
            compute_dead_zone_fraction,
            find_minimum_feature_size,
        )
        from stage1_2d.metrics import (
            _compute_maldistribution_proxy,
            _compute_thermal_path_uniformity_proxy,
        )

        mask = _build_edge_case_masks()["connected_plus_stub_and_islands"]

        # Precomputed connectivity labels
        _, num_components, labeled = check_connectivity(mask)
        dz_default = compute_dead_zone_fraction(mask, "left", "right")
        dz_precomputed = compute_dead_zone_fraction(
            mask, "left", "right", labeled=labeled, num_components=num_components
        )
        dz_labeled_only = compute_dead_zone_fraction(
            mask, "left", "right", labeled=labeled
        )
        assert dz_default == dz_precomputed == dz_labeled_only

        # Precomputed distance transform
        fluid_dist = ndimage.distance_transform_edt(mask)
        maldist_default = _compute_maldistribution_proxy(mask)
        therm_default = _compute_thermal_path_uniformity_proxy(mask)
        min_feat_default = find_minimum_feature_size(mask, is_fluid=True)

        # Ensure passing dist skips distance_transform_edt
        def forbid_edt(*args, **kwargs):
            raise AssertionError(
                "distance_transform_edt should not be called when dist is supplied"
            )

        monkeypatch.setattr(ndimage, "distance_transform_edt", forbid_edt)
        assert _compute_maldistribution_proxy(mask, dist=fluid_dist) == maldist_default
        assert (
            _compute_thermal_path_uniformity_proxy(mask, dist=fluid_dist)
            == therm_default
        )
        assert (
            find_minimum_feature_size(mask, is_fluid=True, dist=fluid_dist)
            == min_feat_default
        )


class TestNumericalEquivalence:
    """Exact numerical equivalence tests against the baseline reference implementation."""

    @pytest.mark.parametrize(
        "inlet_side,outlet_side",
        [
            ("left", "right"),
            ("right", "left"),
            ("top", "bottom"),
            ("bottom", "top"),
        ],
    )
    def test_exact_equivalence_all_baseline_families(self, inlet_side, outlet_side):
        """All 15 metrics match reference output exactly on all six baseline families."""
        for name, mask in _build_baseline_family_masks(size=64):
            actual = compute_all_metrics(
                mask, inlet_side=inlet_side, outlet_side=outlet_side
            )
            expected = _reference_all_metric_values(
                mask, inlet_side=inlet_side, outlet_side=outlet_side
            )
            assert (
                set(actual.keys())
                == set(expected.keys())
                == set(get_metric_definitions().keys())
            )
            assert len(actual) == 15
            for key, exp_val in expected.items():
                act_val = actual[key].value
                if np.isinf(exp_val):
                    assert np.isinf(act_val), (
                        f"{name} ({inlet_side}->{outlet_side}) {key}"
                    )
                else:
                    assert act_val == exp_val, (
                        f"Mismatch on {name} ({inlet_side}->{outlet_side}) metric {key}: "
                        f"actual={act_val!r} != expected={exp_val!r}"
                    )

    @pytest.mark.parametrize(
        "inlet_side,outlet_side",
        [
            ("left", "right"),
            ("right", "left"),
            ("top", "bottom"),
            ("bottom", "top"),
        ],
    )
    def test_exact_equivalence_edge_case_masks(self, inlet_side, outlet_side):
        """All 15 metrics match reference output exactly on edge-case masks."""
        for name, mask in _build_edge_case_masks().items():
            actual = compute_all_metrics(
                mask, inlet_side=inlet_side, outlet_side=outlet_side
            )
            expected = _reference_all_metric_values(
                mask, inlet_side=inlet_side, outlet_side=outlet_side
            )
            assert len(actual) == 15
            for key, exp_val in expected.items():
                act_val = actual[key].value
                if np.isinf(exp_val):
                    assert np.isinf(act_val), (
                        f"{name} ({inlet_side}->{outlet_side}) {key}"
                    )
                else:
                    assert act_val == exp_val, (
                        f"Mismatch on {name} ({inlet_side}->{outlet_side}) metric {key}: "
                        f"actual={act_val!r} != expected={exp_val!r}"
                    )


class TestSpreadingProxyVectorization:
    """Unit and regression tests for vectorized _compute_spreading_proxy."""

    def test_spreading_proxy_exact_parity_baseline_families(self):
        """Vectorized _compute_spreading_proxy matches row-loop reference on all 6 baseline families."""
        from stage1_2d.metrics import _compute_spreading_proxy

        for name, mask in _build_baseline_family_masks(size=64):
            actual = _compute_spreading_proxy(mask)
            expected = _reference_spreading_proxy(mask)
            assert actual == expected, (
                f"Mismatch on {name}: actual={actual!r} != expected={expected!r}"
            )

    def test_spreading_proxy_exact_parity_edge_cases_and_dtypes(self):
        """Vectorized _compute_spreading_proxy matches reference on edge cases and dtypes."""
        from stage1_2d.metrics import _compute_spreading_proxy

        rng = np.random.default_rng(12345)

        empty = np.zeros((32, 32), dtype=np.uint8)
        full = np.ones((32, 32), dtype=np.uint8)
        zero_rows = np.zeros((0, 32), dtype=np.uint8)
        zero_cols = np.zeros((32, 0), dtype=np.uint8)

        single_row = np.zeros((32, 32), dtype=np.uint8)
        single_row[10, 5:20] = 1

        sparse_rows = np.zeros((40, 48), dtype=np.uint8)
        sparse_rows[2, 3:8] = 1
        sparse_rows[17, 20:35] = 1
        sparse_rows[39, 40:48] = 1

        bool_mask = sparse_rows.astype(bool)

        # Non-binary uint8 with nx > 255 to guard against uint8 overflow
        non_binary_uint8 = rng.integers(0, 10, size=(20, 300), dtype=np.uint8)
        non_binary_uint8[::3, :] = 0

        # Weighted float64 mask with sparse active rows
        float64_mask = np.zeros((24, 64), dtype=np.float64)
        float64_mask[0, 10:25] = np.linspace(0.25, 2.5, 15)
        float64_mask[11, 0:40] = np.linspace(1.0, 4.0, 40)
        float64_mask[23, 50:64] = 0.5

        cases = [
            ("empty", empty),
            ("full", full),
            ("zero_rows", zero_rows),
            ("zero_cols", zero_cols),
            ("single_row", single_row),
            ("sparse_rows", sparse_rows),
            ("bool_mask", bool_mask),
            ("non_binary_uint8_wide", non_binary_uint8),
            ("float64_mask", float64_mask),
        ]

        assert _compute_spreading_proxy(empty) == 0.0
        assert _compute_spreading_proxy(zero_rows) == 0.0
        assert _compute_spreading_proxy(zero_cols) == 0.0
        assert _compute_spreading_proxy(full) == 1.0
        assert _compute_spreading_proxy(single_row) == 1.0

        for name, mask in cases:
            actual = _compute_spreading_proxy(mask)
            expected = _reference_spreading_proxy(mask)
            assert actual == expected, (
                f"Mismatch on {name}: actual={actual!r} != expected={expected!r}"
            )

    def test_spreading_proxy_does_not_call_np_average(self, monkeypatch):
        """Regression guard ensuring _compute_spreading_proxy never reverts to per-row np.average."""
        from stage1_2d.metrics import _compute_spreading_proxy

        def forbid_average(*args, **kwargs):
            raise AssertionError(
                "np.average should not be called by _compute_spreading_proxy"
            )

        monkeypatch.setattr(np, "average", forbid_average)

        for _, mask in _build_baseline_family_masks(size=64):
            val = _compute_spreading_proxy(mask)
            assert 0.0 <= val <= 1.0
            metrics = compute_all_metrics(mask)
            assert metrics["spreading_proxy"].value == val


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
