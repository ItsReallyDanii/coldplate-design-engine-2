"""Unit and regression tests for Stage 4 staggered Darcy face velocity export
and direct Stage 5 consumption.

Covers:
1. compute_velocity_field exports exact staggered face arrays (vx_f, vy_f, vz_f,
   vz_in, vz_out) alongside cell-centered (vx, vy, vz).
2. run_flow_simulation scales cell-centered and staggered face velocities
   consistently during equal-pumping-power matching (both outer loop and CG polish).
3. Locked (8, 40, 40) at 0.5 mm regression across straight_ch_10_d50,
   straight_ch_20_d50, pin_fin_5x5, diamond_p3_t00, primitive_p4_t00, and
   gyroid_p3_t00 at 0.03 W and 0.15 W:
   - Q5 / Q4 == 1.0000 (within 1e-6)
   - min(vz_in) >= 0.0 (zero spurious negative inlet backflow)
   - Effective Stage 5 pumping power within DEFAULT_PUMPING_POWER_TOLERANCE (2%)
   - max_divergence < 1e-10 on all active fluid voxels (with and without baseplate)
   - compute_conservative_face_velocities is bypassed
4. prepend_solid_baseplate zero-pads staggered face arrays along all 4 heated_face
   orientations without mutating caller arrays or dictionaries.
5. save_candidate_results -> verify_velocity_npz -> load_stage4_candidate
   round-trip reproduces identical Stage 5 temperature fields vs in-memory handoff.
6. Backward compatibility for legacy {'vx', 'vy', 'vz'} dicts and legacy
   velocity_field.npz archives (logs warning and falls back cleanly).
7. compute_convective_field remains unchanged (uses cell-centered vx, vy, vz).
"""

import json
import logging
from pathlib import Path
from typing import Dict, Tuple

import numpy as np
import pytest

from stage4_sim import (
    boundary_conditions as s4_bc,
)
from stage4_sim import (
    compare as s4_compare,
)
from stage4_sim import (
    io as s4_io,
)
from stage4_sim import (
    mesh_or_grid as s4_grid,
)
from stage4_sim import (
    metrics as s4_metrics,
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
    coupling as s5_coupling,
)
from stage5_thermal import (
    load_cases as s5_load,
)
from stage5_thermal import (
    solver as s5_solver,
)

LOCKED_SHAPE: Tuple[int, int, int] = (8, 40, 40)
LOCKED_VOXEL_MM: float = 0.5
BENCHMARK_CANDIDATES = (
    "straight_ch_10_d50",
    "straight_ch_20_d50",
    "pin_fin_5x5",
    "diamond_p3_t00",
    "primitive_p4_t00",
    "gyroid_p3_t00",
)


def _build_locked_candidate_volume(candidate_id: str) -> Tuple[np.ndarray, Dict]:
    """Construct locked (8, 40, 40) at 0.5 mm cold-plate geometry (flow along z)."""
    nx, ny, nz = LOCKED_SHAPE
    dx = LOCKED_VOXEL_MM
    lx, ly, lz = nx * dx, ny * dx, nz * dx

    x = (np.arange(nx) + 0.5) * dx
    y = (np.arange(ny) + 0.5) * dx
    z = (np.arange(nz) + 0.5) * dx
    xx, yy, zz = np.meshgrid(x, y, z, indexing="ij")

    if candidate_id == "straight_ch_10_d50":
        phase = (y / ly) * 10.0
        fluid_y = (phase - np.floor(phase)) < 0.5
        vol = np.zeros(LOCKED_SHAPE, dtype=np.uint8)
        vol[:, fluid_y, :] = 1
        meta = {"type": "3d_straight_channel", "n_channels": 10}
    elif candidate_id == "straight_ch_20_d50":
        phase = (y / ly) * 20.0
        fluid_y = (phase - np.floor(phase)) < 0.5
        vol = np.zeros(LOCKED_SHAPE, dtype=np.uint8)
        vol[:, fluid_y, :] = 1
        meta = {"type": "3d_straight_channel", "n_channels": 20}
    elif candidate_id == "pin_fin_5x5":
        vol = np.ones(LOCKED_SHAPE, dtype=np.uint8)
        pin_centers_y = np.linspace(ly / 10.0, ly * 9.0 / 10.0, 5)
        pin_centers_z = np.linspace(lz / 10.0, lz * 9.0 / 10.0, 5)
        pin_r = 1.0  # mm (2 voxels radius)
        for cy in pin_centers_y:
            for cz in pin_centers_z:
                pin_mask = ((yy - cy) ** 2 + (zz - cz) ** 2) <= (pin_r**2)
                vol[pin_mask] = 0
        meta = {"type": "3d_pin_fin", "grid": "5x5"}
    elif candidate_id == "diamond_p3_t00":
        kx = 2.0 * np.pi * 1.0 / lx
        ky = 2.0 * np.pi * 3.0 / ly
        kz = 2.0 * np.pi * 3.0 / lz
        phi = (
            np.sin(kx * xx) * np.sin(ky * yy) * np.sin(kz * zz)
            + np.sin(kx * xx) * np.cos(ky * yy) * np.cos(kz * zz)
            + np.cos(kx * xx) * np.sin(ky * yy) * np.cos(kz * zz)
            + np.cos(kx * xx) * np.cos(ky * yy) * np.sin(kz * zz)
        )
        vol = (phi > 0.0).astype(np.uint8)
        meta = {"type": "tpms_diamond", "periods": 3}
    elif candidate_id == "primitive_p4_t00":
        kx = 2.0 * np.pi * 1.0 / lx
        ky = 2.0 * np.pi * 4.0 / ly
        kz = 2.0 * np.pi * 4.0 / lz
        phi = np.cos(kx * xx) + np.cos(ky * yy) + np.cos(kz * zz)
        vol = (phi > 0.0).astype(np.uint8)
        meta = {"type": "tpms_primitive", "periods": 4}
    elif candidate_id == "gyroid_p3_t00":
        kx = 2.0 * np.pi * 1.0 / lx
        ky = 2.0 * np.pi * 3.0 / ly
        kz = 2.0 * np.pi * 3.0 / lz
        phi = (
            np.sin(kx * xx) * np.cos(ky * yy)
            + np.sin(ky * yy) * np.cos(kz * zz)
            + np.sin(kz * zz) * np.cos(kx * xx)
        )
        vol = (phi > 0.0).astype(np.uint8)
        meta = {"type": "tpms_gyroid", "periods": 3}
    else:
        raise ValueError(f"Unknown candidate_id: {candidate_id}")

    return vol, meta


class TestStage4StaggeredFaceExport:
    """Verify Stage 4 compute_velocity_field and run_flow_simulation staggered face export."""

    def test_compute_velocity_field_exports_staggered_faces_and_matches_cell_averages(
        self,
    ):
        rng = np.random.default_rng(42)
        shape = (6, 8, 10)
        p = rng.uniform(0.0, 1000.0, size=shape)
        perm = rng.uniform(1e-9, 1e-7, size=shape)
        vel = s4_solver.compute_velocity_field(
            p, perm, voxel_size_mm=0.5, fluid_viscosity_pa_s=0.001
        )

        expected_keys = {"vx", "vy", "vz", "vx_f", "vy_f", "vz_f", "vz_in", "vz_out"}
        assert set(vel.keys()) == expected_keys
        assert vel["vx_f"].shape == (5, 8, 10)
        assert vel["vy_f"].shape == (6, 7, 10)
        assert vel["vz_f"].shape == (6, 8, 9)
        assert vel["vz_in"].shape == (6, 8)
        assert vel["vz_out"].shape == (6, 8)

        np.testing.assert_allclose(vel["vz_in"], vel["vz_f"][:, :, 0])
        np.testing.assert_allclose(vel["vz_out"], vel["vz_f"][:, :, -1])
        np.testing.assert_allclose(
            vel["vx"][1:-1], 0.5 * (vel["vx_f"][:-1] + vel["vx_f"][1:])
        )
        np.testing.assert_allclose(
            vel["vy"][:, 1:-1, :],
            0.5 * (vel["vy_f"][:, :-1, :] + vel["vy_f"][:, 1:, :]),
        )
        np.testing.assert_allclose(
            vel["vz"][:, :, 1:-1],
            0.5 * (vel["vz_f"][:, :, :-1] + vel["vz_f"][:, :, 1:]),
        )

    @pytest.mark.parametrize("friction_model", ["laminar_darcy", "turbulent_dw"])
    def test_run_flow_simulation_scales_staggered_faces_consistently(
        self, friction_model
    ):
        vol, meta = _build_locked_candidate_volume("gyroid_p3_t00")
        # Use a compact sub-grid with > direct_threshold voxels so turbulent_dw triggers polish too
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=LOCKED_VOXEL_MM, geometry_metadata=meta
        )
        bc = s4_bc.get_matched_boundary_conditions(
            mode="equal_pumping_power",
            target_pumping_power_w=0.15,
            friction_model=friction_model,
        )
        res = s4_solver.run_flow_simulation(grid, bc)
        vel = res["velocity"]

        for key in ("vx", "vy", "vz", "vx_f", "vy_f", "vz_f", "vz_in", "vz_out"):
            assert key in vel, f"Missing {key} in run_flow_simulation velocity output"
            assert np.all(np.isfinite(vel[key]))

        # Scaling consistency: vz[:, :, 0] must match vz_in and vz[:, :, -1] must match vz_out
        np.testing.assert_allclose(
            vel["vz"][:, :, 0], vel["vz_in"], rtol=1e-12, atol=1e-12
        )
        np.testing.assert_allclose(
            vel["vz"][:, :, -1], vel["vz_out"], rtol=1e-12, atol=1e-12
        )
        np.testing.assert_allclose(
            vel["vz"][:, :, 1:-1],
            0.5 * (vel["vz_f"][:, :, :-1] + vel["vz_f"][:, :, 1:]),
            rtol=1e-12,
            atol=1e-12,
        )


class TestStage5DirectStaggeredConsumption:
    """Verify Q5/Q4=1.0000, zero backflow, <2% pumping power error, and <1e-10 divergence."""

    @pytest.mark.parametrize("candidate_id", BENCHMARK_CANDIDATES)
    @pytest.mark.parametrize("target_power_w", [0.03, 0.15])
    def test_locked_domain_mass_conservation_and_zero_inlet_backflow(
        self, candidate_id, target_power_w, monkeypatch
    ):
        vol, meta = _build_locked_candidate_volume(candidate_id)
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=LOCKED_VOXEL_MM, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(
            mode="equal_pumping_power",
            target_pumping_power_w=target_power_w,
            friction_model="turbulent_dw",
        )
        res4 = s4_solver.run_flow_simulation(grid, bc4)
        assert res4["converged"] is True

        dx = LOCKED_VOXEL_MM / 1000.0
        dA = dx * dx
        fluid = vol == 1
        dp4 = float(
            np.mean(res4["pressure"][:, :, 0]) - np.mean(res4["pressure"][:, :, -1])
        )
        q4 = float(
            np.sum(np.abs(res4["velocity"]["vz"][:, :, -1][fluid[:, :, -1]])) * dA
        )
        assert q4 > 0.0

        # Ensure compute_conservative_face_velocities is bypassed when staggered faces are supplied
        def _forbid_projection(*args, **kwargs):
            raise AssertionError(
                "compute_conservative_face_velocities should be bypassed!"
            )

        monkeypatch.setattr(
            s5_solver, "compute_conservative_face_velocities", _forbid_projection
        )

        # 1. Without prepended baseplate (explicit strict tolerance)
        fv_raw = s5_solver.resolve_face_velocities(fluid, res4["velocity"], tol=1e-10)
        assert fv_raw["max_divergence"] < 1e-10, (
            f"{candidate_id} ({target_power_w} W) raw max_div={fv_raw['max_divergence']:.3e}"
        )
        assert "relative_divergence" in fv_raw and fv_raw["relative_divergence"] >= 0.0

        q5_in = float(np.sum(fv_raw["vz_in"]) * dA)
        q5_out = float(np.sum(fv_raw["vz_out"]) * dA)
        assert abs(q5_in / q4 - 1.0) < 1e-6, (
            f"{candidate_id}: Q5_in/Q4 = {q5_in / q4:.8f}"
        )
        assert abs(q5_out / q4 - 1.0) < 1e-6, (
            f"{candidate_id}: Q5_out/Q4 = {q5_out / q4:.8f}"
        )
        assert float(np.min(fv_raw["vz_in"])) >= 0.0, (
            f"{candidate_id} ({target_power_w} W): negative vz_in={np.min(fv_raw['vz_in']):.3e}"
        )

        # Effective Stage 5 pumping power within locked 2% tolerance
        p5_eff = dp4 * q5_out
        rel_power_err = abs(p5_eff - target_power_w) / target_power_w
        assert rel_power_err <= s4_compare.DEFAULT_PUMPING_POWER_TOLERANCE, (
            f"{candidate_id} ({target_power_w} W): Stage 5 pumping power error {rel_power_err:.4%}"
        )

        # 2. With prepended solid baseplate (2 voxels on x_min)
        k_field = s5_coupling.prepare_thermal_conductivity_field(vol, 200.0, 0.6)
        vol_bp, _, _, vel_bp, n_bp, _ = s5_solver.prepend_solid_baseplate(
            volume=vol,
            voxel_size_mm=LOCKED_VOXEL_MM,
            thermal_conductivity=k_field,
            velocity=res4["velocity"],
            boundary_conditions={"heated_face": "x_min", "baseplate_voxels": 2},
        )
        assert n_bp == 2
        fv_bp = s5_solver.resolve_face_velocities(vol_bp == 1, vel_bp, tol=1e-10)
        assert fv_bp["max_divergence"] < 1e-10
        assert float(np.min(fv_bp["vz_in"])) >= 0.0
        q5_bp = float(np.sum(fv_bp["vz_out"]) * dA)
        assert abs(q5_bp / q4 - 1.0) < 1e-6

    @pytest.mark.parametrize("heated_face", ["x_min", "x_max", "y_min", "y_max"])
    def test_prepend_solid_baseplate_zero_pads_staggered_faces_without_mutation(
        self, heated_face
    ):
        vol, meta = _build_locked_candidate_volume("diamond_p3_t00")
        # Compact subvolume for fast check
        vol_small = vol[:, :12, :12]
        grid = s4_grid.setup_simulation_grid(
            vol_small, voxel_size_mm=LOCKED_VOXEL_MM, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(
            mode="equal_pumping_power",
            target_pumping_power_w=0.15,
            friction_model="laminar_darcy",
        )
        res4 = s4_solver.run_flow_simulation(grid, bc4)

        vel_orig = res4["velocity"]
        vel_snapshots = {k: v.copy() for k, v in vel_orig.items()}
        orig_keys = set(vel_orig.keys())

        k_field = s5_coupling.prepare_thermal_conductivity_field(vol_small, 200.0, 0.6)
        vol_pad, _, _, vel_pad, n_bp, _ = s5_solver.prepend_solid_baseplate(
            volume=vol_small,
            voxel_size_mm=LOCKED_VOXEL_MM,
            thermal_conductivity=k_field,
            velocity=vel_orig,
            boundary_conditions={"heated_face": heated_face, "baseplate_voxels": 2},
        )
        assert n_bp == 2

        # Caller dict and arrays were NOT mutated
        assert set(vel_orig.keys()) == orig_keys
        for k, snap in vel_snapshots.items():
            np.testing.assert_array_equal(vel_orig[k], snap)

        # Padded staggered face arrays have exact shapes and divergence < 1e-10
        nx, ny, nz = vol_pad.shape
        assert vel_pad["vx_f"].shape == (nx - 1, ny, nz)
        assert vel_pad["vy_f"].shape == (nx, ny - 1, nz)
        assert vel_pad["vz_f"].shape == (nx, ny, nz - 1)
        assert vel_pad["vz_in"].shape == (nx, ny)
        assert vel_pad["vz_out"].shape == (nx, ny)

        fv = s5_solver.resolve_face_velocities(vol_pad == 1, vel_pad, tol=1e-10)
        assert fv["max_divergence"] < 1e-10
        assert float(np.min(fv["vz_in"])) >= 0.0


class TestPersistenceRoundTripAndBackwardCompatibility:
    """Verify save/load round-trip fidelity and legacy velocity_field.npz fallback."""

    def test_save_and_reload_reproduces_identical_stage5_temperature(
        self, tmp_path: Path
    ):
        # Use a geometry reconstructible by load_stage4_candidate (3d_straight_channel or tpms_gyroid)
        from stage3_geometry import tpms3d

        vol, meta = tpms3d.generate_gyroid_3d(
            params={"porosity": 0.55, "unit_cell_size": 1.0, "wall_thickness": 0.2},
            resolution=12,
        )
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=0.5, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(
            mode="equal_pumping_power",
            target_pumping_power_w=0.15,
            friction_model="laminar_darcy",
        )
        sim4 = s4_solver.run_flow_simulation(grid, bc4)
        met4 = s4_metrics.compute_all_metrics(sim4, grid, bc4)

        cid = "gyroid_roundtrip_test"
        saved = s4_io.save_candidate_results(
            {"simulation_result": sim4, "metrics": met4},
            tmp_path,
            cid,
        )

        # verify_velocity_npz accepts the 8-key archive
        s4_runner.verify_velocity_npz(
            Path(saved["velocity_field"]), expected_shape=vol.shape
        )

        # Write provenance.json so load_stage4_candidate can reconstruct the candidate
        prov = {
            "stage": "stage4_sim",
            "stage3_source": {"metadata": meta, "voxel_size_mm": 0.5},
            "simulation": {
                "grid": {
                    "voxel_size_mm": 0.5,
                    "hydraulic_diameter_m": grid["hydraulic_diameter_m"],
                    "area_method": grid["area_method"],
                }
            },
        }
        with open(tmp_path / cid / "provenance.json", "w") as f:
            json.dump(prov, f)

        reloaded = s5_load.load_stage4_candidate(str(tmp_path), cid)
        for key in ("vx", "vy", "vz", "vx_f", "vy_f", "vz_f", "vz_in", "vz_out"):
            assert key in reloaded["velocity"]
            np.testing.assert_allclose(reloaded["velocity"][key], sim4["velocity"][key])

        # In-memory candidate dict for direct handoff comparison
        in_memory = {
            "candidate_id": cid,
            "geometry": vol,
            "pressure": sim4["pressure"],
            "velocity": sim4["velocity"],
            "metrics": met4,
            "provenance": prov,
            "solver_info": {"converged": sim4["converged"]},
            "grid_info": reloaded["grid_info"],
        }

        bc5 = s5_bc.get_matched_thermal_boundary_conditions(baseplate_voxels=2)
        res_mem = s5_coupling.run_coupled_thermal_simulation(
            in_memory, bc5, solver_params={"method": "direct"}
        )
        res_disk = s5_coupling.run_coupled_thermal_simulation(
            reloaded, bc5, solver_params={"method": "direct"}
        )

        assert res_mem["converged"] is True
        assert res_disk["converged"] is True
        np.testing.assert_allclose(
            res_disk["temperature"], res_mem["temperature"], rtol=1e-12, atol=1e-12
        )

    def test_legacy_velocity_dict_and_archive_fall_back_with_warning(
        self, tmp_path: Path, caplog
    ):
        vol = np.zeros((6, 6, 8), dtype=np.uint8)
        vol[2:4, 2:4, :] = 1
        legacy_vel = {
            "vx": np.zeros((6, 6, 8), dtype=np.float64),
            "vy": np.zeros((6, 6, 8), dtype=np.float64),
            "vz": np.where(vol == 1, 0.25, 0.0),
        }

        # verify_velocity_npz still accepts legacy 3-key archives
        legacy_npz = tmp_path / "velocity_field.npz"
        np.savez_compressed(legacy_npz, **legacy_vel)
        assert (
            s4_runner.verify_velocity_npz(legacy_npz, expected_shape=vol.shape)
            == vol.shape
        )

        # Stage 5 logs warning and succeeds via compute_conservative_face_velocities
        k_field = s5_coupling.prepare_thermal_conductivity_field(vol, 200.0, 0.6)
        bc5 = s5_bc.get_matched_thermal_boundary_conditions(baseplate_voxels=0)
        with caplog.at_level(logging.WARNING, logger="stage5_thermal.solver"):
            res = s5_solver.solve_thermal_field(
                vol == 1,
                k_field,
                voxel_size_mm=0.5,
                boundary_conditions=bc5,
                velocity=legacy_vel,
                solver_params={"method": "direct"},
            )

        assert res["converged"] is True
        assert res["face_velocities"]["max_divergence"] < 1e-10
        assert any(
            "falling back to compute_conservative_face_velocities" in r.message
            for r in caplog.records
        )

    def test_compute_convective_field_unchanged_with_staggered_keys(self):
        vol, meta = _build_locked_candidate_volume("gyroid_p3_t00")
        vol_small = vol[:, :12, :12]
        grid = s4_grid.setup_simulation_grid(
            vol_small, voxel_size_mm=LOCKED_VOXEL_MM, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(
            mode="equal_pumping_power",
            target_pumping_power_w=0.15,
            friction_model="laminar_darcy",
        )
        res4 = s4_solver.run_flow_simulation(grid, bc4)

        bc5 = s5_bc.get_matched_thermal_boundary_conditions()
        vel_full = res4["velocity"]
        vel_cell_only = {k: vel_full[k] for k in ("vx", "vy", "vz")}

        h_full = s5_coupling.compute_convective_field(
            vel_full,
            vol_small == 1,
            LOCKED_VOXEL_MM,
            bc5,
            hydraulic_diameter_m=grid["hydraulic_diameter_m"],
        )
        h_cell = s5_coupling.compute_convective_field(
            vel_cell_only,
            vol_small == 1,
            LOCKED_VOXEL_MM,
            bc5,
            hydraulic_diameter_m=grid["hydraulic_diameter_m"],
        )
        np.testing.assert_array_equal(h_full, h_cell)


class TestScaleNormalizedAndAdaptiveCleanup:
    """Verify scale-normalized divergence threshold, adaptive CG rtol, and 3D performance."""

    @pytest.mark.parametrize("friction_model", ["laminar_darcy", "turbulent_dw"])
    def test_well_converged_3d_gyroid_bypasses_neumann_cg_cleanup(
        self, friction_model, monkeypatch
    ):
        """Regression test: well-converged Stage 4 3D staggered faces must not trigger 1e-12 CG."""
        import time

        from stage3_geometry import tpms3d

        vol, meta = tpms3d.generate_gyroid_3d({}, resolution=32)
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=0.5, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(friction_model=friction_model)
        res4 = s4_solver.run_flow_simulation(grid, bc4)
        assert res4["converged"] is True

        fluid = vol == 1
        dx = 0.5 / 1000.0
        dA = dx * dx
        q4 = float(
            np.sum(np.abs(res4["velocity"]["vz"][:, :, -1][fluid[:, :, -1]])) * dA
        )
        assert q4 > 0.0

        # Fail immediately if Neumann CG cleanup or fallback projection is invoked
        def _forbid_cleanup(*args, **kwargs):
            raise AssertionError(
                "resolve_face_velocities triggered _solve_neumann_interior_cleanup on "
                "well-converged Stage 4 staggered faces!"
            )

        def _forbid_fallback(*args, **kwargs):
            raise AssertionError(
                "compute_conservative_face_velocities should be bypassed!"
            )

        monkeypatch.setattr(
            s5_solver, "_solve_neumann_interior_cleanup", _forbid_cleanup
        )
        monkeypatch.setattr(
            s5_solver, "compute_conservative_face_velocities", _forbid_fallback
        )

        t0 = time.perf_counter()
        fv = s5_solver.resolve_face_velocities(fluid, res4["velocity"])
        elapsed = time.perf_counter() - t0

        assert elapsed < 0.1, f"Expected fast bypass (<0.1s), took {elapsed:.4f}s"
        assert "relative_divergence" in fv
        assert fv["relative_divergence"] <= s5_solver.DEFAULT_STAGGERED_REL_TOL
        assert fv["max_divergence"] >= 0.0

        q5_in = float(np.sum(fv["vz_in"]) * dA)
        q5_out = float(np.sum(fv["vz_out"]) * dA)
        assert abs(q5_in / q4 - 1.0) < 1e-6
        assert abs(q5_out / q4 - 1.0) < 1e-6
        assert float(np.min(fv["vz_in"])) >= 0.0

        # Solid-fluid faces and disconnected pockets must remain exact zero
        active = fv["active_fluid"]
        fx_mask = active[:-1, :, :] & active[1:, :, :]
        fy_mask = active[:, :-1, :] & active[:, 1:, :]
        fz_mask = active[:, :, :-1] & active[:, :, 1:]
        assert np.all(fv["vx_f"][~fx_mask] == 0.0)
        assert np.all(fv["vy_f"][~fy_mask] == 0.0)
        assert np.all(fv["vz_f"][~fz_mask] == 0.0)
        assert np.all(fv["vz_in"][~active[:, :, 0]] == 0.0)
        assert np.all(fv["vz_out"][~active[:, :, -1]] == 0.0)

    def test_adaptive_cg_rtol_is_used_when_cleanup_triggers(self, monkeypatch):
        """When cleanup runs, cg_rtol must adapt to target reduction instead of hard-coded 1e-12."""
        from stage3_geometry import tpms3d

        vol, meta = tpms3d.generate_gyroid_3d({}, resolution=32)
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=0.5, geometry_metadata=meta
        )
        bc4 = s4_bc.get_matched_boundary_conditions(friction_model="turbulent_dw")
        res4 = s4_solver.run_flow_simulation(grid, bc4)
        fluid = vol == 1

        # Perturb interior faces slightly so relative divergence exceeds rel_tol=1e-4
        vel_perturbed = {k: v.copy() for k, v in res4["velocity"].items()}
        vel_perturbed["vz_f"] = vel_perturbed["vz_f"] * 1.005

        captured_rtols = []
        orig_solve = s5_solver._solve_projection_poisson

        def _spy_solve(L, rhs_phi, active, direct_threshold, cg_rtol):
            captured_rtols.append(cg_rtol)
            return orig_solve(L, rhs_phi, active, direct_threshold, cg_rtol)

        monkeypatch.setattr(s5_solver, "_solve_projection_poisson", _spy_solve)

        # 1. Default rel_tol=1e-4 cleanup on perturbed field
        fv_rel = s5_solver.resolve_face_velocities(fluid, vel_perturbed)
        assert len(captured_rtols) == 1
        assert captured_rtols[0] > 1e-12, (
            f"Expected adaptive cg_rtol > 1e-12, got {captured_rtols[0]:.3e}"
        )
        assert fv_rel["relative_divergence"] <= s5_solver.DEFAULT_STAGGERED_REL_TOL

        # 2. Explicit strict tol=1e-10 on original Stage 4 field
        captured_rtols.clear()
        fv_strict = s5_solver.resolve_face_velocities(
            fluid, res4["velocity"], tol=1e-10
        )
        assert len(captured_rtols) == 1
        assert captured_rtols[0] > 1e-12, (
            f"Expected adaptive cg_rtol > 1e-12, got {captured_rtols[0]:.3e}"
        )
        assert fv_strict["max_divergence"] < 1e-10

        dx = 0.5 / 1000.0
        dA = dx * dx
        q4 = float(
            np.sum(np.abs(res4["velocity"]["vz"][:, :, -1][fluid[:, :, -1]])) * dA
        )
        q5_in = float(np.sum(fv_strict["vz_in"]) * dA)
        q5_out = float(np.sum(fv_strict["vz_out"]) * dA)
        assert abs(q5_in / q4 - 1.0) < 1e-6
        assert abs(q5_out / q4 - 1.0) < 1e-6

    def test_per_component_flux_balancing_active_when_cleanup_bypassed(
        self, monkeypatch
    ):
        """Even when Neumann cleanup is bypassed, component inlet/outlet flux mismatch is balanced."""
        vol = np.zeros((6, 6, 8), dtype=bool)
        vol[1:3, 1:3, :] = True
        vz_val = 2.0
        vel = {
            "vx": np.zeros((6, 6, 8)),
            "vy": np.zeros((6, 6, 8)),
            "vz": np.where(vol, vz_val, 0.0),
            "vx_f": np.zeros((5, 6, 8)),
            "vy_f": np.zeros((6, 5, 8)),
            "vz_f": np.where(vol[:, :, :-1] & vol[:, :, 1:], vz_val, 0.0),
            # Tiny 1e-5 relative mismatch on inlet (below default rel_tol=1e-4)
            "vz_in": np.where(vol[:, :, 0], vz_val * (1.0 - 1e-5), 0.0),
            "vz_out": np.where(vol[:, :, -1], vz_val, 0.0),
        }

        def _forbid_cleanup(*args, **kwargs):
            raise AssertionError(
                "Cleanup should be bypassed for divergence below rel_tol!"
            )

        monkeypatch.setattr(
            s5_solver, "_solve_neumann_interior_cleanup", _forbid_cleanup
        )

        fv = s5_solver.resolve_face_velocities(vol, vel)
        assert float(np.sum(fv["vz_in"])) == pytest.approx(
            float(np.sum(fv["vz_out"])), rel=1e-12
        )
        assert float(np.min(fv["vz_in"])) >= 0.0
        assert fv["relative_divergence"] <= s5_solver.DEFAULT_STAGGERED_REL_TOL

    def test_incompatible_component_fluxes_fall_back_and_return_relative_divergence(
        self, caplog
    ):
        """Incompatible inlet/outlet flux signs still fall back to compute_conservative_face_velocities."""
        vol = np.zeros((6, 6, 8), dtype=bool)
        vol[2:4, 2:4, :] = True
        vel = {
            "vx": np.zeros((6, 6, 8)),
            "vy": np.zeros((6, 6, 8)),
            "vz": np.where(vol, 1.0, 0.0),
            "vx_f": np.zeros((5, 6, 8)),
            "vy_f": np.zeros((6, 5, 8)),
            "vz_f": np.where(vol[:, :, :-1] & vol[:, :, 1:], 1.0, 0.0),
            "vz_in": np.where(vol[:, :, 0], -1.0, 0.0),  # opposite sign to outlet
            "vz_out": np.where(vol[:, :, -1], 1.0, 0.0),
        }

        with caplog.at_level(logging.WARNING, logger="stage5_thermal.solver"):
            fv = s5_solver.resolve_face_velocities(vol, vel)

        assert fv["max_divergence"] < 1e-10
        assert "relative_divergence" in fv and fv["relative_divergence"] < 1e-10
        assert any("incompatible inlet/outlet" in r.message for r in caplog.records)

    def test_invalid_tolerances_raise_value_error(self):
        vol = np.ones((4, 4, 4), dtype=bool)
        vel = {
            "vx": np.zeros((4, 4, 4)),
            "vy": np.zeros((4, 4, 4)),
            "vz": np.zeros((4, 4, 4)),
        }
        with pytest.raises(ValueError, match="tol"):
            s5_solver.resolve_face_velocities(vol, vel, tol=-1e-5)
        with pytest.raises(ValueError, match="rel_tol"):
            s5_solver.resolve_face_velocities(vol, vel, rel_tol=-1e-4)
        with pytest.raises(ValueError, match="rel_tol"):
            s5_solver.resolve_face_velocities(vol, vel, rel_tol=float("nan"))
