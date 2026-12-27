"""Unit and integration tests for Stage 4 -> Stage 5 interfacial_area_scale propagation."""

import json
import logging
import os
import tempfile

import numpy as np
import pytest

from stage3_geometry import channels3d, tpms3d
from stage4_sim import (
    boundary_conditions as s4_bc,
)
from stage4_sim import (
    mesh_or_grid as s4_grid,
)
from stage4_sim import (
    metrics as s4_metrics,
)
from stage4_sim import (
    provenance as s4_prov,
)
from stage4_sim import (
    solver as s4_solver,
)
from stage5_thermal import (
    boundary_conditions as s5_bc,
)
from stage5_thermal import (
    coupling as s5_coupling,
)
from stage5_thermal import (
    io as s5_io,
)
from stage5_thermal import (
    load_cases as s5_load,
)
from stage5_thermal import (
    metrics as s5_metrics,
)
from stage5_thermal import (
    provenance as s5_prov,
)
from stage5_thermal import (
    solver as s5_solver,
)


def _write_stage4_candidate_dir(stage4_dir, cid, sim_res, metrics_s4, prov4):
    cand_dir = stage4_dir / cid
    cand_dir.mkdir(parents=True, exist_ok=True)
    np.save(cand_dir / "pressure_field.npy", sim_res["pressure"])
    np.savez(
        cand_dir / "velocity_field.npz",
        vx=sim_res["velocity"]["vx"],
        vy=sim_res["velocity"]["vy"],
        vz=sim_res["velocity"]["vz"],
    )
    with open(cand_dir / "metrics.json", "w") as f:
        json.dump(metrics_s4, f)
    with open(cand_dir / "solver_info.json", "w") as f:
        json.dump({"converged": bool(sim_res["converged"])}, f)
    with open(cand_dir / "provenance.json", "w") as f:
        json.dump(prov4, f)


def _run_stage4_case(vol, meta, voxel_size_mm, target_power_w=0.15):
    grid = s4_grid.setup_simulation_grid(
        vol, voxel_size_mm=voxel_size_mm, geometry_metadata=meta
    )
    bc_s4 = s4_bc.get_equal_pumping_power_boundary_conditions(
        target_pumping_power_w=target_power_w,
        max_pressure_drop_pa=None,
    )
    sim_res = s4_solver.run_flow_simulation(grid, bc_s4)
    m4 = s4_metrics.compute_all_metrics(sim_res, grid, bc_s4)
    return grid, bc_s4, sim_res, m4


class TestStage4InterfacialAreaScale:
    """Verify Stage 4 computes and persists interfacial_area_scale accurately."""

    def test_straight_channel_and_serpentine_keep_unit_scale(self):
        vol_sc, meta_sc = channels3d.generate_straight_channel_3d(
            {"num_channels": 4, "channel_width_fraction": 0.5}, resolution=16
        )
        grid_sc = s4_grid.setup_simulation_grid(
            vol_sc, voxel_size_mm=0.5, geometry_metadata=meta_sc
        )
        assert grid_sc["area_method"] == "voxel"
        assert grid_sc["interfacial_area_scale"] == 1.0

        vol_serp, meta_serp = channels3d.generate_serpentine_channel_3d(
            {"channel_width_px": 2, "wall_thickness_px": 2, "num_passes": 3},
            resolution=16,
        )
        grid_serp = s4_grid.setup_simulation_grid(
            vol_serp, voxel_size_mm=0.5, geometry_metadata=meta_serp
        )
        assert grid_serp["area_method"] == "voxel"
        assert grid_serp["interfacial_area_scale"] == 1.0

    @pytest.mark.parametrize("family", ["gyroid", "diamond", "primitive", "pin_fin"])
    def test_curved_families_match_a_mc_over_a_voxel_and_stay_in_unit_interval(
        self, family
    ):
        voxel_mm = 0.5
        dx = voxel_mm / 1000.0
        if family == "gyroid":
            vol, meta = tpms3d.generate_gyroid_3d(
                {"threshold": 0.0, "wavelength_px": 10.0}, resolution=20
            )
        elif family == "diamond":
            vol, meta = tpms3d.generate_diamond_3d(
                {"threshold": 0.0, "wavelength_px": 10.0}, resolution=20
            )
        elif family == "primitive":
            vol, meta = tpms3d.generate_primitive_3d(
                {"threshold": 0.0, "wavelength_px": 10.0}, resolution=20
            )
        else:
            vol, meta = channels3d.generate_pin_fin_3d(
                {"pin_diameter_px": 4, "nx_pins": 3, "ny_pins": 3}, resolution=20
            )

        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=voxel_mm, geometry_metadata=meta
        )
        assert grid["area_method"] == "marching_cubes"

        fluid_mask = vol == 1
        n_faces = s4_grid._count_interior_solid_fluid_faces(fluid_mask)
        assert n_faces > 0
        a_mc = s4_grid._compute_smooth_interior_wetted_area(fluid_mask, dx, n_faces)
        a_vox = float(n_faces) * (dx**2)
        expected_scale = min(a_mc / a_vox, 1.0)

        assert 0.0 < grid["interfacial_area_scale"] <= 1.0
        assert grid["interfacial_area_scale"] == pytest.approx(
            expected_scale, rel=1e-12
        )
        # Curved families experience genuine staircase inflation so scale < 1
        assert grid["interfacial_area_scale"] < 0.95

    def test_zero_interior_faces_returns_unit_scale(self):
        all_fluid = np.ones((8, 8, 8), dtype=np.uint8)
        all_solid = np.zeros((8, 8, 8), dtype=np.uint8)
        for vol in (all_fluid, all_solid):
            assert (
                s4_grid.compute_interfacial_area_scale(
                    vol.astype(bool), voxel_size_mm=0.5, area_method="marching_cubes"
                )
                == 1.0
            )
            grid = s4_grid.setup_simulation_grid(
                vol, voxel_size_mm=0.5, area_method="marching_cubes"
            )
            assert grid["interfacial_area_scale"] == 1.0

    def test_stage4_provenance_persists_interfacial_area_scale(self):
        vol, meta = tpms3d.generate_gyroid_3d(
            {"threshold": 0.0, "wavelength_px": 8.0}, resolution=12
        )
        grid, bc_s4, sim_res, m4 = _run_stage4_case(vol, meta, voxel_size_mm=0.5)
        prov4 = s4_prov.create_provenance_record(
            "gyroid_prov_test",
            {"provenance": {}, "metadata": meta},
            sim_res,
            m4,
            bc_s4,
            grid,
            {},
        )
        assert prov4["simulation"]["grid"]["interfacial_area_scale"] == pytest.approx(
            grid["interfacial_area_scale"], rel=1e-12
        )


class TestStage5LoadingFallbackAndBaseplateInvariance:
    """Verify Stage 5 loading, legacy fallback logging, and baseplate invariance."""

    def test_load_stage4_candidate_reads_and_falls_back_with_logging(
        self, tmp_path, caplog
    ):
        cid = "gyroid_load_test"
        voxel_mm = 0.5
        vol, meta = tpms3d.generate_gyroid_3d(
            {"threshold": 0.0, "wavelength_px": 8.0}, height_mm=2.0, resolution=12
        )
        grid, bc_s4, sim_res, m4 = _run_stage4_case(vol, meta, voxel_size_mm=voxel_mm)
        prov4 = s4_prov.create_provenance_record(
            cid, {"provenance": {}, "metadata": meta}, sim_res, m4, bc_s4, grid, {}
        )
        _write_stage4_candidate_dir(tmp_path, cid, sim_res, m4, prov4)

        # Case 1: Provenance contains interfacial_area_scale
        cand = s5_load.load_stage4_candidate(str(tmp_path), cid)
        assert cand["grid_info"]["interfacial_area_scale"] == pytest.approx(
            grid["interfacial_area_scale"], rel=1e-12
        )

        # Case 2: Legacy provenance omits interfacial_area_scale (keeps D_h and area_method)
        cid_legacy = "gyroid_legacy_no_scale"
        prov_legacy = json.loads(json.dumps(prov4))
        prov_legacy["simulation"]["grid"].pop("interfacial_area_scale", None)
        _write_stage4_candidate_dir(tmp_path, cid_legacy, sim_res, m4, prov_legacy)

        with caplog.at_level(logging.INFO, logger="stage5_thermal.load_cases"):
            cand_legacy = s5_load.load_stage4_candidate(str(tmp_path), cid_legacy)

        assert cand_legacy["grid_info"]["interfacial_area_scale"] == pytest.approx(
            grid["interfacial_area_scale"], rel=1e-12
        )
        assert any(
            "interfacial_area_scale" in rec.message and cid_legacy in rec.message
            for rec in caplog.records
        )

        # Case 3: Manual candidate dict omitting interfacial_area_scale in grid_info & provenance
        manual_cand = {
            "candidate_id": "manual_gyroid_legacy",
            "geometry": vol,
            "velocity": sim_res["velocity"],
            "metrics": m4,
            "provenance": prov_legacy,
            "solver_info": {"converged": True},
            "grid_info": {"shape": vol.shape, "voxel_size_mm": voxel_mm},
        }
        with caplog.at_level(logging.INFO, logger="stage5_thermal.coupling"):
            resolved = s5_coupling.resolve_interfacial_area_scale(manual_cand)
        assert resolved == pytest.approx(grid["interfacial_area_scale"], rel=1e-12)
        assert any(
            "interfacial_area_scale" in rec.message
            and "manual_gyroid_legacy" in rec.message
            for rec in caplog.records
        )

    @pytest.mark.parametrize("baseplate_voxels", [1, 2, 4])
    def test_interfacial_area_scale_invariant_to_prepended_baseplate(
        self, baseplate_voxels
    ):
        voxel_mm = 0.5
        vol, meta = tpms3d.generate_diamond_3d(
            {"threshold": 0.0, "wavelength_px": 8.0}, resolution=12
        )
        grid, _, sim_res, m4 = _run_stage4_case(vol, meta, voxel_size_mm=voxel_mm)
        prov4 = {
            "stage": "stage4_sim",
            "stage3_source": {"metadata": meta},
            "simulation": {"grid": {}},  # Force fallback computation on core geometry
        }
        cand = {
            "candidate_id": "diamond_bp_invariance",
            "geometry": vol,
            "velocity": sim_res["velocity"],
            "metrics": m4,
            "provenance": prov4,
            "solver_info": {"converged": True},
            "grid_info": {"shape": vol.shape, "voxel_size_mm": voxel_mm},
        }

        bc_bp = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, baseplate_voxels=baseplate_voxels
        )
        vol_pad, _, _, _, _, scale_bp = s5_coupling._prepare_coupled_thermal_inputs(
            cand, bc_bp
        )
        assert vol_pad.shape[0] == vol.shape[0] + baseplate_voxels
        assert scale_bp == pytest.approx(grid["interfacial_area_scale"], rel=1e-12)


class TestThermalOperatorScalingAndValidation:
    """Verify operator scaling affects only solid-fluid faces and validates inputs."""

    @pytest.mark.parametrize(
        "bad_scale",
        [0.0, -0.5, float("nan"), float("inf"), float("-inf"), True, False, "invalid"],
    )
    def test_invalid_interfacial_area_scale_raises(self, bad_scale):
        vol = np.zeros((4, 4, 4), dtype=bool)
        vol[2:, :, :] = True
        k_field = np.where(vol, 0.6, 200.0)
        h_field = np.where(vol, 5000.0, 0.0)
        bc = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e5)

        with pytest.raises(ValueError, match="interfacial_area_scale"):
            s5_solver.build_thermal_operator(
                vol, 0.5, k_field, h_field, bc, interfacial_area_scale=bad_scale
            )

    def test_scale_above_one_clamps_to_one(self):
        vol = np.zeros((4, 4, 4), dtype=bool)
        vol[2:, :, :] = True
        k_field = np.where(vol, 0.6, 200.0)
        h_field = np.where(vol, 5000.0, 0.0)
        vel = {
            "vx": np.zeros(vol.shape),
            "vy": np.zeros(vol.shape),
            "vz": np.where(vol, 0.2, 0.0),
        }
        bc = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e5)

        res_one = s5_solver.solve_thermal_field(
            vol,
            k_field,
            0.5,
            bc,
            h_field,
            {"method": "direct"},
            velocity=vel,
            interfacial_area_scale=1.0,
        )
        res_clamped = s5_solver.solve_thermal_field(
            vol,
            k_field,
            0.5,
            bc,
            h_field,
            {"method": "direct"},
            velocity=vel,
            interfacial_area_scale=1.5,
        )
        assert res_clamped["interfacial_area_scale"] == 1.0
        np.testing.assert_allclose(
            res_clamped["temperature"], res_one["temperature"], rtol=0.0, atol=1e-12
        )

    def test_scaling_modifies_only_solid_fluid_convective_faces(self):
        vol = np.zeros((6, 6, 6), dtype=bool)
        vol[2:5, 1:5, :] = True  # Solid baseplate at x=0,1; fluid core; solid walls
        k_field = np.where(vol, 0.6, 200.0)
        h_field = np.where(vol, 4000.0, 0.0)
        vel = {
            "vx": np.zeros(vol.shape),
            "vy": np.zeros(vol.shape),
            "vz": np.where(vol, 0.3, 0.0),
        }
        bc = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e5)
        scale = 0.65

        A1, rhs1 = s5_solver.build_thermal_operator(
            vol, 0.5, k_field, h_field, bc, velocity=vel, interfacial_area_scale=1.0
        )
        As, rhss = s5_solver.build_thermal_operator(
            vol, 0.5, k_field, h_field, bc, velocity=vel, interfacial_area_scale=scale
        )
        np.testing.assert_array_equal(rhss, rhs1)

        A1_coo = A1.tocoo()
        As_csr = As.tocsr()
        fluid_flat = vol.ravel()

        n_sf = 0
        n_ss = 0
        n_ff = 0
        for r, c, v1 in zip(A1_coo.row, A1_coo.col, A1_coo.data):
            if r == c:
                continue
            vs = As_csr[r, c]
            if fluid_flat[r] != fluid_flat[c]:
                n_sf += 1
                assert vs == pytest.approx(v1 * scale, rel=1e-12)
            elif not fluid_flat[r] and not fluid_flat[c]:
                n_ss += 1
                assert vs == pytest.approx(v1, rel=1e-15, abs=0.0)
            else:
                n_ff += 1
                assert vs == pytest.approx(v1, rel=1e-15, abs=0.0)

        assert n_sf > 0 and n_ss > 0 and n_ff > 0


class TestCoupledThermalBehaviorAndAuditability:
    """Verify coupled W_unseen shifts, energy balance, refinement convergence, and audit fields."""

    def test_axis_aligned_unchanged_and_curved_w_unseen_increases_with_energy_balance(
        self,
    ):
        voxel_mm = 0.5
        bc_s5 = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, baseplate_voxels=2
        )

        # 1. Straight channel (area_method == 'voxel') -> zero change in W_unseen
        vol_sc, meta_sc = channels3d.generate_straight_channel_3d(
            {"num_channels": 3, "channel_width_fraction": 0.5}, resolution=12
        )
        grid_sc, _, sim_sc, m4_sc = _run_stage4_case(vol_sc, meta_sc, voxel_mm, 0.03)
        cand_sc = {
            "candidate_id": "straight_test",
            "geometry": vol_sc,
            "velocity": sim_sc["velocity"],
            "metrics": m4_sc,
            "provenance": {
                "stage3_source": {"metadata": meta_sc},
                "simulation": {"grid": grid_sc},
            },
            "solver_info": {"converged": True},
            "grid_info": {
                "shape": vol_sc.shape,
                "voxel_size_mm": voxel_mm,
                "hydraulic_diameter_m": grid_sc["hydraulic_diameter_m"],
                "area_method": grid_sc["area_method"],
                "interfacial_area_scale": grid_sc["interfacial_area_scale"],
            },
        }
        hs_sc = s5_coupling.run_hotspot_suite_evaluation(
            cand_sc, bc_s5, {"method": "direct"}, splits=("held_out",)
        )
        assert hs_sc["interfacial_area_scale"] == 1.0

        # Compare against explicit unscaled run
        vol_pad, vel_pad, _, k_pad, h_pad = s5_coupling._prepare_coupled_thermal_fields(
            cand_sc, bc_s5
        )
        bc_solver = s5_coupling._strip_baseplate_bc_keys(bc_s5)
        res_sc_default = s5_coupling.run_coupled_thermal_simulation(
            cand_sc, bc_s5, {"method": "direct"}
        )
        res_sc_unscaled = s5_solver.solve_thermal_field(
            vol_pad,
            k_pad,
            voxel_mm,
            bc_solver,
            h_pad,
            {"method": "direct"},
            velocity=vel_pad,
            interfacial_area_scale=1.0,
        )
        np.testing.assert_allclose(
            res_sc_default["temperature"],
            res_sc_unscaled["temperature"],
            rtol=0.0,
            atol=1e-12,
        )

        # 2. Gyroid TPMS (area_method == 'marching_cubes') -> scale < 1, W_unseen increases
        vol_g, meta_g = tpms3d.generate_gyroid_3d(
            {"threshold": 0.0, "wavelength_px": 8.0}, resolution=12
        )
        grid_g, _, sim_g, m4_g = _run_stage4_case(vol_g, meta_g, voxel_mm, 0.03)
        assert grid_g["interfacial_area_scale"] < 0.85

        cand_g = {
            "candidate_id": "gyroid_test",
            "geometry": vol_g,
            "velocity": sim_g["velocity"],
            "metrics": m4_g,
            "provenance": {
                "stage3_source": {"metadata": meta_g},
                "simulation": {"grid": grid_g},
            },
            "solver_info": {"converged": True},
            "grid_info": {
                "shape": vol_g.shape,
                "voxel_size_mm": voxel_mm,
                "hydraulic_diameter_m": grid_g["hydraulic_diameter_m"],
                "area_method": grid_g["area_method"],
                "interfacial_area_scale": grid_g["interfacial_area_scale"],
            },
        }
        cand_g_unscaled = dict(cand_g)
        cand_g_unscaled["grid_info"] = dict(
            cand_g["grid_info"], interfacial_area_scale=1.0
        )

        hs_g_scaled = s5_coupling.run_hotspot_suite_evaluation(
            cand_g, bc_s5, {"method": "direct"}, splits=("held_out",)
        )
        hs_g_unscaled = s5_coupling.run_hotspot_suite_evaluation(
            cand_g_unscaled, bc_s5, {"method": "direct"}, splits=("held_out",)
        )
        assert hs_g_scaled["interfacial_area_scale"] == pytest.approx(
            grid_g["interfacial_area_scale"], rel=1e-12
        )
        assert (
            hs_g_scaled["splits"]["held_out"]["W_c"]
            > hs_g_unscaled["splits"]["held_out"]["W_c"]
        )

        # Verify single solve, energy balance, provenance, metrics, and I/O auditability
        res_g = s5_coupling.run_coupled_thermal_simulation(
            cand_g, bc_s5, {"method": "direct"}
        )
        assert res_g["converged"] is True
        assert res_g["interfacial_area_scale"] == pytest.approx(
            grid_g["interfacial_area_scale"], rel=1e-12
        )

        m5 = s5_metrics.compute_all_thermal_metrics(res_g, cand_g, bc_s5)
        assert (
            m5["thermal_simulated_quantities"]["coupling_diagnostics"][
                "energy_balance_error_pct"
            ]
            < 1.0
        )
        assert m5["solver_info"]["interfacial_area_scale"] == pytest.approx(
            grid_g["interfacial_area_scale"], rel=1e-12
        )

        prov5 = s5_prov.create_stage5_provenance(
            cand_g, bc_s5, {"method": "direct"}, res_g, hotspot_evaluation=hs_g_scaled
        )
        assert prov5["thermal_simulation"]["interfacial_area_scale"] == pytest.approx(
            grid_g["interfacial_area_scale"], rel=1e-12
        )
        assert prov5["hotspot_suite"]["interfacial_area_scale"] == pytest.approx(
            grid_g["interfacial_area_scale"], rel=1e-12
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            s5_io.save_candidate_results(
                tmpdir, cand_g["candidate_id"], res_g, m5, prov5, bc_s5, hs_g_scaled
            )
            with open(
                os.path.join(tmpdir, cand_g["candidate_id"], "solver_info.json")
            ) as f:
                saved_info = json.load(f)
            assert saved_info["interfacial_area_scale"] == pytest.approx(
                grid_g["interfacial_area_scale"], rel=1e-12
            )

            s5_io.save_stage5_summary(
                tmpdir,
                [
                    {
                        "candidate_id": cand_g["candidate_id"],
                        "thermal_result": res_g,
                        "metrics": m5,
                        "hotspot_evaluation": hs_g_scaled,
                    }
                ],
            )
            with open(os.path.join(tmpdir, "stage5_summary.json")) as f:
                summary = json.load(f)
            assert summary["candidates"][0]["interfacial_area_scale"] == pytest.approx(
                grid_g["interfacial_area_scale"], rel=1e-12
            )

    def test_grid_refinement_050mm_to_025mm_removes_staircase_conductance_bias(self):
        """Total corrected interfacial conductance matches smooth wetted area within 1% at 0.50 mm and 0.25 mm."""
        h_uniform = 5000.0
        k_solid = 200.0
        k_fluid = 0.6

        for resolution, voxel_mm in [(20, 0.50), (40, 0.25)]:
            wavelength_px = (
                resolution / 2.0
            )  # Fixed physical domain (10 mm) with 2 unit cells per axis
            vol, meta = tpms3d.generate_gyroid_3d(
                {"threshold": 0.0, "wavelength_px": wavelength_px},
                resolution=resolution,
            )
            dx = voxel_mm / 1000.0
            grid = s4_grid.setup_simulation_grid(
                vol, voxel_size_mm=voxel_mm, geometry_metadata=meta
            )
            scale = grid["interfacial_area_scale"]
            # Raw voxel face area is inflated by ~1.4x even at 0.25 mm
            assert 1.0 / scale > 1.30

            fluid = vol.astype(bool)
            n_faces = s4_grid._count_interior_solid_fluid_faces(fluid)
            a_smooth = s4_grid._compute_smooth_interior_wetted_area(fluid, dx, n_faces)

            # Build operator with uniform h and k_solid (no baseplate) to sum solid-fluid conductance
            k_field = np.where(fluid, k_fluid, k_solid)
            h_field = np.where(fluid, h_uniform, 0.0)
            bc = s5_bc.get_matched_thermal_boundary_conditions(
                heat_flux_w_m2=1e5, allow_fluid_on_heated_face=True
            )
            A_corr, _ = s5_solver.build_thermal_operator(
                fluid, voxel_mm, k_field, h_field, bc, interfacial_area_scale=scale
            )
            # Extract total solid-fluid conductance G_total_W_K = sum_{sf faces} (-A[s, f]) * dx^3
            coo = A_corr.tocoo()
            fluid_flat = fluid.ravel()
            sf_entries = (
                (coo.row != coo.col) & (~fluid_flat[coo.row]) & (fluid_flat[coo.col])
            )
            total_conductance_w_k = float(np.sum(-coo.data[sf_entries]) * (dx**3))

            u_sf = 1.0 / (dx / (2.0 * k_solid) + 1.0 / h_uniform)
            expected_smooth_conductance_w_k = u_sf * a_smooth

            rel_err = (
                abs(total_conductance_w_k - expected_smooth_conductance_w_k)
                / expected_smooth_conductance_w_k
            )
            assert rel_err < 0.01
