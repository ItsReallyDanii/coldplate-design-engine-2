"""Unit tests for enclosed-duct hydraulic diameter and Stage 4 control reconstruction.

Verifies:
1. Outer lateral duct walls (x=0, x=-1, y=0, y=-1) are included in
   ``compute_hydraulic_diameter`` by default, while open inlet/outlet faces
   (z=0, z=-1) are excluded.
2. Exact analytical match ``2 * Lx * Ly / (Lx + Ly)`` for all-fluid ducts
   without relying on a discontinuous fallback branch.
3. Continuity from porosity 1.0 down to sparse obstructions (specifically
   ``single_obstruction_20`` dropping from 13.9429 mm to 1.7123 mm).
4. Optional ``include_outer_walls=False`` ablation mode.
5. Automatic propagation through ``compute_calibrated_fluid_permeability``,
   ``setup_simulation_grid``, ``compute_permeability_field``, and Stage 5
   ``compute_convective_field``.
6. ``reconstruct_geometry_from_metadata`` handling both ``type`` and
   ``geometry_type`` keys for ``uniform_channel`` and ``single_obstruction``.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from stage4_sim import mesh_or_grid as s4_grid
from stage5_thermal import boundary_conditions as s5_bc
from stage5_thermal import coupling as s5_coupling
from stage5_thermal import load_cases as s5_load

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_single_obstruction(nx: int, ny: int, nz: int) -> np.ndarray:
    vol = np.ones((nx, ny, nz), dtype=np.uint8)
    vol[
        int(nx * 0.40) : int(nx * 0.60),
        int(ny * 0.40) : int(ny * 0.60),
        int(nz * 0.20) : int(nz * 0.80),
    ] = 0
    return vol


class TestComputeHydraulicDiameterOuterWalls:
    """Verify enclosed-duct hydraulic diameter behavior."""

    @pytest.mark.parametrize(
        "shape,voxel_size_mm",
        [
            ((20, 20, 20), 0.1),
            ((50, 50, 50), 0.1),
            ((20, 40, 15), 0.1),
            ((1, 1, 10), 0.2),
        ],
    )
    def test_all_fluid_duct_matches_analytical_without_fallback(
        self, shape, voxel_size_mm
    ):
        nx, ny, nz = shape
        fluid_mask = np.ones(shape, dtype=bool)
        dx = voxel_size_mm / 1000.0
        lx = nx * dx
        ly = ny * dx
        expected_dh = 2.0 * lx * ly / (lx + ly)

        d_h = s4_grid.compute_hydraulic_diameter(
            fluid_mask, voxel_size_mm=voxel_size_mm
        )
        assert np.isclose(d_h, expected_dh, rtol=1e-12)

    def test_single_obstruction_20_drops_from_13_9429mm_to_1_7123mm(self):
        vol = _make_single_obstruction(20, 20, 20)
        fluid_mask = vol == 1
        assert np.isclose(np.mean(fluid_mask), 0.976, atol=1e-12)

        d_h_all_fluid = s4_grid.compute_hydraulic_diameter(
            np.ones((20, 20, 20), dtype=bool), voxel_size_mm=0.1
        )
        d_h_enclosed = s4_grid.compute_hydraulic_diameter(
            fluid_mask, voxel_size_mm=0.1, include_outer_walls=True
        )
        d_h_open = s4_grid.compute_hydraulic_diameter(
            fluid_mask, voxel_size_mm=0.1, include_outer_walls=False
        )

        # Enclosed-duct value is ~1.7123 mm and strictly below the 2.0 mm all-fluid duct
        assert np.isclose(d_h_enclosed * 1000.0, 1.7123, atol=1e-4)
        assert d_h_enclosed < d_h_all_fluid

        # Open-wall ablation reproduces the ~13.9429 mm jump (~8.143x D_h, ~66.306x k_fluid)
        assert np.isclose(d_h_open * 1000.0, 13.9429, atol=1e-4)
        assert np.isclose(d_h_open / d_h_enclosed, 8.143, atol=1e-3)

        k_enclosed = s4_grid.compute_calibrated_fluid_permeability(
            fluid_mask, voxel_size_mm=0.1, include_outer_walls=True
        )
        k_open = s4_grid.compute_calibrated_fluid_permeability(
            fluid_mask, voxel_size_mm=0.1, include_outer_walls=False
        )
        assert np.isclose(k_open / k_enclosed, 66.306, atol=1e-2)

    def test_continuity_from_porosity_one_no_upward_jump(self):
        """Adding any solid obstruction to an all-fluid duct strictly lowers D_h."""
        base_mask = np.ones((20, 20, 20), dtype=bool)
        d_h_base = s4_grid.compute_hydraulic_diameter(base_mask, voxel_size_mm=0.1)

        # Single solid voxel in the interior (porosity = 7999 / 8000 = 0.999875)
        tiny_obs = base_mask.copy()
        tiny_obs[10, 10, 10] = False
        d_h_tiny = s4_grid.compute_hydraulic_diameter(tiny_obs, voxel_size_mm=0.1)

        # Larger central obstruction (porosity = 0.976)
        med_obs = _make_single_obstruction(20, 20, 20) == 1
        d_h_med = s4_grid.compute_hydraulic_diameter(med_obs, voxel_size_mm=0.1)

        assert d_h_med < d_h_tiny < d_h_base
        # Continuity: single-voxel obstruction should perturb D_h only slightly (< 1%)
        assert (d_h_base - d_h_tiny) / d_h_base < 0.01

    def test_inlet_and_outlet_z_faces_not_counted_as_wetted_walls(self):
        """Varying axial length nz on a uniform duct must not change D_h."""
        d_h_short = s4_grid.compute_hydraulic_diameter(
            np.ones((20, 20, 5), dtype=bool), voxel_size_mm=0.1
        )
        d_h_long = s4_grid.compute_hydraulic_diameter(
            np.ones((20, 20, 50), dtype=bool), voxel_size_mm=0.1
        )
        assert np.isclose(d_h_short, d_h_long, rtol=1e-12)

    def test_downstream_propagation_stage4_and_stage5(self):
        """setup_simulation_grid, permeability, and Stage 5 coupling inherit enclosed-duct D_h."""
        vol = _make_single_obstruction(20, 20, 20)
        fluid_mask = vol == 1
        expected_dh = s4_grid.compute_hydraulic_diameter(fluid_mask, voxel_size_mm=0.1)
        expected_k = (expected_dh**2) / 32.0

        grid = s4_grid.setup_simulation_grid(vol, voxel_size_mm=0.1)
        assert np.isclose(grid["hydraulic_diameter_m"], expected_dh, rtol=1e-12)
        assert np.isclose(grid["k_fluid_m2"], expected_k, rtol=1e-12)

        k_field = s4_grid.compute_permeability_field(fluid_mask, voxel_size_mm=0.1)
        assert np.allclose(k_field[fluid_mask], expected_k, rtol=1e-12)

        # Stage 5 compute_convective_field uses enclosed-duct D_h as length_scale_m
        bc5 = s5_bc.get_matched_thermal_boundary_conditions()
        vz_val = 0.5
        velocity = {
            "vx": np.zeros(vol.shape, dtype=np.float64),
            "vy": np.zeros(vol.shape, dtype=np.float64),
            "vz": np.where(fluid_mask, vz_val, 0.0),
        }
        h_field = s5_coupling.compute_convective_field(
            velocity, fluid_mask, voxel_size_mm=0.1, boundary_conditions=bc5
        )
        expected_h = s5_bc.estimate_convective_coefficient_array(
            np.full(int(np.sum(fluid_mask)), vz_val),
            bc5,
            length_scale_m=expected_dh,
            channel_length_m=vol.shape[2] * 0.0001,
        )
        assert np.allclose(h_field[fluid_mask], expected_h, rtol=1e-12)


class TestControlGeometryReconstruction:
    """Verify reconstruct_geometry_from_metadata for control geometries."""

    @pytest.mark.parametrize("key", ["type", "geometry_type"])
    def test_reconstruct_uniform_channel_accepts_both_keys(self, key):
        meta = {key: "uniform_channel", "dimensions": {"nx": 16, "ny": 12, "nz": 20}}
        vol = s5_load.reconstruct_geometry_from_metadata(meta)
        assert vol.shape == (16, 12, 20)
        assert vol.dtype == np.uint8
        assert np.all(vol == 1)

    @pytest.mark.parametrize("key", ["type", "geometry_type"])
    def test_reconstruct_single_obstruction_accepts_both_keys(self, key):
        meta = {key: "single_obstruction", "dimensions": {"nx": 20, "ny": 20, "nz": 20}}
        vol = s5_load.reconstruct_geometry_from_metadata(meta)
        expected = _make_single_obstruction(20, 20, 20)
        assert vol.shape == (20, 20, 20)
        assert vol.dtype == np.uint8
        assert np.array_equal(vol, expected)

    def test_reconstruct_control_from_shape_and_resolution_fallbacks(self):
        vol_shape = s5_load.reconstruct_geometry_from_metadata(
            {"geometry_type": "uniform_channel", "shape": [10, 12, 14]}
        )
        assert vol_shape.shape == (10, 12, 14)

        vol_res = s5_load.reconstruct_geometry_from_metadata(
            {"type": "single_obstruction", "resolution": 30}
        )
        assert vol_res.shape == (30, 30, 30)
        assert np.array_equal(vol_res, _make_single_obstruction(30, 30, 30))

    def test_unsupported_geometry_type_raises_value_error(self):
        with pytest.raises(
            ValueError, match="Unsupported geometry type: unknown_shape"
        ):
            s5_load.reconstruct_geometry_from_metadata(
                {"geometry_type": "unknown_shape"}
            )
