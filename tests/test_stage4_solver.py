"""Tests for Stage 4 solver and simulation."""

import pytest
import numpy as np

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

        # Fluid pressure and velocity match legacy laminar Darcy within 0.1%
        # (solid voxels are filled with outlet_pressure_pa on the fluid-masked CSR path)
        fluid_mask = grid['fluid_mask']
        np.testing.assert_allclose(
            res_turb['pressure'][fluid_mask], res_lam['pressure'][fluid_mask], rtol=1e-3
        )
        np.testing.assert_allclose(
            res_turb['velocity']['vz'][fluid_mask], res_lam['velocity']['vz'][fluid_mask], rtol=1e-3
        )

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


class TestWarmStartedSpdCg:
    """Tests for interior SPD CG solver, warm-starting, fallback, and edge cases."""

    @staticmethod
    def _create_24_cube_channel():
        """Create a 24^3 multi-channel volume (13,824 voxels > default direct_threshold)."""
        n = 24
        vol = np.zeros((n, n, n), dtype=np.uint8)
        for j in range(2, n - 2, 6):
            vol[4:n - 4, j:j + 3, :] = 1
        # Inlet and outlet transverse headers
        vol[4:n - 4, 2:n - 2, :3] = 1
        vol[4:n - 4, 2:n - 2, n - 3:] = 1
        return vol

    @pytest.mark.parametrize("friction_model", ["laminar_darcy", "turbulent_dw"])
    def test_spd_cg_matches_spsolve_on_24_cube(self, friction_model):
        """SPD CG matches direct spsolve within 1e-5 relative pressure and flow-rate error on 24^3 grids."""
        vol = self._create_24_cube_channel()
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=5000.0,
            friction_model=friction_model,
        )

        res_direct = solver.run_flow_simulation(
            grid, bc, solver_params={'direct_threshold': 10**9}
        )
        res_cg = solver.run_flow_simulation(
            grid, bc, solver_params={'direct_threshold': 1000}
        )

        assert res_direct['converged'] is True
        assert res_cg['converged'] is True
        # Confirm CG path actually ran multiple inner iterations rather than direct spsolve
        assert res_cg['iterations'] > res_direct['iterations']

        fluid_mask = grid['fluid_mask']
        p_direct = res_direct['pressure'][fluid_mask]
        p_cg = res_cg['pressure'][fluid_mask]
        p_rel = np.linalg.norm(p_cg - p_direct) / np.linalg.norm(p_direct)
        assert p_rel < 1e-5

        q_direct = res_direct['pumping_power_scaling']['scaled_flow_rate_m3_s']
        q_cg = res_cg['pumping_power_scaling']['scaled_flow_rate_m3_s']
        q_rel = abs(q_cg - q_direct) / abs(q_direct)
        assert q_rel < 1e-5

    @pytest.mark.parametrize("mode", ["fixed_pressure_drop", "equal_pumping_power"])
    def test_warm_start_reduces_inner_iterations(self, monkeypatch, mode):
        """Warm-started outer turbulent loops use fewer inner CG iterations than cold starts."""
        vol = self._create_24_cube_channel()
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        if mode == "equal_pumping_power":
            bc = boundary_conditions.get_equal_pumping_power_boundary_conditions(
                target_pumping_power_w=0.25,
                friction_model="turbulent_dw",
            )
        else:
            bc = boundary_conditions.get_matched_boundary_conditions(
                reference_pressure_drop_pa=5000.0,
                friction_model="turbulent_dw",
            )

        res_warm = solver.run_flow_simulation(grid, bc)
        assert res_warm['converged'] is True
        assert res_warm['outer_iterations'] > 1

        orig_solve = solver.solve_pressure_field

        def _cold_solve(*args, **kwargs):
            kwargs['x0_pressure'] = None
            return orig_solve(*args, **kwargs)

        monkeypatch.setattr(solver, "solve_pressure_field", _cold_solve)
        res_cold = solver.run_flow_simulation(grid, bc)
        assert res_cold['converged'] is True

        assert res_warm['iterations'] < res_cold['iterations']
        fluid_mask = grid['fluid_mask']
        np.testing.assert_allclose(
            res_warm['pressure'][fluid_mask], res_cold['pressure'][fluid_mask], rtol=1e-4
        )

    @pytest.mark.parametrize("failure_mode", ["nonzero_info", "nonfinite"])
    def test_cg_failure_falls_back_to_spsolve_with_exact_dirichlet(self, monkeypatch, failure_mode):
        """When CG returns info != 0 or non-finite values, solve_pressure_field falls back to spsolve."""
        shape = (12, 12, 12)  # 1,728 voxels > default direct_threshold=1000
        vol = np.ones(shape, dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        perm = np.full(shape, 1e-8, dtype=np.float64)

        A, rhs = solver.build_pressure_poisson_operator(
            grid['fluid_mask'], perm, grid['voxel_size_mm'], inlet_mask, outlet_mask
        )

        inlet_p = 102325.0
        outlet_p = 101325.0
        ref = solver.solve_pressure_field(
            A, rhs, inlet_mask, outlet_mask, inlet_p, outlet_p, shape, direct_threshold=10**9
        )

        def _failing_cg(A_ii, rhs_i, **kwargs):
            if failure_mode == "nonzero_info":
                return np.zeros_like(rhs_i), 1
            bad = np.full_like(rhs_i, np.nan)
            return bad, 0

        monkeypatch.setattr(solver.splinalg, "cg", _failing_cg)
        res = solver.solve_pressure_field(
            A, rhs, inlet_mask, outlet_mask, inlet_p, outlet_p, shape, direct_threshold=1000
        )

        assert res['converged'] is True
        assert res['iterations'] == 1
        np.testing.assert_allclose(res['pressure'], ref['pressure'], rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(res['pressure'][inlet_mask], inlet_p)
        np.testing.assert_array_equal(res['pressure'][outlet_mask], outlet_p)

    def test_empty_interior_takes_direct_path_without_calling_cg(self, monkeypatch):
        """Grids with nz <= 2 (zero interior voxels) bypass CG even when n_total > direct_threshold."""
        shape = (40, 40, 2)  # 3,200 voxels > 1,000, all voxels are inlet or outlet
        vol = np.ones(shape, dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        perm = np.full(shape, 1e-8, dtype=np.float64)

        A, rhs = solver.build_pressure_poisson_operator(
            grid['fluid_mask'], perm, grid['voxel_size_mm'], inlet_mask, outlet_mask
        )

        def _forbid_cg(*args, **kwargs):
            raise AssertionError("splinalg.cg must not be called when interior is empty")

        monkeypatch.setattr(solver.splinalg, "cg", _forbid_cg)
        inlet_p = 102325.0
        outlet_p = 101325.0
        res = solver.solve_pressure_field(
            A, rhs, inlet_mask, outlet_mask, inlet_p, outlet_p, shape, direct_threshold=1000
        )

        assert res['converged'] is True
        assert res['iterations'] == 1
        np.testing.assert_array_equal(res['pressure'][inlet_mask], inlet_p)
        np.testing.assert_array_equal(res['pressure'][outlet_mask], outlet_p)


class TestReusableCsrInexactCgAndAnderson:
    """Tests for reusable interior CSR updates, inexact CG polish, and Anderson(m=2)."""

    @pytest.mark.parametrize("shape", [(8, 8, 8), (5, 7, 11), (9, 4, 6)])
    def test_reusable_interior_csr_matches_full_operator_on_cubic_and_non_cubic_grids(self, shape):
        """_InteriorPoissonCSR matches build_pressure_poisson_operator + A[interior] to machine precision."""
        rng = np.random.default_rng(42)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        fluid_mask = rng.random(shape) > 0.3
        voxel_size_mm = 0.25
        inlet_p = 106325.0
        outlet_p = 101325.0
        dp = inlet_p - outlet_p

        op = solver._InteriorPoissonCSR(shape, voxel_size_mm, inlet_mask, outlet_mask)

        # Verify multiple in-place updates including zero-permeability entries
        for step in range(3):
            perm = rng.uniform(1e-10, 1e-6, size=shape)
            if step == 2:
                perm[~fluid_mask] = 0.0
            op.update(perm)

            A_ref, rhs_ref = solver.build_pressure_poisson_operator(
                fluid_mask, perm, voxel_size_mm, inlet_mask, outlet_mask
            )
            flat_inlet = inlet_mask.ravel()
            flat_outlet = outlet_mask.ravel()
            interior = ~(flat_inlet | flat_outlet)
            p_bc_full = np.zeros(A_ref.shape[0], dtype=np.float64)
            p_bc_full[flat_inlet] = dp
            p_bc_full[flat_outlet] = 0.0

            A_i_ref = A_ref[interior]
            A_ii_ref = (-A_i_ref[:, interior]).tocsr()
            rhs_i_ref = A_i_ref @ p_bc_full - rhs_ref[interior]

            diff_mat = (op.A_ii - A_ii_ref).toarray()
            np.testing.assert_allclose(diff_mat, 0.0, atol=1e-11, rtol=0.0)
            np.testing.assert_allclose(op.A_ii.toarray(), A_ii_ref.toarray(), rtol=1e-13, atol=1e-13)
            np.testing.assert_allclose(op.diag, A_ii_ref.diagonal(), rtol=1e-13, atol=1e-13)
            np.testing.assert_allclose(dp * op.rhs_unit, rhs_i_ref, rtol=1e-13, atol=1e-13)

    def test_anderson_accelerator_safeguard_fallbacks_and_acceleration(self):
        """_AndersonAccelerator accelerates smooth maps and falls back to damped Picard on safeguards."""
        omega = 0.5

        # 1. Non-finite target falls back to damped Picard without poisoning history
        aa = solver._AndersonAccelerator(m=2)
        x0 = np.array([1.0, 2.0, 3.0])
        g_bad = np.array([1.5, np.nan, 3.5])
        x_next, used = aa.step(x0, g_bad, omega)
        assert used is False
        assert np.isnan(x_next[1])
        assert x_next[0] == pytest.approx(1.25)

        # 2. First finite step has empty difference history -> damped Picard
        aa = solver._AndersonAccelerator(m=2)
        g0 = np.array([0.0, 0.0, 0.0])
        x1, used1 = aa.step(x0, g0, omega)
        assert used1 is False
        np.testing.assert_allclose(x1, x0 + omega * (g0 - x0))

        # 3. Collinear/zero residual difference falls back to Picard
        x2_col, used_col = aa.step(x0, g0, omega)
        assert used_col is False
        np.testing.assert_allclose(x2_col, x0 + omega * (g0 - x0))

        # 4. Excessive extrapolated step size triggers step-size bound fallback to Picard
        aa_bound = solver._AndersonAccelerator(m=2, max_step=0.5, rel_bound=2.0)
        x_a = np.array([0.0, 0.0])
        g_a = np.array([1.0, 1.0])
        aa_bound.step(x_a, g_a, omega)
        # Tiny df relative to dx forces huge gamma -> exceeds max_step / rel_bound
        x_b = np.array([0.5, 0.5])
        g_b = np.array([1.499, 1.499])
        x_fb, used_fb = aa_bound.step(x_b, g_b, omega)
        assert used_fb is False
        np.testing.assert_allclose(x_fb, x_b + omega * (g_b - x_b))

        # 5. Smooth contracting linear fixed-point map uses Anderson acceleration
        aa_ok = solver._AndersonAccelerator(m=2)
        x_cur = np.array([2.0, -3.0, 1.5])
        used_any = False
        for _ in range(5):
            g_cur = 0.4 * x_cur + np.array([1.0, -0.5, 0.25])
            x_cur, used = aa_ok.step(x_cur, g_cur, omega)
            used_any = used_any or used
        assert used_any is True
        x_star = np.array([1.0, -0.5, 0.25]) / 0.6
        np.testing.assert_allclose(x_cur, x_star, rtol=1e-10, atol=1e-10)

    def test_inexact_cg_runs_final_full_tol_polish_on_convergence(self, monkeypatch):
        """Converged multi-iteration turbulent CG solve caps Anderson inexact CG at 1e-6 and polishes at tol."""
        vol = TestWarmStartedSpdCg._create_24_cube_channel()
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=5000.0,
            friction_model='turbulent_dw',
        )

        recorded_rtols = []
        orig_cg = solver.splinalg.cg

        def _spy_cg(*args, **kwargs):
            recorded_rtols.append(float(kwargs.get('rtol', 0.0)))
            return orig_cg(*args, **kwargs)

        monkeypatch.setattr(solver.splinalg, "cg", _spy_cg)
        tol = 1e-8
        res = solver.run_flow_simulation(grid, bc, solver_params={'tol': tol, 'direct_threshold': 1000})

        assert res['converged'] is True
        assert res['outer_iterations'] > 1
        # Intermediate solves used relaxed tolerances (> tol) bounded above by 1e-6 under Anderson
        assert any(r > tol for r in recorded_rtols[:-1])
        assert all(r <= 1e-6 + 1e-15 for r in recorded_rtols)
        # Final solve (either converged step or polish) ran at exact full tol
        assert recorded_rtols[-1] == pytest.approx(tol, rel=0.0, abs=1e-15)

    def test_anderson_accelerator_reset_clears_history_and_restarts(self):
        """_AndersonAccelerator.reset() clears secant history and falls back to Picard on the next step."""
        omega = 0.5
        aa = solver._AndersonAccelerator(m=2)
        target_offset = np.array([1.0, -0.5, 0.25])
        x_cur = np.array([2.0, -3.0, 1.5])

        used_flags = []
        for _ in range(3):
            g_cur = 0.4 * x_cur + target_offset
            x_cur, used = aa.step(x_cur, g_cur, omega)
            used_flags.append(used)

        assert used_flags[0] is False
        assert any(used_flags[1:])
        assert aa._x_prev is not None
        assert aa._f_prev is not None
        assert len(aa._dx_hist) > 0
        assert len(aa._df_hist) > 0

        aa.reset()
        assert aa._x_prev is None
        assert aa._f_prev is None
        assert aa._dx_hist == []
        assert aa._df_hist == []

        # Immediate post-reset step must take damped Picard and rebuild history cleanly
        x_restart = np.array([-1.0, 2.5, -0.5])
        g_restart = 0.4 * x_restart + target_offset
        x_after_reset, used_after_reset = aa.step(x_restart, g_restart, omega)
        assert used_after_reset is False
        np.testing.assert_allclose(
            x_after_reset, x_restart + omega * (g_restart - x_restart)
        )

        # Subsequent steps resume Anderson acceleration and converge to the fixed point
        x_cur = x_after_reset
        used_again = False
        for _ in range(5):
            g_cur = 0.4 * x_cur + target_offset
            x_cur, used = aa.step(x_cur, g_cur, omega)
            used_again = used_again or used
        assert used_again is True
        np.testing.assert_allclose(x_cur, target_offset / 0.6, rtol=1e-10, atol=1e-10)

    @pytest.mark.parametrize(
        "residual_schedule,expected_reset_iter",
        [
            # Rises above best_outer_residual on iter 2 -> immediate reset + Picard + tol tightening
            ([0.5, 0.6, 0.0], 2),
            # Flat plateau for 2 consecutive non-decreasing steps (2x is IEEE-754 exact) -> reset on iter 3
            ([1.0, 1.0, 1.0, 0.0], 3),
        ],
    )
    def test_anderson_stall_reset_tightens_inner_tol_and_takes_picard(
        self, monkeypatch, residual_schedule, expected_reset_iter
    ):
        """Stalling or rising outer_residual resets Anderson, locks inner_tol=tol, and takes Picard."""
        vol = np.ones((12, 12, 12), dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0,
            friction_model='turbulent_dw',
        )

        tol = 1e-8
        omega = 0.5
        k_lam = float(grid['k_fluid_m2'])
        n_fluid = int(np.sum(grid['fluid_mask']))

        # Track k_fluid_vals seen via permeability updates and spy on CG/Anderson calls
        recorded_rtols = []
        reset_iters = []
        step_iters = []
        iter_state = {'k_cur': np.full(n_fluid, k_lam, dtype=np.float64), 'idx': 0}

        orig_cg = solver.splinalg.cg
        orig_reset = solver._AndersonAccelerator.reset
        orig_step = solver._AndersonAccelerator.step

        def _spy_cg(*args, **kwargs):
            recorded_rtols.append(float(kwargs.get('rtol', 0.0)))
            return orig_cg(*args, **kwargs)

        def _spy_reset(self):
            reset_iters.append(iter_state['idx'])
            return orig_reset(self)

        def _spy_step(self, x, g, om):
            step_iters.append(iter_state['idx'])
            x_next, used = orig_step(self, x, g, om)
            iter_state['k_cur'] = np.exp(x_next)
            return x_next, used

        def _fake_k_eff(**kwargs):
            idx = iter_state['idx']
            iter_state['idx'] += 1
            rel_err = residual_schedule[min(idx, len(residual_schedule) - 1)]
            # Return target with exact relative difference rel_err from current k_fluid_vals
            k_cur = iter_state['k_cur']
            k_tgt = k_cur * (1.0 + rel_err)
            if idx + 1 == expected_reset_iter:
                # Mirror damped Picard update that run_flow_simulation will take on stall
                log_k_next = (1.0 - omega) * np.log(k_cur) + omega * np.log(k_tgt)
                iter_state['k_cur'] = np.exp(log_k_next)
            return k_tgt

        monkeypatch.setattr(solver.splinalg, "cg", _spy_cg)
        monkeypatch.setattr(solver._AndersonAccelerator, "reset", _spy_reset)
        monkeypatch.setattr(solver._AndersonAccelerator, "step", _spy_step)
        monkeypatch.setattr(
            mesh_or_grid, "compute_effective_turbulent_permeability", _fake_k_eff
        )

        res = solver.run_flow_simulation(
            grid,
            bc,
            solver_params={'tol': tol, 'omega': omega, 'direct_threshold': 1000, 'max_outer_iter': 10},
        )

        assert res['converged'] is True
        assert reset_iters == [expected_reset_iter]
        # Anderson.step must be skipped on the stalled iteration (damped Picard taken instead)
        assert expected_reset_iter not in step_iters
        # Before stall, inexact CG ran at 1e-6 (> tol); after stall reset, CG tightened to exact tol
        assert recorded_rtols[0] == pytest.approx(1e-6, rel=0.0, abs=1e-15)
        assert recorded_rtols[expected_reset_iter] == pytest.approx(tol, rel=0.0, abs=1e-15)

    @pytest.mark.parametrize("candidate_id,periods,geom_type", [
        ("primitive_p4_t00", 4.0, "tpms_primitive"),
        ("gyroid_p3_t00", 3.0, "tpms_gyroid"),
    ])
    @pytest.mark.parametrize("target_power_w", [0.03, 0.15])
    def test_tpms_turbulent_convergence_within_outer_iteration_budget(
        self, candidate_id, periods, geom_type, target_power_w
    ):
        """Tortuous TPMS geometries on (8, 40, 40) 0.5 mm domain converge reliably in <= 15 outer iterations."""
        x = (np.arange(8) + 0.5) * 0.5
        y = (np.arange(40) + 0.5) * 0.5
        z = (np.arange(40) + 0.5) * 0.5
        xx, yy, zz = np.meshgrid(x, y, z, indexing='ij')
        k = 2.0 * np.pi * periods / 20.0
        if candidate_id == "primitive_p4_t00":
            phi = np.cos(k * xx) + np.cos(k * yy) + np.cos(k * zz)
        else:
            phi = (
                np.sin(k * xx) * np.cos(k * yy)
                + np.sin(k * yy) * np.cos(k * zz)
                + np.sin(k * zz) * np.cos(k * xx)
            )
        vol = (phi > 0.0).astype(np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(
            vol, voxel_size_mm=0.5, geometry_metadata={'type': geom_type}
        )
        bc = boundary_conditions.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=target_power_w,
            friction_model='turbulent_dw',
        )
        res = solver.run_flow_simulation(grid, bc)

        assert res['converged'] is True
        assert res['outer_iterations'] <= 15

    def test_reusable_csr_skipped_for_laminar_small_and_empty_interior(self, monkeypatch):
        """Reusable CSR setup is skipped for laminar_darcy, small grids, and empty-interior grids."""
        def _forbid_csr(*args, **kwargs):
            raise AssertionError("_InteriorPoissonCSR must not be constructed on bypassed paths")

        monkeypatch.setattr(solver, "_InteriorPoissonCSR", _forbid_csr)

        # 1. Single-iteration laminar_darcy on large grid (> direct_threshold)
        vol_big = np.ones((12, 12, 12), dtype=np.uint8)
        grid_big = mesh_or_grid.setup_simulation_grid(vol_big, voxel_size_mm=0.25)
        bc_lam = boundary_conditions.get_matched_boundary_conditions(friction_model='laminar_darcy')
        res_lam = solver.run_flow_simulation(grid_big, bc_lam, solver_params={'direct_threshold': 1000})
        assert res_lam['converged'] is True

        # 2. Small grid (<= direct_threshold) under turbulent_dw
        vol_small = np.ones((6, 6, 6), dtype=np.uint8)
        grid_small = mesh_or_grid.setup_simulation_grid(vol_small, voxel_size_mm=0.5)
        bc_turb = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )
        res_small = solver.run_flow_simulation(grid_small, bc_turb, solver_params={'direct_threshold': 1000})
        assert res_small['converged'] is True

        # 3. Empty interior (nz <= 2) even when n_total > direct_threshold
        vol_thin = np.ones((35, 35, 2), dtype=np.uint8)
        grid_thin = mesh_or_grid.setup_simulation_grid(vol_thin, voxel_size_mm=0.25)
        res_thin = solver.run_flow_simulation(grid_thin, bc_turb, solver_params={'direct_threshold': 1000})
        assert res_thin['converged'] is True

    def test_reusable_csr_cg_failure_falls_back_to_spsolve_with_exact_dirichlet(self, monkeypatch):
        """When CG fails inside _InteriorPoissonCSR.solve, it falls back to spsolve with exact Dirichlet BCs."""
        shape = (12, 12, 12)
        vol = np.ones(shape, dtype=np.uint8)
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)

        res_ref = solver.run_flow_simulation(grid, bc, solver_params={'direct_threshold': 10**9})

        def _failing_cg(A_ii, rhs_i, **kwargs):
            return np.zeros_like(rhs_i), 1

        monkeypatch.setattr(solver.splinalg, "cg", _failing_cg)
        res_fb = solver.run_flow_simulation(grid, bc, solver_params={'direct_threshold': 1000})

        assert res_fb['converged'] is True
        np.testing.assert_allclose(res_fb['pressure'], res_ref['pressure'], rtol=1e-10, atol=1e-10)
        np.testing.assert_array_equal(res_fb['pressure'][faces['inlet_mask']], bc['inlet_pressure_pa'])
        np.testing.assert_array_equal(res_fb['pressure'][faces['outlet_mask']], bc['outlet_pressure_pa'])

    def test_fluid_masked_csr_reduces_dofs_and_nnz_and_enforces_neumann_walls(self):
        """Regression test: fluid_mask restricts _InteriorPoissonCSR to connected interior fluid DOFs."""
        shape = (12, 12, 12)
        vol = np.zeros(shape, dtype=np.uint8)
        # ~50% porosity straight channels connecting inlet (z=0) to outlet (z=-1)
        vol[:, 0:6, :] = 1
        fluid_mask = vol.astype(bool)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        bc_3d = inlet_mask | outlet_mask

        op_full = solver._InteriorPoissonCSR(shape, 0.25, inlet_mask, outlet_mask)
        op_fluid = solver._InteriorPoissonCSR(
            shape, 0.25, inlet_mask, outlet_mask, fluid_mask=fluid_mask
        )

        expected_n_int = int(np.sum(fluid_mask & ~bc_3d))
        assert op_fluid.n_int == expected_n_int
        assert op_fluid.n_int < op_full.n_int
        assert op_fluid.A_ii.nnz < op_full.A_ii.nnz

        # Solid-wall permeability must not affect A_ii, diag, or rhs_unit (zero-flux Neumann)
        perm_a = np.full(shape, 1e-14, dtype=np.float64)
        perm_a[fluid_mask] = 1e-8
        perm_b = np.full(shape, 1e-2, dtype=np.float64)
        perm_b[fluid_mask] = 1e-8

        op_fluid.update(perm_a)
        data_a = op_fluid.A_ii.data.copy()
        diag_a = op_fluid.diag.copy()
        rhs_a = op_fluid.rhs_unit.copy()

        op_fluid.update(perm_b)
        np.testing.assert_array_equal(op_fluid.A_ii.data, data_a)
        np.testing.assert_array_equal(op_fluid.diag, diag_a)
        np.testing.assert_array_equal(op_fluid.rhs_unit, rhs_a)

    def test_fluid_masked_csr_handles_disconnected_fluid_pockets_without_singularity(self):
        """Disconnected fluid pockets are excluded from A_ii, filled with outlet_p, and have zero velocity."""
        shape = (12, 12, 12)
        vol = np.zeros(shape, dtype=np.uint8)
        # Main through-channel connected to inlet and outlet
        vol[2:6, 2:6, :] = 1
        # Isolated trapped fluid pocket disconnected from both inlet (z=0) and outlet (z=11)
        pocket_mask = np.zeros(shape, dtype=bool)
        pocket_mask[8:11, 8:11, 4:8] = True
        vol[pocket_mask] = 1

        fluid_mask = vol.astype(bool)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        bc_3d = inlet_mask | outlet_mask

        op = solver._InteriorPoissonCSR(shape, 0.25, inlet_mask, outlet_mask, fluid_mask=fluid_mask)
        connected_interior = (vol.astype(bool) & ~pocket_mask) & ~bc_3d
        assert op.n_int == int(np.sum(connected_interior))

        perm = np.full(shape, 1e-14, dtype=np.float64)
        perm[fluid_mask] = 1e-8
        op.update(perm)

        inlet_p = 102325.0
        outlet_p = 101325.0
        res_op = op.solve(inlet_p, outlet_p, tol=1e-10, max_iter=2000, x0_pressure=None)
        assert res_op['converged'] is True
        assert np.all(np.isfinite(res_op['pressure']))
        np.testing.assert_array_equal(res_op['pressure'][inlet_mask], inlet_p)
        np.testing.assert_array_equal(res_op['pressure'][outlet_mask], outlet_p)
        np.testing.assert_array_equal(res_op['pressure'][pocket_mask], outlet_p)
        np.testing.assert_array_equal(res_op['pressure'][~fluid_mask & ~bc_3d], outlet_p)

        # End-to-end turbulent_dw run on the same geometry with trapped pocket
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.25)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )
        res = solver.run_flow_simulation(grid, bc, solver_params={'direct_threshold': 1000})
        assert res['converged'] is True
        assert np.all(np.isfinite(res['pressure']))
        np.testing.assert_array_equal(res['pressure'][pocket_mask], bc['outlet_pressure_pa'])
        # Interior of trapped pocket has zero pressure gradient -> zero velocity
        np.testing.assert_allclose(res['velocity']['vx'][pocket_mask], 0.0, atol=1e-12)
        np.testing.assert_allclose(res['velocity']['vy'][pocket_mask], 0.0, atol=1e-12)
        np.testing.assert_allclose(res['velocity']['vz'][pocket_mask], 0.0, atol=1e-12)

    def test_fluid_masked_csr_cg_failure_falls_back_to_compact_spsolve(self, monkeypatch):
        """CG failure inside fluid-masked _InteriorPoissonCSR.solve uses spsolve(self.A_ii, rhs_i) directly."""
        shape = (12, 12, 12)
        vol = np.zeros(shape, dtype=np.uint8)
        vol[2:10, 2:10, :] = 1
        fluid_mask = vol.astype(bool)
        faces = mesh_or_grid.get_inlet_outlet_faces(shape)
        inlet_mask = faces['inlet_mask']
        outlet_mask = faces['outlet_mask']
        bc_3d = inlet_mask | outlet_mask

        perm = np.full(shape, 1e-14, dtype=np.float64)
        perm[fluid_mask] = 1e-8

        op = solver._InteriorPoissonCSR(shape, 0.25, inlet_mask, outlet_mask, fluid_mask=fluid_mask)
        op.update(perm)
        inlet_p = 103325.0
        outlet_p = 101325.0
        ref = op.solve(inlet_p, outlet_p, tol=1e-12, max_iter=2000, x0_pressure=None)

        def _failing_cg(A_ii, rhs_i, **kwargs):
            return np.zeros_like(rhs_i), 1

        def _forbid_full_build(*args, **kwargs):
            raise AssertionError("build_pressure_poisson_operator must not be called on compact fallback")

        monkeypatch.setattr(solver.splinalg, "cg", _failing_cg)
        monkeypatch.setattr(solver, "build_pressure_poisson_operator", _forbid_full_build)

        fb = op.solve(inlet_p, outlet_p, tol=1e-10, max_iter=2000, x0_pressure=None)
        assert fb['converged'] is True
        assert fb['iterations'] == 1
        np.testing.assert_allclose(fb['pressure'], ref['pressure'], rtol=1e-10, atol=1e-10)
        np.testing.assert_array_equal(fb['pressure'][inlet_mask], inlet_p)
        np.testing.assert_array_equal(fb['pressure'][outlet_mask], outlet_p)
        np.testing.assert_array_equal(fb['pressure'][~fluid_mask & ~bc_3d], outlet_p)

    def test_run_flow_simulation_respects_k_solid_override_and_empty_connected_fluid(self, monkeypatch):
        """Explicit k_solid retains full-domain CSR; disconnected-only fluid bypasses CSR."""
        shape = (12, 12, 12)
        vol = np.zeros(shape, dtype=np.uint8)
        vol[2:10, 2:10, :] = 1
        grid = mesh_or_grid.setup_simulation_grid(vol, voxel_size_mm=0.5)
        bc = boundary_conditions.get_matched_boundary_conditions(
            reference_pressure_drop_pa=1000.0, friction_model='turbulent_dw'
        )

        orig_cls = solver._InteriorPoissonCSR
        recorded_fluid_masks = []

        class _SpyCSR(orig_cls):
            def __init__(self, shape, voxel_size_mm, inlet_mask, outlet_mask, fluid_mask=None):
                recorded_fluid_masks.append(fluid_mask)
                super().__init__(shape, voxel_size_mm, inlet_mask, outlet_mask, fluid_mask=fluid_mask)

        monkeypatch.setattr(solver, "_InteriorPoissonCSR", _SpyCSR)

        # Default k_solid=None passes fluid_mask
        res_default = solver.run_flow_simulation(grid, bc, solver_params={'direct_threshold': 1000})
        assert res_default['converged'] is True
        assert len(recorded_fluid_masks) == 1
        assert recorded_fluid_masks[-1] is not None

        # Explicit k_solid override passes fluid_mask=None (full-domain operator)
        res_porous = solver.run_flow_simulation(
            grid, bc, solver_params={'direct_threshold': 1000, 'k_solid': 1e-10}
        )
        assert res_porous['converged'] is True
        assert len(recorded_fluid_masks) == 2
        assert recorded_fluid_masks[-1] is None

        # Disconnected-only fluid (not touching inlet or outlet) bypasses _InteriorPoissonCSR
        vol_disc = np.zeros(shape, dtype=np.uint8)
        vol_disc[4:8, 4:8, 4:8] = 1
        grid_disc = mesh_or_grid.setup_simulation_grid(vol_disc, voxel_size_mm=0.5)
        res_disc = solver.run_flow_simulation(grid_disc, bc, solver_params={'direct_threshold': 1000})
        assert res_disc['converged'] is True
        assert len(recorded_fluid_masks) == 2


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
