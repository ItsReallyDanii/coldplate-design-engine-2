"""
Automated OpenFOAM v1912+ ``chtMultiRegionSimpleFoam`` runner with:
- Fast-fail ``checkMesh`` mesh-quality gate (non-orthogonality and negative volumes)
- Log-space secant pumping-power matching loop (``|dP * Q - P_target| / P_target <= 2%``
  and ``dP <= 30000 Pa``)
- Two-grid (coarse + fine) six-unseen-heat-map orchestration feeding
  ``openfoam_importer.import_two_grid_openfoam_candidate``.
"""

from __future__ import annotations

import math
import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from stage4_cfd import openfoam_importer, openfoam_protocol
from stage4_sim import compare as stage4_compare
from stage5_thermal import load_cases


class MeshQualityError(RuntimeError):
    """Raised when ``checkMesh`` detects negative volumes, mesh errors, or excessive non-orthogonality."""


class PumpingPowerInfeasibleError(RuntimeError):
    """Raised when target pumping power cannot be matched within dP <= 30000 Pa or max iterations."""


def verify_check_mesh_result(
    mesh_info: Mapping[str, Any],
    max_non_orthogonality: float = openfoam_importer.DEFAULT_MAX_MESH_NON_ORTHOGONALITY,
    max_skewness: float = openfoam_importer.DEFAULT_MAX_MESH_SKEWNESS,
) -> None:
    """Fail fast if parsed ``checkMesh`` output indicates invalid mesh quality."""
    if int(mesh_info.get("total_cells", 0)) <= 0:
        raise MeshQualityError("checkMesh reported zero cells")
    if bool(mesh_info.get("has_negative_volume", False)):
        raise MeshQualityError(
            f"checkMesh detected zero or negative cell volume (min_volume={mesh_info.get('min_volume')})"
        )
    if int(mesh_info.get("failed_checks", 0)) > 0:
        raise MeshQualityError(f"checkMesh failed {mesh_info['failed_checks']} mesh checks")
    if bool(mesh_info.get("severe_non_orthogonality", False)):
        raise MeshQualityError("checkMesh detected severely non-orthogonal faces")
    non_ortho = float(mesh_info.get("max_non_orthogonality", 0.0))
    if non_ortho > float(max_non_orthogonality):
        raise MeshQualityError(
            f"checkMesh max non-orthogonality ({non_ortho:.2f} deg) exceeds limit ({max_non_orthogonality:.2f} deg)"
        )
    skew = float(mesh_info.get("max_skewness", 0.0))
    if skew > float(max_skewness):
        raise MeshQualityError(
            f"checkMesh max skewness ({skew:.2f}) exceeds limit ({max_skewness:.2f})"
        )


def _openfoam_env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    if "FOAM_ETC" not in env and Path("/usr/share/openfoam/etc").is_dir():
        env.setdefault("WM_PROJECT_DIR", "/usr/share/openfoam")
        env["FOAM_ETC"] = "/usr/share/openfoam/etc"
    return env


def _run_cmd(cmd: list[str], cwd: Path, log_path: Path) -> str:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=_openfoam_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    log_path.write_text(proc.stdout, encoding="utf-8")
    if proc.returncode != 0:
        tail = "\n".join(proc.stdout.splitlines()[-30:])
        raise RuntimeError(
            f"Command {' '.join(cmd)} failed with exit code {proc.returncode} in {cwd}.\n{tail}"
        )
    return proc.stdout


def build_and_check_mesh(
    case_dir: str | Path,
    candidate_id: str,
    max_non_orthogonality: float = openfoam_importer.DEFAULT_MAX_MESH_NON_ORTHOGONALITY,
    max_skewness: float = openfoam_importer.DEFAULT_MAX_MESH_SKEWNESS,
) -> dict[str, Any]:
    """
    Build the OpenFOAM mesh (``blockMesh`` for straight channels; ``blockMesh`` +
    ``snappyHexMesh -overwrite`` for TPMS), run ``checkMesh``, split into
    ``fluid`` and ``solid`` regions via ``splitMeshRegions``, and run
    ``checkMesh -allRegions`` with fail-fast quality enforcement.
    """
    root = Path(case_dir)
    is_straight = candidate_id in openfoam_protocol.STRAIGHT_CHANNEL_COUNTS

    _run_cmd(["blockMesh"], root, root / "log.blockMesh")
    if not is_straight:
        _run_cmd(["snappyHexMesh", "-overwrite"], root, root / "log.snappyHexMesh")
        _run_cmd(["topoSet"], root, root / "log.topoSet")

    base_cm = _run_cmd(["checkMesh"], root, root / "log.checkMesh.base")
    verify_check_mesh_result(
        openfoam_importer.parse_check_mesh_log(base_cm),
        max_non_orthogonality=max_non_orthogonality,
        max_skewness=max_skewness,
    )

    _run_cmd(["splitMeshRegions", "-cellZonesOnly", "-overwrite"], root, root / "log.splitMeshRegions")

    fluid_cm = _run_cmd(["checkMesh", "-region", "fluid"], root, root / "log.checkMesh.fluid")
    solid_cm = _run_cmd(["checkMesh", "-region", "solid"], root, root / "log.checkMesh.solid")
    combined_cm = (
        "Checking mesh for region fluid\n"
        + fluid_cm
        + "\nChecking mesh for region solid\n"
        + solid_cm
    )
    (root / "log.checkMesh").write_text(combined_cm, encoding="utf-8")
    mesh_info = openfoam_importer.parse_check_mesh_log(combined_cm)
    verify_check_mesh_result(
        mesh_info,
        max_non_orthogonality=max_non_orthogonality,
        max_skewness=max_skewness,
    )
    return mesh_info


def match_pumping_power_secant(
    eval_fn: Callable[[float], tuple[float, float]],
    target_pumping_power_w: float,
    initial_flow_m3_s: float,
    pumping_power_tolerance: float = stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
    max_pressure_drop_pa: float = stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
    max_iterations: int = 10,
    initial_step_ratio: float = 1.25,
) -> dict[str, Any]:
    """
    Match target pumping power ``P_target = dP * Q`` within
    ``|dP * Q - P_target| / P_target <= pumping_power_tolerance`` (default 2%)
    while enforcing ``dP <= max_pressure_drop_pa`` (default 30,000 Pa).

    Uses damped log-space secant iteration on ``f(log Q) = log(dP * Q) - log(P_target)``
    because hydraulic pumping power scales approximately as a power law ``Q^n``
    (``n ~ 2`` laminar to ``n ~ 2.75-3`` turbulent/Forchheimer).

    ``eval_fn(q_m3_s)`` must return ``(pressure_drop_pa, measured_q_m3_s)``.
    """
    p_target = float(target_pumping_power_w)
    if p_target <= 0.0 or not math.isfinite(p_target):
        raise ValueError(f"target_pumping_power_w must be positive finite, got {target_pumping_power_w}")
    q_curr = float(initial_flow_m3_s)
    if q_curr <= 0.0 or not math.isfinite(q_curr):
        raise ValueError(f"initial_flow_m3_s must be positive finite, got {initial_flow_m3_s}")

    history: list[dict[str, float]] = []
    log_p_target = math.log(p_target)

    q_prev: float | None = None
    f_prev: float | None = None

    for it in range(1, int(max_iterations) + 1):
        dp_pa, q_meas = eval_fn(q_curr)
        dp_pa = float(dp_pa)
        q_meas = float(q_meas)
        if not (math.isfinite(dp_pa) and math.isfinite(q_meas)) or dp_pa <= 0.0 or q_meas <= 0.0:
            raise PumpingPowerInfeasibleError(
                f"Non-positive or non-finite hydraulic response at iteration {it}: dP={dp_pa}, Q={q_meas}"
            )

        p_meas = dp_pa * q_meas
        rel_err = abs(p_meas - p_target) / p_target
        history.append(
            {
                "iteration": float(it),
                "q_cmd_m3_s": q_curr,
                "q_meas_m3_s": q_meas,
                "pressure_drop_pa": dp_pa,
                "pumping_power_w": p_meas,
                "rel_error": rel_err,
            }
        )

        if rel_err <= float(pumping_power_tolerance):
            if dp_pa > float(max_pressure_drop_pa):
                raise PumpingPowerInfeasibleError(
                    f"Matched pumping power {p_meas:.5f} W exceeds dP_max ceiling: "
                    f"dP={dp_pa:.2f} Pa > {max_pressure_drop_pa:.2f} Pa"
                )
            return {
                "converged": True,
                "iterations": it,
                "flow_rate_m3_s": q_meas,
                "flow_rate_lpm": q_meas * 60000.0,
                "pressure_drop_pa": dp_pa,
                "pumping_power_w": p_meas,
                "pumping_power_error_pct": rel_err * 100.0,
                "history": history,
            }

        f_curr = math.log(p_meas) - log_p_target
        log_q_curr = math.log(q_curr)

        if q_prev is None or f_prev is None or abs(f_curr - f_prev) < 1e-12:
            # Power-law predictor assuming P ~ Q^2.2 for first step
            delta_log_q = -f_curr / 2.2
            if abs(delta_log_q) < 1e-3:
                delta_log_q = math.log(initial_step_ratio) * (-1.0 if f_curr > 0 else 1.0)
        else:
            log_q_prev = math.log(q_prev)
            slope = (f_curr - f_prev) / (log_q_curr - log_q_prev)
            if not math.isfinite(slope) or slope <= 0.2:
                slope = 2.2
            delta_log_q = -f_curr / slope

        # Clamp step per iteration to prevent overshoot (factor 0.25x .. 4x)
        delta_log_q = max(-1.386, min(1.386, delta_log_q))
        q_next = math.exp(log_q_curr + delta_log_q)

        q_prev, f_prev = q_curr, f_curr
        q_curr = q_next

    last = history[-1]
    raise PumpingPowerInfeasibleError(
        f"Secant pumping-power loop did not converge within {max_iterations} iterations "
        f"(last P={last['pumping_power_w']:.5f} W vs target {p_target:.5f} W, "
        f"dP={last['pressure_drop_pa']:.1f} Pa, err={last['rel_error']*100:.2f}%)"
    )


def _run_cht_solver(case_dir: Path) -> str:
    """
    Run ``chtMultiRegionSimpleFoam`` in ``case_dir``. If the host OpenFOAM build
    encounters the known ``IOstream "sha1"`` bug in ``libfieldFunctionObjects.so``,
    automatically retry with ``-noFunctionObjects`` (metrics are then extracted
    directly from the ASCII OpenFOAM boundary fields).
    """
    log_path = case_dir / f"log.{openfoam_protocol.OPENFOAM_STEADY_SOLVER}"
    proc = subprocess.run(
        [openfoam_protocol.OPENFOAM_STEADY_SOLVER],
        cwd=str(case_dir),
        env=_openfoam_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        log_path.write_text(proc.stdout, encoding="utf-8")
        return proc.stdout
    if 'error in IOstream "sha1"' in proc.stdout:
        return _run_cmd(
            [openfoam_protocol.OPENFOAM_STEADY_SOLVER, "-noFunctionObjects"],
            case_dir,
            log_path,
        )
    log_path.write_text(proc.stdout, encoding="utf-8")
    tail = "\n".join(proc.stdout.splitlines()[-30:])
    raise RuntimeError(
        f"Command {openfoam_protocol.OPENFOAM_STEADY_SOLVER} failed with exit code "
        f"{proc.returncode} in {case_dir}.\n{tail}"
    )


def _clean_time_dirs(case_dir: Path) -> None:
    """Remove post-0 time directories and postProcessing before a fresh solve."""
    for child in case_dir.iterdir():
        if child.is_dir() and child.name not in ("0", "constant", "system"):
            if child.name == "postProcessing":
                shutil.rmtree(child)
            else:
                try:
                    if float(child.name) > 0.0:
                        shutil.rmtree(child)
                except ValueError:
                    pass


def _latest_time_dir(case_dir: Path) -> str:
    times: list[tuple[float, str]] = []
    for child in case_dir.iterdir():
        if child.is_dir():
            try:
                times.append((float(child.name), child.name))
            except ValueError:
                pass
    if not times:
        return "0"
    times.sort(key=lambda t: t[0])
    return times[-1][1]


def _scale_openfoam_scalar_field(
    src_path: Path,
    dst_path: Path,
    mult: float,
    offset: float,
    new_obj: str,
    new_dims: str,
) -> None:
    """Scale an ASCII OpenFOAM volScalarField or surfaceScalarField (val * mult + offset)."""
    import re

    import numpy as np

    txt = src_path.read_text(encoding="utf-8")
    txt = re.sub(r"object\s+\S+;", f"object      {new_obj};", txt)
    txt = re.sub(r"dimensions\s+\[[^\]]+\];", f"dimensions      {new_dims};", txt)

    def _repl_list(m: Any) -> str:
        n = m.group(1)
        vals = np.fromstring(m.group(2), sep=" ", dtype=np.float64) * float(mult) + float(offset)
        return f"nonuniform List<scalar>\n{n}\n(\n" + "\n".join(f"{v:.10g}" for v in vals) + "\n)"

    txt = re.sub(r"nonuniform\s+List<scalar>\s*(\d+)\s*\((.*?)\)", _repl_list, txt, flags=re.DOTALL)

    def _repl_uni(m: Any) -> str:
        v = float(m.group(1)) * float(mult) + float(offset)
        return f"uniform {v:.10g}"

    txt = re.sub(r"\buniform\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", _repl_uni, txt)
    dst_path.write_text(txt, encoding="utf-8")


def _prepare_simplefoam_flow_case(
    cht_case_dir: Path,
    flow_dir: Path,
    volumetric_flow_rate_m3_s: float,
    flow_iters: int,
    n_non_ortho_correctors: int,
    turbulence_model: str = "laminar",
) -> None:
    """Build a single-region ``simpleFoam`` case on the exact ``fluid`` region polyMesh."""
    import re

    from stage4_cfd import cht_gate

    if flow_dir.exists():
        shutil.rmtree(flow_dir)
    for sub in ("0", "constant", "system"):
        (flow_dir / sub).mkdir(parents=True, exist_ok=True)

    shutil.copytree(cht_case_dir / "constant" / "fluid" / "polyMesh", flow_dir / "constant" / "polyMesh")
    # Convert mappedWall -> wall for single-region simpleFoam
    b_path = flow_dir / "constant" / "polyMesh" / "boundary"
    b_txt = b_path.read_text(encoding="utf-8").replace("mappedWall", "wall")
    b_txt = re.sub(r"sampleMode[^;]*;\s*sampleRegion[^;]*;\s*samplePatch[^;]*;", "", b_txt)
    b_path.write_text(b_txt, encoding="utf-8")

    (flow_dir / "0" / "U").write_text(
        openfoam_protocol._fluid_u_field(volumetric_flow_rate_m3_s), encoding="utf-8"
    )
    p_kin = (
        openfoam_protocol._fluid_p_rgh_field(0.0)
        .replace("object      p_rgh;", "object      p;")
        .replace("[1 -1 -2 0 0 0 0]", "[0 2 -2 0 0 0 0]")
        .replace("fixedFluxPressure", "zeroGradient")
    )
    (flow_dir / "0" / "p").write_text(p_kin, encoding="utf-8")

    nu = cht_gate.WATER_MU_PA_S / cht_gate.WATER_RHO_KG_M3
    (flow_dir / "constant" / "transportProperties").write_text(
        openfoam_protocol._foam_header("dictionary", "transportProperties", "constant")
        + f"transportModel  Newtonian;\nnu              [0 2 -1 0 0 0 0] {nu:.10g};\n",
        encoding="utf-8",
    )
    (flow_dir / "constant" / "turbulenceProperties").write_text(
        openfoam_protocol._fluid_turbulence_dict(turbulence_model), encoding="utf-8"
    )
    (flow_dir / "system" / "controlDict").write_text(
        openfoam_protocol._foam_header("dictionary", "controlDict", "system")
        + "application     simpleFoam;\n"
        + "startFrom       startTime;\n"
        + "startTime       0;\n"
        + "stopAt          endTime;\n"
        + f"endTime         {int(flow_iters)};\n"
        + "deltaT          1;\n"
        + "writeControl    timeStep;\n"
        + f"writeInterval   {int(flow_iters)};\n"
        + "purgeWrite      2;\n"
        + "writeFormat     ascii;\n"
        + "writePrecision  8;\n"
        + "writeCompression off;\n"
        + "timeFormat      general;\n"
        + "timePrecision   6;\n"
        + "runTimeModifiable yes;\n",
        encoding="utf-8",
    )
    (flow_dir / "system" / "fvSchemes").write_text(
        openfoam_protocol._fluid_fv_schemes_dict().replace(
            "div(((rho*nuEff)*dev2(T(grad(U)))))",
            "div((nuEff*dev2(T(grad(U)))))",
        ),
        encoding="utf-8",
    )
    (flow_dir / "system" / "fvSolution").write_text(
        openfoam_protocol._fluid_fv_solution_dict(n_non_ortho_correctors=n_non_ortho_correctors).replace(
            "p_rgh", "p"
        ),
        encoding="utf-8",
    )


def _extract_simplefoam_dp_q(flow_dir: Path) -> tuple[float, float]:
    """Read exact area-averaged pressure drop (Pa) and volumetric flow rate (m^3/s) from simpleFoam."""
    import numpy as np

    from stage4_cfd import cht_gate

    t_dir = openfoam_importer._latest_time_dir(flow_dir)
    pm_dir = flow_dir / "constant" / "polyMesh"
    _, in_areas = openfoam_protocol.read_polymesh_patch_faces(pm_dir, "inlet")
    _, out_areas = openfoam_protocol.read_polymesh_patch_faces(pm_dir, "outlet")

    # Read patch kinematic p and volumetric phi directly from single-region layout
    def _read_single_patch(field_name: str, patch_name: str) -> Any:
        import re

        b_txt = (pm_dir / "boundary").read_text(encoding="utf-8")
        n_f, s_f = openfoam_protocol._parse_openfoam_boundary_patch(b_txt, patch_name)
        f_txt = (t_dir / field_name).read_text(encoding="utf-8")
        bf_m = re.search(r"\bboundaryField\s*\{", f_txt)
        bf_txt = f_txt[bf_m.end():]
        pm = re.search(rf"\b{re.escape(patch_name)}\s*\{{([^}}]*)\}}", bf_txt, re.MULTILINE | re.DOTALL)
        block = pm.group(1)
        vm = re.search(r"\bvalue\s+(.*?);", block, re.DOTALL)
        if vm:
            return openfoam_importer._parse_openfoam_scalar_list(vm.group(1), n_expected=n_f)
        if_m = re.search(r"\binternalField\s+(.*?);", f_txt[: bf_m.start()], re.DOTALL)
        iv = openfoam_importer._parse_openfoam_scalar_list(if_m.group(1))
        if iv.size == 1:
            return np.full(n_f, float(iv[0]), dtype=np.float64)
        owner = openfoam_importer._read_polymesh_owner(pm_dir)
        return iv[owner[s_f : s_f + n_f]]

    p_in = float(np.sum(_read_single_patch("p", "inlet") * in_areas) / np.sum(in_areas))
    p_out = float(np.sum(_read_single_patch("p", "outlet") * out_areas) / np.sum(out_areas))
    dp_pa = (p_in - p_out) * cht_gate.WATER_RHO_KG_M3

    phi_in = abs(float(np.sum(_read_single_patch("phi", "inlet"))))
    phi_out = abs(float(np.sum(_read_single_patch("phi", "outlet"))))
    q_m3_s = 0.5 * (phi_in + phi_out)
    return dp_pa, q_m3_s


def run_openfoam_grid_level(
    work_dir: str | Path,
    candidate_id: str,
    grid_level: str,
    target_pumping_power_w: float,
    initial_flow_m3_s: float = 1.5e-5,
    flow_iters: int = 300,
    thermal_iters: int = 600,
    turbulence_model: str = "laminar",
    mesh_spec: dict[str, Any] | None = None,
    max_non_orthogonality: float = openfoam_importer.DEFAULT_MAX_MESH_NON_ORTHOGONALITY,
    max_workers: int = 1,
) -> dict[str, Any]:
    """
    Generate mesh, run ``checkMesh`` gate, match pumping power via secant loop
    on the exact 3D fluid mesh (``simpleFoam`` with ``bounded Gauss linearUpwind``),
    and solve all six locked unseen shifting heat maps with coupled
    ``chtMultiRegionSimpleFoam`` (``bounded Gauss linearUpwind`` enthalpy +
    ``turbulentTemperatureCoupledBaffleMixed``).
    """
    from concurrent.futures import ThreadPoolExecutor

    from stage4_cfd import cht_gate

    base_dir = Path(work_dir) / f"{candidate_id}_{grid_level}"
    if base_dir.exists():
        shutil.rmtree(base_dir)

    openfoam_protocol.generate_openfoam_case(
        case_dir=base_dir,
        candidate_id=candidate_id,
        grid_level=grid_level,
        volumetric_flow_rate_m3_s=initial_flow_m3_s,
        end_time=thermal_iters,
        write_interval=thermal_iters,
        turbulence_model=turbulence_model,
        mesh_spec=mesh_spec,
    )
    mesh_info = build_and_check_mesh(
        base_dir,
        candidate_id=candidate_id,
        max_non_orthogonality=max_non_orthogonality,
    )

    is_straight = candidate_id in openfoam_protocol.STRAIGHT_CHANNEL_COUNTS
    n_non_ortho = 0 if is_straight else 1

    flow_dir = Path(work_dir) / f"{candidate_id}_{grid_level}_flow"
    _prepare_simplefoam_flow_case(
        cht_case_dir=base_dir,
        flow_dir=flow_dir,
        volumetric_flow_rate_m3_s=initial_flow_m3_s,
        flow_iters=flow_iters,
        n_non_ortho_correctors=n_non_ortho,
        turbulence_model=turbulence_model,
    )

    def _eval_flow(q_m3_s: float) -> tuple[float, float]:
        _clean_time_dirs(flow_dir)
        (flow_dir / "0" / "U").write_text(
            openfoam_protocol._fluid_u_field(q_m3_s), encoding="utf-8"
        )
        _run_cmd(["simpleFoam"], flow_dir, flow_dir / "log.simpleFoam")
        return _extract_simplefoam_dp_q(flow_dir)

    secant_res = match_pumping_power_secant(
        eval_fn=_eval_flow,
        target_pumping_power_w=target_pumping_power_w,
        initial_flow_m3_s=initial_flow_m3_s,
        pumping_power_tolerance=0.005,
    )

    # Map converged 3D Navier-Stokes flow field (U, p_rgh, p, phi) into base_dir/0/fluid
    flow_latest = openfoam_importer._latest_time_dir(flow_dir)
    shutil.copy2(flow_latest / "U", base_dir / "0" / "fluid" / "U")
    shutil.copy2(flow_dir / "log.simpleFoam", base_dir / "log.simpleFoam")
    _scale_openfoam_scalar_field(
        flow_latest / "p",
        base_dir / "0" / "fluid" / "p_rgh",
        mult=cht_gate.WATER_RHO_KG_M3,
        offset=1e5,
        new_obj="p_rgh",
        new_dims="[1 -1 -2 0 0 0 0]",
    )
    _scale_openfoam_scalar_field(
        flow_latest / "p",
        base_dir / "0" / "fluid" / "p",
        mult=cht_gate.WATER_RHO_KG_M3,
        offset=1e5,
        new_obj="p",
        new_dims="[1 -1 -2 0 0 0 0]",
    )
    _scale_openfoam_scalar_field(
        flow_latest / "phi",
        base_dir / "0" / "fluid" / "phi",
        mult=cht_gate.WATER_RHO_KG_M3,
        offset=0.0,
        new_obj="phi",
        new_dims="[1 0 -1 0 0 0 0]",
    )

    def _solve_unseen_map(map_name: str) -> tuple[str, dict[str, Any]]:
        map_dir = Path(work_dir) / f"{candidate_id}_{grid_level}_{map_name}"
        if map_dir.exists():
            shutil.rmtree(map_dir)
        shutil.copytree(base_dir, map_dir)

        _clean_time_dirs(map_dir)
        openfoam_protocol.apply_unseen_heat_map_to_case(map_dir, map_name=map_name, time_dir="0")

        # Coupled CHT enthalpy solve on the converged constant-property 3D NS flow field
        (map_dir / "system" / "fluid" / "fvSolution").write_text(
            openfoam_protocol._fluid_fv_solution_dict(
                n_non_ortho_correctors=n_non_ortho,
                frozen_flow=True,
            ),
            encoding="utf-8",
        )
        (map_dir / "system" / "controlDict").write_text(
            openfoam_protocol._control_dict(end_time=thermal_iters, write_interval=thermal_iters),
            encoding="utf-8",
        )
        _run_cht_solver(map_dir)
        return map_name, openfoam_importer.extract_case_metrics(map_dir)

    map_metrics: dict[str, dict[str, Any]] = {}
    if max_workers > 1:
        with ThreadPoolExecutor(max_workers=int(max_workers)) as pool:
            for m_name, m_data in pool.map(_solve_unseen_map, load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES):
                map_metrics[m_name] = m_data
    else:
        for map_name in load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES:
            m_name, m_data = _solve_unseen_map(map_name)
            map_metrics[m_name] = m_data

    return {
        "candidate_id": candidate_id,
        "grid_level": grid_level,
        "mesh_info": mesh_info,
        "secant_result": secant_res,
        "map_metrics": map_metrics,
    }


def run_openfoam_candidate_two_grid(
    work_dir: str | Path,
    candidate_id: str,
    target_pumping_power_w: float,
    initial_flow_m3_s: float = 1.5e-5,
    flow_iters: int = 300,
    thermal_iters: int = 600,
    turbulence_model: str = "laminar",
    coarse_mesh_spec: dict[str, Any] | None = None,
    fine_mesh_spec: dict[str, Any] | None = None,
    solver_version: str = "OpenFOAM v1912",
    reference_metrics: Mapping[str, float] | None = None,
    validate: bool = True,
    max_workers: int = 1,
) -> dict[str, Any]:
    """
    Execute coarse and fine OpenFOAM ``chtMultiRegionSimpleFoam`` runs across all
    six unseen shifting heat maps and import the validated candidate record into
    ``cht_gate.validate_external_cht_candidate``.
    """
    coarse_res = run_openfoam_grid_level(
        work_dir=work_dir,
        candidate_id=candidate_id,
        grid_level="coarse",
        target_pumping_power_w=target_pumping_power_w,
        initial_flow_m3_s=initial_flow_m3_s,
        flow_iters=flow_iters,
        thermal_iters=thermal_iters,
        turbulence_model=turbulence_model,
        mesh_spec=coarse_mesh_spec,
        max_workers=max_workers,
    )
    fine_res = run_openfoam_grid_level(
        work_dir=work_dir,
        candidate_id=candidate_id,
        grid_level="fine",
        target_pumping_power_w=target_pumping_power_w,
        initial_flow_m3_s=coarse_res["secant_result"]["flow_rate_m3_s"],
        flow_iters=flow_iters,
        thermal_iters=thermal_iters,
        turbulence_model=turbulence_model,
        mesh_spec=fine_mesh_spec,
        max_workers=max_workers,
    )
    return openfoam_importer.import_two_grid_openfoam_candidate(
        candidate_id=candidate_id,
        target_pumping_power_w=target_pumping_power_w,
        coarse_map_metrics=coarse_res["map_metrics"],
        fine_map_metrics=fine_res["map_metrics"],
        coarse_cell_count=coarse_res["mesh_info"]["total_cells"],
        fine_cell_count=fine_res["mesh_info"]["total_cells"],
        solver_version=solver_version,
        reference_metrics=reference_metrics,
        turbulence_model=turbulence_model,
        validate=validate,
    )
