"""Tests for Stage 5 thermal validation."""

import pytest
import os
import sys
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from stage5_thermal import (
    load_cases,
    boundary_conditions as bc_module,
    solver as thermal_solver,
    coupling,
    metrics as metrics_module,
    compare as compare_module
)


class TestLoadCases:
    """Test case loading from Stage 4."""
    
    def test_load_stage4_summary(self):
        """Test loading Stage 4 summary file."""
        stage4_dir = 'results/stage4_sim_smoke'
        
        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")
        
        summary = load_cases.load_stage4_summary(stage4_dir)
        
        assert 'n_candidates' in summary
        assert 'candidates' in summary
        assert summary['n_candidates'] > 0
    
    def test_load_stage4_candidate(self):
        """Test loading a single Stage 4 candidate."""
        stage4_dir = 'results/stage4_sim_smoke'
        
        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")
        
        summary = load_cases.load_stage4_summary(stage4_dir)
        candidate_id = summary['candidates'][0]['candidate_id']
        
        candidate = load_cases.load_stage4_candidate(stage4_dir, candidate_id)
        
        assert 'geometry' in candidate
        assert 'pressure' in candidate
        assert 'velocity' in candidate
        assert 'metrics' in candidate
        assert 'provenance' in candidate
        
        # Check geometry shape
        assert candidate['geometry'].shape == candidate['pressure'].shape
        
        # Check velocity components
        assert 'vx' in candidate['velocity']
        assert 'vy' in candidate['velocity']
        assert 'vz' in candidate['velocity']
    
    def test_select_candidates_for_thermal(self):
        """Test candidate selection."""
        stage4_dir = 'results/stage4_sim_smoke'
        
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
        
        assert 'heat_flux_w_m2' in bc
        assert 'inlet_temperature_c' in bc
        assert 'k_solid_w_m_k' in bc
        assert 'k_fluid_w_m_k' in bc
        assert bc['bc_label'] == 'MATCHED_THERMAL_BC_V1'
    
    def test_estimate_convective_coefficient(self):
        """Test convective coefficient estimation."""
        fluid_props = {
            'rho_fluid_kg_m3': 1000.0,
            'mu_fluid_pa_s': 0.001,
            'cp_fluid_j_kg_k': 4180.0,
            'k_fluid_w_m_k': 0.6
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
        bc3['heat_flux_w_m2'] = bc1['heat_flux_w_m2'] * 2.0
        
        assert not bc_module.verify_matched_thermal_conditions(bc1, bc3)

    @pytest.mark.parametrize(
        'module_name',
        [
            'stage5_thermal',
            'stage5_thermal.boundary_conditions',
            'stage5_thermal.cli',
            'stage5_thermal.compare',
            'stage5_thermal.coupling',
            'stage5_thermal.hotspot_suite',
            'stage5_thermal.io',
            'stage5_thermal.load_cases',
            'stage5_thermal.metrics',
            'stage5_thermal.provenance',
            'stage5_thermal.solver',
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
        bc2['inlet_temperature_c'] = bc1['inlet_temperature_c'] * 1.005
        assert bc_module.verify_matched_thermal_conditions(bc1, bc2)

        # Exceeding 1% relative tolerance on each critical scalar should fail
        for param in ('inlet_temperature_c', 'k_solid_w_m_k', 'k_fluid_w_m_k'):
            mismatched = bc1.copy()
            mismatched[param] = bc1[param] * 1.1
            assert not bc_module.verify_matched_thermal_conditions(bc1, mismatched)

    @pytest.mark.parametrize(
        'invalid_value',
        [
            True,
            False,
            np.bool_(True),
            np.bool_(False),
            float('nan'),
            float('inf'),
            float('-inf'),
            None,
        ],
    )
    def test_verify_matched_conditions_rejects_invalid_scalars(self, invalid_value):
        """Boolean, non-finite, and None scalar values must return False without raising."""
        bc1 = bc_module.get_matched_thermal_boundary_conditions()
        for param in ('inlet_temperature_c', 'k_solid_w_m_k', 'k_fluid_w_m_k'):
            bad_bc = bc1.copy()
            bad_bc[param] = invalid_value
            assert bc_module.verify_matched_thermal_conditions(bc1, bad_bc) is False
            assert bc_module.verify_matched_thermal_conditions(bad_bc, bc1) is False
            assert bc_module.verify_matched_thermal_conditions(bad_bc, bad_bc.copy()) is False


class TestThermalSolver:
    """Test thermal solver."""
    
    def create_simple_geometry(self, nx=10, ny=10, nz=10):
        """Create simple test geometry."""
        volume = np.zeros((nx, ny, nz), dtype=np.uint8)
        
        # Create channel in center
        cx_min, cx_max = nx//4, 3*nx//4
        cy_min, cy_max = ny//4, 3*ny//4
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
        bc['heat_flux_w_m2'] = 1e4  # Use lower heat flux for small test geometry
        
        # Solve
        result = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {'tol': 1e-4}
        )
        
        assert 'temperature' in result
        assert 'converged' in result
        # Small test geometry without convection may diverge - just check structure
        assert result['temperature'].shape == volume.shape
    
    def test_thermal_solver_deterministic(self):
        """Test that thermal solver gives deterministic results."""
        volume = self.create_simple_geometry(nx=8, ny=8, nz=8)
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=200.0, k_fluid=0.6
        )
        bc = bc_module.get_matched_thermal_boundary_conditions()
        
        # Solve twice
        result1 = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {'tol': 1e-6}
        )
        result2 = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, None, {'tol': 1e-6}
        )
        
        # Results should be identical
        np.testing.assert_allclose(
            result1['temperature'], result2['temperature'], rtol=1e-6
        )

    def test_iterative_fallback_when_max_iter_too_small_for_jacobi(self):
        """When max_iter is too small for Jacobi convergence, solver falls back to spilu or direct_sparse_fallback."""
        nx, ny, nz = 12, 12, 20  # n = 2880 > 2000
        volume = self.create_simple_geometry(nx=nx, ny=ny, nz=nz)
        fluid = volume == 1
        velocity = {
            'vx': np.zeros((nx, ny, nz), dtype=np.float64),
            'vy': np.zeros((nx, ny, nz), dtype=np.float64),
            'vz': np.where(fluid, 0.5, 0.0),
        }
        bc = bc_module.get_matched_thermal_boundary_conditions()
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=bc['k_solid_w_m_k'], k_fluid=bc['k_fluid_w_m_k']
        )
        h_field = coupling.compute_convective_field(velocity, volume, 0.1, bc)

        res_direct = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, h_field,
            solver_params={'method': 'direct', 'tol': 1e-8}, velocity=velocity
        )
        res_fallback = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc, h_field,
            solver_params={'method': 'auto', 'tol': 1e-8, 'max_iter': 2}, velocity=velocity
        )

        assert res_direct['converged'] is True
        assert res_fallback['converged'] is True
        assert res_fallback['solver'] in (
            'bicgstab_spilu', 'gmres_spilu', 'direct_sparse_fallback'
        ), f"Expected lazy spilu or direct fallback, got {res_fallback['solver']}"
        np.testing.assert_allclose(
            res_fallback['temperature'], res_direct['temperature'], rtol=1e-4, atol=1e-4
        )

    def test_heated_face_c_order_alignment(self):
        """Test C-order indexing applies heat flux to the configured heated_face and keeps inlet at z=0."""
        nx, ny, nz = 6, 8, 10
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
        k_field = np.full((nx, ny, nz), 200.0, dtype=float)
        bc = bc_module.get_matched_thermal_boundary_conditions(
            allow_fluid_on_heated_face=True
        )
        bc['heated_face'] = 'x_min'

        result = thermal_solver.solve_thermal_field(
            volume, k_field, 0.1, bc
        )
        assert result['converged'] is True

        temp = result['temperature']
        # Inlet at z=0 is held at T_inlet
        np.testing.assert_allclose(temp[:, :, 0], bc['inlet_temperature_c'], atol=1e-6)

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
        bc_y['heated_face'] = 'y_min'
        result_y = thermal_solver.solve_thermal_field(volume, k_field, 0.1, bc_y)
        assert result_y['converged'] is True
        temp_y = result_y['temperature']
        assert float(np.mean(temp_y[:, 0, :])) > float(np.mean(temp_y[0, :, :]))
        assert float(np.mean(temp_y[:, 0, :])) > float(np.mean(temp_y[:, -1, :]))

    def _create_coupled_test_problem(self, nx=8, ny=8, nz=8):
        """Create a small coupled advection-conduction test problem."""
        volume = self.create_simple_geometry(nx=nx, ny=ny, nz=nz)
        k_field = coupling.prepare_thermal_conductivity_field(
            volume, k_solid=200.0, k_fluid=0.6
        )
        velocity = {
            'vx': np.zeros((nx, ny, nz), dtype=np.float64),
            'vy': np.zeros((nx, ny, nz), dtype=np.float64),
            'vz': np.where(volume > 0, 0.5, 0.0).astype(np.float64),
        }
        bc = bc_module.get_matched_thermal_boundary_conditions()
        bc['heat_flux_w_m2'] = 1e5
        h_field = coupling.compute_convective_field(velocity, volume, 0.1, bc)
        _, face_shape = thermal_solver._get_heated_face_slice(
            volume.shape, bc.get('heated_face', 'x_min')
        )
        yy, zz = np.meshgrid(
            np.linspace(0.0, 1.0, face_shape[0]),
            np.linspace(0.0, 1.0, face_shape[1]),
            indexing='ij',
        )
        heat_flux_maps = {
            'uniform': np.full(face_shape, 1e5, dtype=np.float64),
            'corner_hotspot': 1e5 * (0.5 + 2.0 * np.exp(-((yy - 0.2) ** 2 + (zz - 0.2) ** 2) / 0.08)),
            'center_hotspot': 1e5 * (0.5 + 2.0 * np.exp(-((yy - 0.5) ** 2 + (zz - 0.5) ** 2) / 0.08)),
            'linear_gradient': 1e5 * (0.5 + yy),
        }
        return volume, k_field, velocity, bc, h_field, heat_flux_maps

    def test_batch_reuses_jacobi_preconditioner_and_matches_single_solve(self):
        """Batch iterative solve builds Jacobi once, avoids spilu, and matches solve_thermal_field."""
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        )
        solver_params = {'method': 'bicgstab', 'tol': 1e-8, 'max_iter': 1000}

        with patch.object(
            thermal_solver, '_build_preconditioner', wraps=thermal_solver._build_preconditioner
        ) as mock_build, patch.object(
            thermal_solver.splinalg, 'spilu', wraps=thermal_solver.splinalg.spilu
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
            assert mock_build.call_count == 1
            assert mock_spilu.call_count == 0

        assert set(batch_results.keys()) == set(heat_flux_maps.keys())
        for map_id, flux_map in heat_flux_maps.items():
            res_batch = batch_results[map_id]
            assert res_batch['converged'] is True
            assert res_batch['solver'] == 'bicgstab_jacobi'

            map_bc = dict(bc)
            map_bc['heat_flux_map_w_m2'] = flux_map
            res_single = thermal_solver.solve_thermal_field(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=map_bc,
                convective_coefficient=h_field,
                solver_params=solver_params,
                velocity=velocity,
            )
            assert res_single['converged'] is True
            assert res_single['solver'] == res_batch['solver']
            np.testing.assert_allclose(
                res_batch['temperature'], res_single['temperature'], rtol=0.0, atol=1e-12
            )

    def test_batch_reuses_lazy_spilu_preconditioner_and_matches_single_solve(self):
        """When Jacobi fails to converge, batch computes lazy spilu once and reuses it across maps."""
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        )
        solver_params = {'method': 'bicgstab', 'tol': 1e-8, 'max_iter': 2}

        with patch.object(
            thermal_solver.splinalg, 'spilu', wraps=thermal_solver.splinalg.spilu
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

        assert set(batch_results.keys()) == set(heat_flux_maps.keys())
        for map_id, flux_map in heat_flux_maps.items():
            res_batch = batch_results[map_id]
            assert res_batch['converged'] is True
            assert res_batch['solver'] in (
                'bicgstab_spilu', 'gmres_spilu', 'direct_sparse_fallback'
            )

            map_bc = dict(bc)
            map_bc['heat_flux_map_w_m2'] = flux_map
            res_single = thermal_solver.solve_thermal_field(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=map_bc,
                convective_coefficient=h_field,
                solver_params=solver_params,
                velocity=velocity,
            )
            assert res_single['converged'] is True
            assert res_single['solver'] == res_batch['solver']
            np.testing.assert_allclose(
                res_batch['temperature'], res_single['temperature'], rtol=0.0, atol=1e-12
            )

    def test_batch_caches_spilu_failure_and_falls_back_to_direct(self):
        """When Jacobi fails and spilu raises, batch caches the failure once and falls back to direct."""
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=12, ny=12, nz=20)
        )
        solver_params = {'method': 'bicgstab', 'tol': 1e-8, 'max_iter': 2}

        with patch.object(
            thermal_solver.splinalg, 'spilu', side_effect=RuntimeError("spilu failed")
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

            for map_id, flux_map in heat_flux_maps.items():
                res_batch = batch_results[map_id]
                assert res_batch['converged'] is True
                assert res_batch['solver'] == 'direct_sparse_fallback'

                map_bc = dict(bc)
                map_bc['heat_flux_map_w_m2'] = flux_map
                res_single = thermal_solver.solve_thermal_field(
                    volume=volume,
                    thermal_conductivity=k_field,
                    voxel_size_mm=0.1,
                    boundary_conditions=map_bc,
                    convective_coefficient=h_field,
                    solver_params=solver_params,
                    velocity=velocity,
                )
                assert res_single['solver'] == res_batch['solver']
                np.testing.assert_allclose(
                    res_batch['temperature'], res_single['temperature'], rtol=0.0, atol=1e-12
                )

    def test_batch_skips_preconditioner_for_empty_maps_and_direct_paths(self):
        """Skip preconditioner setup for empty map batches and direct solve paths."""
        from unittest.mock import patch

        volume, k_field, velocity, bc, h_field, heat_flux_maps = (
            self._create_coupled_test_problem(nx=8, ny=8, nz=8)
        )

        with patch.object(
            thermal_solver, '_build_preconditioner', wraps=thermal_solver._build_preconditioner
        ) as mock_build:
            empty_res = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps={},
                convective_coefficient=h_field,
                solver_params={'method': 'bicgstab', 'tol': 1e-6},
                velocity=velocity,
            )
            assert empty_res == {}
            assert mock_build.call_count == 0

            direct_res = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps={'uniform': heat_flux_maps['uniform']},
                convective_coefficient=h_field,
                solver_params={'method': 'direct', 'tol': 1e-6},
                velocity=velocity,
            )
            assert direct_res['uniform']['converged'] is True
            assert mock_build.call_count == 0

            auto_small_res = thermal_solver.solve_thermal_fields_batch(
                volume=volume,
                thermal_conductivity=k_field,
                voxel_size_mm=0.1,
                boundary_conditions=bc,
                heat_flux_maps={'uniform': heat_flux_maps['uniform']},
                convective_coefficient=h_field,
                solver_params={'method': 'auto', 'tol': 1e-6},
                velocity=velocity,
            )
            assert auto_small_res['uniform']['converged'] is True
            assert mock_build.call_count == 0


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
        
        assert stats['label'] == 'SIMULATED'
        assert 'T_mean_c' in stats
        assert 'T_max_c' in stats
        assert 'T_min_c' in stats
        assert 'T_solid_mean_c' in stats
        assert 'T_fluid_mean_c' in stats
        
        # Check values are reasonable
        assert stats['T_min_c'] < stats['T_mean_c'] < stats['T_max_c']
    
    def test_compute_thermal_resistance(self):
        """Test thermal resistance computation."""
        temperature = np.ones((10, 10, 10)) * 50.0
        volume = np.zeros((10, 10, 10), dtype=np.uint8)
        
        bc = bc_module.get_matched_thermal_boundary_conditions()
        
        thermal_res = metrics_module.compute_thermal_resistance(
            temperature, volume, 0.1, bc
        )
        
        assert thermal_res['label'] == 'SIMULATED'
        assert 'thermal_resistance_k_w' in thermal_res
        assert 'delta_T_max_c' in thermal_res
        assert 'heat_input_w' in thermal_res
        
        # Check values are positive
        assert thermal_res['thermal_resistance_k_w'] > 0
        assert thermal_res['delta_T_max_c'] > 0
        assert thermal_res['heat_input_w'] > 0


class TestComparison:
    """Test comparison framework."""
    
    def create_mock_result(self, candidate_id, R_th, T_max):
        """Create mock result for testing."""
        return {
            'candidate_id': candidate_id,
            'metrics': {
                'thermal_simulated_quantities': {
                    'thermal_resistance': {
                        'thermal_resistance_k_w': R_th
                    },
                    'temperature_statistics': {
                        'T_max_c': T_max,
                        'T_mean_c': T_max - 5.0
                    },
                    'uniformity': {
                        'temperature_spread_c': 10.0
                    }
                }
            },
            'boundary_conditions': bc_module.get_matched_thermal_boundary_conditions()
        }
    
    def test_rank_candidates(self):
        """Test candidate ranking."""
        results = [
            self.create_mock_result('cand1', 1.5, 60.0),
            self.create_mock_result('cand2', 1.0, 55.0),
            self.create_mock_result('cand3', 2.0, 65.0),
        ]
        
        ranked = compare_module.rank_candidates_by_thermal_performance(results)
        
        # Should be sorted by thermal resistance
        assert ranked[0]['candidate_id'] == 'cand2'  # R_th = 1.0
        assert ranked[1]['candidate_id'] == 'cand1'  # R_th = 1.5
        assert ranked[2]['candidate_id'] == 'cand3'  # R_th = 2.0
    
    def test_compute_comparison_metrics(self):
        """Test comparison metrics computation."""
        results = [
            self.create_mock_result('cand1', 1.5, 60.0),
            self.create_mock_result('cand2', 1.0, 55.0),
        ]
        
        comparison = compare_module.compute_comparison_metrics(results)
        
        assert comparison['n_candidates'] == 2
        assert 'thermal_resistance' in comparison
        assert 'peak_temperature' in comparison
        
        # Check best values
        assert comparison['thermal_resistance']['best_k_w'] == 1.0
        assert comparison['peak_temperature']['lowest_c'] == 55.0
    
    def test_verify_matched_thermal_conditions(self):
        """Test matched condition verification."""
        results = [
            self.create_mock_result('cand1', 1.5, 60.0),
            self.create_mock_result('cand2', 1.0, 55.0),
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
        stage4_dir = 'results/stage4_sim_smoke'
        
        if not os.path.exists(stage4_dir):
            pytest.skip("Stage 4 smoke outputs not available")
        
        # Load candidates
        candidates = load_cases.load_candidates_for_thermal(stage4_dir, top_k=1)
        
        if len(candidates) == 0:
            pytest.skip("No candidates loaded")
        
        candidate = candidates[0]
        
        # Get boundary conditions with solid baseplate prepended for raw TPMS core
        bc = bc_module.get_matched_thermal_boundary_conditions(baseplate_voxels=2)
        
        # Run thermal simulation
        thermal_result = coupling.run_coupled_thermal_simulation(
            candidate, bc, {'tol': 1e-6}
        )
        
        assert thermal_result['converged']
        nx, ny, nz = candidate['geometry'].shape
        assert thermal_result['temperature'].shape == (nx + 2, ny, nz)
        assert thermal_result['heated_face_fluid_frac'] == 0.0
        assert thermal_result['baseplate_voxels_prepended'] == 2
        
        # Compute metrics
        cand_metrics = metrics_module.compute_all_thermal_metrics(
            thermal_result, candidate, bc
        )
        
        assert 'thermal_simulated_quantities' in cand_metrics
        assert 'flow_simulated_quantities' in cand_metrics
        assert 'geometric_quantities' in cand_metrics
