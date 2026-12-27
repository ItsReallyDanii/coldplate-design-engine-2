"""Regression tests for Stage 5 pressure-cap enforcement, Stage 3 cumulative
channel width allocation, and Stage 4 serpentine/pin-fin drag calibration.
"""

import json

import numpy as np
import pytest

from stage3_geometry import channels3d
from stage4_sim import (
    boundary_conditions as s4_bc,
)
from stage4_sim import (
    mesh_or_grid,
)
from stage4_sim import (
    runner as s4_runner,
)
from stage4_sim import (
    solver as s4_solver,
)
from stage5_thermal import (
    boundary_conditions as s5_bc,
)
from stage5_thermal import (
    cli as s5_cli,
)
from stage5_thermal import (
    compare as s5_compare,
)
from stage5_thermal import (
    load_cases as s5_load,
)


class TestStage3CumulativeChannelAllocation:
    """Verify exact target porosity and contiguous channels on odd-pitch grids."""

    @pytest.mark.parametrize("num_channels", [5, 8, 10, 12, 16, 20])
    @pytest.mark.parametrize("orientation", ["vertical", "horizontal"])
    def test_exact_half_porosity_and_contiguous_channels_at_res40(
        self, num_channels, orientation
    ):
        resolution = 40
        vol, meta = channels3d.generate_straight_channel_3d(
            params={
                "num_channels": num_channels,
                "channel_width_fraction": 0.5,
                "orientation": orientation,
            },
            resolution=resolution,
        )
        assert vol.shape == (resolution, resolution, resolution)
        assert float(np.mean(vol)) == pytest.approx(0.50, abs=1e-12)

        # Slice along the channel-slicing axis and count fluid columns and contiguous runs
        profile = (
            vol[0, :, 0].astype(bool)
            if orientation == "vertical"
            else vol[:, 0, 0].astype(bool)
        )
        assert int(np.sum(profile)) == 20
        padded = np.concatenate(([False], profile, [False]))
        n_contiguous = int(np.sum(np.diff(padded.astype(np.int8)) == 1))
        assert n_contiguous == num_channels
        assert meta["num_channels"] == num_channels


class TestStage4SerpentineCalibration:
    """Verify Shah-London Po(AR) and U-turn bend minor losses for 3d_serpentine_channel."""

    @pytest.mark.parametrize("num_passes,width_px", [(3, 4), (3, 6), (4, 4), (4, 6)])
    def test_serpentine_pressure_drop_within_15_pct_of_analytical_at_0_15w(
        self, num_passes, width_px
    ):
        # 20 x 20 x 4 mm plate at dx = 0.5 mm -> (8, 40, 40)
        vol_full, meta = channels3d.generate_serpentine_channel_3d(
            {"channel_width_px": width_px, "num_passes": num_passes},
            resolution=40,
        )
        vol_plate = vol_full[:8, :, :]
        voxel_size_mm = 0.5
        dx = voxel_size_mm / 1000.0

        # Backward-compatible 2-tuple return from infer_geometry_calibration
        area_method, po_inferred = mesh_or_grid.infer_geometry_calibration(
            vol_plate.astype(bool), meta
        )
        assert area_method == "voxel"

        h_m = 8 * dx
        w_m = float(meta["effective_channel_width_px"]) * dx
        expected_ar = max(h_m, w_m) / min(h_m, w_m)
        expected_po = mesh_or_grid.compute_shah_london_poiseuille_number(expected_ar)
        assert po_inferred == pytest.approx(expected_po, rel=1e-6)

        grid = mesh_or_grid.setup_simulation_grid(
            vol_plate, voxel_size_mm=voxel_size_mm, geometry_metadata=meta
        )
        expected_k_minor = (
            float(meta["num_u_turns"]) * mesh_or_grid.DEFAULT_SERPENTINE_K_BEND
        )
        assert grid["k_minor"] == pytest.approx(expected_k_minor, rel=1e-6)
        assert grid["poiseuille_number"] == pytest.approx(expected_po, rel=1e-6)

        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15,
            friction_model="turbulent_dw",
        )
        res = s4_solver.run_flow_simulation(grid, bc)
        assert res["converged"] is True
        assert res["k_minor"] == pytest.approx(expected_k_minor, rel=1e-6)

        # Analytical Shah-London + U-turn bend loss reference at P_pump = 0.15 W
        rho = bc["fluid_density_kg_m3"]
        mu = bc["fluid_viscosity_pa_s"]
        a_ch = h_m * w_m
        d_h_ana = 2.0 * h_m * w_m / (h_m + w_m)
        l_path = float(np.sum(vol_plate == 1)) * (dx**3) / a_ch
        q_ana = 1e-4
        for _ in range(100):
            v = q_ana / a_ch
            re = rho * v * d_h_ana / mu
            f = mesh_or_grid.compute_darcy_friction_factor(
                re, poiseuille_number=expected_po
            )
            dp_ana = (f * l_path / d_h_ana + expected_k_minor) * 0.5 * rho * (v**2)
            q_ana = q_ana * (0.15 / (dp_ana * q_ana)) ** (1.0 / 3.0)

        dp_sim = res["pumping_power_scaling"]["scaled_pressure_drop_pa"]
        rel_err = abs(dp_sim - dp_ana) / dp_ana
        assert rel_err <= 0.15, (
            f"Serpentine {num_passes}-pass w={width_px}px: "
            f"dP_sim={dp_sim:.1f} Pa vs dP_ana={dp_ana:.1f} Pa (rel_err={rel_err:.2%})"
        )

    def test_serpentine_explicit_overrides_preserved(self):
        vol_full, meta = channels3d.generate_serpentine_channel_3d(
            {"channel_width_px": 4, "num_passes": 3}, resolution=20
        )
        vol_plate = vol_full[:4, :, :]
        grid = mesh_or_grid.setup_simulation_grid(
            vol_plate,
            voxel_size_mm=0.5,
            geometry_metadata=meta,
            area_method="cauchy_crofton",
            poiseuille_number=64.0,
        )
        assert grid["area_method"] == "cauchy_crofton"
        assert grid["poiseuille_number"] == pytest.approx(64.0)

        bc = s4_bc.get_matched_boundary_conditions(
            reference_pressure_drop_pa=100.0, friction_model="turbulent_dw"
        )
        res = s4_solver.run_flow_simulation(grid, bc, solver_params={"k_minor": 0.0})
        assert res["converged"] is True
        assert res["k_minor"] == pytest.approx(0.0)


class TestStage4PinFinJakobAndExtrudedArea:
    """Verify 2D pi/4 extruded wetted area and Jakob inline cylinder-bank drag."""

    @pytest.mark.parametrize("n_pins,diam_px", [(5, 4), (8, 3)])
    def test_pin_fin_extruded_pi_over_4_area_and_jakob_drag_at_0_15w(
        self, n_pins, diam_px
    ):
        vol_full, meta = channels3d.generate_pin_fin_3d(
            {"pin_diameter_px": diam_px, "nx_pins": n_pins, "ny_pins": n_pins},
            resolution=40,
        )
        vol_plate = vol_full[:8, :, :]
        mask = vol_plate.astype(bool)
        voxel_size_mm = 0.5
        dx = voxel_size_mm / 1000.0

        # Verify _compute_smooth_interior_wetted_area uses exact 2D pi/4 factor
        faces_x = int(np.sum(mask[:-1, :, :] != mask[1:, :, :]))
        faces_y = int(np.sum(mask[:, :-1, :] != mask[:, 1:, :]))
        faces_z = int(np.sum(mask[:, :, :-1] != mask[:, :, 1:]))
        assert faces_x == 0
        n_int = faces_x + faces_y + faces_z
        a_smooth = mesh_or_grid._compute_smooth_interior_wetted_area(mask, dx, n_int)
        assert a_smooth == pytest.approx((np.pi / 4.0) * n_int * (dx**2), rel=1e-12)

        grid = mesh_or_grid.setup_simulation_grid(
            vol_plate, voxel_size_mm=voxel_size_mm, geometry_metadata=meta
        )
        assert grid["drag_model"] == "pin_fin_jakob"
        assert "pin_fin_geometry" in grid

        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15,
            friction_model="turbulent_dw",
        )
        res = s4_solver.run_flow_simulation(grid, bc)
        assert res["converged"] is True
        assert res["friction_diagnostics"]["drag_model"] == "pin_fin_jakob"

        # Analytical Jakob inline cylinder-bank reference at P_pump = 0.15 W
        rho = bc["fluid_density_kg_m3"]
        mu = bc["fluid_viscosity_pa_s"]
        pin_geom = grid["pin_fin_geometry"]
        q_ana = 1e-4
        for _ in range(100):
            dp_ana = mesh_or_grid.compute_pin_fin_jakob_pressure_drop(
                q_ana, pin_geom, rho, mu
            )
            q_ana = q_ana * (0.15 / (dp_ana * q_ana)) ** (1.0 / 3.0)

        dp_sim = res["pumping_power_scaling"]["scaled_pressure_drop_pa"]
        rel_err = abs(dp_sim - dp_ana) / dp_ana
        assert rel_err <= 0.15, (
            f"PinFin {n_pins}x{n_pins} d={diam_px}px: "
            f"dP_sim={dp_sim:.1f} Pa vs dP_jakob={dp_ana:.1f} Pa (rel_err={rel_err:.2%})"
        )

    def test_pin_fin_explicit_poiseuille_override_uses_darcy_weisbach(self):
        vol_full, meta = channels3d.generate_pin_fin_3d(
            {"pin_diameter_px": 4, "nx_pins": 4, "ny_pins": 4}, resolution=20
        )
        vol_plate = vol_full[:4, :, :]
        grid = mesh_or_grid.setup_simulation_grid(
            vol_plate, voxel_size_mm=0.5, geometry_metadata=meta
        )
        bc = s4_bc.get_matched_boundary_conditions(
            reference_pressure_drop_pa=100.0, friction_model="turbulent_dw"
        )
        res = s4_solver.run_flow_simulation(
            grid, bc, solver_params={"poiseuille_number": 64.0}
        )
        assert res["converged"] is True
        assert res["friction_diagnostics"]["drag_model"] == "darcy_weisbach"


class TestStage5PressureCapEnforcement:
    """Verify Stage 5 rejects > 30 kPa candidates, fails closed, and reports exclusions."""

    def _make_mock_stage5_result(
        self,
        candidate_id: str,
        r_th: float,
        t_max: float,
        dp_pa: float,
        max_dp_pa: float | None = 30000.0,
        exceeds: bool | None = None,
        feasible: bool | None = None,
    ):
        if exceeds is None:
            exceeds = bool(max_dp_pa is not None and dp_pa > max_dp_pa)
        if feasible is None:
            feasible = not exceeds
        return {
            "candidate_id": candidate_id,
            "max_pressure_drop_pa": max_dp_pa,
            "exceeds_max_pressure_drop": exceeds,
            "pressure_cap_feasible": feasible,
            "metrics": {
                "thermal_simulated_quantities": {
                    "thermal_resistance": {"thermal_resistance_k_w": r_th},
                    "temperature_statistics": {
                        "T_max_c": t_max,
                        "T_mean_c": t_max - 5.0,
                    },
                    "uniformity": {"temperature_spread_c": 10.0},
                },
                "flow_simulated_quantities": {
                    "pressure_drop": {
                        "pressure_drop_pa": dp_pa,
                        "max_pressure_drop_pa": max_dp_pa,
                        "exceeds_max_pressure_drop": exceeds,
                        "pressure_cap_feasible": feasible,
                    }
                },
                "solver_info": {
                    "max_pressure_drop_pa": max_dp_pa,
                    "exceeds_max_pressure_drop": exceeds,
                    "pressure_cap_feasible": feasible,
                },
            },
            "boundary_conditions": s5_bc.get_matched_thermal_boundary_conditions(),
        }

    def test_compare_excludes_infeasible_from_best_candidate_and_lists_in_report(self):
        infeasible = self._make_mock_stage5_result(
            "cand_infeasible_fine_10ch",
            r_th=0.12,
            t_max=37.0,
            dp_pa=52208.99,
            max_dp_pa=30000.0,
        )
        feasible = self._make_mock_stage5_result(
            "cand_feasible_wide_3ch",
            r_th=0.22,
            t_max=47.0,
            dp_pa=24832.80,
            max_dp_pa=30000.0,
        )

        ranked = s5_compare.rank_candidates_by_thermal_performance(
            [infeasible, feasible]
        )
        assert [r["candidate_id"] for r in ranked] == ["cand_feasible_wide_3ch"]

        comp = s5_compare.compute_comparison_metrics([infeasible, feasible])
        assert comp["n_feasible_candidates"] == 1
        assert comp["n_infeasible_candidates"] == 1
        assert comp["thermal_resistance"]["best_candidate"] == "cand_feasible_wide_3ch"
        assert comp["peak_temperature"]["best_candidate"] == "cand_feasible_wide_3ch"
        assert len(comp["infeasible_candidates"]) == 1
        assert (
            comp["infeasible_candidates"][0]["candidate_id"]
            == "cand_infeasible_fine_10ch"
        )
        assert comp["infeasible_candidates"][0]["pressure_drop_pa"] == pytest.approx(
            52208.99
        )

        summary_md = s5_compare.generate_comparison_summary(
            [infeasible, feasible], comp
        )
        assert "## Infeasible Candidates (Excluded from Ranking)" in summary_md
        assert "cand_infeasible_fine_10ch" in summary_md
        assert "52208.99" in summary_md

    def test_compare_fails_closed_on_mismatched_pressure_caps(self):
        r1 = self._make_mock_stage5_result(
            "cand_a", 0.20, 45.0, 20000.0, max_dp_pa=30000.0
        )
        r2 = self._make_mock_stage5_result(
            "cand_b", 0.25, 50.0, 22000.0, max_dp_pa=50000.0
        )
        r3 = self._make_mock_stage5_result(
            "cand_c", 0.25, 50.0, 22000.0, max_dp_pa=None
        )

        with pytest.raises(ValueError, match="Mismatched max_pressure_drop_pa"):
            s5_compare.compute_comparison_metrics([r1, r2], fail_closed=True)

        with pytest.raises(ValueError, match="Mismatched max_pressure_drop_pa"):
            s5_compare.compute_comparison_metrics([r1, r3], fail_closed=True)

    def test_compare_fails_closed_when_zero_feasible_candidates_remain(self):
        r1 = self._make_mock_stage5_result(
            "cand_inf_1", 0.12, 37.0, 52208.99, max_dp_pa=30000.0
        )
        r2 = self._make_mock_stage5_result(
            "cand_inf_2", 0.15, 40.0, 41000.0, max_dp_pa=30000.0
        )

        with pytest.raises(ValueError, match="Zero feasible candidates remain"):
            s5_compare.compute_comparison_metrics([r1, r2], fail_closed=True)

        with pytest.raises(ValueError, match="Zero feasible candidates remain"):
            s5_compare.compute_comparison_metrics([r1], fail_closed=True)

    def test_end_to_end_stage4_to_stage5_pressure_cap_at_0_50w(self, tmp_path):
        """End-to-end Stage 4 -> Stage 5 validation at 0.50 W with 30 kPa cap."""
        stage4_dir = tmp_path / "stage4_out"
        stage5_dir = tmp_path / "stage5_out"
        stage4_dir.mkdir()

        # Construct fine high-dP candidate (> 30 kPa at 0.50 W) and wide feasible candidate (<= 30 kPa)
        vol_fine, meta_fine = channels3d.generate_straight_channel_3d(
            {"num_channels": 10, "channel_width_fraction": 0.50},
            height_mm=2.0,
            resolution=20,
        )
        vol_wide, meta_wide = channels3d.generate_straight_channel_3d(
            {"num_channels": 3, "channel_width_fraction": 0.50},
            height_mm=2.0,
            resolution=20,
        )

        bc_s4 = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.50,
            max_pressure_drop_pa=30000.0,
            friction_model="turbulent_dw",
        )

        s4_results = []
        for cid, vol, meta in [
            ("cand_infeasible_fine_10ch", vol_fine, meta_fine),
            ("cand_feasible_wide_3ch", vol_wide, meta_wide),
        ]:
            res = s4_runner.simulate_and_save_candidate(
                candidate_id=cid,
                volume=vol,
                candidate_data={
                    "provenance": {"stage": "stage3_geometry"},
                    "metadata": meta,
                },
                boundary_conditions=bc_s4,
                output_dir=stage4_dir,
                config={"mode": "test", "bc_mode": "equal_pumping_power"},
                voxel_size_mm=0.06,
            )
            assert res["saved"] is True
            s4_results.append(res)

        s4_runner.finalize_stage4_run(
            s4_results, stage4_dir, {"mode": "test", "target_pumping_power_w": 0.50}
        )

        # Verify Stage 4 preserved uncapped pressure drop and recorded feasibility flags
        fine_scaling = s4_results[0]["simulation_result"]["pumping_power_scaling"]
        wide_scaling = s4_results[1]["simulation_result"]["pumping_power_scaling"]
        assert fine_scaling["scaled_pressure_drop_pa"] > 30000.0
        assert fine_scaling["exceeds_max_pressure_drop"] is True
        assert fine_scaling["pressure_cap_feasible"] is False
        assert wide_scaling["scaled_pressure_drop_pa"] <= 30000.0
        assert wide_scaling["exceeds_max_pressure_drop"] is False
        assert wide_scaling["pressure_cap_feasible"] is True

        # Stage 5 selection excludes infeasible candidate by default
        selected = s5_load.select_candidates_for_thermal(str(stage4_dir))
        assert selected == ["cand_feasible_wide_3ch"]

        # End-to-end Stage 5 validation run
        s5_out = s5_cli.run_thermal_validation(
            stage4_dir=str(stage4_dir),
            output_dir=str(stage5_dir),
            mode="test",
            baseplate_voxels=2,
        )
        assert s5_out["status"] == "success"
        comp = s5_out["comparison"]
        assert comp["thermal_resistance"]["best_candidate"] == "cand_feasible_wide_3ch"
        assert comp["n_feasible_candidates"] == 1
        assert comp["n_infeasible_candidates"] == 1
        assert (
            comp["infeasible_candidates"][0]["candidate_id"]
            == "cand_infeasible_fine_10ch"
        )
        assert comp["infeasible_candidates"][0]["pressure_drop_pa"] == pytest.approx(
            fine_scaling["scaled_pressure_drop_pa"], rel=1e-6
        )

        # Verify Stage 5 provenance propagates pressure-cap metadata
        prov_path = stage5_dir / "cand_feasible_wide_3ch" / "provenance.json"
        with open(prov_path) as f:
            prov = json.load(f)
        assert prov["stage4_source"]["max_pressure_drop_pa"] == pytest.approx(30000.0)
        assert prov["stage4_source"]["exceeds_max_pressure_drop"] is False
        assert prov["stage4_source"]["pressure_cap_feasible"] is True

        # Verify summary markdown includes excluded infeasible candidate
        summary_md = (stage5_dir / "thermal_comparison_summary.md").read_text()
        assert "Infeasible Candidates" in summary_md
        assert "cand_infeasible_fine_10ch" in summary_md
