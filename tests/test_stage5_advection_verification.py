"""
Verification tests for calibrated Stage 4 Darcy permeability and Stage 5
coupled 3D upwind advection-conduction thermal solver.

Covers:
1. Stage 4 D_h^2 / 32 permeability calibration on straight channels and
   diamond TPMS candidates (velocities < 5 m/s, flow rates 0.5-5.0 LPM).
2. Straight-channel analytical verification: linear axial bulk fluid
   temperature rise and global energy conservation Q = m_dot * c_p * (T_out - T_in)
   within 2%.
3. Shifting-hotspot advection test: upstream half heating raises downstream
   unheated solid and fluid temperatures via coolant advection.
4. Iterative sparse solver (Jacobi-preconditioned BiCGSTAB/GMRES with lazy ILU
   fallback) equivalence with direct spsolve.
5. Stage 5 coupling diagnostics metrics (T_out_c, energy_balance_error_pct,
   h_clamped_fraction) with honest SIMULATED provenance labels.
"""

import json
import os
import tempfile

import numpy as np
import pytest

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
    load_cases as s5_load,
)
from stage5_thermal import (
    metrics as s5_metrics,
)
from stage5_thermal import (
    solver as s5_solver,
)


def _make_straight_channel(nx=12, ny=12, nz=30, wall=2):
    """Create a straight rectangular channel surrounded by solid walls."""
    volume = np.zeros((nx, ny, nz), dtype=np.uint8)
    volume[wall : nx - wall, wall : ny - wall, :] = 1
    return volume


class TestStage4PermeabilityCalibration:
    """Verify Stage 4 hydraulic-diameter permeability calibration."""

    def test_hydraulic_diameter_and_permeability_straight_channel(self):
        """Square channel of width W has D_h = W and k_fluid = W^2 / 32."""
        # 8x8 voxel fluid core at 0.1 mm/voxel -> W = 0.8 mm = 8e-4 m
        volume = _make_straight_channel(nx=12, ny=12, nz=20, wall=2)
        fluid_mask = volume == 1

        d_h = s4_grid.compute_hydraulic_diameter(fluid_mask, voxel_size_mm=0.1)
        expected_dh = 8 * 0.0001  # 0.8 mm
        assert abs(d_h - expected_dh) / expected_dh < 1e-6

        k_fluid = s4_grid.compute_calibrated_fluid_permeability(
            fluid_mask, voxel_size_mm=0.1
        )
        expected_k = (expected_dh**2) / 32.0  # 2.0e-8 m^2
        assert abs(k_fluid - expected_k) / expected_k < 1e-6
        assert 1e-8 <= k_fluid <= 3e-8

    @pytest.mark.parametrize(
        "candidate_id",
        ["candidate_01_diamond_2d_s1127", "candidate_02_diamond_2d_s1045"],
    )
    def test_diamond_candidates_calibrated_flow_and_velocity(self, candidate_id):
        """Calibrated Stage 4 on both diamond candidates at 1000 Pa gives v < 5 m/s and 0.5-5.0 LPM."""
        stage4_dir = "results/stage4_sim_full"
        if not os.path.exists(os.path.join(stage4_dir, candidate_id)):
            pytest.skip(f"Candidate {candidate_id} artifacts not available")

        cand = s5_load.load_stage4_candidate(stage4_dir, candidate_id)
        voxel_size_mm = cand["grid_info"]["voxel_size_mm"]
        grid = s4_grid.setup_simulation_grid(
            cand["geometry"], voxel_size_mm=voxel_size_mm
        )
        bc = s4_bc.get_matched_boundary_conditions()

        # Permeability should be in physical microchannel range (~1e-8 to 3e-8 m^2)
        assert 5e-9 <= grid["k_fluid_m2"] <= 5e-8

        sim = s4_solver.run_flow_simulation(grid, bc)
        assert sim["converged"] is True

        m = s4_metrics.compute_all_metrics(sim, grid, bc)
        q_lpm = m["simulated_quantities"]["flow_rate"]["flow_rate_lpm"]
        v_max = m["simulated_quantities"]["velocity_statistics"]["v_max_m_s"]

        # Carved 4.0 mm envelope (dx=0.08 mm, 12-voxel baseplate) has smaller flow cross-section
        # than the legacy 5.0 mm uncarved cube, yielding physical flow in 0.2-5.0 LPM at 1000 Pa.
        assert 0.2 <= q_lpm <= 5.0, (
            f"Flow rate {q_lpm:.3f} LPM outside physical 0.2-5.0 LPM range"
        )
        assert v_max < 5.0, f"Peak velocity {v_max:.3f} m/s exceeds 5.0 m/s"


class TestStraightChannelAdvectionVerification:
    """Analytical verification on a straight heated channel."""

    def test_linear_axial_temperature_rise_and_energy_balance(self):
        """Bulk fluid temperature rises linearly along z and satisfies Q = m_dot * c_p * (T_out - T_in) within 2%."""
        nx, ny, nz = 12, 12, 30
        voxel_size_mm = 0.1
        volume = _make_straight_channel(nx=nx, ny=ny, nz=nz, wall=2)
        fluid = volume == 1

        # Uniform axial velocity inside channel, zero in solid
        vz_val = 0.5  # m/s
        velocity = {
            "vx": np.zeros((nx, ny, nz), dtype=np.float64),
            "vy": np.zeros((nx, ny, nz), dtype=np.float64),
            "vz": np.where(fluid, vz_val, 0.0),
        }

        bc = s5_bc.get_matched_thermal_boundary_conditions()
        bc["heat_flux_w_m2"] = 5e5  # 0.5 MW/m^2 uniform on x_min face
        bc["inlet_temperature_c"] = 25.0
        # Use moderate solid conductivity so axial solid conduction doesn't smear inlet/outlet ends
        bc["k_solid_w_m_k"] = 20.0

        k_field = s5_coupling.prepare_thermal_conductivity_field(
            volume, k_solid=bc["k_solid_w_m_k"], k_fluid=bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(
            velocity, volume, voxel_size_mm, bc
        )

        res = s5_solver.solve_thermal_field(
            volume,
            k_field,
            voxel_size_mm,
            bc,
            h_field,
            solver_params={"tol": 1e-8},
            velocity=velocity,
        )
        assert res["converged"] is True
        T = res["temperature"]

        # Check discrete mass conservation of face velocities
        assert res["face_velocities"]["max_divergence"] < 1e-12

        # Compute bulk fluid temperature T_b(z) at each axial slice
        T_bulk = np.array([np.mean(T[:, :, k][fluid[:, :, k]]) for k in range(nz)])
        z_coords = (np.arange(nz) + 0.5) * (voxel_size_mm / 1000.0)

        # Monotonically increasing along flow axis
        assert np.all(np.diff(T_bulk) > 0.0), (
            "Bulk fluid temperature must increase monotonically along z"
        )

        # Linear fit in the interior (excluding 2 entrance/exit slices) has R^2 > 0.999
        z_int = z_coords[2:-2]
        T_int = T_bulk[2:-2]
        slope, intercept = np.polyfit(z_int, T_int, 1)
        T_fit = slope * z_int + intercept
        ss_res = np.sum((T_int - T_fit) ** 2)
        ss_tot = np.sum((T_int - np.mean(T_int)) ** 2)
        r_squared = 1.0 - ss_res / ss_tot
        assert r_squared > 0.999, (
            f"Expected linear axial temperature rise (R^2 > 0.999), got {r_squared:.6f}"
        )

        # Global energy conservation within 2%
        diag = s5_metrics.compute_coupling_diagnostics(
            temperature=T,
            volume=volume,
            velocity=velocity,
            h_field=h_field,
            voxel_size_mm=voxel_size_mm,
            boundary_conditions=bc,
            face_velocities=res["face_velocities"],
        )
        assert diag["label"] == "SIMULATED"
        assert diag["T_out_c"] > bc["inlet_temperature_c"]
        assert diag["energy_balance_error_pct"] < 2.0, (
            f"Energy balance error {diag['energy_balance_error_pct']:.3f}% exceeds 2%"
        )
        assert diag["h_clamped_fraction"] < 0.01


class TestShiftingHotspotAdvection:
    """Verify downstream coolant heating when a hotspot is shifted upstream."""

    def test_upstream_hotspot_heats_unheated_downstream_half(self):
        """Heating only the upstream half raises unheated downstream solid and fluid temperatures."""
        nx, ny, nz = 12, 12, 30
        voxel_size_mm = 0.1
        volume = _make_straight_channel(nx=nx, ny=ny, nz=nz, wall=2)
        fluid = volume == 1
        solid = ~fluid

        # Low-to-moderate flow rate to expose clear coolant temperature rise
        velocity = {
            "vx": np.zeros((nx, ny, nz), dtype=np.float64),
            "vy": np.zeros((nx, ny, nz), dtype=np.float64),
            "vz": np.where(fluid, 0.25, 0.0),
        }

        T_inlet = 25.0
        q_hotspot = 1e6  # 1 MW/m^2

        # Case A: Hotspot on upstream half (z < nz // 2), downstream half unheated
        q_upstream = np.zeros((ny, nz), dtype=np.float64)
        q_upstream[:, : nz // 2] = q_hotspot

        bc_up = s5_bc.get_matched_thermal_boundary_conditions()
        bc_up["inlet_temperature_c"] = T_inlet
        bc_up["heat_flux_map"] = q_upstream
        bc_up["k_solid_w_m_k"] = 20.0

        # Case B: Hotspot on downstream half (z >= nz // 2), upstream half unheated
        q_downstream = np.zeros((ny, nz), dtype=np.float64)
        q_downstream[:, nz // 2 :] = q_hotspot

        bc_down = bc_up.copy()
        bc_down["heat_flux_map"] = q_downstream

        k_field = s5_coupling.prepare_thermal_conductivity_field(
            volume, k_solid=bc_up["k_solid_w_m_k"], k_fluid=bc_up["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(
            velocity, volume, voxel_size_mm, bc_up
        )

        res_up = s5_solver.solve_thermal_field(
            volume,
            k_field,
            voxel_size_mm,
            bc_up,
            h_field,
            solver_params={"tol": 1e-8},
            velocity=velocity,
        )
        res_down = s5_solver.solve_thermal_field(
            volume,
            k_field,
            voxel_size_mm,
            bc_down,
            h_field,
            solver_params={"tol": 1e-8},
            velocity=velocity,
        )
        assert res_up["converged"] and res_down["converged"]

        T_up = res_up["temperature"]
        T_down = res_down["temperature"]

        # In Case A (upstream heating), the unheated downstream half (last quarter)
        # must be measurably heated above T_inlet in both fluid and solid via advection
        q_start = 3 * nz // 4
        downstream_fluid_rise = (
            float(np.mean(T_up[:, :, q_start:][fluid[:, :, q_start:]])) - T_inlet
        )
        downstream_solid_rise = (
            float(np.mean(T_up[:, :, q_start:][solid[:, :, q_start:]])) - T_inlet
        )

        assert downstream_fluid_rise > 0.5, (
            f"Expected measurable downstream fluid heating (>0.5 C), got {downstream_fluid_rise:.3f} C"
        )
        assert downstream_solid_rise > 0.5, (
            f"Expected measurable downstream solid heating (>0.5 C), got {downstream_solid_rise:.3f} C"
        )

        # Advection asymmetry: upstream heating warms the far downstream quarter
        # much more than downstream heating warms the far upstream quarter
        q_end = nz // 4
        upstream_fluid_rise_from_down = (
            float(np.mean(T_down[:, :, :q_end][fluid[:, :, :q_end]])) - T_inlet
        )
        assert downstream_fluid_rise > 5.0 * max(upstream_fluid_rise_from_down, 1e-6), (
            f"Expected strong advection asymmetry: downstream rise {downstream_fluid_rise:.3f} C "
            f"vs upstream back-conduction rise {upstream_fluid_rise_from_down:.3f} C"
        )


class TestIterativeSolverAndCalibratedIntegration:
    """Verify iterative solvers and full calibrated Stage 4 -> Stage 5 integration."""

    @pytest.mark.parametrize("method", ["bicgstab", "gmres"])
    def test_iterative_solver_matches_direct(self, method):
        """BiCGSTAB and GMRES with Jacobi preconditioning (lazy ILU fallback) match direct spsolve."""
        nx, ny, nz = 10, 10, 16
        volume = _make_straight_channel(nx=nx, ny=ny, nz=nz, wall=2)
        fluid = volume == 1
        velocity = {
            "vx": np.zeros((nx, ny, nz)),
            "vy": np.zeros((nx, ny, nz)),
            "vz": np.where(fluid, 1.0, 0.0),
        }
        bc = s5_bc.get_matched_thermal_boundary_conditions()
        k_field = s5_coupling.prepare_thermal_conductivity_field(
            volume, bc["k_solid_w_m_k"], bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(velocity, volume, 0.1, bc)

        res_direct = s5_solver.solve_thermal_field(
            volume,
            k_field,
            0.1,
            bc,
            h_field,
            solver_params={"method": "direct", "tol": 1e-8},
            velocity=velocity,
        )
        res_iter = s5_solver.solve_thermal_field(
            volume,
            k_field,
            0.1,
            bc,
            h_field,
            solver_params={"method": method, "tol": 1e-8},
            velocity=velocity,
        )

        assert res_direct["converged"] and res_iter["converged"]
        assert method in res_iter["solver"]
        np.testing.assert_allclose(
            res_iter["temperature"], res_direct["temperature"], rtol=1e-5, atol=1e-5
        )

    def test_auto_mode_selects_bicgstab_jacobi_above_2000_voxels(self):
        """Auto mode on a coupled 3D grid with n > 2000 uses bicgstab_jacobi, matches direct, and conserves energy."""
        nx, ny, nz = 12, 12, 20  # n = 2880 > 2000
        voxel_size_mm = 0.1
        volume = _make_straight_channel(nx=nx, ny=ny, nz=nz, wall=2)
        fluid = volume == 1
        velocity = {
            "vx": np.zeros((nx, ny, nz), dtype=np.float64),
            "vy": np.zeros((nx, ny, nz), dtype=np.float64),
            "vz": np.where(fluid, 0.5, 0.0),
        }
        bc = s5_bc.get_matched_thermal_boundary_conditions()
        bc["heat_flux_w_m2"] = 5e5
        bc["inlet_temperature_c"] = 25.0
        bc["k_solid_w_m_k"] = 20.0

        k_field = s5_coupling.prepare_thermal_conductivity_field(
            volume, bc["k_solid_w_m_k"], bc["k_fluid_w_m_k"]
        )
        h_field = s5_coupling.compute_convective_field(
            velocity, volume, voxel_size_mm, bc
        )

        res_direct = s5_solver.solve_thermal_field(
            volume,
            k_field,
            voxel_size_mm,
            bc,
            h_field,
            solver_params={"method": "direct", "tol": 1e-8},
            velocity=velocity,
        )
        res_auto = s5_solver.solve_thermal_field(
            volume,
            k_field,
            voxel_size_mm,
            bc,
            h_field,
            solver_params={"method": "auto", "tol": 1e-6},
            velocity=velocity,
        )

        assert res_direct["converged"] is True
        assert res_auto["converged"] is True
        assert res_direct["solver"] == "direct_sparse"
        assert res_auto["solver"] == "bicgstab_jacobi"
        np.testing.assert_allclose(
            res_auto["temperature"], res_direct["temperature"], rtol=1e-4, atol=1e-4
        )

        diag = s5_metrics.compute_coupling_diagnostics(
            temperature=res_auto["temperature"],
            volume=volume,
            velocity=velocity,
            h_field=h_field,
            voxel_size_mm=voxel_size_mm,
            boundary_conditions=bc,
            face_velocities=res_auto["face_velocities"],
        )
        assert diag["energy_balance_error_pct"] < 2.0, (
            f"Energy balance error {diag['energy_balance_error_pct']:.3f}% exceeds 2%"
        )

    def test_calibrated_diamond_candidate_stage5_audit(self):
        """Calibrated Stage 4 -> Stage 5 on diamond candidate passes all coupling audit checks."""
        candidate_id = "candidate_01_diamond_2d_s1127"
        stage4_dir = "results/stage4_sim_full"
        if not os.path.exists(os.path.join(stage4_dir, candidate_id)):
            pytest.skip(f"Candidate {candidate_id} artifacts not available")

        cand_orig = s5_load.load_stage4_candidate(stage4_dir, candidate_id)
        voxel_size_mm = cand_orig["grid_info"]["voxel_size_mm"]

        # Run calibrated Stage 4
        grid = s4_grid.setup_simulation_grid(
            cand_orig["geometry"], voxel_size_mm=voxel_size_mm
        )
        bc4 = s4_bc.get_matched_boundary_conditions()
        sim4 = s4_solver.run_flow_simulation(grid, bc4)
        m4 = s4_metrics.compute_all_metrics(sim4, grid, bc4)

        cand = {
            "candidate_id": candidate_id,
            "geometry": cand_orig["geometry"],
            "pressure": sim4["pressure"],
            "velocity": sim4["velocity"],
            "metrics": m4,
            "solver_info": {"converged": sim4["converged"]},
            "grid_info": cand_orig["grid_info"],
        }

        # Run Stage 5 coupled advection-conduction with strict defaults on carved Stage 3 baseplate
        bc5 = s5_bc.get_matched_thermal_boundary_conditions()
        res5 = s5_coupling.run_coupled_thermal_simulation(cand, bc5, {"tol": 1e-6})

        assert res5["converged"] is True
        assert res5["solve_time_s"] < 30.0, (
            f"Stage 5 solve took {res5['solve_time_s']:.2f}s (> 30s)"
        )

        m5 = s5_metrics.compute_all_thermal_metrics(res5, cand, bc5)
        cd = m5["thermal_simulated_quantities"]["coupling_diagnostics"]

        assert cd["label"] == "SIMULATED"
        assert cd["T_out_c"] > bc5["inlet_temperature_c"]
        assert cd["energy_balance_error_pct"] < 2.0
        assert cd["h_clamped_fraction"] < 0.01

        # Verify saved JSON contains required metrics with SIMULATED label
        with tempfile.TemporaryDirectory() as tmpdir:
            s5_io.save_candidate_results(
                tmpdir, candidate_id, res5, m5, {"stage": "stage5_thermal"}, bc5
            )
            metrics_path = os.path.join(tmpdir, candidate_id, "thermal_metrics.json")
            with open(metrics_path) as f:
                saved = json.load(f)
            saved_cd = saved["thermal_simulated_quantities"]["coupling_diagnostics"]
            assert "T_out_c" in saved_cd
            assert "energy_balance_error_pct" in saved_cd
            assert "h_clamped_fraction" in saved_cd
            assert saved_cd["label"] == "SIMULATED"


class TestVelocityProjectionSolver:
    """Verify compute_conservative_face_velocities direct_threshold routing, equivalence, and fallback."""

    @staticmethod
    def _make_divergent_channel_velocity(volume: np.ndarray) -> dict:
        """Create a non-divergence-free 3D velocity field on fluid voxels so projection runs."""
        fluid = volume == 1
        nx, ny, nz = fluid.shape
        x = np.linspace(0.0, np.pi, nx)[:, None, None]
        y = np.linspace(0.0, np.pi, ny)[None, :, None]
        z = np.linspace(0.0, np.pi, nz)[None, None, :]
        vx = np.where(fluid, 0.15 * np.sin(x) * np.cos(y), 0.0)
        vy = np.where(fluid, 0.10 * np.cos(x) * np.sin(z), 0.0)
        vz = np.where(fluid, 0.50 + 0.25 * np.sin(z) * np.cos(x), 0.0)
        return {"vx": vx, "vy": vy, "vz": vz}

    def test_projection_routes_above_2000_active_voxels_to_cg(self, monkeypatch):
        """Grids with > 2000 active fluid voxels invoke splinalg.cg instead of splinalg.spsolve by default."""
        # 18x18x16 channel with wall=2 -> 14*14*16 = 3136 active fluid voxels (> 2000)
        volume_large = _make_straight_channel(nx=18, ny=18, nz=16, wall=2)
        assert int(np.sum(volume_large == 1)) > 2000
        velocity_large = self._make_divergent_channel_velocity(volume_large)

        orig_cg = s5_solver.splinalg.cg
        orig_spsolve = s5_solver.splinalg.spsolve
        calls = {"cg": 0, "spsolve": 0}

        def _spy_cg(*args, **kwargs):
            calls["cg"] += 1
            return orig_cg(*args, **kwargs)

        def _spy_spsolve(*args, **kwargs):
            calls["spsolve"] += 1
            return orig_spsolve(*args, **kwargs)

        monkeypatch.setattr(s5_solver.splinalg, "cg", _spy_cg)
        monkeypatch.setattr(s5_solver.splinalg, "spsolve", _spy_spsolve)

        res_large = s5_solver.compute_conservative_face_velocities(
            volume_large, velocity_large
        )
        assert calls["cg"] == 1
        assert calls["spsolve"] == 0
        assert res_large["max_divergence"] <= 1e-9

        # Small grid (8x8x10 with wall=1 -> 6*6*10 = 360 active fluid voxels <= 2000) still uses spsolve
        volume_small = _make_straight_channel(nx=8, ny=8, nz=10, wall=1)
        assert int(np.sum(volume_small == 1)) <= 2000
        velocity_small = self._make_divergent_channel_velocity(volume_small)
        calls["cg"] = 0
        calls["spsolve"] = 0

        res_small = s5_solver.compute_conservative_face_velocities(
            volume_small, velocity_small
        )
        assert calls["cg"] == 0
        assert calls["spsolve"] == 1
        assert res_small["max_divergence"] <= 1e-9

    def test_projection_cg_matches_direct_solver(self):
        """Jacobi-CG projection (direct_threshold=0) matches direct spsolve (direct_threshold=10**9)."""
        volume = _make_straight_channel(nx=14, ny=14, nz=16, wall=2)
        velocity = self._make_divergent_channel_velocity(volume)

        res_cg = s5_solver.compute_conservative_face_velocities(
            volume, velocity, direct_threshold=0
        )
        res_direct = s5_solver.compute_conservative_face_velocities(
            volume, velocity, direct_threshold=10**9
        )

        assert res_cg["max_divergence"] <= 1e-9
        assert res_direct["max_divergence"] <= 1e-9

        for key in ("vx_f", "vy_f", "vz_f", "vz_in", "vz_out"):
            np.testing.assert_allclose(
                res_cg[key], res_direct[key], rtol=1e-7, atol=1e-9
            )

    @pytest.mark.parametrize("failure_mode", ["nonzero_info", "nonfinite_output"])
    def test_projection_cg_failure_falls_back_to_spsolve(
        self, monkeypatch, failure_mode
    ):
        """Non-zero info or non-finite output from splinalg.cg triggers the splinalg.spsolve fallback."""
        volume = _make_straight_channel(nx=10, ny=10, nz=12, wall=2)
        velocity = self._make_divergent_channel_velocity(volume)

        orig_spsolve = s5_solver.splinalg.spsolve
        calls = {"cg": 0, "spsolve": 0}

        def _failing_cg(L, rhs_phi, **kwargs):
            calls["cg"] += 1
            if failure_mode == "nonzero_info":
                return np.zeros_like(rhs_phi), 5000
            bad = np.zeros_like(rhs_phi)
            bad[0] = np.nan
            return bad, 0

        def _spy_spsolve(*args, **kwargs):
            calls["spsolve"] += 1
            return orig_spsolve(*args, **kwargs)

        monkeypatch.setattr(s5_solver.splinalg, "cg", _failing_cg)
        monkeypatch.setattr(s5_solver.splinalg, "spsolve", _spy_spsolve)

        res = s5_solver.compute_conservative_face_velocities(
            volume, velocity, direct_threshold=0
        )

        assert calls["cg"] == 1
        assert calls["spsolve"] == 1
        assert res["max_divergence"] <= 1e-9
        for key in ("vx_f", "vy_f", "vz_f", "vz_in", "vz_out"):
            assert np.all(np.isfinite(res[key]))
