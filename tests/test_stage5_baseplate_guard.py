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


class TestStage3InternalBaseplateCarving:
    """Verify all six Stage 3 families carve solid baseplates inside the locked 4.0 mm envelope."""

    @pytest.mark.parametrize(
        "family,params",
        [
            ("straight_channel", {"num_channels": 3, "channel_width_fraction": 0.4}),
            ("serpentine_channel", {"channel_width_px": 4, "num_passes": 3}),
            ("pin_fin", {"pin_diameter_px": 4, "nx_pins": 3, "ny_pins": 3}),
            ("gyroid_2d", {"threshold": 0.0, "wavelength_px": 10.0}),
            ("diamond_2d", {"threshold": 0.0, "wavelength_px": 10.0}),
            ("primitive_2d", {"threshold": 0.0, "wavelength_px": 10.0}),
        ],
    )
    def test_all_six_families_promoted_with_default_envelope_have_solid_heated_face_and_4mm_height(
        self, family, params
    ):
        from stage3_geometry import config as s3_cfg
        from stage3_geometry import promote as s3_promote
        from stage3_geometry import validate as s3_validate
        from stage5_thermal import load_cases as s5_load

        candidate = {
            "rank": 1,
            "family": family,
            "seed": 42,
            "total_score": 100.0,
            "params": dict(params),
        }
        res = s3_cfg.SMOKE_RESOLUTION
        vol, meta, err = s3_promote.promote_candidate_to_3d(candidate, resolution=res)
        assert err is None
        assert vol is not None
        assert vol.shape == (res, res, res)

        # Solid heated face (axis 0 index 0) and exact 4.0 mm package height
        assert s5_solver.compute_heated_face_fluid_fraction(vol, "x_min") == 0.0
        existing_bp = s5_solver.count_existing_solid_baseplate_voxels(vol, "x_min")
        assert existing_bp == s3_cfg.SMOKE_BASEPLATE_VOXELS
        assert meta["baseplate_voxels"] == s3_cfg.SMOKE_BASEPLATE_VOXELS
        assert meta["baseplate_thickness_mm"] == pytest.approx(1.0)
        assert meta["total_package_height_mm"] == pytest.approx(4.0)
        assert meta["height_mm"] == pytest.approx(4.0)
        assert meta["envelope_mode"] == "internal_carved"

        # Inlet-to-outlet flow path must remain connected on coarse smoke grid
        io_conn = s3_validate.check_inlet_outlet_connectivity(vol)
        assert io_conn["inlet_outlet_connected"] is True

        # Stage 5 metadata reconstruction must round-trip bit-for-bit
        vol_reconstructed = s5_load.reconstruct_geometry_from_metadata(meta)
        assert np.array_equal(vol, vol_reconstructed)

    def test_optional_symmetric_top_cap_carving_preserves_4mm_height(self):
        from stage3_geometry import promote as s3_promote

        candidate = {
            "rank": 1,
            "family": "gyroid_2d",
            "seed": 7,
            "total_score": 100.0,
            "params": {"threshold": 0.0, "wavelength_px": 10.0},
        }
        vol, meta, err = s3_promote.promote_candidate_to_3d(
            candidate,
            height_mm=4.0,
            resolution=20,
            baseplate_thickness_mm=1.0,
            top_cap_thickness_mm=1.0,
        )
        assert err is None
        assert vol.shape == (20, 20, 20)
        assert np.all(vol[:5, :, :] == 0)
        assert np.all(vol[-5:, :, :] == 0)
        assert np.any(vol[5:-5, :, :] == 1)
        assert meta["baseplate_voxels"] == 5
        assert meta["top_cap_voxels"] == 5
        assert meta["fluid_core_height_mm"] == pytest.approx(2.0)
        assert meta["total_package_height_mm"] == pytest.approx(4.0)


class TestDuplicateBaseplateGuardAndEnvelopeProvenance:
    """Verify Stage 5 rejects duplicate padding on already-solid heated faces and records envelope metadata."""

    @pytest.mark.parametrize("heated_face", ["x_min", "x_max", "y_min", "y_max"])
    def test_count_existing_solid_baseplate_voxels_all_faces(self, heated_face):
        vol = np.ones((10, 10, 10), dtype=np.uint8)
        assert s5_solver.count_existing_solid_baseplate_voxels(vol, heated_face) == 0

        if heated_face == "x_min":
            vol[:3, :, :] = 0
        elif heated_face == "x_max":
            vol[-3:, :, :] = 0
        elif heated_face == "y_min":
            vol[:, :3, :] = 0
        elif heated_face == "y_max":
            vol[:, -3:, :] = 0

        assert s5_solver.count_existing_solid_baseplate_voxels(vol, heated_face) == 3

    @pytest.mark.parametrize(
        "extra_bc",
        [
            {"baseplate_voxels": 2},
            {"baseplate_thickness_mm": 1.0},
        ],
    )
    def test_duplicate_padding_raises_value_error_across_all_stage5_entrypoints(
        self, extra_bc
    ):
        cand = _make_straight_channel_candidate(
            resolution=10, voxel_size_mm=0.4, baseplate_voxels=2
        )
        vol = cand["geometry"]
        vel = cand["velocity"]
        dx_mm = cand["grid_info"]["voxel_size_mm"]

        bc = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, **extra_bc
        )
        k_field = s5_coupling.prepare_thermal_conductivity_field(
            vol, bc["k_solid_w_m_k"], bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(vel, vol, dx_mm, bc)

        # 1. prepend_solid_baseplate
        with pytest.raises(ValueError, match="Duplicate baseplate padding rejected"):
            s5_solver.prepend_solid_baseplate(
                volume=vol,
                voxel_size_mm=dx_mm,
                thermal_conductivity=k_field,
                convective_coefficient=h_field,
                velocity=vel,
                boundary_conditions=bc,
            )

        # 2. solve_thermal_field
        with pytest.raises(ValueError, match="Duplicate baseplate padding rejected"):
            s5_solver.solve_thermal_field(
                vol,
                k_field,
                dx_mm,
                bc,
                h_field,
                solver_params={"method": "direct"},
                velocity=vel,
            )

        # 3. solve_thermal_fields_batch
        face_shape = (vol.shape[1], vol.shape[2])
        maps = {"uniform": np.full(face_shape, 1e5, dtype=np.float64)}
        with pytest.raises(ValueError, match="Duplicate baseplate padding rejected"):
            s5_solver.solve_thermal_fields_batch(
                vol,
                k_field,
                dx_mm,
                bc,
                maps,
                h_field,
                solver_params={"method": "direct"},
                velocity=vel,
            )

        # 4. run_coupled_thermal_simulation & run_hotspot_suite_evaluation
        with pytest.raises(ValueError, match="Duplicate baseplate padding rejected"):
            s5_coupling.run_coupled_thermal_simulation(cand, bc, {"method": "direct"})
        with pytest.raises(ValueError, match="Duplicate baseplate padding rejected"):
            s5_coupling.run_hotspot_suite_evaluation(
                cand, bc, {"method": "direct"}, splits=("dev",)
            )

    def test_internal_carved_and_external_prepended_envelope_metadata_in_results_and_provenance(
        self,
    ):
        # Internal carved 4.0 mm package (10 voxels * 0.4 mm = 4.0 mm, 2-voxel = 0.8 mm baseplate)
        cand_carved = _make_straight_channel_candidate(
            resolution=10, voxel_size_mm=0.4, baseplate_voxels=2
        )
        bc_default = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e5)

        res_carved = s5_coupling.run_coupled_thermal_simulation(
            cand_carved, bc_default, {"method": "direct"}
        )
        assert res_carved["existing_baseplate_voxels"] == 2
        assert res_carved["baseplate_voxels_prepended"] == 0
        assert res_carved["total_baseplate_thickness_mm"] == pytest.approx(0.8)
        assert res_carved["total_package_height_mm"] == pytest.approx(4.0)
        assert res_carved["envelope_mode"] == "internal_carved"

        hs_carved = s5_coupling.run_hotspot_suite_evaluation(
            cand_carved, bc_default, {"method": "direct"}, splits=("dev",)
        )
        assert hs_carved["existing_baseplate_voxels"] == 2
        assert hs_carved["baseplate_voxels_prepended"] == 0
        assert hs_carved["total_baseplate_thickness_mm"] == pytest.approx(0.8)
        assert hs_carved["total_package_height_mm"] == pytest.approx(4.0)
        assert hs_carved["envelope_mode"] == "internal_carved"

        prov = s5_prov.create_stage5_provenance(
            cand_carved, bc_default, {"method": "direct"}, res_carved, hs_carved
        )
        for section in (prov["thermal_simulation"], prov["hotspot_suite"]):
            assert section["existing_baseplate_voxels"] == 2
            assert section["baseplate_voxels_prepended"] == 0
            assert section["total_baseplate_thickness_mm"] == pytest.approx(0.8)
            assert section["total_package_height_mm"] == pytest.approx(4.0)
            assert section["envelope_mode"] == "internal_carved"

        # External prepended legacy volume (0 existing, 2 prepended -> 12 * 0.4 = 4.8 mm)
        cand_raw = _make_straight_channel_candidate(
            resolution=10, voxel_size_mm=0.4, baseplate_voxels=0
        )
        bc_pad = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, baseplate_voxels=2
        )
        res_pad = s5_coupling.run_coupled_thermal_simulation(
            cand_raw, bc_pad, {"method": "direct"}
        )
        assert res_pad["existing_baseplate_voxels"] == 0
        assert res_pad["baseplate_voxels_prepended"] == 2
        assert res_pad["total_baseplate_thickness_mm"] == pytest.approx(0.8)
        assert res_pad["total_package_height_mm"] == pytest.approx(4.8)
        assert res_pad["envelope_mode"] == "external_prepended"

    @pytest.mark.parametrize(
        "stage4_dir", ["results/stage4_sim_smoke", "results/stage4_sim_full"]
    )
    def test_default_stage5_cli_run_succeeds_with_4mm_internal_carved_envelope(
        self, stage4_dir, tmp_path
    ):
        from stage5_thermal import cli as s5_cli

        out_dir = tmp_path / os.path.basename(stage4_dir)
        summary = s5_cli.run_thermal_validation(stage4_dir, str(out_dir))
        assert summary["status"] == "success"
        assert summary["n_candidates"] >= 2

        for cand_name in os.listdir(out_dir):
            prov_path = out_dir / cand_name / "provenance.json"
            if not prov_path.exists():
                continue
            with open(prov_path) as f:
                prov = json.load(f)
            ts = prov["thermal_simulation"]
            assert ts["converged"] is True
            assert ts["heated_face_fluid_frac"] == 0.0
            assert ts["existing_baseplate_voxels"] > 0
            assert ts["baseplate_voxels_prepended"] == 0
            assert ts["total_package_height_mm"] == pytest.approx(4.0)
            assert ts["envelope_mode"] == "internal_carved"


class TestConstantEnvelopeTPMSRankingRegression:
    """Controlled regression test: gyroid_p4_t00 vs diamond_p4_t00 at P_pump=0.15W, dP_max=30kPa."""

    def test_gyroid_vs_diamond_p4_t00_constant_envelope_w_unseen_ranking(self):
        rankings = []
        for res in (20, 24):
            dx_mm = 4.0 / res
            bp_vox = res // 4
            wavelength_px = res / 4.0
            w_by_name = {}
            for name, gen_fn in (
                ("gyroid_p4_t00", tpms3d.generate_gyroid_3d),
                ("diamond_p4_t00", tpms3d.generate_diamond_3d),
            ):
                vol, meta = gen_fn(
                    {"threshold": 0.0, "wavelength_px": wavelength_px},
                    height_mm=4.0,
                    resolution=res,
                    baseplate_voxels=bp_vox,
                    voxel_size_mm=dx_mm,
                )
                grid = s4_grid.setup_simulation_grid(
                    vol, voxel_size_mm=dx_mm, geometry_metadata=meta
                )
                bc4 = s4_bc.get_equal_pumping_power_boundary_conditions(
                    target_pumping_power_w=0.15, max_pressure_drop_pa=30000.0
                )
                sim4 = s4_solver.run_flow_simulation(grid, bc4)
                assert sim4["converged"] is True
                m4 = s4_metrics.compute_all_metrics(sim4, grid, bc4)

                dp_pa = m4["simulated_quantities"]["pressure_drop"]["pressure_drop_pa"]
                p_pump_w = m4["simulated_quantities"]["pumping_power"][
                    "pumping_power_w"
                ]
                assert dp_pa <= 30000.0
                assert p_pump_w == pytest.approx(0.15, rel=0.02)

                cand = {
                    "candidate_id": name,
                    "geometry": vol,
                    "pressure": sim4["pressure"],
                    "velocity": sim4["velocity"],
                    "metrics": m4,
                    "solver_info": {"converged": sim4["converged"]},
                    "grid_info": {"shape": vol.shape, "voxel_size_mm": dx_mm},
                }
                bc5 = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e6)
                bc5["k_solid_w_m_k"] = 385.0
                hs = s5_coupling.run_hotspot_suite_evaluation(
                    cand, bc5, {"tol": 1e-6}, splits=("held_out",)
                )
                assert hs["heated_face_fluid_frac"] == 0.0
                assert hs["existing_baseplate_voxels"] == bp_vox
                assert hs["baseplate_voxels_prepended"] == 0
                assert hs["total_package_height_mm"] == pytest.approx(4.0)
                assert hs["envelope_mode"] == "internal_carved"
                assert hs["splits"]["held_out"]["all_converged"] is True
                w_by_name[name] = hs["splits"]["held_out"]["W_c"]

                # Duplicate baseplate padding must raise ValueError on carved TPMS
                bc5_dup = s5_bc.get_matched_thermal_boundary_conditions(
                    heat_flux_w_m2=1e6, baseplate_thickness_mm=1.0
                )
                with pytest.raises(
                    ValueError, match="Duplicate baseplate padding rejected"
                ):
                    s5_coupling.run_hotspot_suite_evaluation(
                        cand, bc5_dup, {"tol": 1e-6}, splits=("held_out",)
                    )

            ranking = sorted(w_by_name.keys(), key=lambda k: w_by_name[k])
            rankings.append(ranking)
            assert w_by_name["diamond_p4_t00"] < w_by_name["gyroid_p4_t00"]

        assert rankings[0] == rankings[1] == ["diamond_p4_t00", "gyroid_p4_t00"]
