"""Tests for Stage 5 solid baseplate guard and auto-prepend behavior."""

import json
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
    metrics as s5_metrics,
)
from stage5_thermal import (
    provenance as s5_prov,
)
from stage5_thermal import (
    solver as s5_solver,
)


def _make_straight_channel_candidate(
    resolution=10, voxel_size_mm=0.5, baseplate_voxels=0
):
    vol, meta = channels3d.generate_straight_channel_3d(
        params={
            "num_channels": 3,
            "channel_width_fraction": 0.5,
            "baseplate_voxels": baseplate_voxels,
        },
        resolution=resolution,
    )
    fluid = vol.astype(bool)
    vel = {
        "vx": np.zeros(vol.shape, dtype=np.float64),
        "vy": np.zeros(vol.shape, dtype=np.float64),
        "vz": np.where(fluid, 0.4, 0.0),
    }
    return {
        "candidate_id": "test_straight_channel",
        "geometry": vol,
        "velocity": vel,
        "metrics": {"simulated_quantities": {}, "geometric_quantities": {}},
        "provenance": {"stage": "stage4_sim"},
        "solver_info": {"converged": True},
        "grid_info": {"shape": vol.shape, "voxel_size_mm": voxel_size_mm},
    }


def _make_tpms_candidate(resolution=10, voxel_size_mm=0.5):
    vol, meta = tpms3d.generate_diamond_3d(
        params={"threshold": 0.0, "wavelength_px": 8.0},
        resolution=resolution,
    )
    fluid = vol.astype(bool)
    vel = {
        "vx": np.zeros(vol.shape, dtype=np.float64),
        "vy": np.zeros(vol.shape, dtype=np.float64),
        "vz": np.where(fluid, 0.4, 0.0),
    }
    return {
        "candidate_id": "test_diamond_tpms",
        "geometry": vol,
        "velocity": vel,
        "metrics": {"simulated_quantities": {}, "geometric_quantities": {}},
        "provenance": {"stage": "stage4_sim"},
        "solver_info": {"converged": True},
        "grid_info": {"shape": vol.shape, "voxel_size_mm": voxel_size_mm},
    }


class TestHeatedFaceGuardRejection:
    """Verify default rejection when fluid voxels are exposed on heated_face."""

    @pytest.mark.parametrize(
        "cand_factory", [_make_straight_channel_candidate, _make_tpms_candidate]
    )
    def test_zero_baseplate_raises_value_error_in_operator_single_and_batch(
        self, cand_factory
    ):
        cand = cand_factory(resolution=10, voxel_size_mm=0.5)
        vol = cand["geometry"]
        vel = cand["velocity"]
        dx_mm = cand["grid_info"]["voxel_size_mm"]
        bc = s5_bc.get_matched_thermal_boundary_conditions()
        k_field = s5_coupling.prepare_thermal_conductivity_field(
            vol, bc["k_solid_w_m_k"], bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(vel, vol, dx_mm, bc)

        expected_frac = float(np.mean(vol[0, :, :].astype(bool)))
        assert expected_frac > 0.0

        # 1. build_thermal_operator
        with pytest.raises(ValueError) as exc_op:
            s5_solver.build_thermal_operator(
                vol, dx_mm, k_field, h_field, bc, velocity=vel
            )
        msg_op = str(exc_op.value)
        assert "heated_face='x_min'" in msg_op
        assert f"heated_face_fluid_frac={expected_frac:.4f}" in msg_op
        assert "baseplate_voxels" in msg_op
        assert "baseplate_thickness_mm" in msg_op
        assert "allow_fluid_on_heated_face" in msg_op

        # 2. solve_thermal_field
        with pytest.raises(ValueError, match="heated_face='x_min'"):
            s5_solver.solve_thermal_field(
                vol, k_field, dx_mm, bc, h_field, velocity=vel
            )

        # 3. solve_thermal_fields_batch (with maps and empty maps)
        face_shape = (vol.shape[1], vol.shape[2])
        maps = {"uniform": np.full(face_shape, 1e5, dtype=np.float64)}
        with pytest.raises(ValueError, match="heated_face='x_min'"):
            s5_solver.solve_thermal_fields_batch(
                vol, k_field, dx_mm, bc, maps, h_field, velocity=vel
            )
        with pytest.raises(ValueError, match="heated_face='x_min'"):
            s5_solver.solve_thermal_fields_batch(
                vol, k_field, dx_mm, bc, {}, h_field, velocity=vel
            )

        # 4. coupling entrypoints
        with pytest.raises(ValueError, match="heated_face='x_min'"):
            s5_coupling.run_coupled_thermal_simulation(cand, bc)
        with pytest.raises(ValueError, match="heated_face='x_min'"):
            s5_coupling.run_hotspot_suite_evaluation(cand, bc, splits=("dev",))


class TestLegacyOptInMetadata:
    """Verify allow_fluid_on_heated_face=True allows legacy runs and records metadata/warnings."""

    def test_legacy_opt_in_runs_and_records_metadata_and_provenance(self):
        cand = _make_straight_channel_candidate(resolution=10, voxel_size_mm=0.5)
        vol = cand["geometry"]
        expected_frac = float(np.mean(vol[0, :, :].astype(bool)))
        assert expected_frac > 0.0

        bc = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, allow_fluid_on_heated_face=True
        )
        res = s5_coupling.run_coupled_thermal_simulation(cand, bc, {"method": "direct"})
        assert res["converged"] is True
        assert res["heated_face_fluid_frac"] == pytest.approx(expected_frac)
        assert res["baseplate_voxels_prepended"] == 0
        assert res["baseplate_thickness_mm"] == 0.0
        assert res["allow_fluid_on_heated_face"] is True
        assert res["boundary_warning"] is not None
        assert "NON_PHYSICAL_HEATED_FACE_FLUID_EXPOSURE" in res["boundary_warning"]

        hs = s5_coupling.run_hotspot_suite_evaluation(
            cand, bc, {"method": "direct"}, splits=("dev",)
        )
        assert hs["heated_face_fluid_frac"] == pytest.approx(expected_frac)
        assert hs["baseplate_voxels_prepended"] == 0
        assert hs["baseplate_thickness_mm"] == 0.0
        assert hs["allow_fluid_on_heated_face"] is True
        assert hs["boundary_warning"] is not None

        prov = s5_prov.create_stage5_provenance(cand, bc, {"method": "direct"}, res, hs)
        sim_prov = prov["thermal_simulation"]
        assert sim_prov["heated_face_fluid_frac"] == pytest.approx(expected_frac)
        assert sim_prov["baseplate_voxels_prepended"] == 0
        assert sim_prov["baseplate_thickness_mm"] == 0.0
        assert sim_prov["allow_fluid_on_heated_face"] is True
        assert sim_prov["boundary_warning"] is not None
        assert prov["hotspot_suite"]["heated_face_fluid_frac"] == pytest.approx(
            expected_frac
        )
        assert prov["hotspot_suite"]["allow_fluid_on_heated_face"] is True

        m5 = s5_metrics.compute_all_thermal_metrics(res, cand, bc)
        assert m5["solver_info"]["heated_face_fluid_frac"] == pytest.approx(
            expected_frac
        )
        assert m5["solver_info"]["allow_fluid_on_heated_face"] is True

        with tempfile.TemporaryDirectory() as tmpdir:
            s5_io.save_candidate_results(
                tmpdir, cand["candidate_id"], res, m5, prov, bc, hs
            )
            with open(
                os.path.join(tmpdir, cand["candidate_id"], "solver_info.json")
            ) as f:
                saved_info = json.load(f)
            assert saved_info["heated_face_fluid_frac"] == pytest.approx(expected_frac)
            assert saved_info["allow_fluid_on_heated_face"] is True
            assert saved_info["boundary_warning"] is not None


class TestSolidBaseplatePrepend:
    """Verify solid baseplate prepending, non-mutation, h-invariance, and single/batch parity."""

    @pytest.mark.parametrize("heated_face", ["x_min", "x_max", "y_min", "y_max"])
    def test_prepend_all_four_heated_faces_and_single_batch_machine_precision(
        self, heated_face
    ):
        cand = _make_tpms_candidate(resolution=8, voxel_size_mm=0.5)
        vol = cand["geometry"]
        vel = cand["velocity"]
        dx_mm = cand["grid_info"]["voxel_size_mm"]

        # Snapshot caller arrays to verify zero in-place mutation
        vol_orig = vol.copy()
        vx_orig = vel["vx"].copy()
        vy_orig = vel["vy"].copy()
        vz_orig = vel["vz"].copy()

        bc = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5,
            heated_face=heated_face,
            baseplate_thickness_mm=1.0,  # 2 voxels at dx = 0.5 mm
        )
        k_field = s5_coupling.prepare_thermal_conductivity_field(
            vol, bc["k_solid_w_m_k"], bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(vel, vol, dx_mm, bc)
        k_orig = k_field.copy()
        h_orig = h_field.copy()

        _, face_shape = s5_solver._get_heated_face_slice(vol.shape, heated_face)
        yy, zz = np.meshgrid(
            np.linspace(0.0, 1.0, face_shape[0]),
            np.linspace(0.0, 1.0, face_shape[1]),
            indexing="ij",
        )
        heat_flux_maps = {
            "uniform": np.full(face_shape, 1e5, dtype=np.float64),
            "hotspot": 1e5
            * (0.5 + 1.5 * np.exp(-((yy - 0.3) ** 2 + (zz - 0.7) ** 2) / 0.1)),
        }

        batch_res = s5_solver.solve_thermal_fields_batch(
            volume=vol,
            thermal_conductivity=k_field,
            voxel_size_mm=dx_mm,
            boundary_conditions=bc,
            heat_flux_maps=heat_flux_maps,
            convective_coefficient=h_field,
            solver_params={"method": "direct"},
            velocity=vel,
        )

        # Verify caller-owned arrays were NOT mutated
        assert np.array_equal(vol, vol_orig)
        assert np.array_equal(k_field, k_orig)
        assert np.array_equal(h_field, h_orig)
        assert np.array_equal(vel["vx"], vx_orig)
        assert np.array_equal(vel["vy"], vy_orig)
        assert np.array_equal(vel["vz"], vz_orig)

        nx, ny, nz = vol.shape
        expected_shape = (
            (nx + 2, ny, nz) if heated_face in ("x_min", "x_max") else (nx, ny + 2, nz)
        )

        for map_id, flux_map in heat_flux_maps.items():
            bc_single = dict(bc)
            bc_single["heat_flux_map_w_m2"] = flux_map
            single_res = s5_solver.solve_thermal_field(
                volume=vol,
                thermal_conductivity=k_field,
                voxel_size_mm=dx_mm,
                boundary_conditions=bc_single,
                convective_coefficient=h_field,
                solver_params={"method": "direct"},
                velocity=vel,
            )

            b_res = batch_res[map_id]
            assert single_res["converged"] is True
            assert b_res["converged"] is True
            assert single_res["temperature"].shape == expected_shape
            assert b_res["temperature"].shape == expected_shape
            assert single_res["heated_face_fluid_frac"] == 0.0
            assert b_res["heated_face_fluid_frac"] == 0.0
            assert single_res["baseplate_voxels_prepended"] == 2
            assert b_res["baseplate_voxels_prepended"] == 2
            assert single_res["baseplate_thickness_mm"] == pytest.approx(1.0)
            assert b_res["baseplate_thickness_mm"] == pytest.approx(1.0)
            assert single_res["allow_fluid_on_heated_face"] is False
            assert b_res["allow_fluid_on_heated_face"] is False
            assert single_res["boundary_warning"] is None
            assert b_res["boundary_warning"] is None

            np.testing.assert_allclose(
                b_res["temperature"], single_res["temperature"], rtol=0.0, atol=1e-12
            )

    def test_coupling_preserves_core_h_field_and_does_not_double_prepend(self):
        cand = _make_straight_channel_candidate(resolution=10, voxel_size_mm=0.5)
        vol = cand["geometry"]
        vel = cand["velocity"]
        dx_mm = cand["grid_info"]["voxel_size_mm"]

        bc_no_bp = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e5)
        h_core = s5_coupling.compute_convective_field(vel, vol, dx_mm, bc_no_bp)

        bc_bp = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, baseplate_voxels=2
        )
        vol_pad, vel_pad, out_dx, k_pad, h_pad = (
            s5_coupling._prepare_coupled_thermal_fields(cand, bc_bp)
        )

        nx, ny, nz = vol.shape
        assert out_dx == dx_mm
        assert vol_pad.shape == (nx + 2, ny, nz)
        assert k_pad.shape == (nx + 2, ny, nz)
        assert h_pad.shape == (nx + 2, ny, nz)
        assert vel_pad["vz"].shape == (nx + 2, ny, nz)

        # Prepended baseplate layers must be solid, k_solid, h=0, v=0
        assert np.all(vol_pad[:2, :, :] == 0)
        assert np.all(k_pad[:2, :, :] == bc_bp["k_solid_w_m_k"])
        assert np.all(h_pad[:2, :, :] == 0.0)
        assert np.all(vel_pad["vx"][:2, :, :] == 0.0)
        assert np.all(vel_pad["vy"][:2, :, :] == 0.0)
        assert np.all(vel_pad["vz"][:2, :, :] == 0.0)

        # Core h_field must be bit-for-bit identical to unpadded core h_field
        np.testing.assert_array_equal(h_pad[2:, :, :], h_core)

        # run_coupled_thermal_simulation must NOT double-prepend
        res = s5_coupling.run_coupled_thermal_simulation(
            cand, bc_bp, {"method": "direct"}
        )
        assert res["converged"] is True
        assert res["temperature"].shape == (nx + 2, ny, nz)
        assert res["baseplate_voxels_prepended"] == 2
        assert res["baseplate_thickness_mm"] == pytest.approx(1.0)
        assert res["heated_face_fluid_frac"] == 0.0

        # Energy conservation and zero velocity in baseplate voxels
        assert res["face_velocities"]["max_divergence"] < 1e-12
        assert np.all(res["face_velocities"]["vz_in"][:2, :] == 0.0)
        assert np.all(res["face_velocities"]["vz_out"][:2, :] == 0.0)

        m5 = s5_metrics.compute_all_thermal_metrics(res, cand, bc_bp)
        cd = m5["thermal_simulated_quantities"]["coupling_diagnostics"]
        assert cd["energy_balance_error_pct"] < 2.0

        # Hotspot suite evaluation also must not double-prepend and must record metadata
        hs = s5_coupling.run_hotspot_suite_evaluation(
            cand, bc_bp, {"method": "direct"}, splits=("dev",)
        )
        assert hs["baseplate_voxels_prepended"] == 2
        assert hs["baseplate_thickness_mm"] == pytest.approx(1.0)
        assert hs["heated_face_fluid_frac"] == 0.0
        assert hs["splits"]["dev"]["all_converged"] is True

    def test_prepend_matches_manual_solid_baseplate_and_removes_zero_bp_bias(self):
        """Auto-prepended 1.0 mm baseplate matches manual padding and eliminates the zero-BP bias."""
        dx_mm = 0.5
        vol_raw, _ = channels3d.generate_straight_channel_3d(
            params={
                "num_channels": 4,
                "channel_width_fraction": 0.5,
                "baseplate_voxels": 0,
            },
            resolution=12,
        )
        bc4 = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15, max_pressure_drop_pa=None
        )
        grid = s4_grid.setup_simulation_grid(vol_raw, voxel_size_mm=dx_mm)
        sim4 = s4_solver.run_flow_simulation(grid, bc4)
        m4 = s4_metrics.compute_all_metrics(sim4, grid, bc4)
        cand = {
            "candidate_id": "sc_raw",
            "geometry": vol_raw,
            "pressure": sim4["pressure"],
            "velocity": sim4["velocity"],
            "metrics": m4,
            "solver_info": {"converged": sim4["converged"]},
            "grid_info": {"shape": vol_raw.shape, "voxel_size_mm": dx_mm},
        }

        bc_legacy = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e6, allow_fluid_on_heated_face=True
        )
        bc_legacy["k_solid_w_m_k"] = 385.0
        res_legacy = s5_coupling.run_coupled_thermal_simulation(
            cand, bc_legacy, {"method": "direct"}
        )

        bc_auto = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e6, baseplate_thickness_mm=1.0
        )
        bc_auto["k_solid_w_m_k"] = 385.0
        res_auto = s5_coupling.run_coupled_thermal_simulation(
            cand, bc_auto, {"method": "direct"}
        )

        # Manually pad arrays and solve directly without Stage 5 prepend
        pad_width = ((2, 0), (0, 0), (0, 0))
        vol_manual = np.pad(vol_raw, pad_width, mode="constant", constant_values=0)
        k_core = s5_coupling.prepare_thermal_conductivity_field(vol_raw, 385.0, 0.6)
        k_manual = np.pad(k_core, pad_width, mode="constant", constant_values=385.0)
        h_core = s5_coupling.compute_convective_field(
            sim4["velocity"], vol_raw, dx_mm, bc_auto
        )
        h_manual = np.pad(h_core, pad_width, mode="constant", constant_values=0.0)
        vel_manual = {
            c: np.pad(
                sim4["velocity"][c], pad_width, mode="constant", constant_values=0.0
            )
            for c in ("vx", "vy", "vz", "vx_f", "vy_f", "vz_f")
            if c in sim4["velocity"]
        }
        for c in ("vz_in", "vz_out"):
            if c in sim4["velocity"]:
                vel_manual[c] = np.pad(
                    sim4["velocity"][c],
                    (pad_width[0], pad_width[1]),
                    mode="constant",
                    constant_values=0.0,
                )
        bc_manual = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e6)
        bc_manual["k_solid_w_m_k"] = 385.0
        res_manual = s5_solver.solve_thermal_field(
            vol_manual,
            k_manual,
            dx_mm,
            bc_manual,
            h_manual,
            solver_params={"method": "direct"},
            velocity=vel_manual,
        )

        np.testing.assert_allclose(
            res_auto["temperature"], res_manual["temperature"], rtol=0.0, atol=1e-12
        )
        # Adding the 1.0 mm solid baseplate removes the artificial fluid-on-heated-face shortcut,
        # raising peak temperature rise substantially (>50%) above the legacy zero-baseplate run.
        t_in = bc_auto["inlet_temperature_c"]
        dt_legacy = float(np.max(res_legacy["temperature"])) - t_in
        dt_auto = float(np.max(res_auto["temperature"])) - t_in
        assert dt_auto > 1.5 * dt_legacy


class TestBaseplateConfigValidation:
    """Verify strict validation of baseplate parameters and matched BC checks."""

    @pytest.mark.parametrize(
        "bad_bc",
        [
            {"baseplate_voxels": -1},
            {"baseplate_voxels": True},
            {"baseplate_voxels": 1.5},
            {"baseplate_thickness_mm": -0.5},
            {"baseplate_thickness_mm": float("nan")},
            {"baseplate_thickness_mm": True},
            {"baseplate_voxels": 2, "baseplate_thickness_mm": 2.0},
        ],
    )
    def test_invalid_or_conflicting_baseplate_specs_raise_value_error(self, bad_bc):
        with pytest.raises(ValueError):
            s5_solver.resolve_baseplate_voxels(bad_bc, voxel_size_mm=0.5)

    def test_consistent_voxels_and_thickness_mm_accepted(self):
        assert (
            s5_solver.resolve_baseplate_voxels(
                {"baseplate_voxels": 2, "baseplate_thickness_mm": 1.0},
                voxel_size_mm=0.5,
            )
            == 2
        )

    def test_verify_matched_conditions_checks_baseplate_and_guard_flags(self):
        bc1 = s5_bc.get_matched_thermal_boundary_conditions(baseplate_voxels=2)
        bc2 = s5_bc.get_matched_thermal_boundary_conditions(baseplate_voxels=2)
        assert s5_bc.verify_matched_thermal_conditions(bc1, bc2) is True

        bc_diff_vox = s5_bc.get_matched_thermal_boundary_conditions(baseplate_voxels=4)
        assert s5_bc.verify_matched_thermal_conditions(bc1, bc_diff_vox) is False

        bc_diff_mm = s5_bc.get_matched_thermal_boundary_conditions(
            baseplate_thickness_mm=1.0
        )
        assert s5_bc.verify_matched_thermal_conditions(bc1, bc_diff_mm) is False

        bc_opt_in = s5_bc.get_matched_thermal_boundary_conditions(
            baseplate_voxels=2, allow_fluid_on_heated_face=True
        )
        assert s5_bc.verify_matched_thermal_conditions(bc1, bc_opt_in) is False
