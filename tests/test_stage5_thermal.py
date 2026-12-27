"""Tests for Stage 5 thermal validation."""

import os

import numpy as np
import pytest

from stage5_thermal import boundary_conditions as bc_module
from stage5_thermal import compare as compare_module
from stage5_thermal import coupling, load_cases
from stage5_thermal import metrics as metrics_module
from stage5_thermal import solver as thermal_solver


class TestLoadCases:
    """Test case loading from Stage 4."""

    def test_load_stage4_summary(self):
        """Test loading Stage 4 summary file."""
        stage4_dir = "results/stage4_sim_smoke"

        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")

        summary = load_cases.load_stage4_summary(stage4_dir)

        assert "n_candidates" in summary
        assert "candidates" in summary
        assert summary["n_candidates"] > 0

    def test_load_stage4_candidate(self):
        """Test loading a single Stage 4 candidate."""
        stage4_dir = "results/stage4_sim_smoke"

        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")

        summary = load_cases.load_stage4_summary(stage4_dir)
        candidate_id = summary["candidates"][0]["candidate_id"]

        candidate = load_cases.load_stage4_candidate(stage4_dir, candidate_id)

        assert "geometry" in candidate
        assert "pressure" in candidate
        assert "velocity" in candidate
        assert "metrics" in candidate
        assert "provenance" in candidate

        # Check geometry shape
        assert candidate["geometry"].shape == candidate["pressure"].shape

        # Check velocity components
        assert "vx" in candidate["velocity"]
        assert "vy" in candidate["velocity"]
        assert "vz" in candidate["velocity"]

    def test_select_candidates_for_thermal(self):
        """Test candidate selection."""
        stage4_dir = "results/stage4_sim_smoke"

        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")

        candidate_ids = load_cases.select_candidates_for_thermal(stage4_dir, top_k=1)

        assert len(candidate_ids) >= 1
        assert isinstance(candidate_ids[0], str)


class TestBoundaryConditions:
    """Test thermal boundary conditions."""

    def test_matched_thermal_bcs(self):
        """Test getting matched thermal boundary conditions."""
        bc = bc_module.get_matched_thermal_boundary_conditions()

        assert "heat_flux_w_m2" in bc
        assert "inlet_temperature_c" in bc
        assert "k_solid_w_m_k" in bc
        assert "k_fluid_w_m_k" in bc
        assert bc["bc_label"] == "MATCHED_THERMAL_BC_V1"

    def test_estimate_convective_coefficient(self):
        """Test convective coefficient estimation."""
        fluid_props = {
            "rho_fluid_kg_m3": 1000.0,
            "mu_fluid_pa_s": 0.001,
            "cp_fluid_j_kg_k": 4180.0,
            "k_fluid_w_m_k": 0.6,
        }

        # Test with various velocities
        h1 = bc_module.estimate_convective_coefficient(0.1, fluid_props, 0.0001)
        h2 = bc_module.estimate_convective_coefficient(1.0, fluid_props, 0.0001)
        h3 = bc_module.estimate_convective_coefficient(10.0, fluid_props, 0.0001)

        # Higher velocity should give higher h
        assert h2 > h1
        assert h3 > h2

        # Should be in reasonable range
        assert 10.0 < h1 < 50000.0
        assert 10.0 < h2 < 50000.0
        assert 10.0 <= h3 <= 50000.0  # May hit upper limit

    def test_verify_matched_conditions(self):
        """Test matched condition verification."""
        bc1 = bc_module.get_matched_thermal_boundary_conditions()
        bc2 = bc_module.get_matched_thermal_boundary_conditions()

        # Same BCs should match
        assert bc_module.verify_matched_thermal_conditions(bc1, bc2)

        # Different BCs should not match
        bc3 = bc1.copy()
        bc3["heat_flux_w_m2"] = bc1["heat_flux_w_m2"] * 2.0

        assert not bc_module.verify_matched_thermal_conditions(bc1, bc3)

    @pytest.mark.parametrize(
        "module_name",
        [
            "stage5_thermal",
            "stage5_thermal.boundary_conditions",
            "stage5_thermal.cli",
            "stage5_thermal.compare",
            "stage5_thermal.coupling",
            "stage5_thermal.hotspot_suite",
            "stage5_thermal.io",
            "stage5_thermal.load_cases",
            "stage5_thermal.metrics",
            "stage5_thermal.provenance",
            "stage5_thermal.solver",
        ],
    )
    def test_stage5_thermal_module_smoke_imports(self, module_name):
        """Smoke-import all stage5_thermal modules to catch missing imports."""
        import importlib

        mod = importlib.import_module(module_name)
        assert mod is not None

    def test_verify_matched_conditions_scalar_matching_and_mismatch(self):
        """Test matching within tolerance and mismatched scalar parameters."""
        bc1 = bc_module.get_matched_thermal_boundary_conditions()
        bc2 = bc1.copy()
        # Within 1% relative tolerance should still match
        bc2["inlet_temperature_c"] = bc1["inlet_temperature_c"] * 1.005
        assert bc_module.verify_matched_thermal_conditions(bc1, bc2)

        # Exceeding 1% relative tolerance on each critical scalar should fail
        for param in ("inlet_temperature_c", "k_solid_w_m_k", "k_fluid_w_m_k"):
            mismatched = bc1.copy()
            mismatched[param] = bc1[param] * 1.1
            assert not bc_module.verify_matched_thermal_conditions(bc1, mismatched)

    @pytest.mark.parametrize(
        "invalid_value",
        [
            True,
            False,
            np.bool_(True),
            np.bool_(False),
            float("nan"),
            float("inf"),
            float("-inf"),
            None,
        ],
    )
    def test_verify_matched_conditions_rejects_invalid_scalars(self, invalid_value):
        """Boolean, non-finite, and None scalar values must return False without raising."""
        bc1 = bc_module.get_matched_thermal_boundary_conditions()
        for param in ("inlet_temperature_c", "k_solid_w_m_k", "k_fluid_w_m_k"):
            bad_bc = bc1.copy()
            bad_bc[param] = invalid_value
            assert bc_module.verify_matched_thermal_conditions(bc1, bad_bc) is False
            assert bc_module.verify_matched_thermal_conditions(bad_bc, bc1) is False
            assert (
                bc_module.verify_matched_thermal_conditions(bad_bc, bad_bc.copy())
                is False
            )


class TestThermalSolver:
    """Test thermal solver."""

    def create_simple_geometry(self, nx=10, ny=10, nz=10):
        """Create simple test geometry."""
        volume = np.zeros((nx, ny, nz), dtype=np.uint8)

        # Create channel in center
        cx_min, cx_max = nx // 4, 3 * nx // 4
        cy_min, cy_max = ny // 4, 3 * ny // 4
        volume[cx_min:cx_max, cy_min:cy_max, :] = 1

        return volume

    def test_thermal_solver_smoke(self):
        """Smoke test for thermal solver."""
        volume = self.create_simple_geometry(nx=10, ny=10, nz=10)

        # Prepare thermal conductivity
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=200.0, k_fluid=0.6
        )

        # Get boundary conditions - use much lower heat flux for small test
        bc = bc_module.get_matched_thermal_boundary_conditions()
        bc["heat_flux_w_m2"] = 1e4  # Use lower heat flux for small test geometry

        # Solve
        result = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {"tol": 1e-4}
        )

        assert "temperature" in result
        assert "converged" in result
        # Small test geometry without convection may diverge - just check structure
        assert result["temperature"].shape == volume.shape

    def test_thermal_solver_deterministic(self):
        """Test that thermal solver gives deterministic results."""
        volume = self.create_simple_geometry(nx=8, ny=8, nz=8)
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=200.0, k_fluid=0.6
        )
        bc = bc_module.get_matched_thermal_boundary_conditions()

        # Solve twice
        result1 = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {"tol": 1e-6}
        )
        result2 = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {"tol": 1e-6}
        )

        # Results should be identical
        np.testing.assert_allclose(
            result1["temperature"], result2["temperature"], rtol=1e-6
        )

    def test_iterative_fallback_when_max_iter_too_small_for_jacobi(self):
        """When max_iter is too small for Jacobi convergence, solver falls back to spilu or direct_sparse_fallback."""
        nx, ny, nz = 12, 12, 20  # n = 2880 > 2000
        volume = self.create_simple_geometry(nx=nx, ny=ny, nz=nz)
        fluid = volume == 1
        velocity = {
            "vx": np.zeros((nx, ny, nz), dtype=np.float64),
            "vy": np.zeros((nx, ny, nz), dtype=np.float64),
            "vz": np.where(fluid, 0.5, 0.0),
        }
        bc = bc_module.get_matched_thermal_boundary_conditions()
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=bc["k_solid_w_m_k"], k_fluid=bc["k_fluid_w_m_k"]
        )
        h_field = coupling.compute_convective_field(velocity, volume, 0.1, bc)

        res_direct = thermal_solver.solve_thermal_field(
            volume,
            k_field,
            0.1,
            bc,
            h_field,
            solver_params={"method": "direct", "tol": 1e-8},
            velocity=velocity,
        )
        res_fallback = thermal_solver.solve_thermal_field(
            volume,
            k_field,
            0.1,
            bc,
            h_field,
            solver_params={"method": "auto", "tol": 1e-8, "max_iter": 2},
            velocity=velocity,
        )

        assert res_direct["converged"] is True
        assert res_fallback["converged"] is True
        assert res_fallback["solver"] in (
            "bicgstab_spilu",
            "gmres_spilu",
            "direct_sparse_fallback",
        ), f"Expected lazy spilu or direct fallback, got {res_fallback['solver']}"
        np.testing.assert_allclose(
            res_fallback["temperature"], res_direct["temperature"], rtol=1e-4, atol=1e-4
        )

    def test_heated_face_c_order_alignment(self):
        """Test C-order indexing applies heat flux to the configured heated_face and keeps inlet at z=0."""
        nx, ny, nz = 6, 8, 10
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
        k_field = np.full((nx, ny, nz), 200.0, dtype=float)
        bc = bc_module.get_matched_thermal_boundary_conditions(
            allow_fluid_on_heated_face=True
        )
        bc["heated_face"] = "x_min"

        result = thermal_solver.solve_thermal_field(volume, k_field, 0.1, bc)
        assert result["converged"] is True

        temp = result["temperature"]
        # Inlet at z=0 is held at T_inlet
        np.testing.assert_allclose(temp[:, :, 0], bc["inlet_temperature_c"], atol=1e-6)

        mean_i0 = float(np.mean(temp[0, :, :]))
        mean_in = float(np.mean(temp[-1, :, :]))
        mean_j0 = float(np.mean(temp[:, 0, :]))
        mean_jn = float(np.mean(temp[:, -1, :]))
        mean_k0 = float(np.mean(temp[:, :, 0]))

        # Heated x_min (i=0) face must have strictly higher mean temperature than opposite/transverse/inlet faces
        assert mean_i0 > mean_in
        assert mean_i0 > mean_j0
        assert mean_i0 > mean_jn
        assert mean_i0 > mean_k0

        # Temperature should be uniform across y on a uniform domain with x_min heating and decrease along +x
        assert np.max(np.std(temp, axis=1)) < 1e-6
        x_means = [float(np.mean(temp[i, :, :])) for i in range(nx)]
        assert all(x_means[i] > x_means[i + 1] for i in range(nx - 1))

        # Verify switching heated_face to y_min moves the hottest face to j=0
        bc_y = bc.copy()
        bc_y["heated_face"] = "y_min"
        result_y = thermal_solver.solve_thermal_field(volume, k_field, 0.1, bc_y)
        assert result_y["converged"] is True
        temp_y = result_y["temperature"]
        assert float(np.mean(temp_y[:, 0, :])) > float(np.mean(temp_y[0, :, :]))
        assert float(np.mean(temp_y[:, 0, :])) > float(np.mean(temp_y[:, -1, :]))

    def _create_coupled_test_problem(self, nx=8, ny=8, nz=8):
        """Create a small coupled advection-conduction test problem."""
        volume = self.create_simple_geometry(nx=nx, ny=ny, nz=nz)
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=200.0, k_fluid=0.6
        )
        velocity = {
            "vx": np.zeros((nx, ny, nz), dtype=np.float64),
            "vy": np.zeros((nx, ny, nz), dtype=np.float64),
            "vz": np.where(volume > 0, 0.5, 0.0).astype(np.float64),
        }
        bc = bc_module.get_matched_thermal_boundary_conditions()
        bc["heat_flux_w_m2"] = 1e5
        h_field = coupling.compute_convective_field(velocity, volume, 0.1, bc)
        _, face_shape = thermal_solver._get_heated_face_slice(
            volume.shape, bc.get("heated_face", "x_min")
        )
        yy, zz = np.meshgrid(
            np.linspace(0.0, 1.0, face_shape[0]),
            np.linspace(0.0, 1.0, face_shape[1]),
            indexing="ij",
        )
        heat_flux_maps = {
            "uniform": np.full(face_shape, 1e5, dtype=np.float64),
            "corner_hotspot": 1e5
            * (0.5 + 2.0 * np.exp(-((yy - 0.2) ** 2 + (zz - 0.2) ** 2) / 0.08)),
            "center_hotspot": 1e5
            * (0.5 + 2.0 * np.exp(-((yy - 0.5) ** 2 + (zz - 0.5) ** 2) / 0.08)),
            "linear_gradient": 1e5 * (0.5 + yy),
        }
        return volume, k_field, velocity, bc, h_field, heat_flux_maps

    def _solve_coupled_batch(self, problem, solver_params, heat_flux_maps=None):
        """Solve a batch of heat flux maps for a coupled test problem."""
        volume, k_field, velocity, bc, h_field, default_maps = problem
        return thermal_solver.solve_thermal_fields_batch(
            volume=volume,
            thermal_conductivity=k_field,
            voxel_size_mm=0.1,
            boundary_conditions=bc,
            heat_flux_maps=default_maps if heat_flux_maps is None else heat_flux_maps,
            convective_coefficient=h_field,
            solver_params=solver_params,
            velocity=velocity,
        )

    def _assert_batch_matches_single_solve(
        self, problem, solver_params, batch_results, expected_solvers
    ):
        """Assert each batch result matches solve_thermal_field within tight tolerance."""
        volume, k_field, velocity, bc, h_field, heat_flux_maps = problem
        allowed_solvers = (
            (expected_solvers,)
            if isinstance(expected_solvers, str)
            else expected_solvers
        )

        assert set(batch_results.keys()) == set(heat_flux_maps.keys())
        for map_id, flux_map in heat_flux_maps.items():
            res_batch = batch_results[map_id]
            assert res_batch["converged"] is True
            assert res_batch["solver"] in allowed_solvers

            map_bc = dict(bc)
            map_bc["heat_flux_map_w_m2"] = flux_map
            res_single = thermal_solver.solve_thermal_field(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=map_bc,
                convective_coefficient=h_field,
                solver_params=solver_params,
                velocity=velocity,
            )
            assert res_single["converged"] is True
            assert res_single["solver"] == res_batch["solver"]
            np.testing.assert_allclose(
                res_batch["temperature"],
                res_single["temperature"],
                rtol=0.0,
                atol=1e-12,
            )

    def test_batch_reuses_jacobi_preconditioner_and_matches_single_solve(self):
        """Batch iterative solve builds Jacobi once, avoids spilu, and matches solve_thermal_field."""
        from unittest.mock import patch

        problem = self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        solver_params = {"method": "bicgstab", "tol": 1e-8, "max_iter": 1000}

        with patch.object(
            thermal_solver,
            "_build_preconditioner",
            wraps=thermal_solver._build_preconditioner,
        ) as mock_build, patch.object(
            thermal_solver.splinalg, "spilu", wraps=thermal_solver.splinalg.spilu
        ) as mock_spilu:
            batch_results = self._solve_coupled_batch(problem, solver_params)
            assert mock_build.call_count == 1
            assert mock_spilu.call_count == 0

        self._assert_batch_matches_single_solve(
            problem, solver_params, batch_results, "bicgstab_jacobi"
        )

    def test_batch_reuses_lazy_spilu_preconditioner_and_matches_single_solve(self):
        """When Jacobi fails to converge, batch computes lazy spilu once and reuses it across maps."""
        from unittest.mock import patch

        problem = self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        solver_params = {"method": "bicgstab", "tol": 1e-8, "max_iter": 2}

        with patch.object(
            thermal_solver.splinalg, "spilu", wraps=thermal_solver.splinalg.spilu
        ) as mock_spilu:
            batch_results = self._solve_coupled_batch(problem, solver_params)
            assert mock_spilu.call_count == 1

        self._assert_batch_matches_single_solve(
            problem,
            solver_params,
            batch_results,
            ("bicgstab_spilu", "gmres_spilu", "direct_sparse_fallback"),
        )

    def test_batch_caches_spilu_failure_and_falls_back_to_direct(self):
        """When Jacobi fails and spilu raises, batch caches the failure once and falls back to direct."""
        from unittest.mock import patch

        problem = self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        solver_params = {"method": "bicgstab", "tol": 1e-8, "max_iter": 2}

        with patch.object(
            thermal_solver.splinalg, "spilu", side_effect=RuntimeError("spilu failed")
        ) as mock_spilu:
            batch_results = self._solve_coupled_batch(problem, solver_params)
            assert mock_spilu.call_count == 1

            self._assert_batch_matches_single_solve(
                problem, solver_params, batch_results, "direct_sparse_fallback"
            )

    def test_batch_skips_preconditioner_for_empty_maps_and_direct_paths(self):
        """Skip preconditioner setup for empty map batches and direct solve paths."""
        from unittest.mock import patch

        problem = self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        heat_flux_maps = problem[5]

        with patch.object(
            thermal_solver,
            "_build_preconditioner",
            wraps=thermal_solver._build_preconditioner,
        ) as mock_build:
            empty_res = self._solve_coupled_batch(
                problem,
                {"method": "bicgstab", "tol": 1e-6},
                heat_flux_maps={},
            )
            assert empty_res == {}
            assert mock_build.call_count == 0

            direct_res = self._solve_coupled_batch(
                problem,
                {"method": "direct", "tol": 1e-6},
                heat_flux_maps={"uniform": heat_flux_maps["uniform"]},
            )
            assert direct_res["uniform"]["converged"] is True
            assert mock_build.call_count == 0

            auto_small_res = self._solve_coupled_batch(
                problem,
                {"method": "auto", "tol": 1e-6},
                heat_flux_maps={"uniform": heat_flux_maps["uniform"]},
            )
            assert auto_small_res["uniform"]["converged"] is True
            assert mock_build.call_count == 0

    def test_build_preconditioner_left_scaled_csr_and_near_zero_diag(self):
        """_build_preconditioner returns left-scaled CSR and keeps scale 1.0 for near-zero diagonals."""
        from scipy import sparse

        A = sparse.csr_matrix(
            np.array(
                [
                    [4.0, -1.0, 0.0],
                    [-2.0, 1e-35, 1.0],
                    [0.0, 3.0, -5.0],
                ],
                dtype=np.float64,
            )
        )
        (inv_diag, A_scaled), name = thermal_solver._build_preconditioner(A)

        assert name == "jacobi"
        assert sparse.isspmatrix_csr(A_scaled)
        np.testing.assert_allclose(inv_diag, [0.25, 1.0, -0.2], rtol=0.0, atol=1e-15)
        expected = np.array(
            [
                [1.0, -0.25, 0.0],
                [-2.0, 1e-35, 1.0],
                [0.0, -0.6, 1.0],
            ],
            dtype=np.float64,
        )
        np.testing.assert_allclose(A_scaled.toarray(), expected, rtol=0.0, atol=1e-15)

    def test_batch_concurrent_matches_sequential_and_preserves_order(self):
        """Concurrent multi-map batch solve is deterministic, preserves key order, and matches sequential."""
        volume, k_field, velocity, bc, h_field, base_maps = (
            self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        )
        ordered_maps = {
            "z_last": base_maps["linear_gradient"],
            "a_first": base_maps["uniform"],
            "m_middle": base_maps["center_hotspot"],
            "b_second": base_maps["corner_hotspot"],
        }
        seq_params = {
            "method": "bicgstab",
            "tol": 1e-8,
            "max_iter": 1000,
            "max_workers": 1,
        }
        par_params = {
            "method": "bicgstab",
            "tol": 1e-8,
            "max_iter": 1000,
            "max_workers": 4,
        }

        res_seq = thermal_solver.solve_thermal_fields_batch(
            volume=volume,
            thermal_conductivity=k_field,
            voxel_size_mm=0.1,
            boundary_conditions=bc,
            heat_flux_maps=ordered_maps,
            convective_coefficient=h_field,
            solver_params=seq_params,
            velocity=velocity,
        )
        res_par_1 = thermal_solver.solve_thermal_fields_batch(
            volume=volume,
            thermal_conductivity=k_field,
            voxel_size_mm=0.1,
            boundary_conditions=bc,
            heat_flux_maps=ordered_maps,
            convective_coefficient=h_field,
            solver_params=par_params,
            velocity=velocity,
        )
        res_par_2 = thermal_solver.solve_thermal_fields_batch(
            volume=volume,
            thermal_conductivity=k_field,
            voxel_size_mm=0.1,
            boundary_conditions=bc,
            heat_flux_maps=ordered_maps,
            convective_coefficient=h_field,
            solver_params=par_params,
            velocity=velocity,
        )

        assert list(res_par_1.keys()) == list(ordered_maps.keys())
        assert list(res_par_2.keys()) == list(ordered_maps.keys())
        for map_id in ordered_maps:
            assert res_par_1[map_id]["converged"] is True
            assert res_par_1[map_id]["solver"] == "bicgstab_jacobi"
            assert np.isfinite(res_par_1[map_id]["residual"])
            np.testing.assert_allclose(
                res_par_1[map_id]["temperature"],
                res_seq[map_id]["temperature"],
                rtol=0.0,
                atol=1e-12,
            )
            np.testing.assert_allclose(
                res_par_1[map_id]["temperature"],
                res_par_2[map_id]["temperature"],
                rtol=0.0,
                atol=1e-12,
            )

    def test_batch_concurrent_spilu_fallback_builds_once_and_skips_tier1_when_cached(
        self,
    ):
        """Simultaneous fallback across threads builds spilu once, and cached M_ilu skips Tier 1 Jacobi."""
        import threading
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        )
        solver_params = {
            "method": "bicgstab",
            "tol": 1e-8,
            "max_iter": 2,
            "max_workers": 4,
        }

        # Synchronize all 4 worker threads right before Tier 2 spilu check
        barrier = threading.Barrier(len(heat_flux_maps))
        orig_gmres = thermal_solver.splinalg.gmres

        def _sync_gmres(mat, b, *args, **kwargs):
            x, info = orig_gmres(mat, b, *args, **kwargs)
            if kwargs.get("M") is None:
                barrier.wait(timeout=10.0)
            return x, info

        with patch.object(
            thermal_solver.splinalg, "gmres", side_effect=_sync_gmres
        ), patch.object(
            thermal_solver.splinalg, "spilu", wraps=thermal_solver.splinalg.spilu
        ) as mock_spilu:
            batch_results = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps=heat_flux_maps,
                convective_coefficient=h_field,
                solver_params=solver_params,
                velocity=velocity,
            )
            assert mock_spilu.call_count == 1

        assert list(batch_results.keys()) == list(heat_flux_maps.keys())
        for map_id, flux_map in heat_flux_maps.items():
            assert batch_results[map_id]["converged"] is True
            assert batch_results[map_id]["solver"] in (
                "bicgstab_spilu",
                "gmres_spilu",
                "direct_sparse_fallback",
            )
            map_bc = dict(bc)
            map_bc["heat_flux_map_w_m2"] = flux_map
            res_single = thermal_solver.solve_thermal_field(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=map_bc,
                convective_coefficient=h_field,
                solver_params={"method": "bicgstab", "tol": 1e-8, "max_iter": 2},
                velocity=velocity,
            )
            np.testing.assert_allclose(
                batch_results[map_id]["temperature"],
                res_single["temperature"],
                rtol=0.0,
                atol=1e-12,
            )

        # Verify a pre-populated ilu_cache['M_ilu'] skips Tier 1 Jacobi completely
        ctx = thermal_solver._prepare_thermal_solve_context(
            volume=volume,
            thermal_conductivity=k_field,
            voxel_size_mm=0.1,
            boundary_conditions=bc,
            convective_coefficient=h_field,
            solver_params={"method": "bicgstab", "tol": 1e-8, "max_iter": 2},
            velocity=velocity,
            zero_flux_base=False,
        )
        A = ctx["A"]
        rhs = ctx["rhs"]
        x0 = np.full(ctx["fluid"].size, ctx["T_inlet"], dtype=np.float64)
        precond = thermal_solver._build_preconditioner(A)
        M_ilu = thermal_solver._build_spilu_preconditioner(A, thread_safe=True)
        assert M_ilu is not None
        ilu_cache = {"lock": threading.Lock(), "M_ilu": M_ilu}

        bicgstab_Ms = []
        orig_bicgstab = thermal_solver.splinalg.bicgstab

        def _record_bicgstab(mat, b, *args, **kwargs):
            bicgstab_Ms.append(kwargs.get("M"))
            return orig_bicgstab(mat, b, *args, **kwargs)

        with patch.object(
            thermal_solver.splinalg, "bicgstab", side_effect=_record_bicgstab
        ):
            _, ok, used_solver, _ = thermal_solver._solve_linear_system(
                A,
                rhs,
                x0,
                solver_method="bicgstab",
                tol=1e-8,
                max_iter=200,
                preconditioner=precond,
                ilu_cache=ilu_cache,
            )
        assert ok is True
        assert used_solver == "bicgstab_spilu"
        assert bicgstab_Ms == [M_ilu]

    def test_batch_concurrent_spilu_failure_caches_none_once(self):
        """Simultaneous spilu failure across worker threads calls spilu once and falls back to direct."""
        import threading
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        )
        solver_params = {
            "method": "bicgstab",
            "tol": 1e-8,
            "max_iter": 2,
            "max_workers": 4,
        }

        barrier = threading.Barrier(len(heat_flux_maps))
        orig_gmres = thermal_solver.splinalg.gmres

        def _sync_gmres(mat, b, *args, **kwargs):
            x, info = orig_gmres(mat, b, *args, **kwargs)
            if kwargs.get("M") is None:
                barrier.wait(timeout=10.0)
            return x, info

        with patch.object(
            thermal_solver.splinalg, "gmres", side_effect=_sync_gmres
        ), patch.object(
            thermal_solver.splinalg, "spilu", side_effect=RuntimeError("spilu failed")
        ) as mock_spilu:
            batch_results = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps=heat_flux_maps,
                convective_coefficient=h_field,
                solver_params=solver_params,
                velocity=velocity,
            )
            assert mock_spilu.call_count == 1

        for map_id in heat_flux_maps:
            assert batch_results[map_id]["converged"] is True
            assert batch_results[map_id]["solver"] == "direct_sparse_fallback"

    def test_batch_single_map_and_direct_paths_stay_sequential(self):
        """Single-map, max_workers=1, and direct-LU batches do not spawn ThreadPoolExecutor."""
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        )

        with patch.object(
            thermal_solver.concurrent.futures,
            "ThreadPoolExecutor",
            side_effect=AssertionError("ThreadPoolExecutor should not be used"),
        ):
            # Single-map iterative batch
            res_single_map = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps={"uniform": heat_flux_maps["uniform"]},
                convective_coefficient=h_field,
                solver_params={"method": "bicgstab", "tol": 1e-6, "max_workers": 4},
                velocity=velocity,
            )
            assert res_single_map["uniform"]["converged"] is True

            # Explicit max_workers=1 multi-map iterative batch
            res_mw1 = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps=heat_flux_maps,
                convective_coefficient=h_field,
                solver_params={"method": "bicgstab", "tol": 1e-6, "max_workers": 1},
                velocity=velocity,
            )
            assert all(r["converged"] for r in res_mw1.values())

            # Direct-LU multi-map batch
            res_direct = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps=heat_flux_maps,
                convective_coefficient=h_field,
                solver_params={"method": "direct", "tol": 1e-6, "max_workers": 4},
                velocity=velocity,
            )
            assert all(r["converged"] for r in res_direct.values())


class TestMetrics:
    """Test thermal metrics."""

    def test_compute_temperature_statistics(self):
        """Test temperature statistics computation."""
        # Create test temperature field
        rng = np.random.default_rng(42)
        temperature = rng.random((10, 10, 10)) * 50 + 25
        volume = rng.random((10, 10, 10)) > 0.5
        volume = volume.astype(np.uint8)

        stats = metrics_module.compute_temperature_statistics(temperature, volume)

        assert stats["label"] == "SIMULATED"
        assert "T_mean_c" in stats
        assert "T_max_c" in stats
        assert "T_min_c" in stats
        assert "T_solid_mean_c" in stats
        assert "T_fluid_mean_c" in stats

        # Check values are reasonable
        assert stats["T_min_c"] < stats["T_mean_c"] < stats["T_max_c"]

    def test_compute_thermal_resistance(self):
        """Test thermal resistance computation."""
        temperature = np.ones((10, 10, 10)) * 50.0
        volume = np.zeros((10, 10, 10), dtype=np.uint8)

        bc = bc_module.get_matched_thermal_boundary_conditions()

        thermal_res = metrics_module.compute_thermal_resistance(
            temperature, volume, 0.1, bc
        )

        assert thermal_res["label"] == "SIMULATED"
        assert "thermal_resistance_k_w" in thermal_res
        assert "delta_T_max_c" in thermal_res
        assert "heat_input_w" in thermal_res

        # Check values are positive
        assert thermal_res["thermal_resistance_k_w"] > 0
        assert thermal_res["delta_T_max_c"] > 0
        assert thermal_res["heat_input_w"] > 0


class TestComparison:
    """Test comparison framework."""

    def create_mock_result(self, candidate_id, R_th, T_max):
        """Create mock result for testing."""
        return {
            "candidate_id": candidate_id,
            "metrics": {
                "thermal_simulated_quantities": {
                    "thermal_resistance": {"thermal_resistance_k_w": R_th},
                    "temperature_statistics": {
                        "T_max_c": T_max,
                        "T_mean_c": T_max - 5.0,
                    },
                    "uniformity": {"temperature_spread_c": 10.0},
                }
            },
            "boundary_conditions": bc_module.get_matched_thermal_boundary_conditions(),
        }

    def test_rank_candidates(self):
        """Test candidate ranking."""
        results = [
            self.create_mock_result("cand1", 1.5, 60.0),
            self.create_mock_result("cand2", 1.0, 55.0),
            self.create_mock_result("cand3", 2.0, 65.0),
        ]

        ranked = compare_module.rank_candidates_by_thermal_performance(results)

        # Should be sorted by thermal resistance
        assert ranked[0]["candidate_id"] == "cand2"  # R_th = 1.0
        assert ranked[1]["candidate_id"] == "cand1"  # R_th = 1.5
        assert ranked[2]["candidate_id"] == "cand3"  # R_th = 2.0

    def test_compute_comparison_metrics(self):
        """Test comparison metrics computation."""
        results = [
            self.create_mock_result("cand1", 1.5, 60.0),
            self.create_mock_result("cand2", 1.0, 55.0),
        ]

        comparison = compare_module.compute_comparison_metrics(results)

        assert comparison["n_candidates"] == 2
        assert "thermal_resistance" in comparison
        assert "peak_temperature" in comparison

        # Check best values
        assert comparison["thermal_resistance"]["best_k_w"] == 1.0
        assert comparison["peak_temperature"]["lowest_c"] == 55.0

    def test_verify_matched_thermal_conditions(self):
        """Test matched condition verification."""
        results = [
            self.create_mock_result("cand1", 1.5, 60.0),
            self.create_mock_result("cand2", 1.0, 55.0),
        ]

        # Should verify as matched
        assert compare_module.verify_matched_thermal_conditions(results)

    @pytest.mark.parametrize(
        "candidate_id,family,expected",
        [
            ("diamond_p3_t00", None, True),
            ("GYROID_P3_T00", None, True),
            ("primitive_p4_t00", "unknown", True),
            ("custom_core", "tpms_custom", True),
            ("custom_core", "TPMS", True),
            ("straight_ch_20_d50", "straight_channel", False),
            ("pin_fin_array", None, False),
            ("", None, False),
        ],
    )
    def test_is_tpms_candidate(self, candidate_id, family, expected):
        """Test shared TPMS candidate predicate."""
        assert compare_module.is_tpms_candidate(candidate_id, family) is expected

    def test_check_cht_tolerances_fail_closed(self):
        """Test shared CHT tolerance validation helper across passing and failing cases."""
        assert compare_module._check_cht_tolerances(1.5, 3.0, 1.0, 0.02) == []
        assert compare_module._check_cht_tolerances(0.0, 3.0, 2.0, 0.02) == []

        assert compare_module._check_cht_tolerances(None, 3.0, 1.0, 0.02) == [
            "missing_grid_independence_error_pct"
        ]
        assert compare_module._check_cht_tolerances(3.5, 3.0, 1.0, 0.02) == [
            "grid_independence_error_exceeds_limit (3.50% > 3.00%)"
        ]
        assert compare_module._check_cht_tolerances(-0.5, 3.0, 1.0, 0.02) == [
            "grid_independence_error_exceeds_limit (-0.50% > 3.00%)"
        ]
        assert compare_module._check_cht_tolerances(1.5, 3.0, 2.5, 0.02) == [
            "pumping_power_tolerance_exceeded"
        ]
        assert compare_module._check_cht_tolerances(1.5, 3.0, None, 0.02) == [
            "pumping_power_tolerance_exceeded"
        ]
        assert compare_module._check_cht_tolerances(None, 3.0, float("nan"), 0.02) == [
            "missing_grid_independence_error_pct",
            "pumping_power_tolerance_exceeded",
        ]


class TestIntegration:
    """Integration tests."""

    def test_full_smoke_pipeline(self):
        """Test full pipeline on smoke test data."""
        stage4_dir = "results/stage4_sim_smoke"

        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")

        # Load candidates
        candidates = load_cases.load_candidates_for_thermal(stage4_dir, top_k=1)

        if len(candidates) == 0:
            pytest.skip("No candidates loaded")

        candidate = candidates[0]

        # Get strict default boundary conditions (stage4_sim_smoke has internally carved baseplate)
        bc = bc_module.get_matched_thermal_boundary_conditions()

        # Run thermal simulation
        thermal_result = coupling.run_coupled_thermal_simulation(
            candidate, bc, {"tol": 1e-6}
        )

        assert thermal_result["converged"]
        nx, ny, nz = candidate["geometry"].shape
        assert thermal_result["temperature"].shape == (nx, ny, nz)
        assert thermal_result["heated_face_fluid_frac"] == 0.0
        assert thermal_result["baseplate_voxels_prepended"] == 0
        assert thermal_result["existing_baseplate_voxels"] > 0
        assert thermal_result["total_package_height_mm"] == pytest.approx(4.0)
        assert thermal_result["envelope_mode"] == "internal_carved"

        # Compute metrics
        cand_metrics = metrics_module.compute_all_thermal_metrics(
            thermal_result, candidate, bc
        )

        assert "thermal_simulated_quantities" in cand_metrics
        assert "flow_simulated_quantities" in cand_metrics
        assert "geometric_quantities" in cand_metrics


class TestStage4ToStage5HydraulicScaleParity:
    """Verify Stage 4 and Stage 5 share identical D_h, area_method, L, Re_mean, and flow_regime."""

    @staticmethod
    def _write_stage4_candidate_dir(
        stage4_dir,
        cid: str,
        sim_res: dict,
        metrics_s4: dict,
        prov4: dict,
    ) -> None:
        import json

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

    @pytest.mark.parametrize(
        "cid,family,expected_area_method",
        [
            ("cand_diamond_tpms", "tpms_diamond", "marching_cubes"),
            ("cand_pin_fin", "pin_fin", "marching_cubes"),
            ("cand_straight_channel", "straight_channel", "voxel"),
        ],
    )
    def test_cross_family_stage4_to_stage5_parity_via_load_stage4_candidate(
        self, tmp_path, cid, family, expected_area_method
    ):
        """TPMS, pin-fin, and straight-channel candidates keep identical D_h, Re_mean, and flow_regime."""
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

        resolution = 12
        voxel_mm = 0.25
        if family == "tpms_diamond":
            vol, meta = tpms3d.generate_diamond_3d(
                {"threshold": -0.15, "wavelength_px": 15.5},
                height_mm=2.0,
                resolution=resolution,
            )
        elif family == "pin_fin":
            vol, meta = channels3d.generate_pin_fin_3d(
                {"pin_diameter_px": 3, "nx_pins": 2, "ny_pins": 2},
                height_mm=2.0,
                resolution=resolution,
            )
        else:
            vol, meta = channels3d.generate_straight_channel_3d(
                {"num_channels": 3, "channel_width_fraction": 0.4},
                height_mm=2.0,
                resolution=resolution,
            )

        bc_s4 = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15,
            max_pressure_drop_pa=None,
        )
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=voxel_mm, geometry_metadata=meta
        )
        assert grid["area_method"] == expected_area_method
        if expected_area_method == "marching_cubes":
            dh_voxel = s4_grid.compute_hydraulic_diameter(
                vol == 1, voxel_size_mm=voxel_mm, area_method="voxel"
            )
            assert not np.isclose(grid["hydraulic_diameter_m"], dh_voxel, rtol=1e-3)

        sim_res = s4_solver.run_flow_simulation(grid, bc_s4)
        m4 = s4_metrics.compute_all_metrics(sim_res, grid, bc_s4)
        prov4 = s4_prov.create_provenance_record(
            cid, {"provenance": {}, "metadata": meta}, sim_res, m4, bc_s4, grid, {}
        )
        self._write_stage4_candidate_dir(tmp_path, cid, sim_res, m4, prov4)

        cand = load_cases.load_stage4_candidate(str(tmp_path), cid)
        assert cand["grid_info"]["hydraulic_diameter_m"] == pytest.approx(
            grid["hydraulic_diameter_m"], rel=1e-12
        )
        assert cand["grid_info"]["area_method"] == expected_area_method

        bc_s5 = bc_module.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, baseplate_voxels=2
        )
        _, _, _, _, h_pad = coupling._prepare_coupled_thermal_fields(cand, bc_s5)
        h_core = h_pad[2:, :, :]

        fluid_mask = cand["geometry"] == 1
        vel = cand["velocity"]
        v_mag = np.sqrt(vel["vx"] ** 2 + vel["vy"] ** 2 + vel["vz"] ** 2)
        dx = voxel_mm / 1000.0
        expected_h = bc_module.estimate_convective_coefficient_array(
            v_mag[fluid_mask],
            bc_s5,
            length_scale_m=grid["hydraulic_diameter_m"],
            channel_length_m=float(max(vol.shape[2] - 1, 1)) * dx,
        )
        np.testing.assert_allclose(h_core[fluid_mask], expected_h, rtol=1e-12)

        # Verify Stage 4 and Stage 5 Re_mean and bulk flow_regime match identically
        rho = float(bc_s5["rho_fluid_kg_m3"])
        mu = float(bc_s5["mu_fluid_pa_s"])
        re_s5_fluid = (
            rho * v_mag[fluid_mask] * cand["grid_info"]["hydraulic_diameter_m"] / mu
        )
        re_mean_s5 = float(np.mean(re_s5_fluid))
        regime_s5 = s4_grid.classify_flow_regime(re_mean_s5)

        flow_s4 = m4["simulated_quantities"]["friction_diagnostics"]
        assert re_mean_s5 == pytest.approx(flow_s4["re_mean"], rel=1e-12)
        assert regime_s5 == flow_s4["flow_regime"]

    def test_fallback_when_provenance_omits_hydraulic_diameter_m(self, tmp_path):
        """Legacy artifacts and manual dicts without hydraulic_diameter_m infer family-aware D_h."""
        from stage3_geometry import tpms3d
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

        cid = "legacy_diamond_tpms"
        voxel_mm = 0.25
        vol, meta = tpms3d.generate_diamond_3d(
            {"threshold": -0.15, "wavelength_px": 15.5},
            height_mm=2.0,
            resolution=12,
        )
        bc_s4 = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15,
            max_pressure_drop_pa=None,
        )
        grid = s4_grid.setup_simulation_grid(
            vol, voxel_size_mm=voxel_mm, geometry_metadata=meta
        )
        sim_res = s4_solver.run_flow_simulation(grid, bc_s4)
        m4 = s4_metrics.compute_all_metrics(sim_res, grid, bc_s4)
        prov4 = s4_prov.create_provenance_record(
            cid, {"provenance": {}, "metadata": meta}, sim_res, m4, bc_s4, grid, {}
        )
        # Simulate legacy Stage 4 provenance omitting hydraulic_diameter_m and area_method
        prov4["simulation"]["grid"].pop("hydraulic_diameter_m", None)
        prov4["simulation"]["grid"].pop("area_method", None)

        self._write_stage4_candidate_dir(tmp_path, cid, sim_res, m4, prov4)
        cand = load_cases.load_stage4_candidate(str(tmp_path), cid)
        assert cand["grid_info"]["area_method"] == "marching_cubes"
        assert cand["grid_info"]["hydraulic_diameter_m"] == pytest.approx(
            grid["hydraulic_diameter_m"], rel=1e-12
        )

        # Manual candidate dict omitting hydraulic_diameter_m & area_method in both grid_info and provenance
        manual_cand = {
            "candidate_id": cid,
            "geometry": vol,
            "pressure": sim_res["pressure"],
            "velocity": sim_res["velocity"],
            "metrics": m4,
            "provenance": prov4,
            "solver_info": {"converged": sim_res["converged"]},
            "grid_info": {
                "shape": vol.shape,
                "voxel_size_mm": voxel_mm,
                "porosity": grid["porosity"],
            },
        }
        bc_s5 = bc_module.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e5, allow_fluid_on_heated_face=True
        )
        _, _, _, _, h_manual = coupling._prepare_coupled_thermal_fields(
            manual_cand, bc_s5
        )
        _, _, _, _, h_loaded = coupling._prepare_coupled_thermal_fields(cand, bc_s5)
        np.testing.assert_allclose(h_manual, h_loaded, rtol=1e-12)

    @pytest.mark.parametrize(
        "bad_dh",
        [0.0, -1e-4, float("nan"), float("inf"), float("-inf"), True, False],
    )
    def test_compute_convective_field_rejects_invalid_hydraulic_diameter(self, bad_dh):
        """Non-positive, non-finite, or boolean hydraulic_diameter_m must raise ValueError."""
        vol = np.ones((4, 4, 6), dtype=bool)
        vel = {
            "vx": np.zeros(vol.shape),
            "vy": np.zeros(vol.shape),
            "vz": np.ones(vol.shape) * 0.5,
        }
        bc_s5 = bc_module.get_matched_thermal_boundary_conditions()
        with pytest.raises(ValueError, match="hydraulic_diameter_m"):
            coupling.compute_convective_field(
                vel,
                vol,
                voxel_size_mm=0.1,
                boundary_conditions=bc_s5,
                hydraulic_diameter_m=bad_dh,
            )

    def test_compute_convective_field_single_slice_channel_length_stays_positive(self):
        """Single-slice volume (shape[2] == 1) uses max(shape[2] - 1, 1) * dx."""
        from stage4_sim import mesh_or_grid as s4_grid

        vol = np.ones((6, 6, 1), dtype=bool)
        vel = {
            "vx": np.zeros(vol.shape),
            "vy": np.zeros(vol.shape),
            "vz": np.ones(vol.shape) * 0.5,
        }
        bc_s5 = bc_module.get_matched_thermal_boundary_conditions()
        h_field = coupling.compute_convective_field(
            vel, vol, voxel_size_mm=0.2, boundary_conditions=bc_s5
        )
        expected_dh = s4_grid.compute_hydraulic_diameter(vol, voxel_size_mm=0.2)
        expected_h = bc_module.estimate_convective_coefficient_array(
            np.full(vol.size, 0.5),
            bc_s5,
            length_scale_m=expected_dh,
            channel_length_m=1.0 * 0.0002,
        )
        assert np.all(np.isfinite(h_field))
        assert np.all(h_field > 0.0)
        np.testing.assert_allclose(h_field.ravel(), expected_h, rtol=1e-12)


class TestUnifiedHotspotSuiteBatch:
    """Verify unified uniform + hotspot suite single-batch coupling and CLI path."""

    @staticmethod
    def _make_coupled_candidate(nx=12, ny=12, nz=16, fluid_on_heated_face=False):
        volume = np.zeros((nx, ny, nz), dtype=bool)
        if fluid_on_heated_face:
            volume[0 : nx - 2, 2 : ny - 2, :] = True
        else:
            volume[2 : nx - 2, 2 : ny - 2, :] = True

        vx = np.zeros((nx, ny, nz), dtype=np.float64)
        vy = np.zeros((nx, ny, nz), dtype=np.float64)
        vz = np.zeros((nx, ny, nz), dtype=np.float64)
        vz[volume] = 0.08
        velocity = {"vx": vx, "vy": vy, "vz": vz}

        return {
            "candidate_id": "cand_unified_test",
            "geometry": volume,
            "pressure": np.zeros((nx, ny, nz), dtype=np.float64),
            "velocity": velocity,
            "metrics": {
                "simulated_quantities": {
                    "pressure_drop": {"pressure_drop_pa": 100.0, "label": "SIMULATED"},
                },
                "geometric_quantities": {"porosity": float(np.mean(volume))},
            },
            "provenance": {},
            "solver_info": {"converged": True},
            "grid_info": {
                "shape": volume.shape,
                "voxel_size_mm": 0.2,
                "porosity": float(np.mean(volume)),
            },
        }

    def test_solve_thermal_fields_batch_preserves_iterations(self):
        """solve_thermal_fields_batch preserves integer iterations on direct and iterative paths."""
        # Direct path (n <= 2000)
        cand_small = self._make_coupled_candidate(nx=8, ny=8, nz=8)
        bc = bc_module.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e6)
        vol, vel, vox_mm, k_field, h_field = coupling._prepare_coupled_thermal_fields(
            cand_small, bc
        )
        q_map = np.full((8, 8), 1e6, dtype=np.float64)

        res_direct = thermal_solver.solve_thermal_fields_batch(
            volume=vol,
            thermal_conductivity=k_field,
            voxel_size_mm=vox_mm,
            boundary_conditions=bc,
            heat_flux_maps={"u": q_map},
            convective_coefficient=h_field,
            solver_params={"method": "direct", "tol": 1e-6},
            velocity=vel,
        )["u"]
        assert res_direct["solver"] == "direct_sparse_lu"
        assert res_direct["iterations"] == 1

        # Iterative path (n > 2000)
        cand_iter = self._make_coupled_candidate(nx=12, ny=12, nz=16)
        vol_i, vel_i, vox_mm_i, k_i, h_i = coupling._prepare_coupled_thermal_fields(
            cand_iter, bc
        )
        q_map_i = np.full((12, 16), 1e6, dtype=np.float64)
        res_single = thermal_solver.solve_thermal_field(
            volume=vol_i,
            thermal_conductivity=k_i,
            voxel_size_mm=vox_mm_i,
            boundary_conditions=bc,
            convective_coefficient=h_i,
            solver_params={"method": "auto", "tol": 1e-6},
            velocity=vel_i,
        )
        res_batch = thermal_solver.solve_thermal_fields_batch(
            volume=vol_i,
            thermal_conductivity=k_i,
            voxel_size_mm=vox_mm_i,
            boundary_conditions=bc,
            heat_flux_maps={"u": q_map_i},
            convective_coefficient=h_i,
            solver_params={"method": "auto", "tol": 1e-6},
            velocity=vel_i,
        )["u"]
        assert res_batch["converged"] is True
        assert res_batch["solver"] == res_single["solver"]
        assert res_batch["iterations"] == res_single["iterations"]
        assert isinstance(res_batch["iterations"], int) and res_batch["iterations"] >= 1
        assert (
            np.max(np.abs(res_batch["temperature"] - res_single["temperature"])) == 0.0
        )

    @pytest.mark.parametrize("bp_voxels", [0, 2])
    def test_unified_matches_legacy_two_call_sequence(self, bp_voxels):
        """Unified batch matches legacy two-call outputs with exact parity and single assembly."""
        from unittest.mock import patch

        from stage5_thermal import hotspot_suite as hs_mod

        suite_id_before = hs_mod.SUITE_ID
        suite_hash_before = hs_mod.SUITE_HASH

        # 12 * 12 * 16 = 2304 > 2000 -> iterative path in 'auto' mode for exact 0.00 C parity
        cand = self._make_coupled_candidate(
            nx=12, ny=12, nz=16, fluid_on_heated_face=(bp_voxels > 0)
        )
        bc = bc_module.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e6,
            baseplate_voxels=bp_voxels if bp_voxels > 0 else None,
        )
        solver_params = {"tol": 1e-6}

        legacy_thermal = coupling.run_coupled_thermal_simulation(
            cand, bc, solver_params
        )
        legacy_hs = coupling.run_hotspot_suite_evaluation(
            cand, bc, solver_params, splits=("dev", "held_out"), base_heat_flux_w_m2=1e6
        )
        legacy_metrics = metrics_module.compute_all_thermal_metrics(
            legacy_thermal, cand, bc
        )

        seen_map_keys = []
        orig_batch = thermal_solver.solve_thermal_fields_batch

        def _spy_batch(*args, **kwargs):
            seen_map_keys.append(list(kwargs["heat_flux_maps"].keys()))
            return orig_batch(*args, **kwargs)

        with patch.object(
            coupling,
            "_prepare_coupled_thermal_fields",
            wraps=coupling._prepare_coupled_thermal_fields,
        ) as mock_prep, patch.object(
            thermal_solver,
            "build_thermal_operator",
            wraps=thermal_solver.build_thermal_operator,
        ) as mock_build, patch.object(
            thermal_solver,
            "solve_thermal_fields_batch",
            side_effect=_spy_batch,
        ):
            unified_thermal, unified_hs = (
                coupling.run_coupled_thermal_with_hotspot_suite(
                    cand,
                    bc,
                    solver_params,
                    splits=("dev", "held_out"),
                    base_heat_flux_w_m2=1e6,
                )
            )

        assert mock_prep.call_count == 1
        assert mock_build.call_count == 1
        # Must reuse dev_uniform_baseline rather than appending a 9th map
        assert len(seen_map_keys) == 1
        assert len(seen_map_keys[0]) == 8
        assert "dev_uniform_baseline" in seen_map_keys[0]

        # Exact 0.00 C parity on identical iterative solver path (and well within 1e-12 C)
        max_diff = float(
            np.max(
                np.abs(unified_thermal["temperature"] - legacy_thermal["temperature"])
            )
        )
        assert max_diff == 0.0

        # Metadata and downstream consumer fields
        assert unified_thermal["converged"] == legacy_thermal["converged"]
        assert unified_thermal["iterations"] == legacy_thermal["iterations"]
        assert unified_thermal["baseplate_voxels_prepended"] == bp_voxels
        assert unified_thermal["baseplate_thickness_mm"] == pytest.approx(
            bp_voxels * 0.2
        )
        assert unified_thermal["h_field"] is not None
        np.testing.assert_array_equal(
            unified_thermal["h_field"], legacy_thermal["h_field"]
        )
        assert unified_thermal["face_velocities"] is not None
        if bp_voxels > 0:
            assert "volume" in unified_thermal
            assert "velocity" in unified_thermal
            assert (
                unified_thermal["volume"].shape[0]
                == cand["geometry"].shape[0] + bp_voxels
            )
            assert (
                unified_thermal["velocity"]["vz"].shape
                == unified_thermal["volume"].shape
            )
        else:
            assert "volume" not in unified_thermal
            assert "velocity" not in unified_thermal

        unified_metrics = metrics_module.compute_all_thermal_metrics(
            unified_thermal, cand, bc
        )
        for key in ("T_max_c", "T_mean_c", "T_min_c", "T_out_c"):
            assert unified_metrics["thermal_simulated_quantities"][
                "temperature_statistics"
            ][key] == pytest.approx(
                legacy_metrics["thermal_simulated_quantities"][
                    "temperature_statistics"
                ][key],
                rel=0.0,
                abs=1e-12,
            )
        assert unified_metrics["thermal_simulated_quantities"]["thermal_resistance"][
            "thermal_resistance_k_w"
        ] == pytest.approx(
            legacy_metrics["thermal_simulated_quantities"]["thermal_resistance"][
                "thermal_resistance_k_w"
            ],
            rel=0.0,
            abs=1e-12,
        )

        # Hotspot evaluation parity
        assert unified_hs["suite_id"] == legacy_hs["suite_id"] == suite_id_before
        assert unified_hs["suite_hash"] == legacy_hs["suite_hash"] == suite_hash_before
        for split_name in ("dev", "held_out"):
            u_split = unified_hs["splits"][split_name]
            l_split = legacy_hs["splits"][split_name]
            assert u_split["worst_map_id"] == l_split["worst_map_id"]
            assert u_split["W_c"] == pytest.approx(l_split["W_c"], rel=0.0, abs=1e-12)
            assert set(u_split["per_map"].keys()) == set(l_split["per_map"].keys())

        # Locked suite arrays remain read-only
        suite_after = hs_mod.get_locked_hotspot_suite((12, 16), include_held_out=True)
        for split_maps in suite_after["splits"].values():
            for arr in split_maps.values():
                assert arr.flags.writeable is False

    def test_unified_handles_missing_dev_split_and_mismatched_base_flux(self):
        """When dev is absent or base_heat_flux differs from BC, solve a dedicated uniform map in-batch."""
        cand = self._make_coupled_candidate(nx=8, ny=8, nz=10)
        bc = bc_module.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e6)
        solver_params = {"tol": 1e-6}

        legacy_thermal = coupling.run_coupled_thermal_simulation(
            cand, bc, solver_params
        )

        # Case 1: splits=('held_out',) omits dev_uniform_baseline
        u_thermal_ho, u_hs_ho = coupling.run_coupled_thermal_with_hotspot_suite(
            cand, bc, solver_params, splits=("held_out",), base_heat_flux_w_m2=1e6
        )
        np.testing.assert_allclose(
            u_thermal_ho["temperature"],
            legacy_thermal["temperature"],
            rtol=1e-12,
            atol=1e-12,
        )
        assert list(u_hs_ho["splits"].keys()) == ["held_out"]
        assert u_hs_ho["splits"]["held_out"]["n_maps"] == 4
        assert "__uniform_baseline__" not in u_hs_ho["splits"]["held_out"]["per_map"]

        # Case 2: base_heat_flux_w_m2 differs from bc['heat_flux_w_m2']
        u_thermal_mm, u_hs_mm = coupling.run_coupled_thermal_with_hotspot_suite(
            cand, bc, solver_params, splits=("dev",), base_heat_flux_w_m2=2e6
        )
        np.testing.assert_allclose(
            u_thermal_mm["temperature"],
            legacy_thermal["temperature"],
            rtol=1e-12,
            atol=1e-12,
        )
        assert u_hs_mm["base_heat_flux_w_m2"] == pytest.approx(2e6)
        assert u_hs_mm["splits"]["dev"]["n_maps"] == 4
        assert "__uniform_baseline__" not in u_hs_mm["splits"]["dev"]["per_map"]
        # dev_uniform_baseline was solved at 2e6, so its peak must exceed the 1e6 uniform baseline
        dev_base_peak = u_hs_mm["splits"]["dev"]["per_map"]["dev_uniform_baseline"][
            "T_peak_c"
        ]
        assert dev_base_peak > float(np.max(u_thermal_mm["temperature"]))

    def test_cli_hotspot_suite_runs_single_pass_and_blocks_redundant_calls(
        self, tmp_path
    ):
        """Regression test: CLI hotspot_suite mode prepares fields and builds operator once per candidate."""
        import json
        from unittest.mock import patch

        from stage5_thermal import cli as s5_cli

        stage4_dir = "results/stage4_sim_smoke"
        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")

        out_hs = tmp_path / "out_hotspot_suite"
        with patch.object(
            coupling,
            "_prepare_coupled_thermal_fields",
            wraps=coupling._prepare_coupled_thermal_fields,
        ) as mock_prep, patch.object(
            thermal_solver,
            "build_thermal_operator",
            wraps=thermal_solver.build_thermal_operator,
        ) as mock_build, patch.object(
            coupling,
            "run_coupled_thermal_simulation",
            wraps=coupling.run_coupled_thermal_simulation,
        ) as mock_standalone, patch.object(
            coupling,
            "run_hotspot_suite_evaluation",
            wraps=coupling.run_hotspot_suite_evaluation,
        ) as mock_hs_only:
            res = s5_cli.run_thermal_validation(
                stage4_dir=stage4_dir,
                output_dir=str(out_hs),
                top_k=1,
                mode="smoke",
                heat_flux_mode="hotspot_suite",
                heat_flux_w_m2=1e6,
            )

        assert res["status"] == "success"
        assert res["n_candidates"] == 1
        assert mock_prep.call_count == 1
        assert mock_build.call_count == 1
        assert mock_standalone.call_count == 0
        assert mock_hs_only.call_count == 0

        summary_path = out_hs / "stage5_summary.json"
        assert summary_path.exists()
        summary = json.loads(summary_path.read_text())
        assert summary["n_candidates"] == 1
        cand_id = summary["candidates"][0]["candidate_id"]
        cand_dir = out_hs / cand_id
        for fname in (
            "thermal_metrics.json",
            "hotspot_evaluation.json",
            "provenance.json",
            "solver_info.json",
            "temperature_field.npy",
        ):
            assert (cand_dir / fname).exists()

        # Verify uniform mode still uses run_coupled_thermal_simulation
        out_uni = tmp_path / "out_uniform"
        with patch.object(
            coupling,
            "run_coupled_thermal_simulation",
            wraps=coupling.run_coupled_thermal_simulation,
        ) as mock_standalone_uni:
            res_uni = s5_cli.run_thermal_validation(
                stage4_dir=stage4_dir,
                output_dir=str(out_uni),
                top_k=1,
                mode="smoke",
                heat_flux_mode="uniform",
                heat_flux_w_m2=1e6,
            )
        assert res_uni["status"] == "success"
        assert mock_standalone_uni.call_count == 1
        assert not (out_uni / cand_id / "hotspot_evaluation.json").exists()
