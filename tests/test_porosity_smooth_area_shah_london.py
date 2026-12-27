"""Unit and regression tests for Stage 3 porosity, Stage 4 smooth wetted area,
Shah-London Poiseuille calibration, and upper-tail Reynolds diagnostics.
"""

import json

import numpy as np
import pytest

from stage3_geometry.channels3d import generate_straight_channel_3d
from stage3_geometry.tpms3d import (
    generate_diamond_3d,
    generate_gyroid_3d,
    generate_primitive_3d,
)
from stage4_sim import boundary_conditions, mesh_or_grid, metrics, runner, solver


class TestStraightChannelFractionalPorosity:
    """Verify exact fractional-pitch channel slicing removes porosity distortion."""

    @pytest.mark.parametrize("num_channels", [5, 8, 10, 12, 20])
    @pytest.mark.parametrize("orientation", ["vertical", "horizontal"])
    def test_porosity_within_half_voxel_per_channel_at_res40(
        self, num_channels, orientation
    ):
        resolution = 40
        target = 0.50
        vol, meta = generate_straight_channel_3d(
            params={
                "num_channels": num_channels,
                "channel_width_fraction": target,
                "orientation": orientation,
            },
            resolution=resolution,
        )
        porosity = float(np.mean(vol))
        max_tol = 0.5 * num_channels / resolution + 1e-12
        assert abs(porosity - target) <= max_tol, (
            f"N={num_channels}, orientation={orientation}: "
            f"porosity={porosity:.4f}, target={target}, tol={max_tol:.4f}"
        )
        assert meta["orientation"] == orientation

    def test_supports_both_even_and_odd_channel_voxel_widths(self):
        # N=5 at res=40, f=0.50 -> exact even width 4 voxels, porosity 0.50
        vol5, _ = generate_straight_channel_3d(
            {"num_channels": 5, "channel_width_fraction": 0.50}, resolution=40
        )
        assert float(np.mean(vol5)) == pytest.approx(0.50, abs=1e-12)
        assert mesh_or_grid._mean_contiguous_run_length(
            vol5[0, :, 0].astype(bool)
        ) == pytest.approx(4.0)

        # N=10 at res=40, f=0.50 -> exact even width 2 voxels, porosity 0.50
        vol10, _ = generate_straight_channel_3d(
            {"num_channels": 10, "channel_width_fraction": 0.50}, resolution=40
        )
        assert float(np.mean(vol10)) == pytest.approx(0.50, abs=1e-12)
        assert mesh_or_grid._mean_contiguous_run_length(
            vol10[0, :, 0].astype(bool)
        ) == pytest.approx(2.0)

        # N=8 at res=40, f=0.50 -> exact 0.50 porosity (20/40 fluid columns, mean run length 2.5)
        vol8, _ = generate_straight_channel_3d(
            {"num_channels": 8, "channel_width_fraction": 0.50}, resolution=40
        )
        assert float(np.mean(vol8)) == pytest.approx(0.50, abs=1e-12)
        assert mesh_or_grid._mean_contiguous_run_length(
            vol8[0, :, 0].astype(bool)
        ) == pytest.approx(2.5)

        # N=20 at res=40, f=0.50 -> exact odd width 1 voxel, porosity 0.50 (no banker's rounding collapse)
        vol20, _ = generate_straight_channel_3d(
            {"num_channels": 20, "channel_width_fraction": 0.50}, resolution=40
        )
        assert float(np.mean(vol20)) == pytest.approx(0.50, abs=1e-12)
        assert mesh_or_grid._mean_contiguous_run_length(
            vol20[0, :, 0].astype(bool)
        ) == pytest.approx(1.0)

        # N=12 at res=40, f=0.50 -> porosity 0.50 (no longer collapsed to 0.30)
        vol12, _ = generate_straight_channel_3d(
            {"num_channels": 12, "channel_width_fraction": 0.50}, resolution=40
        )
        assert float(np.mean(vol12)) == pytest.approx(0.50, abs=1e-12)


class TestSmoothWettedAreaAndFallback:
    """Verify marching-cubes TPMS interior wetted area and Cauchy-Crofton fallback."""

    ANALYTICAL_UNIT_CELL_AREA = {
        "gyroid": 3.0914,
        "diamond": 3.8378,
        "primitive": 2.3451,
    }
    GENERATORS = {
        "gyroid": generate_gyroid_3d,
        "diamond": generate_diamond_3d,
        "primitive": generate_primitive_3d,
    }

    @pytest.mark.parametrize("family", ["gyroid", "diamond", "primitive"])
    @pytest.mark.parametrize("resolution,voxel_size_mm", [(40, 0.50), (80, 0.25)])
    def test_tpms_smooth_interior_area_within_5_percent_of_analytical(
        self, family, resolution, voxel_size_mm
    ):
        n_cells_per_axis = 4
        wavelength_px = resolution / n_cells_per_axis
        vol, _ = self.GENERATORS[family](
            {"wavelength_px": wavelength_px, "threshold": 0.0},
            resolution=resolution,
        )
        mask = vol.astype(bool)
        dx = voxel_size_mm / 1000.0
        v_fluid = float(np.sum(mask)) * (dx**3)

        # Analytical minimal-surface area across 4^3 = 64 unit cells
        l_cell = wavelength_px * dx
        a_analytical = (
            self.ANALYTICAL_UNIT_CELL_AREA[family] * (n_cells_per_axis**3) * (l_cell**2)
        )

        # Voxel face counting inflates area by ~1.47x - 1.60x
        dh_voxel = mesh_or_grid.compute_hydraulic_diameter(
            mask,
            voxel_size_mm=voxel_size_mm,
            include_outer_walls=False,
            area_method="voxel",
        )
        a_voxel = 4.0 * v_fluid / dh_voxel
        assert a_voxel / a_analytical > 1.45

        # Marching-cubes smooth area is within 5% of analytical minimal-surface area
        dh_smooth = mesh_or_grid.compute_hydraulic_diameter(
            mask,
            voxel_size_mm=voxel_size_mm,
            include_outer_walls=False,
            area_method="marching_cubes",
        )
        a_smooth = 4.0 * v_fluid / dh_smooth
        rel_err = abs(a_smooth - a_analytical) / a_analytical
        assert rel_err <= 0.05, (
            f"{family} res={resolution} dx={voxel_size_mm}mm: "
            f"a_smooth/a_ana={a_smooth / a_analytical:.4f} (rel_err={rel_err:.4f})"
        )

    def test_cauchy_crofton_fallback_on_degenerate_grid(self):
        # 1-voxel-thick grid cannot run 3D marching cubes -> must fall back cleanly to 2/3 factor
        mask = np.zeros((1, 10, 10), dtype=bool)
        mask[0, 2:8, :] = True

        dh_mc = mesh_or_grid.compute_hydraulic_diameter(
            mask,
            voxel_size_mm=0.5,
            include_outer_walls=True,
            area_method="marching_cubes",
        )
        dh_cc = mesh_or_grid.compute_hydraulic_diameter(
            mask,
            voxel_size_mm=0.5,
            include_outer_walls=True,
            area_method="cauchy_crofton",
        )
        assert dh_mc == pytest.approx(dh_cc, rel=1e-12)

    def test_axis_aligned_straight_channel_area_exact(self):
        # Single rectangular duct of height 6, width 2, length 20 at dx=0.5mm
        vol = np.zeros((8, 6, 20), dtype=np.uint8)
        vol[2:8, 2:4, :] = 1
        dx = 0.0005
        h = 6 * dx
        w = 2 * dx
        expected_dh = 2.0 * h * w / (h + w)

        dh = mesh_or_grid.compute_hydraulic_diameter(
            vol.astype(bool),
            voxel_size_mm=0.5,
            include_outer_walls=True,
            area_method="voxel",
        )
        assert dh == pytest.approx(expected_dh, rel=1e-12)

    def test_invalid_area_method_raises(self):
        with pytest.raises(ValueError, match="Unsupported area_method"):
            mesh_or_grid.compute_hydraulic_diameter(
                np.ones((4, 4, 4), dtype=bool), area_method="invalid_method"
            )


class TestShahLondonPoiseuilleCalibration:
    """Verify Shah-London Po(AR), k_lam = 2*D_h^2/Po, and C0 continuity."""

    @pytest.mark.parametrize(
        "aspect_ratio,expected_po",
        [
            (1.0, 56.92),
            (3.0, 68.38),
            (3.6, 71.28),
            (6.0, 78.82),
        ],
    )
    def test_shah_london_poiseuille_values(self, aspect_ratio, expected_po):
        po = mesh_or_grid.compute_shah_london_poiseuille_number(aspect_ratio)
        assert po == pytest.approx(expected_po, abs=0.05)
        # Symmetry: Po(AR) == Po(1 / AR)
        assert mesh_or_grid.compute_shah_london_poiseuille_number(
            1.0 / aspect_ratio
        ) == pytest.approx(po, rel=1e-12)

    def test_circular_default_preserves_dh_squared_over_32(self):
        mask = np.ones((10, 10, 20), dtype=bool)
        d_h = mesh_or_grid.compute_hydraulic_diameter(mask, voxel_size_mm=0.2)
        k_default = mesh_or_grid.compute_calibrated_fluid_permeability(
            mask, voxel_size_mm=0.2
        )
        k_po64 = mesh_or_grid.compute_calibrated_fluid_permeability(
            mask, voxel_size_mm=0.2, poiseuille_number=64.0
        )
        assert k_default == pytest.approx((d_h**2) / 32.0, rel=1e-12)
        assert k_po64 == pytest.approx((d_h**2) / 32.0, rel=1e-12)

    @pytest.mark.parametrize("po", [56.92, 64.0, 68.38, 71.28, 78.82, 96.0])
    def test_c0_continuity_at_re_2300_and_4000(self, po):
        eps = 1e-6
        f_2300_lo = mesh_or_grid.compute_darcy_friction_factor(
            2300.0 - eps, poiseuille_number=po
        )
        f_2300_at = mesh_or_grid.compute_darcy_friction_factor(
            2300.0, poiseuille_number=po
        )
        f_2300_hi = mesh_or_grid.compute_darcy_friction_factor(
            2300.0 + eps, poiseuille_number=po
        )
        assert f_2300_lo == pytest.approx(f_2300_at, rel=1e-7)
        assert f_2300_hi == pytest.approx(f_2300_at, rel=1e-7)

        f_4000_lo = mesh_or_grid.compute_darcy_friction_factor(
            4000.0 - eps, poiseuille_number=po
        )
        f_4000_at = mesh_or_grid.compute_darcy_friction_factor(
            4000.0, poiseuille_number=po
        )
        f_4000_hi = mesh_or_grid.compute_darcy_friction_factor(
            4000.0 + eps, poiseuille_number=po
        )
        assert f_4000_lo == pytest.approx(f_4000_at, rel=1e-7)
        assert f_4000_hi == pytest.approx(f_4000_at, rel=1e-7)

        # Ratio is exactly 1.0 at Re=2300 and continuous across Re=2300
        r_2300_at = mesh_or_grid.compute_friction_factor_ratio(
            2300.0, poiseuille_number=po
        )
        r_2300_hi = mesh_or_grid.compute_friction_factor_ratio(
            2300.0 + eps, poiseuille_number=po
        )
        assert r_2300_at == pytest.approx(1.0, abs=1e-12)
        assert r_2300_hi == pytest.approx(1.0, rel=1e-6)

    @pytest.mark.parametrize(
        "h_vox,w_vox",
        [(4, 4), (6, 3), (6, 2), (12, 2)],  # AR = 1:1, 2:1, 3:1, 6:1
    )
    def test_rectangular_laminar_drag_matches_shah_london_within_1_percent(
        self, h_vox, w_vox
    ):
        # Enclosed rectangular channel embedded in solid walls
        nz = 20
        vol = np.zeros((h_vox + 2, w_vox + 2, nz), dtype=np.uint8)
        vol[1 : 1 + h_vox, 1 : 1 + w_vox, :] = 1
        voxel_size_mm = 0.5
        dx = voxel_size_mm / 1000.0
        ar = h_vox / w_vox
        expected_po = mesh_or_grid.compute_shah_london_poiseuille_number(ar)

        grid = mesh_or_grid.setup_simulation_grid(
            vol,
            voxel_size_mm=voxel_size_mm,
            geometry_metadata={
                "type": "3d_straight_channel",
                "orientation": "vertical",
            },
        )
        assert grid["area_method"] == "voxel"
        assert grid["poiseuille_number"] == pytest.approx(expected_po, rel=1e-6)

        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=10.0, friction_model="turbulent_dw"
        )
        res = solver.run_flow_simulation(grid, bc)
        assert res["converged"] is True
        assert res["friction_diagnostics"]["bulk_flow_regime"] == "laminar"

        # Verify simulated laminar Poiseuille number matches Shah-London within 1%
        # Using Dirichlet spacing L = (nz - 1) * dx:
        # dP = (Po / 2) * mu * v_mean * L / D_h^2  =>  Po_sim = 2 * dP * D_h^2 / (mu * v_mean * L)
        dp = res["pumping_power_scaling"]["scaled_pressure_drop_pa"]
        q = res["pumping_power_scaling"]["scaled_flow_rate_m3_s"]
        a_cross = (h_vox * dx) * (w_vox * dx)
        v_mean = q / a_cross
        d_h = grid["hydraulic_diameter_m"]
        length_m = (nz - 1) * dx
        mu = bc["fluid_viscosity_pa_s"]
        po_sim = 2.0 * dp * (d_h**2) / (mu * v_mean * length_m)

        assert po_sim == pytest.approx(expected_po, rel=0.01)


class TestDiamondP4T00DiagnosticsAndRunner:
    """Regression test for localized transitional flow on diamond_p4_t00 and runner propagation."""

    def test_diamond_p4_t00_at_0_03w_reports_re_p95_and_localized_transition(self):
        vol, meta = generate_diamond_3d(
            {"wavelength_px": 10.0, "threshold": 0.0}, resolution=40
        )
        grid = mesh_or_grid.setup_simulation_grid(
            vol, voxel_size_mm=0.5, geometry_metadata=meta
        )
        assert grid["area_method"] == "marching_cubes"
        assert grid["poiseuille_number"] == pytest.approx(64.0)

        bc = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.03, friction_model="turbulent_dw"
        )
        res = solver.run_flow_simulation(grid, bc)
        assert res["converged"] is True

        fd = res["friction_diagnostics"]
        assert "re_mean" in fd
        assert "re_p95" in fd
        assert "re_max" in fd
        assert "bulk_flow_regime" in fd
        assert "peak_flow_regime" in fd
        assert "localized_transition" in fd

        assert fd["re_mean"] <= mesh_or_grid.RE_LAMINAR_MAX
        assert fd["re_p95"] > mesh_or_grid.RE_LAMINAR_MAX
        assert fd["re_max"] >= fd["re_p95"] >= fd["re_mean"]
        assert fd["bulk_flow_regime"] == "laminar"
        assert fd["peak_flow_regime"] in ("transitional", "turbulent")
        assert fd["localized_transition"] is True
        assert fd["f_eff_over_f_lam"] > 1.0

        # Verify metrics propagation and JSON serializability
        all_metrics = metrics.compute_all_metrics(res, grid, bc)
        mfd = all_metrics["simulated_quantities"]["friction_diagnostics"]
        assert mfd["re_p95"] == pytest.approx(fd["re_p95"], rel=1e-12)
        assert mfd["bulk_flow_regime"] == "laminar"
        assert mfd["peak_flow_regime"] == fd["peak_flow_regime"]
        assert mfd["localized_transition"] is True
        json.dumps(all_metrics)

    def test_runner_passes_geometry_metadata_into_setup_simulation_grid(self, tmp_path):
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=50.0, friction_model="turbulent_dw"
        )

        # Straight-channel candidate -> voxel area + Shah-London Po(AR)
        vol_sc, meta_sc = generate_straight_channel_3d(
            {"num_channels": 4, "channel_width_fraction": 0.50}, resolution=16
        )
        res_sc = runner.simulate_and_save_candidate(
            candidate_id="straight_test",
            volume=vol_sc,
            candidate_data={
                "provenance": {"stage": "stage3_geometry"},
                "metadata": meta_sc,
            },
            boundary_conditions=bc,
            output_dir=tmp_path,
            config={"mode": "test"},
            voxel_size_mm=0.5,
        )
        assert res_sc["saved"] is True
        assert res_sc["grid"]["area_method"] == "voxel"
        # 16 tall x 2 wide -> AR = 8.0 -> Po(8.0) ≈ 82.3
        expected_po_sc = mesh_or_grid.compute_shah_london_poiseuille_number(8.0)
        assert res_sc["grid"]["poiseuille_number"] == pytest.approx(
            expected_po_sc, rel=1e-6
        )
        assert res_sc["provenance"]["simulation"]["grid"]["area_method"] == "voxel"
        assert res_sc["provenance"]["simulation"]["grid"][
            "poiseuille_number"
        ] == pytest.approx(expected_po_sc, rel=1e-6)

        # TPMS gyroid candidate -> marching_cubes area + Po=64.0
        vol_tpms, meta_tpms = generate_gyroid_3d(
            {"wavelength_px": 8.0, "threshold": 0.0}, resolution=16
        )
        res_tpms = runner.simulate_and_save_candidate(
            candidate_id="gyroid_test",
            volume=vol_tpms,
            candidate_data={
                "provenance": {"stage": "stage3_geometry"},
                "metadata": meta_tpms,
            },
            boundary_conditions=bc,
            output_dir=tmp_path,
            config={"mode": "test"},
            voxel_size_mm=0.5,
        )
        assert res_tpms["saved"] is True
        assert res_tpms["grid"]["area_method"] == "marching_cubes"
        assert res_tpms["grid"]["poiseuille_number"] == pytest.approx(64.0)
        assert (
            res_tpms["provenance"]["simulation"]["grid"]["area_method"]
            == "marching_cubes"
        )
