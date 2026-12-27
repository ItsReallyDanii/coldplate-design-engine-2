"""
Comprehensive tests for native equal-power scaling, non-TPMS baselines,
serpentine U-turns, and locked shifting-hotspot splits.
"""

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stage3_geometry import channels3d, tpms3d, validate
from stage4_sim import (
    boundary_conditions as s4_bc,
)
from stage4_sim import (
    compare as s4_compare,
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
    compare as s5_compare,
)
from stage5_thermal import (
    coupling as s5_coupling,
)
from stage5_thermal import (
    hotspot_suite,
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

# ---------------------------------------------------------------------------
# 1. Stage 3 Serpentine U-Turns & Continuous Path Verification
# ---------------------------------------------------------------------------


class TestSerpentineUTurns:
    """Verify generate_serpentine_channel_3d carves connected alternating U-turns."""

    @pytest.mark.parametrize("num_passes", [2, 3, 4])
    @pytest.mark.parametrize("resolution", [20, 40])
    def test_non_identical_cross_sections_and_connected_u_turns(
        self, num_passes, resolution
    ):
        vol, meta = channels3d.generate_serpentine_channel_3d(
            params={"channel_width_px": 4, "num_passes": num_passes},
            grid_config={},
            height_mm=2.0,
            resolution=resolution,
        )

        assert vol.shape == (resolution, resolution, resolution)
        assert vol.dtype == np.uint8
        assert meta["type"] == "3d_serpentine_channel"
        assert meta["has_u_turns"] is True
        assert meta["num_u_turns"] == num_passes - 1

        # Cross-sections along flow axis (axis 2) must NOT all be identical
        slices = [vol[:, :, x] for x in range(resolution)]
        unique_slices = []
        for sl in slices:
            if not any(np.array_equal(sl, u) for u in unique_slices):
                unique_slices.append(sl)
        assert len(unique_slices) >= 3, (
            f"Expected distinct cross-sections along flow axis for serpentine "
            f"(num_passes={num_passes}, res={resolution}), got {len(unique_slices)}"
        )

        # Single continuous path connecting inlet (x=0) to outlet (x=-1)
        io_conn = validate.check_inlet_outlet_connectivity(vol)
        assert io_conn["inlet_fluid_voxels"] > 0
        assert io_conn["outlet_fluid_voxels"] > 0
        assert io_conn["inlet_outlet_connected"] is True
        assert io_conn["is_single_continuous_path"] is True
        assert io_conn["num_fluid_components"] == 1

        # Verify alternating U-turns: inlet face should NOT span full y height
        inlet_y_fraction = np.mean(vol[0, :, 0])
        assert inlet_y_fraction < 0.5, (
            f"Inlet should only open into pass 0, got y-fraction={inlet_y_fraction:.2f}"
        )

        # Verify interior wall columns between passes only have fluid at one y-end (U-turn)
        y_mid = resolution // 2
        has_u_turn_slice = False
        for x in range(resolution):
            col = vol[0, :, x]
            # A U-turn slice has fluid at top or bottom, but solid at y_mid
            if np.any(col) and col[y_mid] == 0:
                has_u_turn_slice = True
                break
        assert has_u_turn_slice, (
            "Expected U-turn cross-sections with solid center barrier"
        )

    def test_validate_geometry_rejects_disconnected_serpentine(self):
        """validate_geometry with require_inlet_outlet_connected=True catches breaks."""
        vol, _ = channels3d.generate_serpentine_channel_3d(
            params={"channel_width_px": 3, "num_passes": 3},
            grid_config={},
            resolution=20,
        )
        # Break the serpentine channel in half along axis 2
        broken = vol.copy()
        broken[:, :, 10] = 0

        is_valid, res, errors = validate.validate_geometry(
            broken,
            voxel_size=0.25,
            min_feature_size_mm=0.1,
            require_connected=True,
            require_inlet_outlet_connected=True,
        )
        assert is_valid is False
        assert res["inlet_outlet_connectivity"]["is_single_continuous_path"] is False
        assert any("single continuous fluid path" in e for e in errors)


# ---------------------------------------------------------------------------
# 2. Stage 4 Equal-Pumping-Power Mode & Matched Verification
# ---------------------------------------------------------------------------


class TestEqualPumpingPowerStage4:
    """Verify equal-pumping-power scaling on real Stage 4 diamond candidates."""

    def _load_real_diamond_candidates(self):
        base = Path(__file__).parent.parent / "results" / "stage4_sim_smoke"
        cand_ids = [
            "candidate_01_diamond_2d_s1127",
            "candidate_02_diamond_2d_s1045",
        ]
        loaded = []
        for cid in cand_ids:
            prov_path = base / cid / "provenance.json"
            if not prov_path.exists():
                pytest.skip(f"Missing {prov_path}")
            with open(prov_path) as f:
                prov = json.load(f)
            meta = prov["stage3_source"]["metadata"]
            vol = s5_load.reconstruct_geometry_from_metadata(meta)
            voxel_mm = prov["simulation"]["grid"]["voxel_size_mm"]
            loaded.append((cid, vol, voxel_mm, prov))
        return loaded

    def test_equal_pumping_power_diamond_candidates_match_within_half_percent(self):
        """Running Stage 4 equal-power mode on cand01 & cand02 matches P_pump within 0.5%."""
        candidates = self._load_real_diamond_candidates()
        target_power_w = 1.5
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=target_power_w,
            reference_pressure_drop_pa=1000.0,
            max_pressure_drop_pa=None,
        )

        results = []
        for cid, vol, voxel_mm, stage3_prov in candidates:
            grid = s4_grid.setup_simulation_grid(vol, voxel_size_mm=voxel_mm)
            sim_res = s4_solver.run_flow_simulation(grid, bc)
            assert sim_res["converged"] is True

            scaling = sim_res["pumping_power_scaling"]
            assert scaling["enabled"] is True
            assert scaling["reference_pressure_drop_pa"] == pytest.approx(
                1000.0, rel=1e-6
            )
            assert scaling["scaled_pressure_drop_pa"] != pytest.approx(1000.0, rel=1e-3)

            m = s4_metrics.compute_all_metrics(sim_res, grid, bc)
            pp_w = m["simulated_quantities"]["pumping_power"]["pumping_power_w"]
            assert abs(pp_w - target_power_w) / target_power_w < 0.005

            # Check provenance records both reference dP and scaled dP
            prov_rec = s4_prov.create_provenance_record(
                cid,
                {
                    "provenance": stage3_prov.get("stage3_source", {}).get(
                        "provenance", {}
                    ),
                    "metadata": stage3_prov.get("stage3_source", {}).get(
                        "metadata", {}
                    ),
                },
                sim_res,
                m,
                bc,
                grid,
                {"mode": "test", "bc_mode": "equal_pumping_power"},
            )
            prov_scaling = prov_rec["simulation"]["pumping_power_scaling"]
            assert "reference_pressure_drop_pa" in prov_scaling
            assert "scaled_pressure_drop_pa" in prov_scaling
            assert prov_scaling["scaled_pressure_drop_pa"] == pytest.approx(
                m["simulated_quantities"]["pressure_drop"]["pressure_drop_pa"], rel=1e-9
            )

            results.append(
                {
                    "candidate_id": cid,
                    "grid": grid,
                    "boundary_conditions": bc,
                    "simulation_result": sim_res,
                    "metrics": m,
                }
            )

        matched = s4_compare.verify_matched_conditions(
            results, pumping_power_rel_tol=0.005
        )
        assert matched["matched"] is True
        assert matched["verification"] == "PASS"
        assert matched["pumping_power_max_rel_diff"] < 0.005

    def test_equal_power_scaling_preserves_linear_mass_conservation(self):
        """Scaled pressure field must satisfy A @ p_scaled == rhs_scaled to machine precision."""
        vol, _ = channels3d.generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.4},
            grid_config={},
            resolution=12,
        )
        grid = s4_grid.setup_simulation_grid(vol, voxel_size_mm=0.1)
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.5
        )

        sim_res = s4_solver.run_flow_simulation(grid, bc)
        p_scaled = sim_res["pressure"]
        scaling = sim_res["pumping_power_scaling"]

        # Rebuild exact operator A and scaled Dirichlet RHS
        faces = s4_grid.get_inlet_outlet_faces(grid["shape"])
        perm = s4_grid.compute_permeability_field(grid["fluid_mask"])
        A, rhs = s4_solver.build_pressure_poisson_operator(
            grid["fluid_mask"],
            perm,
            grid["voxel_size_mm"],
            faces["inlet_mask"],
            faces["outlet_mask"],
        )
        rhs_scaled = rhs.copy()
        p_out = bc["outlet_pressure_pa"]
        p_in_scaled = p_out + scaling["scaled_pressure_drop_pa"]
        rhs_scaled[faces["inlet_mask"].ravel()] = p_in_scaled
        rhs_scaled[faces["outlet_mask"].ravel()] = p_out

        residual = np.linalg.norm(A @ p_scaled.ravel() - rhs_scaled)
        assert residual < 1e-6 * np.linalg.norm(rhs_scaled)

    def test_verify_matched_conditions_detects_pumping_power_mismatch(self):
        """verify_matched_conditions fails if pumping_power_w exceeds tolerance."""
        vol, _ = channels3d.generate_straight_channel_3d(
            params={"num_channels": 3, "channel_width_fraction": 0.4},
            grid_config={},
            resolution=10,
        )
        grid = s4_grid.setup_simulation_grid(vol, voxel_size_mm=0.1)
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0
        )
        sim_res = s4_solver.run_flow_simulation(grid, bc)
        m1 = s4_metrics.compute_all_metrics(sim_res, grid, bc)
        m2 = s4_metrics.compute_all_metrics(sim_res, grid, bc)
        # Artificially perturb candidate 2's pumping power by +3% (> 0.5% tolerance)
        m2["simulated_quantities"]["pumping_power"]["pumping_power_w"] *= 1.03

        results = [
            {
                "candidate_id": "c1",
                "grid": grid,
                "boundary_conditions": bc,
                "metrics": m1,
            },
            {
                "candidate_id": "c2",
                "grid": grid,
                "boundary_conditions": bc,
                "metrics": m2,
            },
        ]
        matched = s4_compare.verify_matched_conditions(
            results, pumping_power_rel_tol=0.005
        )
        assert matched["matched"] is False
        assert "pumping_power_w" in matched["mismatches"]

    def test_serpentine_5pass_exceeds_30kpa_cap_flagged_without_clamping(self):
        """A 5-pass serpentine at 1.0 W exceeds 30 kPa, is flagged infeasible, and stays unclamped."""
        vol, _ = channels3d.generate_serpentine_channel_3d(
            params={"channel_width_px": 2, "num_passes": 5},
            grid_config={},
            height_mm=2.0,
            resolution=20,
        )
        grid = s4_grid.setup_simulation_grid(vol, voxel_size_mm=0.1)
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0
        )
        assert bc["max_pressure_drop_pa"] == 30000.0

        sim_res = s4_solver.run_flow_simulation(grid, bc)
        scaling = sim_res["pumping_power_scaling"]

        assert sim_res["converged"] is True
        assert scaling["max_pressure_drop_pa"] == 30000.0
        assert scaling["scaled_pressure_drop_pa"] > 30000.0
        assert scaling["exceeds_max_pressure_drop"] is True
        assert scaling["pressure_cap_feasible"] is False

        # Linear mass conservation remains intact under laminar_darcy (no silent clamping)
        bc_laminar = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0,
            friction_model="laminar_darcy",
        )
        sim_res_lam = s4_solver.run_flow_simulation(grid, bc_laminar)
        scaling_lam = sim_res_lam["pumping_power_scaling"]
        assert scaling_lam["scaled_pressure_drop_pa"] > 30000.0
        assert scaling_lam["exceeds_max_pressure_drop"] is True
        assert scaling_lam["pressure_cap_feasible"] is False

        faces = s4_grid.get_inlet_outlet_faces(grid["shape"])
        perm = s4_grid.compute_permeability_field(
            grid["fluid_mask"], voxel_size_mm=grid["voxel_size_mm"]
        )
        A, rhs = s4_solver.build_pressure_poisson_operator(
            grid["fluid_mask"],
            perm,
            grid["voxel_size_mm"],
            faces["inlet_mask"],
            faces["outlet_mask"],
        )
        rhs_scaled = rhs.copy()
        p_out = bc_laminar["outlet_pressure_pa"]
        rhs_scaled[faces["inlet_mask"].ravel()] = (
            p_out + scaling_lam["scaled_pressure_drop_pa"]
        )
        rhs_scaled[faces["outlet_mask"].ravel()] = p_out
        residual = np.linalg.norm(A @ sim_res_lam["pressure"].ravel() - rhs_scaled)
        assert residual < 1e-5 * np.linalg.norm(rhs_scaled)

        # Downstream verify_matched_pumping_power still sees the true exceeds_dp_max violation
        m_serp = s4_metrics.compute_all_metrics(sim_res, grid, bc)
        pp_check = s4_compare.verify_matched_pumping_power(
            [{"candidate_id": "serp5", "metrics": m_serp}],
            target_pumping_power_w=1.0,
            max_pressure_drop_pa=30000.0,
        )
        assert pp_check["matched"] is False
        assert any("exceeds_dp_max" in v for v in pp_check["violations"])

        # Explicit opt-out with max_pressure_drop_pa=None marks the solve uncapped/feasible
        bc_uncapped = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0,
            max_pressure_drop_pa=None,
        )
        sim_uncapped = s4_solver.run_flow_simulation(grid, bc_uncapped)
        scaling_uncapped = sim_uncapped["pumping_power_scaling"]
        assert scaling_uncapped["max_pressure_drop_pa"] is None
        assert scaling_uncapped["exceeds_max_pressure_drop"] is False
        assert scaling_uncapped["pressure_cap_feasible"] is True
        assert scaling_uncapped["scaled_pressure_drop_pa"] == pytest.approx(
            scaling["scaled_pressure_drop_pa"], rel=1e-9
        )

    def test_verify_matched_conditions_fails_on_pressure_cap_violation_and_mismatch(
        self,
    ):
        """verify_matched_conditions flags exceeds_max_pressure_drop and inconsistent caps."""
        vol_straight, _ = channels3d.generate_straight_channel_3d(
            params={"num_channels": 2, "channel_width_fraction": 0.6},
            grid_config={},
            height_mm=2.0,
            resolution=20,
        )
        vol_serp5, _ = channels3d.generate_serpentine_channel_3d(
            params={"channel_width_px": 2, "num_passes": 5},
            grid_config={},
            height_mm=2.0,
            resolution=20,
        )
        grid_straight = s4_grid.setup_simulation_grid(vol_straight, voxel_size_mm=0.1)
        grid_serp5 = s4_grid.setup_simulation_grid(vol_serp5, voxel_size_mm=0.1)
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0
        )

        sim_straight = s4_solver.run_flow_simulation(grid_straight, bc)
        sim_serp5 = s4_solver.run_flow_simulation(grid_serp5, bc)
        m_straight = s4_metrics.compute_all_metrics(sim_straight, grid_straight, bc)
        m_serp5 = s4_metrics.compute_all_metrics(sim_serp5, grid_serp5, bc)

        assert sim_straight["pumping_power_scaling"]["pressure_cap_feasible"] is True
        assert sim_serp5["pumping_power_scaling"]["exceeds_max_pressure_drop"] is True

        results = [
            {
                "candidate_id": "straight",
                "grid": grid_straight,
                "boundary_conditions": bc,
                "simulation_result": sim_straight,
                "metrics": m_straight,
            },
            {
                "candidate_id": "serp5",
                "grid": grid_serp5,
                "boundary_conditions": bc,
                "simulation_result": sim_serp5,
                "metrics": m_serp5,
            },
        ]
        matched = s4_compare.verify_matched_conditions(
            results, pumping_power_rel_tol=0.005
        )
        assert matched["matched"] is False
        assert matched["verification"] == "FAIL"
        assert matched["mismatches"] == ["exceeds_max_pressure_drop"]
        assert matched["pressure_cap_violations"] == ["serp5"]

        # Mismatched max_pressure_drop_pa caps across candidates
        bc_alt = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=1.0,
            max_pressure_drop_pa=50000.0,
        )
        results_mismatch = [
            {
                "candidate_id": "c1",
                "grid": grid_straight,
                "boundary_conditions": bc,
                "simulation_result": sim_straight,
                "metrics": m_straight,
            },
            {
                "candidate_id": "c2",
                "grid": grid_straight,
                "boundary_conditions": bc_alt,
                "simulation_result": sim_straight,
                "metrics": m_straight,
            },
        ]
        matched_cap = s4_compare.verify_matched_conditions(
            results_mismatch, pumping_power_rel_tol=0.005
        )
        assert matched_cap["matched"] is False
        assert "max_pressure_drop_pa" in matched_cap["mismatches"]


# ---------------------------------------------------------------------------
# 3. Stage 5 Non-TPMS Geometry Reconstruction
# ---------------------------------------------------------------------------


class TestNonTPMSReconstruction:
    """Verify reconstruct_geometry_from_metadata handles all non-TPMS baselines."""

    @pytest.mark.parametrize(
        "generator,params,expected_type",
        [
            (
                channels3d.generate_straight_channel_3d,
                {"num_channels": 3, "channel_width_fraction": 0.35},
                "3d_straight_channel",
            ),
            (
                channels3d.generate_serpentine_channel_3d,
                {"channel_width_px": 4, "num_passes": 3},
                "3d_serpentine_channel",
            ),
            (
                channels3d.generate_pin_fin_3d,
                {"pin_diameter_px": 3, "nx_pins": 3, "ny_pins": 3},
                "3d_pin_fin",
            ),
        ],
    )
    def test_reconstruct_non_tpms_raw_and_promoted(
        self, generator, params, expected_type
    ):
        vol_orig, meta = generator(params, {}, height_mm=2.0, resolution=16)
        assert meta["type"] == expected_type

        # Raw Stage 3 metadata (no stage2_params key)
        vol_raw = s5_load.reconstruct_geometry_from_metadata(meta)
        assert vol_raw.shape == vol_orig.shape
        assert vol_raw.dtype == np.uint8
        assert set(np.unique(vol_raw)).issubset({0, 1})
        assert np.array_equal(vol_raw, vol_orig)

        # Promoted metadata (with stage2_params key)
        promoted_meta = {**meta, "stage2_params": params}
        vol_promoted = s5_load.reconstruct_geometry_from_metadata(promoted_meta)
        assert np.array_equal(vol_promoted, vol_orig)

    @pytest.mark.parametrize(
        "extra_params",
        [
            {"orientation": "vertical", "baseplate_voxels": 0},
            {"orientation": "horizontal", "baseplate_voxels": 0},
            {"orientation": "vertical", "baseplate_voxels": 2},
            {"orientation": "horizontal", "baseplate_voxels": 2},
        ],
    )
    def test_reconstruct_straight_channel_orientation_and_baseplate(self, extra_params):
        """Stage 5 metadata reconstruction round-trips straight-channel orientation and baseplate_voxels."""
        params = {"num_channels": 3, "channel_width_fraction": 0.4, **extra_params}
        vol_orig, meta = channels3d.generate_straight_channel_3d(
            params, {}, height_mm=2.0, resolution=16
        )
        assert meta["orientation"] == extra_params["orientation"]
        assert meta["baseplate_voxels"] == extra_params["baseplate_voxels"]
        assert meta["heated_face_normal_axis"] == 0

        vol_raw = s5_load.reconstruct_geometry_from_metadata(meta)
        assert np.array_equal(vol_raw, vol_orig)

        # Promoted metadata where stage2_params has only legacy keys
        promoted_legacy = {
            **meta,
            "stage2_params": {"num_channels": 3, "channel_width_fraction": 0.4},
        }
        vol_promoted_legacy = s5_load.reconstruct_geometry_from_metadata(
            promoted_legacy
        )
        assert np.array_equal(vol_promoted_legacy, vol_orig)

        # Promoted metadata where stage2_params includes orientation and baseplate_voxels
        promoted_full = {**meta, "stage2_params": params}
        vol_promoted_full = s5_load.reconstruct_geometry_from_metadata(promoted_full)
        assert np.array_equal(vol_promoted_full, vol_orig)

    def test_straight_channel_stage4_hydraulics_invariant_to_orientation(self):
        """Vertical fins and horizontal slabs have identical Stage 4 dP, Q, and porosity on cubic grids."""
        vol_v, _ = channels3d.generate_straight_channel_3d(
            {
                "num_channels": 3,
                "channel_width_fraction": 0.4,
                "orientation": "vertical",
            },
            {},
            resolution=12,
        )
        vol_h, _ = channels3d.generate_straight_channel_3d(
            {
                "num_channels": 3,
                "channel_width_fraction": 0.4,
                "orientation": "horizontal",
            },
            {},
            resolution=12,
        )
        bc = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=0.15
        )

        grid_v = s4_grid.setup_simulation_grid(vol_v, voxel_size_mm=0.25)
        grid_h = s4_grid.setup_simulation_grid(vol_h, voxel_size_mm=0.25)
        assert grid_v["porosity"] == pytest.approx(grid_h["porosity"], rel=1e-12)

        sim_v = s4_solver.run_flow_simulation(grid_v, bc)
        sim_h = s4_solver.run_flow_simulation(grid_h, bc)
        m_v = s4_metrics.compute_all_metrics(sim_v, grid_v, bc)["simulated_quantities"]
        m_h = s4_metrics.compute_all_metrics(sim_h, grid_h, bc)["simulated_quantities"]

        assert m_v["pressure_drop"]["pressure_drop_pa"] == pytest.approx(
            m_h["pressure_drop"]["pressure_drop_pa"], rel=1e-9
        )
        assert m_v["flow_rate"]["flow_rate_lpm"] == pytest.approx(
            m_h["flow_rate"]["flow_rate_lpm"], rel=1e-9
        )


# ---------------------------------------------------------------------------
# 4. Stage 5 2D Heat Flux Maps, Locked Hotspot Suite & All 4 Families
# ---------------------------------------------------------------------------


class TestHotspotSuiteAndStage5FourFamilies:
    """Verify 2D heat flux maps, locked suite splits, and 4-family Stage 5 ranking."""

    def test_2d_heat_flux_uniform_matches_scalar_and_hotspot_shifts_peak(self):
        vol, _ = channels3d.generate_straight_channel_3d(
            params={"num_channels": 2, "channel_width_fraction": 0.4},
            grid_config={},
            resolution=10,
        )
        k_field = s5_coupling.prepare_thermal_conductivity_field(vol, 200.0, 0.6)
        h_field = np.where(vol.astype(bool), 5000.0, 0.0)

        bc_scalar = s5_bc.get_matched_thermal_boundary_conditions(heat_flux_w_m2=1e6)
        bc_2d_uniform = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_map_w_m2=np.full((10, 10), 1e6)
        )

        res_scalar = s5_solver.solve_thermal_field(
            vol, k_field, 0.1, bc_scalar, h_field
        )
        res_2d = s5_solver.solve_thermal_field(
            vol, k_field, 0.1, bc_2d_uniform, h_field
        )
        np.testing.assert_allclose(
            res_scalar["temperature"], res_2d["temperature"], rtol=1e-10
        )

        # Localized hotspot near (y=8, z=8) on heated x_min face (normalized to matched total heat)
        # produces higher peak T than uniform heating
        hotspot_map = np.full((10, 10), 0.2e6)
        hotspot_map[7:10, 7:10] = 8.0e6
        hotspot_map *= 1e6 / float(np.mean(hotspot_map))
        bc_hot = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_map_w_m2=hotspot_map
        )
        res_hot = s5_solver.solve_thermal_field(vol, k_field, 0.1, bc_hot, h_field)
        assert np.max(res_hot["temperature"]) > np.max(res_scalar["temperature"])

        # Peak temperature on heated x_min face should be near the hotspot region
        heated_T = res_hot["temperature"][0, :, :]
        peak_y, peak_z = np.unravel_index(np.argmax(heated_T), heated_T.shape)
        assert peak_y >= 6 and peak_z >= 6

    def test_locked_hotspot_suite_read_only_and_split_isolation(self):
        # Default call hides held_out split during candidate selection
        dev_only = hotspot_suite.get_locked_hotspot_suite((12, 12))
        assert "dev" in dev_only["splits"]
        assert "held_out" not in dev_only["splits"]
        assert hotspot_suite.verify_suite_integrity(dev_only) is True

        full_suite = hotspot_suite.get_locked_hotspot_suite(
            (12, 12), include_held_out=True
        )
        assert "dev" in full_suite["splits"]
        assert "held_out" in full_suite["splits"]

        # Disjoint map IDs between dev and held_out
        dev_ids = set(full_suite["splits"]["dev"].keys())
        held_ids = set(full_suite["splits"]["held_out"].keys())
        assert dev_ids.isdisjoint(held_ids)

        # All held-out arrays must be read-only and normalized to base_heat_flux_w_m2
        for map_id, arr in full_suite["splits"]["held_out"].items():
            assert arr.flags.writeable is False, f"{map_id} must be read-only"
            assert float(np.mean(arr)) == pytest.approx(1e6, rel=1e-6)
            with pytest.raises(ValueError):
                arr[0, 0] = 0.0

        # Tampered hash fails integrity verification
        tampered = dict(full_suite)
        tampered["suite_hash"] = "0" * 64
        assert hotspot_suite.verify_suite_integrity(tampered) is False

    def test_stage5_all_four_families_equal_power_and_hotspot_splits(self):
        """End-to-end Stage 3 -> Stage 4 (equal power) -> Stage 5 (dev & held_out W) across all 4 families."""
        resolution = 12
        voxel_mm = 0.25
        target_power_w = 1.0

        family_specs = [
            (
                "cand_diamond_tpms",
                tpms3d.generate_diamond_3d,
                {"threshold": -0.15, "wavelength_px": 15.5},
            ),
            (
                "cand_straight_channel",
                channels3d.generate_straight_channel_3d,
                {"num_channels": 3, "channel_width_fraction": 0.4},
            ),
            (
                "cand_serpentine_channel",
                channels3d.generate_serpentine_channel_3d,
                {"channel_width_px": 3, "num_passes": 3},
            ),
            (
                "cand_pin_fin",
                channels3d.generate_pin_fin_3d,
                {"pin_diameter_px": 3, "nx_pins": 2, "ny_pins": 2},
            ),
        ]

        bc_s4 = s4_bc.get_equal_pumping_power_boundary_conditions(
            target_pumping_power_w=target_power_w,
            max_pressure_drop_pa=None,
        )
        suite_meta = hotspot_suite.get_suite_metadata(base_heat_flux_w_m2=1e6)
        bc_s5 = s5_bc.get_matched_thermal_boundary_conditions(
            heat_flux_w_m2=1e6,
            heatmap_suite_id=suite_meta["suite_id"],
            heatmap_suite_hash=suite_meta["suite_hash"],
        )

        s4_results = []
        s5_results = []

        for cid, gen_fn, params in family_specs:
            vol, meta = gen_fn(params, {}, height_mm=2.0, resolution=resolution)
            # Confirm Stage 5 reconstruction works without ValueError for all 4 families
            vol_reconstructed = s5_load.reconstruct_geometry_from_metadata(meta)
            assert np.array_equal(vol_reconstructed, vol)

            # Stage 4 equal-pumping-power flow solve
            grid = s4_grid.setup_simulation_grid(
                vol_reconstructed, voxel_size_mm=voxel_mm
            )
            sim_res = s4_solver.run_flow_simulation(grid, bc_s4)
            m4 = s4_metrics.compute_all_metrics(sim_res, grid, bc_s4)
            prov4 = s4_prov.create_provenance_record(
                cid, {"provenance": {}, "metadata": meta}, sim_res, m4, bc_s4, grid, {}
            )

            s4_results.append(
                {
                    "candidate_id": cid,
                    "grid": grid,
                    "boundary_conditions": bc_s4,
                    "simulation_result": sim_res,
                    "metrics": m4,
                }
            )

            # Stage 5 coupled thermal + locked hotspot suite (dev + held_out)
            candidate_s5 = {
                "candidate_id": cid,
                "geometry": vol_reconstructed,
                "pressure": sim_res["pressure"],
                "velocity": sim_res["velocity"],
                "metrics": m4,
                "provenance": prov4,
                "solver_info": {"converged": sim_res["converged"]},
                "grid_info": {
                    "shape": vol_reconstructed.shape,
                    "voxel_size_mm": voxel_mm,
                    "porosity": grid["porosity"],
                },
            }
            thermal_res = s5_coupling.run_coupled_thermal_simulation(
                candidate_s5, bc_s5
            )
            m5 = s5_metrics.compute_all_thermal_metrics(
                thermal_res, candidate_s5, bc_s5
            )
            hs_eval = s5_coupling.run_hotspot_suite_evaluation(
                candidate_s5, bc_s5, splits=("dev", "held_out")
            )
            prov5 = s5_prov.create_stage5_provenance(
                candidate_s5, bc_s5, {}, thermal_res, hotspot_evaluation=hs_eval
            )

            assert hs_eval["splits"]["dev"]["W_c"] > 0
            assert hs_eval["splits"]["held_out"]["W_c"] > 0
            assert hs_eval["splits"]["dev"]["all_converged"] is True
            assert hs_eval["splits"]["held_out"]["all_converged"] is True

            s5_results.append(
                {
                    "candidate_id": cid,
                    "thermal_result": thermal_res,
                    "metrics": m5,
                    "provenance": prov5,
                    "boundary_conditions": bc_s5,
                    "hotspot_evaluation": hs_eval,
                }
            )

        # Stage 4 equal-power check across all 4 families
        s4_matched = s4_compare.verify_matched_conditions(
            s4_results, pumping_power_rel_tol=0.005
        )
        assert s4_matched["matched"] is True

        # Stage 5 comparison & per-split ranking
        comp = s5_compare.compute_comparison_metrics(s5_results)
        assert comp["n_candidates"] == 4
        assert "hotspot_suite" in comp
        assert "dev" in comp["hotspot_suite"]["splits"]
        assert "held_out" in comp["hotspot_suite"]["splits"]
        assert len(comp["hotspot_suite"]["splits"]["dev"]["ranking"]) == 4
        assert len(comp["hotspot_suite"]["splits"]["held_out"]["ranking"]) == 4

        summary_md = s5_compare.generate_comparison_summary(s5_results, comp)
        assert "Split: `dev`" in summary_md
        assert "Split: `held_out`" in summary_md
        assert "W = max_m (T_peak(m) - T_inlet)" in summary_md

    def test_stage5_comparison_fails_closed_on_mismatched_power_or_suite(self):
        """Stage 5 comparison report raises ValueError on mismatched target pumping power or heat map suite."""
        suite_meta = hotspot_suite.get_suite_metadata()
        bc = s5_bc.get_matched_thermal_boundary_conditions(
            heatmap_suite_id=suite_meta["suite_id"],
            heatmap_suite_hash=suite_meta["suite_hash"],
        )

        def _make_result(cid, target_power_w, suite_id, suite_hash, w_dev, w_held):
            return {
                "candidate_id": cid,
                "target_pumping_power_w": target_power_w,
                "boundary_conditions": {
                    **bc,
                    "heatmap_suite_id": suite_id,
                    "heatmap_suite_hash": suite_hash,
                },
                "metrics": {
                    "thermal_simulated_quantities": {
                        "thermal_resistance": {"thermal_resistance_k_w": 1.0},
                        "temperature_statistics": {"T_max_c": 50.0, "T_mean_c": 40.0},
                        "uniformity": {"temperature_spread_c": 10.0},
                    },
                    "flow_simulated_quantities": {
                        "pumping_power": {"pumping_power_w": target_power_w},
                    },
                },
                "hotspot_evaluation": {
                    "suite_id": suite_id,
                    "suite_hash": suite_hash,
                    "locked": True,
                    "splits": {
                        "dev": {
                            "W_c": w_dev,
                            "worst_map_id": "dev_center_hotspot",
                            "T_peak_worst_c": 25.0 + w_dev,
                        },
                        "held_out": {
                            "W_c": w_held,
                            "worst_map_id": "heldout_corner_nw_hotspot",
                            "T_peak_worst_c": 25.0 + w_held,
                        },
                    },
                },
            }

        # Case A: Mismatched target pumping power -> fails closed
        r1 = _make_result(
            "c1", 1.0, suite_meta["suite_id"], suite_meta["suite_hash"], 20.0, 22.0
        )
        r2 = _make_result(
            "c2", 1.5, suite_meta["suite_id"], suite_meta["suite_hash"], 18.0, 19.0
        )
        assert s5_compare.verify_matched_thermal_conditions([r1, r2]) is False
        with pytest.raises(ValueError, match="Target pumping power mismatch"):
            s5_compare.compute_comparison_metrics([r1, r2])

        # Case B: Mismatched heat map suite hash -> fails closed
        r3 = _make_result("c3", 1.0, "other_suite_v2", "deadbeef" * 8, 19.0, 21.0)
        assert s5_compare.verify_matched_thermal_conditions([r1, r3]) is False
        with pytest.raises(ValueError, match="failed closed"):
            s5_compare.compute_comparison_metrics([r1, r3])
        with pytest.raises(ValueError, match="failed closed"):
            s5_compare.generate_comparison_summary([r1, r3], {"n_candidates": 2})
