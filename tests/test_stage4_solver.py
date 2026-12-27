"""Tests for Stage 4 solver and simulation."""

import pytest
import os
import sys
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from stage4_sim import mesh_or_grid, solver, boundary_conditions


class TestSolver:
    """Test flow solver."""
    
    def create_simple_channel(self, nx=10, ny=10, nz=20):
        """Create simple straight channel for testing."""
        volume = np.zeros((nx, ny, nz), dtype=np.uint8)
        
        # Create channel in center
        cx_min, cx_max = nx//4, 3*nx//4
        cy_min, cy_max = ny//4, 3*ny//4
        volume[cx_min:cx_max, cy_min:cy_max, :] = 1
        
        return volume
    
    def test_solver_smoke(self):
        """Smoke test for solver on simple geometry."""
        # Create simple channel
        volume = self.create_simple_channel(nx=10, ny=10, nz=20)
        
        # Setup grid
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        
        assert grid['shape'] == (10, 10, 20)
        assert grid['porosity'] > 0.0
        
        # Setup boundary conditions
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        # Run simulation
        result = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-4, 'max_iter': 1000})
        
        # Check result structure
        assert 'pressure' in result
        assert 'velocity' in result
        assert 'converged' in result
        assert result['converged'] is True
        
        # Check pressure field shape
        assert result['pressure'].shape == (10, 10, 20)
        
        # Check velocity components
        assert 'vx' in result['velocity']
        assert 'vy' in result['velocity']
        assert 'vz' in result['velocity']
        
        # Check pressure gradient exists (not all zeros)
        assert np.std(result['pressure']) > 0.0
    
    def test_solver_deterministic(self):
        """Test that solver gives deterministic results."""
        volume = self.create_simple_channel(nx=8, ny=8, nz=16)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        # Run twice
        result1 = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-5, 'max_iter': 1000})
        result2 = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-5, 'max_iter': 1000})
        
        # Results should be identical (or very close)
        np.testing.assert_allclose(result1['pressure'], result2['pressure'], rtol=1e-6)
    
    def test_pressure_drop_positive(self):
        """Test that pressure drop is positive (inlet > outlet)."""
        volume = self.create_simple_channel(nx=10, ny=10, nz=20)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        result = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-4, 'max_iter': 1000})
        
        # Get inlet/outlet masks
        faces = mesh_or_grid.get_inlet_outlet_faces(grid['shape'])
        
        p_inlet = np.mean(result['pressure'][faces['inlet_mask']])
        p_outlet = np.mean(result['pressure'][faces['outlet_mask']])
        
        # Inlet pressure should be higher than outlet
        assert p_inlet > p_outlet
    
    def test_velocity_field_computation(self):
        """Test velocity field computation from pressure."""
        volume = self.create_simple_channel(nx=10, ny=10, nz=20)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        result = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-4, 'max_iter': 1000})
        
        velocity = result['velocity']
        
        # Primary flow should be in z-direction
        vz_mean = np.mean(np.abs(velocity['vz'][grid['fluid_mask']]))
        vx_mean = np.mean(np.abs(velocity['vx'][grid['fluid_mask']]))
        vy_mean = np.mean(np.abs(velocity['vy'][grid['fluid_mask']]))
        
        # vz should dominate
        assert vz_mean > vx_mean
        assert vz_mean > vy_mean

    def test_harmonic_mean_zero_guard(self):
        """Test harmonic mean helper handles zero permeability without NaN or ZeroDivisionError."""
        assert solver._harmonic_mean(0.0, 0.0) == 0.0
        assert solver._harmonic_mean(1e-6, 0.0) == 0.0
        assert solver._harmonic_mean(0.0, 1e-6) == 0.0
        expected = 2.0 * 1e-6 * 1e-12 / (1e-6 + 1e-12)
        assert np.isclose(solver._harmonic_mean(1e-6, 1e-12), expected)

    def test_non_cubic_grid_c_order_alignment(self):
        """Test C-order indexing produces exact z-axis linear pressure on a non-cubic grid."""
        nx, ny, nz = 6, 8, 12
        volume = np.ones((nx, ny, nz), dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        bc = boundary_conditions.get_matched_boundary_conditions()

        result = solver.run_flow_simulation(grid, bc)
        assert result['converged'] is True

        pressure = result['pressure']
        expected_z = np.linspace(bc['inlet_pressure_pa'], bc['outlet_pressure_pa'], nz)
        np.testing.assert_allclose(
            pressure,
            np.broadcast_to(expected_z[None, None, :], (nx, ny, nz)),
            rtol=1e-6,
            atol=1e-6,
        )

        # Transverse velocities should be negligible on uniform domain
        assert np.max(np.abs(result['velocity']['vx'])) < 1e-6
        assert np.max(np.abs(result['velocity']['vy'])) < 1e-6
        assert np.all(result['velocity']['vz'] > 0.0)

    def test_single_voxel_solid_wall_blocks_flow(self):
        """Test a 1-voxel solid wall at k = nz // 2 blocks flow under harmonic permeability."""
        nx, ny, nz = 6, 8, 12
        open_volume = np.ones((nx, ny, nz), dtype=np.uint8)
        blocked_volume = open_volume.copy()
        blocked_volume[:, :, nz // 2] = 0

        open_grid = mesh_or_grid.setup_simulation_grid(open_volume, voxel_size_mm=0.1)
        blocked_grid = mesh_or_grid.setup_simulation_grid(blocked_volume, voxel_size_mm=0.1)
        bc = boundary_conditions.get_matched_boundary_conditions()

        open_result = solver.run_flow_simulation(open_grid, bc)
        blocked_result = solver.run_flow_simulation(blocked_grid, bc)

        assert blocked_result['converged'] is True

        vz_open = np.mean(np.abs(open_result['velocity']['vz'][open_grid['fluid_mask']]))
        # Exclude voxels directly adjacent to the wall where central-difference gradient spans the wall jump
        fluid_away_from_wall = blocked_grid['fluid_mask'].copy()
        fluid_away_from_wall[:, :, nz // 2 - 1] = False
        fluid_away_from_wall[:, :, nz // 2 + 1] = False
        vz_blocked = np.mean(np.abs(blocked_result['velocity']['vz'][fluid_away_from_wall]))

        assert vz_blocked < 1e-3 * vz_open
        assert vz_blocked < 1e-2


class TestGridSetup:
    """Test grid setup functions."""
    
    def test_setup_simulation_grid(self):
        """Test grid setup from volume."""
        volume = np.ones((10, 10, 10), dtype=np.uint8)
        volume[5:, :, :] = 0  # Half fluid, half solid
        
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)
        
        assert grid['shape'] == (10, 10, 10)
        assert grid['voxel_size_mm'] == 0.1
        assert abs(grid['porosity'] - 0.5) < 0.01  # Should be ~50%
        assert grid['domain_size_mm'] == (1.0, 1.0, 1.0)
    
    def test_inlet_outlet_faces(self):
        """Test inlet/outlet face definition."""
        shape = (10, 10, 20)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        
        # Check inlet face (z=0)
        assert faces['inlet_mask'][:, :, 0].all()
        assert not faces['inlet_mask'][:, :, 1:].any()
        
        # Check outlet face (z=-1)
        assert faces['outlet_mask'][:, :, -1].all()
        assert not faces['outlet_mask'][:, :, :-1].any()
    
    def test_permeability_field(self):
        """Test permeability field computation."""
        fluid_mask = np.ones((5, 5, 5), dtype=bool)
        fluid_mask[2:, :, :] = False  # Half solid
        
        k = mesh_or_grid.compute_permeability_field(
            fluid_mask,
            k_fluid=1e-6,
            k_solid=1e-12
        )
        
        # Check fluid region has high permeability
        assert np.all(k[fluid_mask] == 1e-6)
        
        # Check solid region has low permeability
        assert np.all(k[~fluid_mask] == 1e-12)


class TestBoundaryConditions:
    """Test boundary condition setup."""
    
    def test_matched_boundary_conditions(self):
        """Test that matched BCs are consistent."""
        bc1 = boundary_conditions.get_matched_boundary_conditions()
        bc2 = boundary_conditions.get_matched_boundary_conditions()
        
        # Should be identical
        assert bc1 == bc2
        
        # Check required fields
        assert 'inlet_pressure_pa' in bc1
        assert 'outlet_pressure_pa' in bc1
        assert 'pressure_drop_pa' in bc1
        assert 'fluid_viscosity_pa_s' in bc1
        assert bc1['matched_conditions'] is True
    
    def test_pressure_drop_consistency(self):
        """Test pressure drop consistency."""
        bc = boundary_conditions.get_matched_boundary_conditions()
        
        computed_dp = bc['inlet_pressure_pa'] - bc['outlet_pressure_pa']
        
        assert abs(computed_dp - bc['pressure_drop_pa']) < 1e-6

    def test_equal_power_default_max_pressure_drop(self):
        """Equal-power BCs default to 30000.0 Pa max_pressure_drop_pa."""
        bc1 = boundary_conditions.get_matched_boundary_conditions(
            mode='equal_pumping_power',
            target_pumping_power_w=1.0,
        )
        bc2 = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0,
        )

        assert bc1['max_pressure_drop_pa'] == 30000.0
        assert bc2['max_pressure_drop_pa'] == 30000.0

        # Fixed-pressure-drop mode does not inject max_pressure_drop_pa
        bc_fixed = boundary_conditions.get_matched_boundary_conditions()
        assert 'max_pressure_drop_pa' not in bc_fixed

    @pytest.mark.parametrize("invalid_cap", [0.0, -1.0, -30000.0])
    def test_invalid_non_positive_max_pressure_drop_rejected(self, invalid_cap):
        """Non-positive max_pressure_drop_pa values raise ValueError."""
        with pytest.raises(ValueError, match="max_pressure_drop_pa must be positive"):
            boundary_conditions.get_matched_boundary_conditions(
                mode='equal_pumping_power',
                target_pumping_power_w=1.0,
                max_pressure_drop_pa=invalid_cap,
            )
        with pytest.raises(ValueError, match="max_pressure_drop_pa must be positive"):
            boundary_conditions.get_equal_pumping_power_boundary_conditions(
                target_pumping_power_w=1.0,
                max_pressure_drop_pa=invalid_cap,
            )

    def test_max_pressure_drop_none_opt_out_and_legacy_bc(self):
        """max_pressure_drop_pa=None and omitted legacy key disable cap enforcement."""
        volume = np.zeros((10, 10, 20), dtype=np.uint8)
        volume[2:8, 2:8, :] = 1
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.25)

        bc_uncapped = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.1,
            max_pressure_drop_pa=None,
        )
        assert bc_uncapped['max_pressure_drop_pa'] is None
        res_uncapped = solver.run_flow_simulation(grid, bc_uncapped, solver_params={'tol': 1e-4, 'max_iter': 1000})
        scaling_uncapped = res_uncapped['pumping_power_scaling']
        assert scaling_uncapped['max_pressure_drop_pa'] is None
        assert scaling_uncapped['exceeds_max_pressure_drop'] is False
        assert scaling_uncapped['pressure_cap_feasible'] is True

        # Legacy BC dictionary omitting max_pressure_drop_pa
        legacy_bc = dict(bc_uncapped)
        del legacy_bc['max_pressure_drop_pa']
        res_legacy = solver.run_flow_simulation(grid, legacy_bc, solver_params={'tol': 1e-4, 'max_iter': 1000})
        scaling_legacy = res_legacy['pumping_power_scaling']
        assert scaling_legacy['max_pressure_drop_pa'] is None
        assert scaling_legacy['exceeds_max_pressure_drop'] is False
        assert scaling_legacy['pressure_cap_feasible'] is True

    def test_low_resistance_straight_channel_is_pressure_cap_feasible(self):
        """A low-resistance straight channel at moderate equal power is feasible under 30 kPa."""
        volume = np.zeros((10, 10, 20), dtype=np.uint8)
        volume[1:9, 1:9, :] = 1
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.25)

        bc = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15,
        )
        res = solver.run_flow_simulation(grid, bc, solver_params={'tol': 1e-4, 'max_iter': 1000})
        scaling = res['pumping_power_scaling']

        assert scaling['max_pressure_drop_pa'] == 30000.0
        assert scaling['scaled_pressure_drop_pa'] <= 30000.0
        assert scaling['exceeds_max_pressure_drop'] is False
        assert scaling['pressure_cap_feasible'] is True

    def test_friction_model_options_and_validation(self):
        """Boundary conditions expose laminar_darcy, turbulent_dw, turbulent_dw_minor."""
        bc_default = boundary_conditions.get_matched_boundary_conditions()
        assert bc_default['friction_model'] == 'turbulent_dw'
        assert bc_default['k_minor'] == 0.0

        bc_lam = boundary_conditions.get_matched_boundary_conditions(friction_model='laminar_darcy')
        assert bc_lam['friction_model'] == 'laminar_darcy'
        assert bc_lam['k_minor'] == 0.0

        bc_minor = boundary_conditions.get_matched_boundary_conditions(friction_model='turbulent_dw_minor')
        assert bc_minor['friction_model'] == 'turbulent_dw_minor'
        assert bc_minor['k_minor'] == pytest.approx(1.5)

        with pytest.raises(ValueError, match="Unsupported friction_model"):
            boundary_conditions.get_matched_boundary_conditions(friction_model='invalid_model')

        with pytest.raises(ValueError, match="k_minor must be non-negative"):
            boundary_conditions.get_matched_boundary_conditions(friction_model='turbulent_dw_minor', k_minor=-0.5)


class TestTurbulentDarcyWeisbach:
    """Tests for shared Darcy-Weisbach friction helper and iterative Stage 4 solver."""

    def test_shared_friction_factor_regimes_and_continuity(self):
        """Friction helper matches laminar 64/Re, transitional blend, and Petukhov turbulent law."""
        # Laminar regime (Re <= 2300)
        assert mesh_or_grid.compute_darcy_friction_factor(1000.0) == pytest.approx(64.0 / 1000.0, rel=1e-12)
        assert mesh_or_grid.compute_friction_factor_ratio(0.0) == pytest.approx(1.0, abs=1e-12)
        assert mesh_or_grid.compute_friction_factor_ratio(1000.0) == pytest.approx(1.0, abs=1e-12)
        assert mesh_or_grid.compute_friction_factor_ratio(2300.0) == pytest.approx(1.0, abs=1e-12)

        # Turbulent regime (Re >= 4000) matches Petukhov formula used in Stage 5
        for re_val in (4000.0, 10000.0, 50000.0):
            expected = (0.79 * np.log(re_val) - 1.64) ** (-2.0)
            assert mesh_or_grid.compute_darcy_friction_factor(re_val) == pytest.approx(expected, rel=1e-12)
            assert mesh_or_grid.compute_friction_factor_ratio(re_val) == pytest.approx(
                expected * re_val / 64.0, rel=1e-12
            )

        # Transitional regime (2300 < Re < 4000) is continuous linear blend
        f_2300 = 64.0 / 2300.0
        f_4000 = (0.79 * np.log(4000.0) - 1.64) ** (-2.0)
        f_mid = mesh_or_grid.compute_darcy_friction_factor(3150.0)
        assert f_mid == pytest.approx(0.5 * (f_2300 + f_4000), rel=1e-12)

        # Effective permeability with and without minor losses
        k_lam = 1e-8
        assert mesh_or_grid.compute_effective_turbulent_permeability(
            k_lam, 1500.0, d_h=1e-3, channel_length_m=0.02, k_minor=0.0
        ) == pytest.approx(k_lam, rel=1e-12)
        k_turb = mesh_or_grid.compute_effective_turbulent_permeability(
            k_lam, 10000.0, d_h=1e-3, channel_length_m=0.02, k_minor=0.0
        )
        k_minor = mesh_or_grid.compute_effective_turbulent_permeability(
            k_lam, 10000.0, d_h=1e-3, channel_length_m=0.02, k_minor=1.5
        )
        assert k_minor < k_turb < k_lam

    def test_laminar_invariance_converges_in_one_outer_iteration(self):
        """When Re <= 2300 everywhere, turbulent_dw converges in 1 outer iteration and matches laminar_darcy within 0.1%."""
        volume = np.zeros((10, 10, 20), dtype=np.uint8)
        volume[2:8, 2:8, :] = 1
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.1)

        # Low dP ensures strictly laminar flow (Re << 2300)
        bc_lam = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=50.0, friction_model='laminar_darcy'
        )
        bc_turb = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=50.0, friction_model='turbulent_dw'
        )

        res_lam = solver.run_flow_simulation(grid, bc_lam)
        res_turb = solver.run_flow_simulation(grid, bc_turb)

        assert res_turb['converged'] is True
        assert res_turb['outer_iterations'] == 1
        assert res_turb['friction_diagnostics']['re_max'] <= 2300.0
        assert res_turb['friction_diagnostics']['flow_regime'] == 'laminar'
        assert res_turb['friction_diagnostics']['f_eff_over_f_lam'] == pytest.approx(1.0, abs=1e-12)

        # Pressure drop and flow rate match legacy laminar Darcy within 0.1%
        np.testing.assert_allclose(res_turb['pressure'], res_lam['pressure'], rtol=1e-3)
        np.testing.assert_allclose(res_turb['velocity']['vz'], res_lam['velocity']['vz'], rtol=1e-3)

    def test_turbulent_dw_and_minor_losses_convergence(self):
        """High-Re duct converges under turbulent_dw and turbulent_dw_minor with monotonically lower flow."""
        # Open 5mm x 5mm x 5mm duct at 1000 Pa is strongly turbulent
        volume = np.ones((10, 10, 10), dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.5)

        bc_lam = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='laminar_darcy'
        )
        bc_dw = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )
        bc_minor = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw_minor', k_minor=1.5
        )

        res_lam = solver.run_flow_simulation(grid, bc_lam)
        res_dw = solver.run_flow_simulation(grid, bc_dw)
        res_minor = solver.run_flow_simulation(grid, bc_minor)

        assert res_dw['converged'] is True
        assert res_minor['converged'] is True
        assert res_dw['outer_iterations'] > 1
        assert res_dw['friction_diagnostics']['flow_regime'] == 'turbulent'
        assert res_dw['friction_diagnostics']['f_eff_over_f_lam'] > 1.0
        assert res_minor['friction_diagnostics']['f_eff_over_f_lam'] > res_dw['friction_diagnostics']['f_eff_over_f_lam']

        q_lam = res_lam['pumping_power_scaling']['scaled_flow_rate_m3_s']
        q_dw = res_dw['pumping_power_scaling']['scaled_flow_rate_m3_s']
        q_minor = res_minor['pumping_power_scaling']['scaled_flow_rate_m3_s']
        assert q_minor < q_dw < q_lam

    @pytest.mark.parametrize("target_power_w", [0.03, 0.15, 0.50])
    @pytest.mark.parametrize("friction_model", ["turbulent_dw", "turbulent_dw_minor"])
    def test_equal_pumping_power_matching_across_power_levels(self, target_power_w, friction_model):
        """Equal-power mode matches P_pump = dP * Q within 2% under 30 kPa ceiling."""
        # 20x20x4 mm plate with 10 straight channels at dx=0.5 mm -> (8, 40, 40)
        volume = np.zeros((8, 40, 40), dtype=np.uint8)
        for j in range(40):
            if (j % 4) < 2:
                volume[2:, j, :] = 1
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.5)

        bc = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=target_power_w,
            friction_model=friction_model,
        )
        res = solver.run_flow_simulation(grid, bc)
        assert res['converged'] is True

        dp = res['pumping_power_scaling']['scaled_pressure_drop_pa']
        q = res['pumping_power_scaling']['scaled_flow_rate_m3_s']
        p_pump = dp * q
        assert abs(p_pump - target_power_w) / target_power_w <= 0.02
        assert dp <= 30000.0

    def test_damping_bounds_and_non_convergence_status(self):
        """Enforce 0.3 <= omega <= 0.7 and fail cleanly on outer iteration cap."""
        volume = np.ones((10, 10, 10), dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(volume, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )

        with pytest.raises(ValueError, match="Outer damping omega"):
            solver.run_flow_simulation(grid, bc, solver_params={'omega': 0.2})

        with pytest.raises(ValueError, match="Outer damping omega"):
            solver.run_flow_simulation(grid, bc, solver_params={'omega': 0.8})

        # Force non-convergence with max_outer_iter=1 on strongly turbulent duct
        res = solver.run_flow_simulation(grid, bc, solver_params={'max_outer_iter': 1})
        assert res['converged'] is False
        assert res['outer_converged'] is False
        assert res['outer_iterations'] == 1
        assert res['convergence_status'] == 'outer_max_iterations_exceeded'
        assert res['outer_residual'] > 0.0


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
