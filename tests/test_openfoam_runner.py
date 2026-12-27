"""
Unit tests for the body-fitted OpenFOAM v1912+ CHT case generator,
secant pumping-power matching loop, checkMesh fail-fast gate,
chtMultiRegionSimpleFoam log/postProcessing importer, and explicit
cht_gate residual/mass-imbalance mapping.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest

from stage4_cfd import (
    cht_gate,
    openfoam_importer,
    openfoam_protocol,
    openfoam_runner,
)
from stage5_thermal import compare as stage5_compare
from stage5_thermal import load_cases

SAMPLE_CHECKMESH_OK = """
Checking mesh for region fluid
Mesh stats
    points:           45000
    faces:            128000
    internal faces:   110000
    cells:            40000
Checking geometry...
    Min volume = 1.25e-12. Max volume = 4.50e-11.  Total volume = 4.00e-07.  Cell volumes OK.
    Mesh non-orthogonality Max: 28.4 average: 4.1
    Non-orthogonality check OK.
    Max skewness = 0.85 OK.
Mesh OK.
Checking mesh for region solid
Mesh stats
    points:           60000
    faces:            175000
    internal faces:   150000
    cells:            55000
Checking geometry...
    Min volume = 2.10e-12. Max volume = 6.00e-11.  Total volume = 1.20e-06.  Cell volumes OK.
    Mesh non-orthogonality Max: 31.2 average: 5.0
    Non-orthogonality check OK.
    Max skewness = 1.12 OK.
Mesh OK.
"""


SAMPLE_CHT_SOLVER_LOG = """
Time = 1
Solving for fluid region fluid
DILUPBiCGStab:  Solving for Ux, Initial residual = 0.25, Final residual = 0.002, No Iterations 5
DILUPBiCGStab:  Solving for Uy, Initial residual = 0.18, Final residual = 0.001, No Iterations 4
DILUPBiCGStab:  Solving for Uz, Initial residual = 0.12, Final residual = 0.001, No Iterations 4
DILUPBiCGStab:  Solving for h, Initial residual = 0.05, Final residual = 0.0004, No Iterations 3
GAMG:  Solving for p_rgh, Initial residual = 0.40, Final residual = 0.004, No Iterations 6
time step continuity errors : sum local = 1.2e-05, global = 0.08, cumulative = 0.08
Solving for solid region solid
GAMG:  Solving for h, Initial residual = 0.01, Final residual = 0.0001, No Iterations 3

Time = 600
Solving for fluid region fluid
DILUPBiCGStab:  Solving for Ux, Initial residual = 3.2e-06, Final residual = 2.1e-08, No Iterations 2
DILUPBiCGStab:  Solving for Uy, Initial residual = 2.4e-06, Final residual = 1.8e-08, No Iterations 2
DILUPBiCGStab:  Solving for Uz, Initial residual = 1.9e-06, Final residual = 1.1e-08, No Iterations 2
DILUPBiCGStab:  Solving for h, Initial residual = 1.52e-05, Final residual = 9.4e-08, No Iterations 2
GAMG:  Solving for p_rgh, Initial residual = 4.1e-06, Final residual = 3.5e-08, No Iterations 3
time step continuity errors : sum local = 8.5e-07, global = 0.131, cumulative = 1.42
Solving for solid region solid
GAMG:  Solving for h, Initial residual = 4.2e-07, Final residual = 3.1e-09, No Iterations 2
SIMPLE solution converged in 600 iterations
"""


def _write_postprocessing_case(
    case_dir: Path,
    dp_pa: float = 4000.0,
    q_m3_s: float = 3.75e-5,
    t_bottom_max_k: float = 324.15,
    mass_imb_frac: float = 2.6e-6,
    heat_load_w: float = 100.0,
    solver_log: str = SAMPLE_CHT_SOLVER_LOG,
    check_mesh_log: str = SAMPLE_CHECKMESH_OK,
) -> Path:
    """Create a minimal synthetic OpenFOAM postProcessing + log case directory."""
    case_dir.mkdir(parents=True, exist_ok=True)
    m_in = q_m3_s * cht_gate.WATER_RHO_KG_M3
    m_out = m_in * (1.0 - mass_imb_frac)
    t_in = openfoam_protocol.INLET_TEMP_K
    t_out = t_in + heat_load_w / (0.5 * (m_in + m_out) * cht_gate.WATER_CP_J_KG_K)
    p_out = 100000.0
    p_in = p_out + dp_pa

    files = {
        "inletPressure": (
            "# Time areaAverage(p_rgh) areaAverage(T)\n"
            f"600 {p_in:.8f} {t_in:.6f}\n"
        ),
        "inletMassFlow": f"# Time sum(phi)\n600 {-m_in:.10e}\n",
        "outletPressure": f"# Time areaAverage(p_rgh)\n600 {p_out:.8f}\n",
        "outletMassFlow": f"# Time sum(phi)\n600 {m_out:.10e}\n",
        "outletBulkTemp": f"# Time weightedAverage(T)\n600 {t_out:.6f}\n",
        "bottomWallTempMax": f"# Time max(T)\n600 {t_bottom_max_k:.6f}\n",
    }
    for func_name, body in files.items():
        p = case_dir / "postProcessing" / func_name / "0" / "surfaceFieldValue.dat"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")

    (case_dir / f"log.{openfoam_protocol.OPENFOAM_STEADY_SOLVER}").write_text(
        solver_log, encoding="utf-8"
    )
    (case_dir / "log.checkMesh").write_text(check_mesh_log, encoding="utf-8")
    return case_dir


class TestOpenFOAMCaseGenerator:
    """Verify straight-channel blockMesh and TPMS snappyHexMesh case generation."""

    @pytest.mark.parametrize(
        "candidate_id",
        ["straight_ch_10_d50", "straight_ch_12_d50", "straight_ch_20_d50"],
    )
    @pytest.mark.parametrize("grid_level,min_ny", [("coarse", 8), ("fine", 12)])
    def test_straight_channel_case_generation_and_wall_grading(
        self, tmp_path: Path, candidate_id: str, grid_level: str, min_ny: int
    ) -> None:
        case_dir = tmp_path / f"{candidate_id}_{grid_level}"
        meta = openfoam_protocol.generate_openfoam_case(
            case_dir=case_dir,
            candidate_id=candidate_id,
            grid_level=grid_level,
            volumetric_flow_rate_m3_s=2.0e-5,
        )
        assert meta["solver"] == "chtMultiRegionSimpleFoam"
        assert meta["mesh_strategy"] == "wall_graded_blockMesh"
        assert meta["locked_envelope"]["size_mm"] == [20.0, 20.0, 4.0]
        assert meta["locked_envelope"]["k_solid_w_m_k"] == 385.0
        assert meta["locked_envelope"]["total_heat_load_w"] == 100.0
        assert meta["locked_envelope"]["max_pressure_drop_pa"] == 30000.0

        bmd = (case_dir / "system" / "blockMeshDict").read_text(encoding="utf-8")
        assert "fluid" in bmd
        assert "solid" in bmd
        assert "bottomWall" in bmd
        assert f" {min_ny} " in bmd
        assert "simpleGrading (1 ((0.5 0.5 " in bmd

        fluid_schemes = (case_dir / "system" / "fluid" / "fvSchemes").read_text(encoding="utf-8")
        assert "div(phi,U)      bounded Gauss linearUpwind grad(U);" in fluid_schemes
        assert "div(phi,h)      bounded Gauss linearUpwind grad(h);" in fluid_schemes

        fluid_thermo = (case_dir / "constant" / "fluid" / "thermophysicalProperties").read_text(encoding="utf-8")
        assert "997" in fluid_thermo
        assert "4180" in fluid_thermo
        solid_thermo = (case_dir / "constant" / "solid" / "thermophysicalProperties").read_text(encoding="utf-8")
        assert "385" in solid_thermo

        assert (case_dir / "Allrun").exists()

    def test_straight_channel_rejects_under_resolved_channel_width(self) -> None:
        with pytest.raises(ValueError, match="ny_channel must be >= 8"):
            openfoam_protocol.generate_straight_channel_blockmesh_dict(
                "straight_ch_20_d50", grid_level="coarse", mesh_spec={"ny_channel": 4}
            )

    @pytest.mark.parametrize(
        "candidate_id",
        ["primitive_p4_t00", "gyroid_p3_t00", "diamond_p3_t00", "diamond_p4_t00"],
    )
    def test_tpms_stl_and_snappy_hex_mesh_generation(
        self, tmp_path: Path, candidate_id: str
    ) -> None:
        case_dir = tmp_path / f"{candidate_id}_coarse"
        meta = openfoam_protocol.generate_openfoam_case(
            case_dir=case_dir,
            candidate_id=candidate_id,
            grid_level="coarse",
            mesh_spec={"stl_resolution": (24, 24, 12), "bg_cells": (18, 18, 8)},
        )
        assert meta["mesh_strategy"] == "snappyHexMesh_addLayers"
        stl_path = case_dir / "constant" / "triSurface" / "tpms_interface.stl"
        assert stl_path.exists()
        raw = stl_path.read_bytes()
        assert len(raw) > 84
        n_tri = struct.unpack("<I", raw[80:84])[0]
        assert n_tri > 100
        assert len(raw) == 84 + 50 * n_tri

        shm = (case_dir / "system" / "snappyHexMeshDict").read_text(encoding="utf-8")
        assert "castellatedMesh true;" in shm
        assert "snap            true;" in shm
        assert "addLayers       true;" in shm
        assert "nSurfaceLayers" in shm

        fluid_schemes = (case_dir / "system" / "fluid" / "fvSchemes").read_text(encoding="utf-8")
        assert "bounded Gauss linearUpwind grad(U)" in fluid_schemes
        assert "bounded Gauss linearUpwind grad(h)" in fluid_schemes

    def test_unseen_heat_maps_normalize_exactly_to_100w(self) -> None:
        xs = np.linspace(0.0005, 0.0195, 20)
        ys = np.linspace(0.0005, 0.0195, 20)
        xx, yy = np.meshgrid(xs, ys, indexing="ij")
        centers = np.column_stack([xx.ravel(), yy.ravel(), np.zeros(xx.size)])
        areas = np.full(xx.size, 0.001 * 0.001, dtype=np.float64)

        for map_name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES:
            q_flux = openfoam_protocol.compute_patch_unseen_heat_flux(
                map_name=map_name,
                face_centers_m=centers,
                face_areas_m2=areas,
                total_heat_load_w=100.0,
            )
            assert np.all(q_flux > 0.0)
            assert float(np.sum(q_flux * areas)) == pytest.approx(100.0, rel=1e-9)


class TestCheckMeshAndSecantRunner:
    """Verify fail-fast checkMesh quality gate and secant pumping-power matching."""

    def test_check_mesh_parser_accepts_clean_mesh(self) -> None:
        info = openfoam_importer.parse_check_mesh_log(SAMPLE_CHECKMESH_OK)
        assert info["total_cells"] == 95000
        assert info["region_cells"] == {"fluid": 40000, "solid": 55000}
        assert info["max_non_orthogonality"] == pytest.approx(31.2)
        assert info["has_negative_volume"] is False
        assert info["mesh_ok"] is True
        openfoam_runner.verify_check_mesh_result(info)

    def test_check_mesh_fails_fast_on_negative_volume(self) -> None:
        bad_log = SAMPLE_CHECKMESH_OK.replace(
            "Min volume = 1.25e-12.",
            "Min volume = -1.5e-14. Zero or negative cell volume (3 cells).",
        )
        info = openfoam_importer.parse_check_mesh_log(bad_log)
        assert info["has_negative_volume"] is True
        with pytest.raises(openfoam_runner.MeshQualityError, match="negative cell volume"):
            openfoam_runner.verify_check_mesh_result(info)

    def test_check_mesh_fails_fast_on_high_non_orthogonality(self) -> None:
        bad_log = SAMPLE_CHECKMESH_OK.replace(
            "Mesh non-orthogonality Max: 31.2",
            "Mesh non-orthogonality Max: 86.5",
        )
        info = openfoam_importer.parse_check_mesh_log(bad_log)
        with pytest.raises(openfoam_runner.MeshQualityError, match="non-orthogonality"):
            openfoam_runner.verify_check_mesh_result(info, max_non_orthogonality=80.0)

    def test_secant_pumping_power_matches_forchheimer_curve(self) -> None:
        # Nonlinear hydraulic curve: dP = a*Q + b*Q^2
        def eval_fn(q: float) -> tuple[float, float]:
            dp = 1.2e8 * q + 2.5e12 * (q ** 2)
            return dp, q

        res = openfoam_runner.match_pumping_power_secant(
            eval_fn=eval_fn,
            target_pumping_power_w=0.15,
            initial_flow_m3_s=1.0e-5,
            pumping_power_tolerance=0.02,
            max_pressure_drop_pa=30000.0,
        )
        assert res["converged"] is True
        assert res["pumping_power_error_pct"] <= 2.0
        assert res["pressure_drop_pa"] <= 30000.0
        assert res["iterations"] <= 6

    def test_secant_pumping_power_rejects_dp_above_30kpa(self) -> None:
        # Very high resistance -> dP exceeds 30,000 Pa at 0.15 W
        def eval_fn(q: float) -> tuple[float, float]:
            dp = 2.0e10 * q
            return dp, q

        with pytest.raises(openfoam_runner.PumpingPowerInfeasibleError, match="dP_max ceiling"):
            openfoam_runner.match_pumping_power_secant(
                eval_fn=eval_fn,
                target_pumping_power_w=0.15,
                initial_flow_m3_s=2.0e-6,
                max_pressure_drop_pa=30000.0,
            )


class TestOpenFOAMImporterAndGateMapping:
    """Verify log/postProcessing parsing and explicit chtMultiRegionSimpleFoam gate mapping."""

    def test_parse_cht_solver_log_extracts_per_region_residuals(self) -> None:
        parsed = openfoam_importer.parse_cht_solver_log(SAMPLE_CHT_SOLVER_LOG)
        assert parsed["iterations"] == 2
        assert parsed["converged_simple"] is True
        assert parsed["continuity_global_abs"] == pytest.approx(0.131)
        assert parsed["region_residuals"]["fluid"]["h"] == pytest.approx(1.52e-5)
        assert parsed["region_residuals"]["fluid"]["U"] == pytest.approx(3.2e-6)
        assert parsed["region_residuals"]["fluid"]["p_rgh"] == pytest.approx(4.1e-6)
        assert parsed["region_residuals"]["solid"]["h"] == pytest.approx(4.2e-7)

    def test_end_to_end_import_and_evaluate_external_cht_results(self, tmp_path: Path) -> None:
        # Build 6 coarse + 6 fine cases for straight_ch_20_d50 and diamond_p3_t00
        def _build_two_grid(
            cid: str,
            dp_pa: float,
            q_m3_s: float,
            fine_temps: dict[str, float],
            shift_frac: float = 0.015,
            ref_metrics: dict[str, float] | None = None,
            max_wall_y_plus: float | None = None,
        ) -> dict:
            coarse_map = {}
            fine_map = {}
            for m, dt_f in fine_temps.items():
                c_dir = _write_postprocessing_case(
                    tmp_path / f"{cid}_coarse_{m}",
                    dp_pa=dp_pa,
                    q_m3_s=q_m3_s,
                    t_bottom_max_k=openfoam_protocol.INLET_TEMP_K + dt_f * (1.0 + shift_frac),
                )
                f_dir = _write_postprocessing_case(
                    tmp_path / f"{cid}_fine_{m}",
                    dp_pa=dp_pa,
                    q_m3_s=q_m3_s,
                    t_bottom_max_k=openfoam_protocol.INLET_TEMP_K + dt_f,
                )
                coarse_map[m] = openfoam_importer.extract_case_metrics(c_dir)
                fine_map[m] = openfoam_importer.extract_case_metrics(f_dir)

            return openfoam_importer.import_two_grid_openfoam_candidate(
                candidate_id=cid,
                target_pumping_power_w=0.15,
                coarse_map_metrics=coarse_map,
                fine_map_metrics=fine_map,
                coarse_cell_count=72000,
                fine_cell_count=138600,
                reference_metrics=ref_metrics,
                max_wall_y_plus=max_wall_y_plus,
                validate=True,
            )

        base_temps = {
            "unseen_downstream_strip": 14.1,
            "unseen_edge_mid_bot": 26.1,
            "unseen_edge_mid_top": 25.9,
            "unseen_corner_inlet_bot": 24.9,
            "unseen_corner_outlet_top": 27.5,
            "unseen_dual_diagonal": 12.6,
        }
        straight_rec = _build_two_grid(
            "straight_ch_20_d50",
            dp_pa=3700.0,
            q_m3_s=4.05e-5,
            fine_temps=base_temps,
            max_wall_y_plus=0.65,
        )
        assert straight_rec["provenance"]["continuity_metric"] == "global_mass_imbalance"
        assert straight_rec["provenance"]["energy_metric"] == "chtMultiRegionSimpleFoam_per_region"
        assert straight_rec["grid_independence_error_pct"] <= 3.0

        diamond_temps = {k: v + 10.0 for k, v in base_temps.items()}
        diamond_rec = _build_two_grid(
            "diamond_p3_t00",
            dp_pa=4200.0,
            q_m3_s=3.57e-5,
            fine_temps=diamond_temps,
            ref_metrics={
                "pressure_drop_pa": straight_rec["pressure_drop_pa"],
                "flow_rate_m3_s": straight_rec["flow_rate_lpm"] / 60000.0,
                "W_unseen_k": straight_rec["W_unseen_k"],
            },
        )
        assert diamond_rec["grid_independence_error_pct"] <= 3.0

        eval_res = cht_gate.evaluate_external_cht_results(
            [straight_rec, diamond_rec],
            target_pumping_power_w=0.15,
        )
        assert eval_res["evidence_tier"] == stage5_compare.EVIDENCE_TIER_CHT
        assert eval_res["n_candidates_total"] == 2
        assert eval_res["n_surviving_finalists"] == 2
        assert len(eval_res["surviving_finalists"]) == 2

    def test_cht_gate_rejects_unconverged_and_non_ns_simplefoam_records(self, tmp_path: Path) -> None:
        base_temps = {m: 25.0 for m in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES}
        coarse_map = {}
        fine_map = {}
        for m, dt in base_temps.items():
            c_dir = _write_postprocessing_case(
                tmp_path / f"c_{m}", t_bottom_max_k=openfoam_protocol.INLET_TEMP_K + dt * 1.01
            )
            f_dir = _write_postprocessing_case(
                tmp_path / f"f_{m}", t_bottom_max_k=openfoam_protocol.INLET_TEMP_K + dt
            )
            coarse_map[m] = openfoam_importer.extract_case_metrics(c_dir)
            fine_map[m] = openfoam_importer.extract_case_metrics(f_dir)

        rec = openfoam_importer.import_two_grid_openfoam_candidate(
            candidate_id="diamond_p3_t00",
            target_pumping_power_w=0.15,
            coarse_map_metrics=coarse_map,
            fine_map_metrics=fine_map,
            coarse_cell_count=70000,
            fine_cell_count=140000,
            validate=False,
        )

        # 1. Valid record passes even with fluid.h = 1.52e-5 (> 1e-6) because solid.h = 4.2e-7 <= 1e-6
        validated = cht_gate.validate_external_cht_candidate(rec, target_pumping_power_w=0.15)
        assert validated["provenance"]["continuity_metric"] == "global_mass_imbalance"

        # 2. Reject excessive global mass imbalance (> 1e-4)
        bad_mass = dict(rec, provenance=dict(rec["provenance"], global_mass_imbalance=5e-4))
        with pytest.raises(ValueError, match="global_mass_imbalance"):
            cht_gate.validate_external_cht_candidate(bad_mass, target_pumping_power_w=0.15)

        # 3. Reject unconverged solid.h (> 1e-6)
        bad_solid_h = dict(
            rec,
            provenance=dict(
                rec["provenance"],
                region_residuals={"fluid": {"h": 1e-5, "U": 1e-6, "p_rgh": 1e-6}, "solid": {"h": 5e-6}},
            ),
        )
        with pytest.raises(ValueError, match="region_residuals.solid.h"):
            cht_gate.validate_external_cht_candidate(bad_solid_h, target_pumping_power_w=0.15)

        # 4. Reject unconverged fluid.h (> 1e-4)
        bad_fluid_h = dict(
            rec,
            provenance=dict(
                rec["provenance"],
                region_residuals={"fluid": {"h": 5e-4, "U": 1e-6, "p_rgh": 1e-6}, "solid": {"h": 1e-7}},
            ),
        )
        with pytest.raises(ValueError, match="region_residuals.fluid.h"):
            cht_gate.validate_external_cht_candidate(bad_fluid_h, target_pumping_power_w=0.15)

        # 5. Reject grid independence > 3.0%
        bad_grid = dict(rec, provenance=dict(rec["provenance"], grid_independence_error_pct=3.5))
        with pytest.raises(ValueError, match="grid_independence_error_pct"):
            cht_gate.validate_external_cht_candidate(bad_grid, target_pumping_power_w=0.15)

        # 6. Reject non-Navier-Stokes solver name
        bad_solver = dict(rec, provenance=dict(rec["provenance"], solver_name="darcy_chtMultiRegionSimpleFoam"))
        with pytest.raises(ValueError, match="disallowed non-NS solver_name"):
            cht_gate.validate_external_cht_candidate(bad_solver, target_pumping_power_w=0.15)

    def test_all_supported_cht_candidates_have_protocol_feature_resolution_specs(self):
        proto = openfoam_protocol.build_openfoam_cht_protocol(include_high_power_0p50w=True)
        assert proto["candidates"] == list(cht_gate.CHT_FALSIFICATION_CANDIDATES)
        for cid in cht_gate.SUPPORTED_CHT_GEOMETRIES:
            for grid_level in ("coarse", "fine"):
                spec = openfoam_protocol.generate_openfoam_case_spec(
                    cid,
                    0.15,
                    "unseen_downstream_strip",
                    grid_level=grid_level,
                )
                assert spec["candidate_id"] == cid
                assert spec["feature_resolution"]["min_cells_per_feature"] >= openfoam_protocol.MIN_CELLS_PER_FEATURE

