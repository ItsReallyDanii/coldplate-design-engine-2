"""Tests for Stage 4 metrics and comparison."""

import pytest
import os
import sys
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from stage4_sim import mesh_or_grid, boundary_conditions, metrics, compare


class TestMetrics:
    """Test metrics computation."""
    
    def create_mock_simulation_result(self):
        """Create mock simulation result for testing."""
        shape = (10, 10, 20)
        
        # Mock pressure field (linear gradient in z)
        pressure = np.zeros(shape)
        for k in range(shape[2]):
            pressure[:, :, k] = 101325.0 + 1000.0 * (1.0 - k / (shape[2] - 1))
        
        # Mock velocity field
        velocity = {
            'vx': np.zeros(shape),
            'vy': np.zeros(shape),
            'vz': np.ones(shape) * 0.01  # 1 cm/s in z-direction
        }
        
        return {
            'pressure': pressure,
            'velocity': velocity,
            'converged': True,
            'iterations': 100,
            'solve_time_s': 0.5,
            'tolerance': 1e-6
        }
    
    def create_mock_grid(self):
        """Create mock grid."""
        fluid_mask = np.ones((10, 10, 20), dtype=bool)
        return {
            'fluid_mask': fluid_mask,
            'shape': (10, 10, 20),
            'voxel_size_mm': 0.1,
            'domain_size_mm': (1.0, 1.0, 2.0),
            'porosity': 1.0
        }
    
    def test_compute_pressure_drop(self):
        """Test pressure drop computation."""
        sim_result = self.create_mock_simulation_result()
        grid = self.create_mock_grid()
        
        faces = mesh_or_grid.get_inlet_outlet_faces(grid['shape'])
        
        pd = metrics.compute_pressure_drop(
            sim_result['pressure'],
            faces['inlet_mask'],
            faces['outlet_mask']
        )
        
        assert 'pressure_drop_pa' in pd
        assert pd['label'] == 'SIMULATED'
        assert pd['pressure_drop_pa'] > 0
    
    def test_compute_all_metrics(self):
        """Test computing all metrics."""
        sim_result = self.create_mock_simulation_result()
        grid = self.create_mock_grid()
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        all_metrics = metrics.compute_all_metrics(sim_result, grid, bc)
        
        # Check structure
        assert 'simulated_quantities' in all_metrics
        assert 'geometric_quantities' in all_metrics
        assert 'proxy_quantities' in all_metrics
        assert 'solver_info' in all_metrics
        
        # Check simulated quantities
        sim_q = all_metrics['simulated_quantities']
        assert 'pressure_drop' in sim_q
        assert 'flow_rate' in sim_q
        assert 'velocity_statistics' in sim_q
        assert 'flow_uniformity' in sim_q
        assert 'hydraulic_resistance' in sim_q
        
        # Check all simulated quantities are labeled
        assert sim_q['pressure_drop']['label'] == 'SIMULATED'
        assert sim_q['flow_rate']['label'] == 'SIMULATED'
        assert sim_q['velocity_statistics']['label'] == 'SIMULATED'
        
        # Check geometric quantities
        assert 'porosity' in all_metrics['geometric_quantities']
        assert all_metrics['geometric_quantities']['label'] == 'GEOMETRIC'
        
        # Check proxy quantities note
        assert all_metrics['proxy_quantities']['label'] == 'NOT_COMPUTED'
    
    def test_metric_labeling_honesty(self):
        """Test that all metrics are honestly labeled."""
        sim_result = self.create_mock_simulation_result()
        grid = self.create_mock_grid()
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        all_metrics = metrics.compute_all_metrics(sim_result, grid, bc)
        
        # Every metric should have a label
        for category in ['simulated_quantities', 'geometric_quantities', 'proxy_quantities']:
            if category == 'simulated_quantities':
                for key, val in all_metrics[category].items():
                    assert 'label' in val
                    assert val['label'] in ['SIMULATED', 'GEOMETRIC', 'PROXY', 'NOT_COMPUTED']
            elif category == 'geometric_quantities':
                assert 'label' in all_metrics[category]
            elif category == 'proxy_quantities':
                assert 'label' in all_metrics[category]

    def test_friction_diagnostics_emitted_and_json_serializable(self):
        """compute_all_metrics emits Reynolds and friction diagnostics in JSON output."""
        import json
        from stage4_sim import solver

        volume = np.ones((10, 10, 10), dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )
        sim_result = solver.run_flow_simulation(grid, bc)
        all_metrics = metrics.compute_all_metrics(sim_result, grid, bc)

        fd = all_metrics['simulated_quantities']['friction_diagnostics']
        required_fields = (
            're_mean',
            're_max',
            'f_eff_over_f_lam',
            'flow_regime',
            'friction_model',
            'outer_iterations',
            'outer_residual',
        )
        for field in required_fields:
            assert field in fd, f"Missing friction diagnostic field: {field}"
        assert fd['label'] == 'SIMULATED'
        assert fd['re_mean'] > 4000.0
        assert fd['re_max'] >= fd['re_mean']
        assert fd['f_eff_over_f_lam'] > 1.0
        assert fd['flow_regime'] == 'turbulent'
        assert fd['friction_model'] == 'turbulent_dw'
        assert fd['outer_iterations'] >= 2

        # Must serialize cleanly to JSON
        serialized = json.dumps(all_metrics)
        parsed = json.loads(serialized)
        assert parsed['simulated_quantities']['friction_diagnostics']['flow_regime'] == 'turbulent'

    def test_reynolds_diagnostics_zero_fluid_mask(self):
        """Empty fluid masks return zero Reynolds stats and laminar defaults."""
        shape = (4, 4, 4)
        empty_mask = np.zeros(shape, dtype=bool)
        velocity = {
            'vx': np.ones(shape) * 5.0,
            'vy': np.zeros(shape),
            'vz': np.ones(shape) * 10.0,
        }

        re_diag = mesh_or_grid.compute_reynolds_diagnostics(
            velocity=velocity,
            fluid_mask=empty_mask,
            d_h=1e-3,
            rho=1000.0,
            mu=0.001,
        )
        assert re_diag['re_fluid'].size == 0
        assert re_diag['re_mean'] == 0.0
        assert re_diag['re_p95'] == 0.0
        assert re_diag['re_max'] == 0.0
        assert re_diag['flow_regime'] == 'laminar'
        assert re_diag['bulk_flow_regime'] == 'laminar'
        assert re_diag['peak_flow_regime'] == 'laminar'
        assert re_diag['localized_transition'] is False

        grid = {
            'fluid_mask': empty_mask,
            'shape': shape,
            'voxel_size_mm': 0.5,
            'domain_size_mm': (2.0, 2.0, 2.0),
            'porosity': 0.0,
        }
        bc = boundary_conditions.get_matched_boundary_conditions(
            friction_model='turbulent_dw'
        )
        diag = metrics.compute_reynolds_and_friction_diagnostics(
            {'velocity': velocity}, grid, bc
        )
        assert diag['re_mean'] == 0.0
        assert diag['re_p95'] == 0.0
        assert diag['re_max'] == 0.0
        assert diag['f_eff_over_f_lam'] == 1.0
        assert diag['flow_regime'] == 'laminar'
        assert diag['bulk_flow_regime'] == 'laminar'
        assert diag['peak_flow_regime'] == 'laminar'
        assert diag['localized_transition'] is False

    @pytest.mark.parametrize(
        're_mean,re_p95,re_max,expected_bulk,expected_peak,expected_localized',
        [
            (2300.0, 2300.0, 2300.0, 'laminar', 'laminar', False),
            (2300.0, 2300.0, 2300.01, 'laminar', 'transitional', True),
            (1500.0, 2300.01, 4000.0, 'laminar', 'turbulent', True),
            (2300.01, 2500.0, 3500.0, 'transitional', 'transitional', False),
            (4000.0, 4500.0, 5000.0, 'turbulent', 'turbulent', False),
        ],
    )
    def test_summarize_flow_regime_localized_transition_boundaries(
        self,
        re_mean,
        re_p95,
        re_max,
        expected_bulk,
        expected_peak,
        expected_localized,
    ):
        """Boundary checks around RE_LAMINAR_MAX and RE_TURBULENT_MIN."""
        summary = mesh_or_grid.summarize_flow_regime(re_mean, re_p95, re_max)
        assert summary['flow_regime'] == expected_bulk
        assert summary['bulk_flow_regime'] == expected_bulk
        assert summary['peak_flow_regime'] == expected_peak
        assert summary['localized_transition'] is expected_localized

    def test_fast_path_partial_friction_diagnostics_preserves_fallbacks(self):
        """Partial friction_diagnostics keeps flow_regime/re_mean fallbacks and computes defaults."""
        grid = self.create_mock_grid()
        bc = boundary_conditions.get_matched_boundary_conditions()
        partial_sim = {
            'friction_diagnostics': {
                're_mean': 1800.0,
                're_max': 2800.0,
                'f_eff_over_f_lam': 1.05,
                'flow_regime': 'custom_bulk_label',
                'friction_model': 'turbulent_dw',
                'outer_iterations': 3,
                'outer_residual': 1e-5,
            }
        }

        diag = metrics.compute_reynolds_and_friction_diagnostics(partial_sim, grid, bc)
        assert diag['re_mean'] == pytest.approx(1800.0)
        assert diag['re_p95'] == pytest.approx(1800.0)
        assert diag['re_max'] == pytest.approx(2800.0)
        assert diag['flow_regime'] == 'custom_bulk_label'
        assert diag['bulk_flow_regime'] == 'custom_bulk_label'
        assert diag['peak_flow_regime'] == 'transitional'
        assert diag['localized_transition'] is True
        assert diag['label'] == 'SIMULATED'

    @pytest.mark.parametrize('friction_model', ['laminar_darcy', 'turbulent_dw'])
    def test_solver_and_metrics_fallback_exact_parity(self, friction_model):
        """Solver friction_diagnostics and metrics fallback path agree on Reynolds and regime fields."""
        from stage4_sim import solver

        volume = np.ones((8, 8, 8), dtype=np.uint8)
        volume[0, :, :] = 0
        volume[-1, :, :] = 0
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=500.0,
            friction_model=friction_model,
        )
        sim_result = solver.run_flow_simulation(grid, bc)
        solver_fd = sim_result['friction_diagnostics']

        # Strip friction_diagnostics to force the metrics.py fallback path
        sim_without_fd = {
            k: v for k, v in sim_result.items() if k != 'friction_diagnostics'
        }
        fallback_fd = metrics.compute_reynolds_and_friction_diagnostics(
            sim_without_fd, grid, bc
        )

        assert fallback_fd['re_mean'] == pytest.approx(solver_fd['re_mean'], rel=1e-12, abs=1e-12)
        assert fallback_fd['re_p95'] == pytest.approx(solver_fd['re_p95'], rel=1e-12, abs=1e-12)
        assert fallback_fd['re_max'] == pytest.approx(solver_fd['re_max'], rel=1e-12, abs=1e-12)
        assert fallback_fd['flow_regime'] == solver_fd['flow_regime']
        assert fallback_fd['bulk_flow_regime'] == solver_fd['bulk_flow_regime']
        assert fallback_fd['peak_flow_regime'] == solver_fd['peak_flow_regime']
        assert fallback_fd['localized_transition'] is solver_fd['localized_transition']
        if friction_model == 'laminar_darcy':
            assert fallback_fd['f_eff_over_f_lam'] == 1.0
            assert solver_fd['f_eff_over_f_lam'] == 1.0
        else:
            # Solver uses damped k_fluid_vals converged to outer_tol; fallback evaluates k_eff from final re_fluid
            assert fallback_fd['f_eff_over_f_lam'] == pytest.approx(
                solver_fd['f_eff_over_f_lam'], rel=1e-2
            )


class TestComparison:
    """Test comparison framework."""
    
    def create_mock_results(self, n=3):
        """Create mock simulation results for comparison."""
        results = []
        for i in range(n):
            result = {
                'candidate_id': f'candidate_{i:02d}_test_s{1000+i}',
                'grid': {
                    'voxel_size_mm': 0.1,
                    'porosity': 0.6 + i * 0.05
                },
                'boundary_conditions': {
                    'inlet_pressure_pa': 102325.0,
                    'outlet_pressure_pa': 101325.0,
                    'fluid_viscosity_pa_s': 0.001
                },
                'metrics': {
                    'simulated_quantities': {
                        'pressure_drop': {
                            'pressure_drop_pa': 1000.0 - i * 100.0,
                            'label': 'SIMULATED'
                        },
                        'flow_rate': {
                            'flow_rate_m3_s': 1e-6 + i * 1e-7,
                            'label': 'SIMULATED'
                        },
                        'hydraulic_resistance': {
                            'hydraulic_resistance_pa_s_m3': 1e9 / (1.0 + i * 0.1),
                            'label': 'SIMULATED'
                        }
                    },
                    'geometric_quantities': {
                        'porosity': 0.6 + i * 0.05,
                        'label': 'GEOMETRIC'
                    }
                }
            }
            results.append(result)
        
        return results
    
    def test_verify_matched_conditions(self):
        """Test matched conditions verification."""
        results = self.create_mock_results(n=3)
        
        matched = compare.verify_matched_conditions(results)
        
        assert matched['matched'] is True
        assert matched['verification'] == 'PASS'
    
    def test_verify_mismatched_conditions(self):
        """Test detection of mismatched conditions."""
        results = self.create_mock_results(n=3)
        
        # Introduce mismatch
        results[1]['boundary_conditions']['inlet_pressure_pa'] = 105000.0
        
        matched = compare.verify_matched_conditions(results)
        
        assert matched['matched'] is False
        assert 'inlet_pressure_pa' in matched['mismatches']
    
    def test_compute_comparison_metrics(self):
        """Test comparison metrics computation."""
        results = self.create_mock_results(n=3)
        
        comp = compare.compute_comparison_metrics(results)
        
        # Check structure
        assert 'n_candidates' in comp
        assert comp['n_candidates'] == 3
        
        assert 'pressure_drop_pa' in comp
        assert 'flow_rate_m3_s' in comp
        assert 'hydraulic_resistance_pa_s_m3' in comp
        assert 'porosity' in comp
        
        # Check labeling
        assert comp['pressure_drop_pa']['label'] == 'SIMULATED'
        assert comp['porosity']['label'] == 'GEOMETRIC'
        
        # Check rankings
        assert len(comp['pressure_drop_pa']['ranking']) == 3
        assert 'best_candidate' in comp['pressure_drop_pa']
    
    def test_generate_comparison_summary(self):
        """Test summary generation."""
        results = self.create_mock_results(n=3)
        matched = compare.verify_matched_conditions(results)
        comp = compare.compute_comparison_metrics(results)
        
        summary = compare.generate_comparison_summary(comp, matched)
        
        # Check it's a string
        assert isinstance(summary, str)
        
        # Check key sections are present
        assert 'Stage 4 Simulation Comparison' in summary
        assert 'Matched Conditions' in summary
        assert 'Pressure Drop' in summary
        assert 'SIMULATED' in summary
        assert 'GEOMETRIC' in summary
    
    def test_ranking_consistency(self):
        """Test that ranking is consistent."""
        results = self.create_mock_results(n=5)
        
        comp = compare.compute_comparison_metrics(results)
        
        # Best candidate should have lowest pressure drop
        best_idx = comp['pressure_drop_pa']['ranking'][0]
        best_dp = comp['pressure_drop_pa']['values'][best_idx]
        
        # All other candidates should have higher or equal pressure drop
        for val in comp['pressure_drop_pa']['values']:
            assert val >= best_dp


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
