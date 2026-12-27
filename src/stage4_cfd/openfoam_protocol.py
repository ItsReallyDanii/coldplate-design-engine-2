"""
Reproducible OpenFOAM `chtMultiRegionFoam` 2-regime 3D Navier-Stokes CHT
falsification protocol specification and manifest generator.

Defines the locked physical domain, thermophysical properties, 2-regime
(0.03 W and 0.15 W, plus optional 0.50 W) pumping-power matching protocol,
two-grid mesh-independence criteria, and external JSON ingestion contract
for `stage4_cfd.cht_gate.evaluate_external_cht_results`.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from stage4_cfd import cht_gate
from stage4_sim import compare as stage4_compare
from stage5_thermal import compare as stage5_compare
from stage5_thermal import load_cases

OPENFOAM_SOLVER = "chtMultiRegionFoam"
OPENFOAM_STEADY_SOLVER = "chtMultiRegionSimpleFoam"

# Locked copper and water properties (consistent with cht_gate.py and locked envelope)
COPPER_RHO_KG_M3 = 8960.0
COPPER_CP_J_KG_K = 385.0
WATER_PR = cht_gate.WATER_MU_PA_S * cht_gate.WATER_CP_J_KG_K / cht_gate.WATER_K_W_M_K
INLET_TEMP_K = cht_gate.INLET_TEMP_C + 273.15
BASEPLATE_THICKNESS_M = 0.001  # 1.0 mm bottom copper baseplate
TOP_CAP_THICKNESS_M = 0.001    # 1.0 mm top copper cap

STRAIGHT_CHANNEL_COUNTS: dict[str, int] = {
    "straight_ch_10_d50": 10,
    "straight_ch_12_d50": 12,
    "straight_ch_20_d50": 20,
}

TPMS_CANDIDATES: tuple[str, ...] = (
    "primitive_p4_t00",
    "gyroid_p3_t00",
    "diamond_p3_t00",
    "diamond_p4_t00",
)

# Default wall-graded blockMesh specs for straight channels (>= 8 cells coarse, >= 12 cells fine across channel width)
STRAIGHT_CHANNEL_MESH_SPECS: dict[str, dict[str, Any]] = {
    "coarse": {
        "nx": 24,
        "ny_channel": 8,
        "ny_fin": 2,
        "nz_base": 3,
        "nz_channel": 10,
        "nz_top": 2,
        "wall_grading_y": 2.5,
        "wall_grading_z": 2.5,
    },
    "fine": {
        "nx": 36,
        "ny_channel": 12,
        "ny_fin": 3,
        "nz_base": 4,
        "nz_channel": 14,
        "nz_top": 3,
        "wall_grading_y": 3.0,
        "wall_grading_z": 3.0,
    },
}

# Default background mesh + snappyHexMesh + addLayers specs for TPMS candidates
TPMS_MESH_SPECS: dict[str, dict[str, Any]] = {
    "coarse": {
        "bg_cells": (42, 42, 14),
        "stl_resolution": (96, 96, 32),
        "surface_level": (1, 1),
        "n_surface_layers": 2,
        "expansion_ratio": 1.2,
        "final_layer_thickness": 0.4,
    },
    "fine": {
        "bg_cells": (48, 48, 16),
        "stl_resolution": (96, 96, 32),
        "surface_level": (1, 1),
        "n_surface_layers": 2,
        "expansion_ratio": 1.2,
        "final_layer_thickness": 0.4,
    },
}


def _foam_header(foam_class: str, obj: str, location: str | None = None) -> str:
    loc_line = f'    location    "{location}";\n' if location else ""
    return (
        "/*--------------------------------*- C++ -*----------------------------------*\\\n"
        "| =========                 |                                                 |\n"
        "| \\\\      /  F ield         | OpenFOAM: The Open Source CFD Toolbox           |\n"
        "|  \\\\    /   O peration     | Version:  v1912                                 |\n"
        "|   \\\\  /    A nd           | Website:  www.openfoam.com                      |\n"
        "|    \\\\/     M anipulation  |                                                 |\n"
        "\\*---------------------------------------------------------------------------*/\n"
        "FoamFile\n"
        "{\n"
        "    version     2.0;\n"
        "    format      ascii;\n"
        f"    class       {foam_class};\n"
        f"{loc_line}"
        f"    object      {obj};\n"
        "}\n"
        "// * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * * //\n\n"
    )


def _symmetric_grading_str(ratio: float) -> str:
    r = float(ratio)
    if r <= 1.0:
        return "1"
    inv_r = 1.0 / r
    return f"((0.5 0.5 {r:.6g}) (0.5 0.5 {inv_r:.6g}))"


def generate_straight_channel_blockmesh_dict(
    candidate_id: str,
    grid_level: str = "coarse",
    mesh_spec: dict[str, Any] | None = None,
) -> str:
    """
    Generate a conformal multi-block OpenFOAM ``blockMeshDict`` for straight-channel
    candidates (``straight_ch_10_d50``, ``straight_ch_12_d50``, ``straight_ch_20_d50``)
    with wall-graded cells across each channel width (>= 8 coarse, >= 12 fine) and
    direct ``fluid`` / ``solid`` cellZone assignments for ``splitMeshRegions``.
    """
    if candidate_id not in STRAIGHT_CHANNEL_COUNTS:
        raise ValueError(
            f"'{candidate_id}' is not a straight-channel candidate. "
            f"Expected one of {tuple(STRAIGHT_CHANNEL_COUNTS.keys())}."
        )
    if grid_level not in ("coarse", "fine"):
        raise ValueError(f"grid_level must be 'coarse' or 'fine', got '{grid_level}'")

    spec = dict(STRAIGHT_CHANNEL_MESH_SPECS[grid_level])
    if mesh_spec:
        spec.update(mesh_spec)

    n_channels = STRAIGHT_CHANNEL_COUNTS[candidate_id]
    nx = int(spec["nx"])
    ny_ch = int(spec["ny_channel"])
    ny_fin = int(spec["ny_fin"])
    nz_base = int(spec["nz_base"])
    nz_ch = int(spec["nz_channel"])
    nz_top = int(spec["nz_top"])
    if ny_ch < 8:
        raise ValueError(f"ny_channel must be >= 8 for wall-resolved channels, got {ny_ch}")

    lx = cht_gate.DOMAIN_SIZE_MM[0] / 1000.0
    ly = cht_gate.DOMAIN_SIZE_MM[1] / 1000.0
    lz = cht_gate.DOMAIN_SIZE_MM[2] / 1000.0
    z_coords = [0.0, BASEPLATE_THICKNESS_M, lz - TOP_CAP_THICKNESS_M, lz]

    n_strips = 2 * n_channels
    y_coords = [ly * i / n_strips for i in range(n_strips + 1)]
    x_coords = [0.0, lx]

    # Vertex indexing: vid(ix, iy, iz)
    ny_pts = n_strips + 1
    nz_pts = len(z_coords)

    def vid(ix: int, iy: int, iz: int) -> int:
        return (ix * ny_pts + iy) * nz_pts + iz

    lines = [_foam_header("dictionary", "blockMeshDict", "system")]
    lines.append("scale 1;\n\nvertices\n(\n")
    for ix, xv in enumerate(x_coords):
        for iy, yv in enumerate(y_coords):
            for iz, zv in enumerate(z_coords):
                lines.append(f"    ({xv:.8g} {yv:.8g} {zv:.8g})\n")
    lines.append(");\n\nblocks\n(\n")

    grad_y_ch = _symmetric_grading_str(float(spec["wall_grading_y"]))
    grad_z_ch = _symmetric_grading_str(float(spec["wall_grading_z"]))
    z_counts = [nz_base, nz_ch, nz_top]
    z_grads = ["1", grad_z_ch, "1"]

    for iz in range(3):
        for iy in range(n_strips):
            is_channel_strip = (iy % 2) == 0
            ny_blk = ny_ch if is_channel_strip else ny_fin
            grad_y = grad_y_ch if is_channel_strip else "1"
            zone = "fluid" if (iz == 1 and is_channel_strip) else "solid"
            v0 = vid(0, iy, iz)
            v1 = vid(1, iy, iz)
            v2 = vid(1, iy + 1, iz)
            v3 = vid(0, iy + 1, iz)
            v4 = vid(0, iy, iz + 1)
            v5 = vid(1, iy, iz + 1)
            v6 = vid(1, iy + 1, iz + 1)
            v7 = vid(0, iy + 1, iz + 1)
            lines.append(
                f"    hex ({v0} {v1} {v2} {v3} {v4} {v5} {v6} {v7}) {zone} "
                f"({nx} {ny_blk} {z_counts[iz]}) simpleGrading (1 {grad_y} {z_grads[iz]})\n"
            )
    lines.append(");\n\nedges\n(\n);\n\nboundary\n(\n")

    inlet_faces = []
    outlet_faces = []
    bottom_faces = []
    top_faces = []
    side_faces = []

    for iz in range(3):
        for iy in range(n_strips):
            is_channel_strip = (iy % 2) == 0
            v0 = vid(0, iy, iz)
            v1 = vid(1, iy, iz)
            v2 = vid(1, iy + 1, iz)
            v3 = vid(0, iy + 1, iz)
            v4 = vid(0, iy, iz + 1)
            v5 = vid(1, iy, iz + 1)
            v6 = vid(1, iy + 1, iz + 1)
            v7 = vid(0, iy + 1, iz + 1)

            if iz == 1 and is_channel_strip:
                inlet_faces.append(f"            ({v0} {v4} {v7} {v3})")
                outlet_faces.append(f"            ({v1} {v2} {v6} {v5})")
            else:
                side_faces.append(f"            ({v0} {v4} {v7} {v3})")
                side_faces.append(f"            ({v1} {v2} {v6} {v5})")

            if iz == 0:
                bottom_faces.append(f"            ({v0} {v3} {v2} {v1})")
            if iz == 2:
                top_faces.append(f"            ({v4} {v5} {v6} {v7})")
            if iy == 0:
                side_faces.append(f"            ({v0} {v1} {v5} {v4})")
            if iy == n_strips - 1:
                side_faces.append(f"            ({v3} {v7} {v6} {v2})")

    def _patch_block(name: str, ptype: str, faces: list[str]) -> str:
        joined = "\n".join(faces)
        return f"    {name}\n    {{\n        type {ptype};\n        faces\n        (\n{joined}\n        );\n    }}\n"

    lines.append(_patch_block("inlet", "patch", inlet_faces))
    lines.append(_patch_block("outlet", "patch", outlet_faces))
    lines.append(_patch_block("bottomWall", "wall", bottom_faces))
    lines.append(_patch_block("topWall", "wall", top_faces))
    lines.append(_patch_block("sideWalls", "wall", side_faces))
    lines.append(");\n\nmergePatchPairs\n(\n);\n")
    return "".join(lines)


def _evaluate_tpms_phi(
    candidate_id: str,
    xx_mm: Any,
    yy_mm: Any,
    zz_mm: Any,
) -> Any:
    """Evaluate analytical TPMS level-set field matching cht_gate.build_matched_power_geometry."""
    import numpy as np

    lx, ly, lz = cht_gate.DOMAIN_SIZE_MM
    z_start_mm = BASEPLATE_THICKNESS_M * 1000.0
    z_end_mm = lz - TOP_CAP_THICKNESS_M * 1000.0
    z_span_mm = z_end_mm - z_start_mm

    zz_local = zz_mm - z_start_mm
    kz = 2.0 * np.pi / z_span_mm

    if candidate_id in ("diamond_p3_t00", "diamond_p4_t00"):
        periods = 4.0 if candidate_id == "diamond_p4_t00" else 3.0
        kx = 2.0 * np.pi * periods / lx
        ky = 2.0 * np.pi * periods / ly
        phi = (
            np.sin(kx * xx_mm) * np.sin(ky * yy_mm) * np.sin(kz * zz_local)
            + np.sin(kx * xx_mm) * np.cos(ky * yy_mm) * np.cos(kz * zz_local)
            + np.cos(kx * xx_mm) * np.sin(ky * yy_mm) * np.cos(kz * zz_local)
            + np.cos(kx * xx_mm) * np.cos(ky * yy_mm) * np.sin(kz * zz_local)
        )
    elif candidate_id == "gyroid_p3_t00":
        kx = 2.0 * np.pi * 3.0 / lx
        ky = 2.0 * np.pi * 3.0 / ly
        phi = (
            np.sin(kx * xx_mm) * np.cos(ky * yy_mm)
            + np.sin(ky * yy_mm) * np.cos(kz * zz_local)
            + np.sin(kz * zz_local) * np.cos(kx * xx_mm)
        )
    elif candidate_id == "primitive_p4_t00":
        kx = 2.0 * np.pi * 4.0 / lx
        ky = 2.0 * np.pi * 4.0 / ly
        phi = np.cos(kx * xx_mm) + np.cos(ky * yy_mm) + np.cos(kz * zz_local)
    else:
        raise ValueError(
            f"Unsupported TPMS candidate '{candidate_id}'. Expected one of {TPMS_CANDIDATES}."
        )
    return phi


def generate_tpms_stl(
    candidate_id: str,
    stl_path: str | Path,
    resolution: tuple[int, int, int] = (72, 72, 24),
) -> Path:
    """
    Generate a closed binary STL surface enclosing the TPMS fluid volume
    (``phi > 0`` within ``z in [1 mm, 3 mm]``) for ``snappyHexMesh`` multi-region
    CHT meshing. Coordinates are written in meters.
    """
    import struct

    import numpy as np
    from skimage.measure import marching_cubes

    if candidate_id not in TPMS_CANDIDATES:
        raise ValueError(
            f"Unsupported TPMS candidate '{candidate_id}'. Expected one of {TPMS_CANDIDATES}."
        )

    nx, ny, nz = (int(resolution[0]), int(resolution[1]), int(resolution[2]))
    lx, ly, lz = cht_gate.DOMAIN_SIZE_MM
    z_start_mm = BASEPLATE_THICKNESS_M * 1000.0
    z_end_mm = lz - TOP_CAP_THICKNESS_M * 1000.0

    # Pad slightly in x/y/z so marching_cubes produces a watertight closed manifold
    # that cleanly slices through x=0 (inlet) and x=lx (outlet) of the background mesh.
    pad_xy = 0.6
    pad_z = 0.3
    xs = np.linspace(-pad_xy, lx + pad_xy, nx)
    ys = np.linspace(-pad_xy, ly + pad_xy, ny)
    zs = np.linspace(z_start_mm - pad_z, z_end_mm + pad_z, nz)
    dx = float(xs[1] - xs[0])
    dy = float(ys[1] - ys[0])
    dz = float(zs[1] - zs[0])

    xx, yy, zz = np.meshgrid(xs, ys, zs, indexing="ij")
    phi = _evaluate_tpms_phi(candidate_id, xx, yy, zz)

    # Cap fluid region strictly inside z in [z_start_mm, z_end_mm] and close outer padding
    outside_mask = (
        (zz < z_start_mm)
        | (zz > z_end_mm)
        | (xx < -0.5 * pad_xy)
        | (xx > lx + 0.5 * pad_xy)
        | (yy < -0.5 * pad_xy)
        | (yy > ly + 0.5 * pad_xy)
    )
    phi = np.where(outside_mask, -1.0, phi)

    verts, faces, _normals, _ = marching_cubes(phi, level=0.0, spacing=(dx, dy, dz))
    # Shift to physical origin and convert mm -> m
    verts_m = np.empty_like(verts, dtype=np.float32)
    verts_m[:, 0] = (verts[:, 0] + xs[0]) / 1000.0
    verts_m[:, 1] = (verts[:, 1] + ys[0]) / 1000.0
    verts_m[:, 2] = (verts[:, 2] + zs[0]) / 1000.0

    # Write binary STL (compact & fast for OpenFOAM snappyHexMesh)
    v0 = verts_m[faces[:, 0]]
    v1 = verts_m[faces[:, 1]]
    v2 = verts_m[faces[:, 2]]
    e1 = v1 - v0
    e2 = v2 - v0
    fn = np.cross(e1, e2)
    fn_norm = np.linalg.norm(fn, axis=1, keepdims=True)
    fn = np.where(fn_norm > 1e-20, fn / np.maximum(fn_norm, 1e-20), 0.0).astype(np.float32)

    out_path = Path(stl_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_tri = int(faces.shape[0])
    header = f"TPMS {candidate_id} fluid surface (meters)".encode("ascii")[:80].ljust(80, b"\x00")
    with out_path.open("wb") as fh:
        fh.write(header)
        fh.write(struct.pack("<I", n_tri))
        dtype = np.dtype(
            [
                ("normal", "<f4", (3,)),
                ("v0", "<f4", (3,)),
                ("v1", "<f4", (3,)),
                ("v2", "<f4", (3,)),
                ("attr", "<u2"),
            ]
        )
        buf = np.empty(n_tri, dtype=dtype)
        buf["normal"] = fn
        buf["v0"] = v0
        buf["v1"] = v1
        buf["v2"] = v2
        buf["attr"] = 0
        fh.write(buf.tobytes())
    return out_path


def generate_tpms_background_blockmesh_dict(
    bg_cells: tuple[int, int, int] = (36, 36, 12),
) -> str:
    """Generate the background ``blockMeshDict`` for TPMS ``snappyHexMesh`` cases."""
    lx = cht_gate.DOMAIN_SIZE_MM[0] / 1000.0
    ly = cht_gate.DOMAIN_SIZE_MM[1] / 1000.0
    lz = cht_gate.DOMAIN_SIZE_MM[2] / 1000.0
    nx, ny, nz = (int(bg_cells[0]), int(bg_cells[1]), int(bg_cells[2]))
    return (
        _foam_header("dictionary", "blockMeshDict", "system")
        + "scale 1;\n\n"
        + "vertices\n(\n"
        + f"    (0 0 0)\n    ({lx:.8g} 0 0)\n    ({lx:.8g} {ly:.8g} 0)\n    (0 {ly:.8g} 0)\n"
        + f"    (0 0 {lz:.8g})\n    ({lx:.8g} 0 {lz:.8g})\n    ({lx:.8g} {ly:.8g} {lz:.8g})\n    (0 {ly:.8g} {lz:.8g})\n"
        + ");\n\n"
        + f"blocks\n(\n    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)\n);\n\n"
        + "edges\n(\n);\n\n"
        + "boundary\n(\n"
        + "    inlet\n    {\n        type patch;\n        faces ( (0 4 7 3) );\n    }\n"
        + "    outlet\n    {\n        type patch;\n        faces ( (1 2 6 5) );\n    }\n"
        + "    bottomWall\n    {\n        type wall;\n        faces ( (0 3 2 1) );\n    }\n"
        + "    topWall\n    {\n        type wall;\n        faces ( (4 5 6 7) );\n    }\n"
        + "    sideWalls\n    {\n        type wall;\n        faces\n        (\n"
        + "            (0 1 5 4)\n"
        + "            (3 7 6 2)\n"
        + "        );\n    }\n"
        + ");\n\nmergePatchPairs\n(\n);\n"
    )


def generate_tpms_snappy_hex_mesh_dict(
    stl_filename: str = "tpms_interface.stl",
    surface_level: tuple[int, int] = (1, 1),
    n_surface_layers: int = 2,
    expansion_ratio: float = 1.2,
    final_layer_thickness: float = 0.4,
) -> str:
    """
    Generate ``system/snappyHexMeshDict`` with ``castellatedMesh``, ``snap``,
    and ``addLayers`` enabled for body-fitted TPMS multi-region CHT meshing.
    """
    lvl_min, lvl_max = int(surface_level[0]), int(surface_level[1])
    return (
        _foam_header("dictionary", "snappyHexMeshDict", "system")
        + "castellatedMesh true;\n"
        + "snap            true;\n"
        + "addLayers       true;\n\n"
        + "geometry\n{\n"
        + f"    {stl_filename}\n"
        + "    {\n"
        + "        type triSurfaceMesh;\n"
        + "        name tpms_interface;\n"
        + "    }\n"
        + "};\n\n"
        + "castellatedMeshControls\n{\n"
        + "    maxLocalCells 2000000;\n"
        + "    maxGlobalCells 4000000;\n"
        + "    minRefinementCells 0;\n"
        + "    maxLoadUnbalance 0.10;\n"
        + "    nCellsBetweenLevels 2;\n\n"
        + "    features\n    (\n    );\n\n"
        + "    refinementSurfaces\n    {\n"
        + "        tpms_interface\n        {\n"
        + f"            level ({lvl_min} {lvl_max});\n"
        + "            faceZone tpms_interface;\n"
        + "            cellZone solid;\n"
        + "            cellZoneInside insidePoint;\n"
        + "            insidePoint (0.010 0.010 0.0005);\n"
        + "        }\n"
        + "    }\n\n"
        + "    resolveFeatureAngle 30;\n"
        + "    refinementRegions\n    {\n    }\n\n"
        + "    locationInMesh (0.010 0.010 0.0005);\n"
        + "    allowFreeStandingZoneFaces true;\n"
        + "}\n\n"
        + "snapControls\n{\n"
        + "    nSmoothPatch 3;\n"
        + "    tolerance 2.0;\n"
        + "    nSolveIter 30;\n"
        + "    nRelaxIter 5;\n"
        + "    nFeatureSnapIter 10;\n"
        + "    implicitFeatureSnap true;\n"
        + "    explicitFeatureSnap false;\n"
        + "    multiRegionFeatureSnap true;\n"
        + "}\n\n"
        + "addLayersControls\n{\n"
        + "    relativeSizes true;\n"
        + "    layers\n    {\n"
        + "        tpms_interface\n        {\n"
        + f"            nSurfaceLayers {int(n_surface_layers)};\n"
        + "        }\n"
        + "    }\n"
        + f"    expansionRatio {float(expansion_ratio):.4g};\n"
        + f"    finalLayerThickness {float(final_layer_thickness):.4g};\n"
        + "    minThickness 0.2;\n"
        + "    nGrow 0;\n"
        + "    featureAngle 60;\n"
        + "    nRelaxIter 5;\n"
        + "    nRelaxedIter 0;\n"
        + "    nSmoothSurfaceNormals 1;\n"
        + "    nSmoothNormals 3;\n"
        + "    nSmoothThickness 10;\n"
        + "    maxFaceThicknessRatio 0.5;\n"
        + "    maxThicknessToMedialRatio 0.3;\n"
        + "    minMedialAxisAngle 90;\n"
        + "    nBufferCellsNoExtrude 0;\n"
        + "    nLayerIter 30;\n"
        + "}\n\n"
        + "meshQualityControls\n{\n"
        + "    maxNonOrtho 60;\n"
        + "    maxBoundarySkewness 15;\n"
        + "    maxInternalSkewness 4;\n"
        + "    maxConcave 80;\n"
        + "    minVol 1e-13;\n"
        + "    minTetQuality 1e-15;\n"
        + "    minArea -1;\n"
        + "    minTwist 0.05;\n"
        + "    minDeterminant 0.005;\n"
        + "    minFaceWeight 0.05;\n"
        + "    minVolRatio 0.02;\n"
        + "    minTriangleTwist -1;\n"
        + "    nSmoothScale 4;\n"
        + "    errorReduction 0.75;\n"
        + "    relaxed\n    {\n        maxNonOrtho 65;\n    }\n"
        + "}\n\n"
        + "debug 0;\n"
        + "mergeTolerance 1e-6;\n"
    )


def _fluid_fv_schemes_dict() -> str:
    return (
        _foam_header("dictionary", "fvSchemes", "system/fluid")
        + "ddtSchemes\n{\n    default         steadyState;\n}\n\n"
        + "gradSchemes\n{\n"
        + "    default         Gauss linear;\n"
        + "    grad(U)         cellLimited Gauss linear 1;\n"
        + "    grad(h)         cellLimited Gauss linear 1;\n"
        + "    grad(K)         cellLimited Gauss linear 1;\n"
        + "}\n\n"
        + "divSchemes\n{\n"
        + "    default         none;\n"
        + "    div(phi,U)      bounded Gauss linearUpwind grad(U);\n"
        + "    div(phi,h)      bounded Gauss linearUpwind grad(h);\n"
        + "    div(phi,K)      bounded Gauss upwind;\n"
        + "    div(((rho*nuEff)*dev2(T(grad(U))))) Gauss linear;\n"
        + "}\n\n"
        + "laplacianSchemes\n{\n"
        + "    default         Gauss linear limited corrected 0.5;\n"
        + "}\n\n"
        + "interpolationSchemes\n{\n"
        + "    default         linear;\n"
        + "}\n\n"
        + "snGradSchemes\n{\n"
        + "    default         limited corrected 0.5;\n"
        + "}\n"
    )


def _solid_fv_schemes_dict() -> str:
    return (
        _foam_header("dictionary", "fvSchemes", "system/solid")
        + "ddtSchemes\n{\n    default         steadyState;\n}\n\n"
        + "gradSchemes\n{\n    default         Gauss linear;\n}\n\n"
        + "divSchemes\n{\n    default         none;\n}\n\n"
        + "laplacianSchemes\n{\n    default         Gauss linear limited corrected 0.5;\n}\n\n"
        + "interpolationSchemes\n{\n    default         linear;\n}\n\n"
        + "snGradSchemes\n{\n    default         limited corrected 0.5;\n}\n"
    )


def _fluid_fv_solution_dict(
    n_non_ortho_correctors: int = 1,
    frozen_flow: bool = False,
) -> str:
    frozen_line = "    frozenFlow      true;\n" if frozen_flow else ""
    return (
        _foam_header("dictionary", "fvSolution", "system/fluid")
        + "solvers\n{\n"
        + "    p_rgh\n    {\n"
        + "        solver          GAMG;\n"
        + "        smoother        GaussSeidel;\n"
        + "        tolerance       1e-8;\n"
        + "        relTol          0.01;\n"
        + "    }\n\n"
        + "    \"(U|h)\"\n    {\n"
        + "        solver          PBiCGStab;\n"
        + "        preconditioner  DILU;\n"
        + "        tolerance       1e-9;\n"
        + "        relTol          0.01;\n"
        + "    }\n"
        + "}\n\n"
        + "SIMPLE\n{\n"
        + f"    nNonOrthogonalCorrectors {int(n_non_ortho_correctors)};\n"
        + frozen_line
        + "    residualControl\n    {\n"
        + "        p_rgh           1e-6;\n"
        + "        U               1e-6;\n"
        + "        h               1e-7;\n"
        + "    }\n"
        + "}\n\n"
        + "relaxationFactors\n{\n"
        + "    fields\n    {\n"
        + "        p_rgh           0.3;\n"
        + "    }\n"
        + "    equations\n    {\n"
        + "        U               0.5;\n"
        + "        h               0.7;\n"
        + "    }\n"
        + "}\n"
    )


def _solid_fv_solution_dict(n_non_ortho_correctors: int = 1) -> str:
    return (
        _foam_header("dictionary", "fvSolution", "system/solid")
        + "solvers\n{\n"
        + "    h\n    {\n"
        + "        solver          GAMG;\n"
        + "        smoother        GaussSeidel;\n"
        + "        tolerance       1e-11;\n"
        + "        relTol          0.01;\n"
        + "    }\n"
        + "}\n\n"
        + "SIMPLE\n{\n"
        + f"    nNonOrthogonalCorrectors {int(n_non_ortho_correctors)};\n"
        + "    residualControl\n    {\n"
        + "        h               1e-8;\n"
        + "    }\n"
        + "}\n\n"
        + "relaxationFactors\n{\n"
        + "    equations\n    {\n"
        + "        h               0.99;\n"
        + "    }\n"
        + "}\n"
    )


def _control_dict(end_time: int = 800, write_interval: int = 200) -> str:
    return (
        _foam_header("dictionary", "controlDict", "system")
        + f"application     {OPENFOAM_STEADY_SOLVER};\n"
        + "startFrom       latestTime;\n"
        + "startTime       0;\n"
        + "stopAt          endTime;\n"
        + f"endTime         {int(end_time)};\n"
        + "deltaT          1;\n"
        + "writeControl    timeStep;\n"
        + f"writeInterval   {int(write_interval)};\n"
        + "purgeWrite      2;\n"
        + "writeFormat     ascii;\n"
        + "writePrecision  8;\n"
        + "writeCompression off;\n"
        + "timeFormat      general;\n"
        + "timePrecision   6;\n"
        + "runTimeModifiable yes;\n\n"
        + "functions\n{\n"
        + "    inletPressure\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          fluid;\n"
        + "        regionType      patch;\n"
        + "        name            inlet;\n"
        + "        operation       areaAverage;\n"
        + "        fields          (p_rgh T);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    inletMassFlow\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          fluid;\n"
        + "        regionType      patch;\n"
        + "        name            inlet;\n"
        + "        operation       sum;\n"
        + "        fields          (phi);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    outletPressure\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          fluid;\n"
        + "        regionType      patch;\n"
        + "        name            outlet;\n"
        + "        operation       areaAverage;\n"
        + "        fields          (p_rgh);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    outletMassFlow\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          fluid;\n"
        + "        regionType      patch;\n"
        + "        name            outlet;\n"
        + "        operation       sum;\n"
        + "        fields          (phi);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    outletBulkTemp\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          fluid;\n"
        + "        regionType      patch;\n"
        + "        name            outlet;\n"
        + "        operation       weightedAverage;\n"
        + "        weightField     phi;\n"
        + "        fields          (T);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    bottomWallTempMax\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          solid;\n"
        + "        regionType      patch;\n"
        + "        name            bottomWall;\n"
        + "        operation       max;\n"
        + "        fields          (T);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "    bottomWallTempAvg\n    {\n"
        + "        type            surfaceFieldValue;\n"
        + '        libs            ("libfieldFunctionObjects.so");\n'
        + "        region          solid;\n"
        + "        regionType      patch;\n"
        + "        name            bottomWall;\n"
        + "        operation       areaAverage;\n"
        + "        fields          (T);\n"
        + "        writeFields     false;\n"
        + "        writeControl    timeStep;\n"
        + "        writeInterval   10;\n"
        + "    }\n"
        + "}\n"
    )


def _fluid_thermophysical_dict() -> str:
    return (
        _foam_header("dictionary", "thermophysicalProperties", "constant/fluid")
        + "thermoType\n{\n"
        + "    type            heRhoThermo;\n"
        + "    mixture         pureMixture;\n"
        + "    transport       const;\n"
        + "    thermo          hConst;\n"
        + "    equationOfState rhoConst;\n"
        + "    specie          specie;\n"
        + "    energy          sensibleEnthalpy;\n"
        + "}\n\n"
        + "mixture\n{\n"
        + "    specie\n    {\n        molWeight       18.015;\n    }\n"
        + f"    equationOfState\n    {{\n        rho             {cht_gate.WATER_RHO_KG_M3:.6g};\n    }}\n"
        + f"    thermodynamics\n    {{\n        Cp              {cht_gate.WATER_CP_J_KG_K:.6g};\n        Hf              0;\n    }}\n"
        + f"    transport\n    {{\n        mu              {cht_gate.WATER_MU_PA_S:.8g};\n        Pr              {WATER_PR:.8g};\n    }}\n"
        + "}\n"
    )


def _solid_thermophysical_dict() -> str:
    return (
        _foam_header("dictionary", "thermophysicalProperties", "constant/solid")
        + "thermoType\n{\n"
        + "    type            heSolidThermo;\n"
        + "    mixture         pureMixture;\n"
        + "    transport       constIso;\n"
        + "    thermo          hConst;\n"
        + "    equationOfState rhoConst;\n"
        + "    specie          specie;\n"
        + "    energy          sensibleEnthalpy;\n"
        + "}\n\n"
        + "mixture\n{\n"
        + "    specie\n    {\n        molWeight       63.546;\n    }\n"
        + f"    transport\n    {{\n        kappa           {cht_gate.COPPER_K_W_M_K:.6g};\n    }}\n"
        + f"    thermodynamics\n    {{\n        Hf              0;\n        Cp              {COPPER_CP_J_KG_K:.6g};\n    }}\n"
        + f"    equationOfState\n    {{\n        rho             {COPPER_RHO_KG_M3:.6g};\n    }}\n"
        + "}\n"
    )


def _fluid_turbulence_dict(turbulence_model: str = "laminar") -> str:
    if turbulence_model == "laminar":
        body = "simulationType  laminar;\n"
    else:
        body = (
            "simulationType  RAS;\n"
            "RAS\n{\n"
            f"    RASModel        {turbulence_model};\n"
            "    turbulence      on;\n"
            "    printCoeffs     on;\n"
            "}\n"
        )
    return _foam_header("dictionary", "turbulenceProperties", "constant/fluid") + body


def _fluid_u_field(volumetric_flow_rate_m3_s: float) -> str:
    return (
        _foam_header("volVectorField", "U", "0/fluid")
        + "dimensions      [0 1 -1 0 0 0 0];\n\n"
        + "internalField   uniform (0 0 0);\n\n"
        + "boundaryField\n{\n"
        + "    inlet\n    {\n"
        + "        type                flowRateInletVelocity;\n"
        + f"        volumetricFlowRate  constant {float(volumetric_flow_rate_m3_s):.10e};\n"
        + "        value               uniform (0 0 0);\n"
        + "    }\n"
        + "    outlet\n    {\n"
        + "        type            inletOutlet;\n"
        + "        inletValue      uniform (0 0 0);\n"
        + "        value           uniform (0 0 0);\n"
        + "    }\n"
        + "    \".*\"\n    {\n"
        + "        type            noSlip;\n"
        + "    }\n"
        + "}\n"
    )


def _fluid_p_rgh_field(p_outlet_pa: float = 1e5) -> str:
    return (
        _foam_header("volScalarField", "p_rgh", "0/fluid")
        + "dimensions      [1 -1 -2 0 0 0 0];\n\n"
        + f"internalField   uniform {float(p_outlet_pa):.8g};\n\n"
        + "boundaryField\n{\n"
        + "    inlet\n    {\n"
        + "        type            zeroGradient;\n"
        + "    }\n"
        + "    outlet\n    {\n"
        + "        type            fixedValue;\n"
        + f"        value           uniform {float(p_outlet_pa):.8g};\n"
        + "    }\n"
        + "    \".*\"\n    {\n"
        + "        type            fixedFluxPressure;\n"
        + f"        value           uniform {float(p_outlet_pa):.8g};\n"
        + "    }\n"
        + "}\n"
    )


def _fluid_p_field(p_outlet_pa: float = 1e5) -> str:
    return (
        _foam_header("volScalarField", "p", "0/fluid")
        + "dimensions      [1 -1 -2 0 0 0 0];\n\n"
        + f"internalField   uniform {float(p_outlet_pa):.8g};\n\n"
        + "boundaryField\n{\n"
        + "    \".*\"\n    {\n"
        + "        type            calculated;\n"
        + "        value           $internalField;\n"
        + "    }\n"
        + "}\n"
    )


def _fluid_t_field() -> str:
    return (
        _foam_header("volScalarField", "T", "0/fluid")
        + "dimensions      [0 0 0 1 0 0 0];\n\n"
        + f"internalField   uniform {INLET_TEMP_K:.6g};\n\n"
        + "boundaryField\n{\n"
        + "    inlet\n    {\n"
        + "        type            fixedValue;\n"
        + f"        value           uniform {INLET_TEMP_K:.6g};\n"
        + "    }\n"
        + "    outlet\n    {\n"
        + "        type            inletOutlet;\n"
        + f"        inletValue      uniform {INLET_TEMP_K:.6g};\n"
        + f"        value           uniform {INLET_TEMP_K:.6g};\n"
        + "    }\n"
        + "    fluid_to_solid\n    {\n"
        + "        type            compressible::turbulentTemperatureCoupledBaffleMixed;\n"
        + "        Tnbr            T;\n"
        + "        kappaMethod     fluidThermo;\n"
        + f"        value           uniform {INLET_TEMP_K:.6g};\n"
        + "    }\n"
        + "    \".*\"\n    {\n"
        + "        type            zeroGradient;\n"
        + "    }\n"
        + "}\n"
    )


def _solid_t_field(q_flux_entry: str | None = None) -> str:
    if q_flux_entry is None:
        lx = cht_gate.DOMAIN_SIZE_MM[0] / 1000.0
        ly = cht_gate.DOMAIN_SIZE_MM[1] / 1000.0
        q_uniform = 100.0 / (lx * ly)
        q_flux_entry = f"uniform {q_uniform:.8g}"
    return (
        _foam_header("volScalarField", "T", "0/solid")
        + "dimensions      [0 0 0 1 0 0 0];\n\n"
        + f"internalField   uniform {INLET_TEMP_K:.6g};\n\n"
        + "boundaryField\n{\n"
        + "    bottomWall\n    {\n"
        + "        type            externalWallHeatFluxTemperature;\n"
        + "        mode            flux;\n"
        + f"        q               {q_flux_entry};\n"
        + "        kappaMethod     solidThermo;\n"
        + f"        value           uniform {INLET_TEMP_K:.6g};\n"
        + "    }\n"
        + "    solid_to_fluid\n    {\n"
        + "        type            compressible::turbulentTemperatureCoupledBaffleMixed;\n"
        + "        Tnbr            T;\n"
        + "        kappaMethod     solidThermo;\n"
        + f"        value           uniform {INLET_TEMP_K:.6g};\n"
        + "    }\n"
        + "    \".*\"\n    {\n"
        + "        type            zeroGradient;\n"
        + "    }\n"
        + "}\n"
    )


def _parse_openfoam_boundary_patch(boundary_text: str, patch_name: str) -> tuple[int, int]:
    """Return (nFaces, startFace) for ``patch_name`` from a polyMesh/boundary file."""
    import re

    pattern = re.compile(
        rf"\b{re.escape(patch_name)}\s*\{{([^}}]*)\}}",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(boundary_text)
    if not match:
        raise ValueError(f"Patch '{patch_name}' not found in polyMesh/boundary")
    block = match.group(1)
    nf_m = re.search(r"\bnFaces\s+(\d+)\s*;", block)
    sf_m = re.search(r"\bstartFace\s+(\d+)\s*;", block)
    if not nf_m or not sf_m:
        raise ValueError(f"Missing nFaces/startFace for patch '{patch_name}'")
    return int(nf_m.group(1)), int(sf_m.group(1))


def read_polymesh_patch_faces(
    poly_mesh_dir: str | Path,
    patch_name: str = "bottomWall",
) -> tuple[Any, Any]:
    """
    Read exact face centers ``(n_faces, 3)`` in meters and face areas ``(n_faces,)``
    in m^2 for ``patch_name`` from an ASCII OpenFOAM ``polyMesh`` directory.
    """
    import re

    import numpy as np

    pm = Path(poly_mesh_dir)
    boundary_text = (pm / "boundary").read_text(encoding="utf-8")
    n_faces, start_face = _parse_openfoam_boundary_patch(boundary_text, patch_name)

    # Parse only the slice [start_face : start_face + n_faces] from polyMesh/faces
    faces_text = (pm / "faces").read_text(encoding="utf-8")
    m_f = re.search(r"\n(\d+)\s*\n\s*\(", faces_text)
    if not m_f:
        raise ValueError(f"Could not parse faces count in {pm / 'faces'}")
    faces_lines = faces_text[m_f.end():].splitlines()
    # Skip leading blank lines if any
    non_empty_faces = [ln.strip() for ln in faces_lines if "(" in ln]
    if len(non_empty_faces) < start_face + n_faces:
        raise ValueError(
            f"Patch '{patch_name}' requires faces [{start_face}:{start_face + n_faces}], "
            f"but polyMesh/faces has only {len(non_empty_faces)} faces"
        )
    patch_face_lines = non_empty_faces[start_face : start_face + n_faces]
    patch_faces: list[list[int]] = []
    for ln in patch_face_lines:
        l_idx = ln.find("(")
        r_idx = ln.find(")", l_idx + 1)
        patch_faces.append([int(tok) for tok in ln[l_idx + 1 : r_idx].split()])

    # Parse points quickly via numpy
    pts_text = (pm / "points").read_text(encoding="utf-8")
    m_pts = re.search(r"\n(\d+)\s*\n\s*\(", pts_text)
    if not m_pts:
        raise ValueError(f"Could not parse points count in {pm / 'points'}")
    n_pts = int(m_pts.group(1))
    pts_body = pts_text[m_pts.end():]
    end_idx = pts_body.find("\n)")
    if end_idx != -1:
        pts_body = pts_body[:end_idx]
    flat_pts = np.fromstring(
        pts_body.replace("(", " ").replace(")", " "),
        sep=" ",
        dtype=np.float64,
    )
    if flat_pts.size < 3 * n_pts:
        raise ValueError(f"Expected {n_pts} points in {pm / 'points'}, found {flat_pts.size // 3}")
    points = flat_pts[: 3 * n_pts].reshape((n_pts, 3))

    centers = np.zeros((n_faces, 3), dtype=np.float64)
    areas = np.zeros(n_faces, dtype=np.float64)
    for idx, v_ids in enumerate(patch_faces):
        verts = points[v_ids]
        c = verts.mean(axis=0)
        centers[idx] = c
        # Triangulate polygon around centroid for exact planar area
        d = verts - c
        d_next = np.roll(d, -1, axis=0)
        area_vec = 0.5 * np.cross(d, d_next).sum(axis=0)
        areas[idx] = float(np.linalg.norm(area_vec))

    return centers, areas


def compute_patch_unseen_heat_flux(
    map_name: str,
    face_centers_m: Any,
    face_areas_m2: Any,
    total_heat_load_w: float = 100.0,
) -> Any:
    """
    Evaluate one of the six locked unseen shifting heat maps from
    ``load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES`` at arbitrary bottom-wall face
    centers and normalize so ``sum(q_flux * face_areas_m2) == total_heat_load_w``
    exactly.
    """
    import numpy as np

    specs = load_cases.get_unseen_shifting_heat_maps()
    if map_name not in specs:
        raise ValueError(
            f"Unknown unseen heat map '{map_name}'. Expected one of {list(specs.keys())}"
        )
    spec = specs[map_name]

    centers = np.asarray(face_centers_m, dtype=np.float64)
    areas = np.asarray(face_areas_m2, dtype=np.float64)
    if centers.ndim != 2 or centers.shape[1] < 2:
        raise ValueError("face_centers_m must have shape (n_faces, 3) or (n_faces, 2)")
    if areas.ndim != 1 or areas.shape[0] != centers.shape[0] or np.any(areas <= 0.0):
        raise ValueError("face_areas_m2 must be a 1D array of positive areas matching face_centers_m")

    x_mm = centers[:, 0] * 1000.0
    y_mm = centers[:, 1] * 1000.0
    total_area = float(np.sum(areas))

    bg_frac = float(spec["background_fraction"])
    hotspot_density = np.zeros(centers.shape[0], dtype=np.float64)
    for hs in spec["hotspots"]:
        g = np.exp(
            -0.5 * (((x_mm - hs["cx_mm"]) / hs["sx_mm"]) ** 2 + ((y_mm - hs["cy_mm"]) / hs["sy_mm"]) ** 2)
        )
        g_int = float(np.sum(g * areas))
        if g_int > 0.0:
            hotspot_density += float(hs["weight"]) * (g / g_int)

    bg_density = np.full(centers.shape[0], bg_frac / total_area, dtype=np.float64)
    q_density = bg_density + hotspot_density
    # Exact normalization to total_heat_load_w
    q_flux = q_density * (float(total_heat_load_w) / float(np.sum(q_density * areas)))
    return q_flux


def apply_unseen_heat_map_to_case(
    case_dir: str | Path,
    map_name: str,
    total_heat_load_w: float = 100.0,
    time_dir: str = "0",
) -> float:
    """
    Apply one of the six locked unseen shifting heat maps to ``<time_dir>/solid/T``
    using the exact ``bottomWall`` face centers and areas from
    ``constant/solid/polyMesh``. Returns the integrated heat input in Watts.
    """
    import numpy as np

    case_path = Path(case_dir)
    solid_pm = case_path / "constant" / "solid" / "polyMesh"
    centers, areas = read_polymesh_patch_faces(solid_pm, patch_name="bottomWall")
    q_flux = compute_patch_unseen_heat_flux(
        map_name=map_name,
        face_centers_m=centers,
        face_areas_m2=areas,
        total_heat_load_w=total_heat_load_w,
    )
    vals_str = "\n".join(f"{float(v):.8g}" for v in q_flux)
    q_entry = f"nonuniform List<scalar>\n{len(q_flux)}\n(\n{vals_str}\n)"
    t_path = case_path / time_dir / "solid" / "T"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    t_path.write_text(_solid_t_field(q_flux_entry=q_entry), encoding="utf-8")
    return float(np.sum(q_flux * areas))


def update_case_inlet_flow_rate(
    case_dir: str | Path,
    volumetric_flow_rate_m3_s: float,
    time_dir: str = "0",
) -> Path:
    """Update ``<time_dir>/fluid/U`` with a new volumetric flow rate (m^3/s)."""
    u_path = Path(case_dir) / time_dir / "fluid" / "U"
    u_path.parent.mkdir(parents=True, exist_ok=True)
    u_path.write_text(_fluid_u_field(volumetric_flow_rate_m3_s), encoding="utf-8")
    return u_path


def generate_openfoam_case(
    case_dir: str | Path,
    candidate_id: str,
    grid_level: str = "coarse",
    volumetric_flow_rate_m3_s: float = 1.5e-5,
    end_time: int = 800,
    write_interval: int = 200,
    turbulence_model: str = "laminar",
    mesh_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Generate a complete, runnable OpenFOAM v1912+ ``chtMultiRegionSimpleFoam``
    case directory on the locked 20 mm x 20 mm x 4 mm copper/water domain.

    - Straight channels (``straight_ch_10_d50``, ``straight_ch_12_d50``,
      ``straight_ch_20_d50``) receive wall-graded conformal ``blockMeshDict`` grids
      with at least 8 (coarse) to 12 (fine) cells across each channel width.
    - TPMS candidates (``primitive_p4_t00``, ``gyroid_p3_t00``, ``diamond_p3_t00``,
      ``diamond_p4_t00``) receive closed STL surfaces in ``constant/triSurface/``
      plus ``blockMeshDict`` and ``snappyHexMeshDict`` with ``addLayers true``.
    - Fluid ``fvSchemes`` uses second-order ``bounded Gauss linearUpwind`` for
      momentum and enthalpy.
    """
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )
    if grid_level not in ("coarse", "fine"):
        raise ValueError(f"grid_level must be 'coarse' or 'fine', got '{grid_level}'")
    if float(volumetric_flow_rate_m3_s) <= 0.0:
        raise ValueError(
            f"volumetric_flow_rate_m3_s must be positive, got {volumetric_flow_rate_m3_s}"
        )

    root = Path(case_dir)
    for rel in (
        "0/fluid",
        "0/solid",
        "constant/fluid",
        "constant/solid",
        "system/fluid",
        "system/solid",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)

    is_straight = candidate_id in STRAIGHT_CHANNEL_COUNTS
    stl_path: Path | None = None

    if is_straight:
        bmd = generate_straight_channel_blockmesh_dict(
            candidate_id=candidate_id,
            grid_level=grid_level,
            mesh_spec=mesh_spec,
        )
        (root / "system" / "blockMeshDict").write_text(bmd, encoding="utf-8")
        n_non_ortho = 0
        mesh_strategy = "wall_graded_blockMesh"
    else:
        spec = dict(TPMS_MESH_SPECS[grid_level])
        if mesh_spec:
            spec.update(mesh_spec)
        stl_path = generate_tpms_stl(
            candidate_id=candidate_id,
            stl_path=root / "constant" / "triSurface" / "tpms_interface.stl",
            resolution=tuple(spec["stl_resolution"]),
        )
        (root / "system" / "blockMeshDict").write_text(
            generate_tpms_background_blockmesh_dict(tuple(spec["bg_cells"])),
            encoding="utf-8",
        )
        (root / "system" / "snappyHexMeshDict").write_text(
            generate_tpms_snappy_hex_mesh_dict(
                stl_filename="tpms_interface.stl",
                surface_level=tuple(spec["surface_level"]),
                n_surface_layers=int(spec["n_surface_layers"]),
                expansion_ratio=float(spec["expansion_ratio"]),
                final_layer_thickness=float(spec["final_layer_thickness"]),
            ),
            encoding="utf-8",
        )
        (root / "system" / "topoSetDict").write_text(
            _foam_header("dictionary", "topoSetDict", "system")
            + "actions\n(\n"
            + "    {\n"
            + "        name    fluidCells;\n"
            + "        type    cellSet;\n"
            + "        action  new;\n"
            + "        source  zoneToCell;\n"
            + "        sourceInfo { name solid; }\n"
            + "    }\n"
            + "    {\n"
            + "        name    fluidCells;\n"
            + "        type    cellSet;\n"
            + "        action  invert;\n"
            + "    }\n"
            + "    {\n"
            + "        name    fluid;\n"
            + "        type    cellZoneSet;\n"
            + "        action  new;\n"
            + "        source  setToCellZone;\n"
            + "        sourceInfo { set fluidCells; }\n"
            + "    }\n"
            + ");\n",
            encoding="utf-8",
        )
        n_non_ortho = 2
        mesh_strategy = "snappyHexMesh_addLayers"

    # Global constant & system dictionaries
    (root / "constant" / "regionProperties").write_text(
        _foam_header("dictionary", "regionProperties", "constant")
        + "regions\n(\n    fluid       (fluid)\n    solid       (solid)\n);\n",
        encoding="utf-8",
    )
    (root / "constant" / "g").write_text(
        _foam_header("uniformDimensionedVectorField", "g", "constant")
        + "dimensions      [0 1 -2 0 0 0 0];\nvalue           (0 0 0);\n",
        encoding="utf-8",
    )
    (root / "constant" / "fluid" / "thermophysicalProperties").write_text(
        _fluid_thermophysical_dict(), encoding="utf-8"
    )
    (root / "constant" / "fluid" / "turbulenceProperties").write_text(
        _fluid_turbulence_dict(turbulence_model), encoding="utf-8"
    )
    (root / "constant" / "fluid" / "fvOptions").write_text(
        _foam_header("dictionary", "fvOptions", "constant/fluid")
        + "limitT\n{\n"
        + "    type            limitTemperature;\n"
        + "    active          yes;\n"
        + "    selectionMode   all;\n"
        + "    min             273.15;\n"
        + "    max             600.0;\n"
        + "}\n",
        encoding="utf-8",
    )
    (root / "constant" / "solid" / "thermophysicalProperties").write_text(
        _solid_thermophysical_dict(), encoding="utf-8"
    )

    (root / "system" / "controlDict").write_text(
        _control_dict(end_time=end_time, write_interval=write_interval), encoding="utf-8"
    )
    (root / "system" / "fvSchemes").write_text(
        _foam_header("dictionary", "fvSchemes", "system")
        + "ddtSchemes { default steadyState; }\n"
        + "gradSchemes { default Gauss linear; }\n"
        + "divSchemes { default none; }\n"
        + "laplacianSchemes { default Gauss linear corrected; }\n"
        + "interpolationSchemes { default linear; }\n"
        + "snGradSchemes { default corrected; }\n",
        encoding="utf-8",
    )
    (root / "system" / "fvSolution").write_text(
        _foam_header("dictionary", "fvSolution", "system") + "solvers {}\nSIMPLE {}\n",
        encoding="utf-8",
    )
    (root / "system" / "fluid" / "fvSchemes").write_text(_fluid_fv_schemes_dict(), encoding="utf-8")
    (root / "system" / "fluid" / "fvSolution").write_text(
        _fluid_fv_solution_dict(n_non_ortho_correctors=n_non_ortho), encoding="utf-8"
    )
    (root / "system" / "solid" / "fvSchemes").write_text(_solid_fv_schemes_dict(), encoding="utf-8")
    (root / "system" / "solid" / "fvSolution").write_text(
        _solid_fv_solution_dict(n_non_ortho_correctors=n_non_ortho), encoding="utf-8"
    )

    # Initial fields
    (root / "0" / "fluid" / "U").write_text(_fluid_u_field(volumetric_flow_rate_m3_s), encoding="utf-8")
    (root / "0" / "fluid" / "p_rgh").write_text(_fluid_p_rgh_field(), encoding="utf-8")
    (root / "0" / "fluid" / "p").write_text(_fluid_p_field(), encoding="utf-8")
    (root / "0" / "fluid" / "T").write_text(_fluid_t_field(), encoding="utf-8")
    (root / "0" / "solid" / "p").write_text(_fluid_p_field(), encoding="utf-8")
    (root / "0" / "solid" / "T").write_text(_solid_t_field(), encoding="utf-8")

    # Executable Allrun helper script
    mesh_cmds = (
        "blockMesh > log.blockMesh 2>&1\n"
        "checkMesh > log.checkMesh.base 2>&1\n"
        "splitMeshRegions -cellZonesOnly -overwrite > log.splitMeshRegions 2>&1\n"
        "checkMesh -region fluid > log.checkMesh.fluid 2>&1\n"
        "checkMesh -region solid > log.checkMesh.solid 2>&1\n"
        if is_straight
        else "blockMesh > log.blockMesh 2>&1\n"
        "snappyHexMesh -overwrite > log.snappyHexMesh 2>&1\n"
        "topoSet > log.topoSet 2>&1\n"
        "checkMesh > log.checkMesh.base 2>&1\n"
        "splitMeshRegions -cellZonesOnly -overwrite > log.splitMeshRegions 2>&1\n"
        "checkMesh -region fluid > log.checkMesh.fluid 2>&1\n"
        "checkMesh -region solid > log.checkMesh.solid 2>&1\n"
    )
    allrun = (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        + mesh_cmds
        + f"{OPENFOAM_STEADY_SOLVER} > log.{OPENFOAM_STEADY_SOLVER} 2>&1\n"
    )
    allrun_path = root / "Allrun"
    allrun_path.write_text(allrun, encoding="utf-8")
    allrun_path.chmod(0o755)

    return {
        "case_dir": str(root),
        "candidate_id": candidate_id,
        "grid_level": grid_level,
        "solver": OPENFOAM_STEADY_SOLVER,
        "mesh_strategy": mesh_strategy,
        "stl_path": str(stl_path) if stl_path else None,
        "volumetric_flow_rate_m3_s": float(volumetric_flow_rate_m3_s),
        "locked_envelope": {
            "size_mm": list(cht_gate.DOMAIN_SIZE_MM),
            "k_solid_w_m_k": cht_gate.COPPER_K_W_M_K,
            "inlet_temperature_k": INLET_TEMP_K,
            "total_heat_load_w": 100.0,
            "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        },
    }


DEFAULT_COARSE_CELLS: Tuple[int, int, int] = (160, 160, 32)
DEFAULT_FINE_CELLS: Tuple[int, int, int] = (240, 240, 48)
DEFAULT_COARSE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_COARSE_CELLS[0]
DEFAULT_FINE_GRID_MM: float = float(cht_gate.DOMAIN_SIZE_MM[0]) / DEFAULT_FINE_CELLS[0]
MIN_CELLS_PER_FEATURE: int = 4
MIN_REFINEMENT_RATIO: float = 1.5

_STRAIGHT_CHANNEL_SPECS: Dict[str, Dict[str, Any]] = {
    "straight_ch_10_d50": {
        "n_channels": 10,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": True,
    },
    "straight_ch_12_d50": {
        "n_channels": 12,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": True,
    },
    "straight_ch_16_d50": {
        "n_channels": 16,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": False,
    },
    "straight_ch_20_d50": {
        "n_channels": 20,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": True,
    },
    "straight_ch_24_d50": {
        "n_channels": 24,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": False,
    },
    "straight_ch_28_d50": {
        "n_channels": 28,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": False,
    },
    "straight_ch_32_d50": {
        "n_channels": 32,
        "duty_cycle": 0.5,
        "family": "straight_channel",
        "require_integer_alignment": False,
    },
    "manifold_straight_ch_16_d50": {
        "n_channels": 16,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "require_integer_alignment": False,
    },
    "manifold_straight_ch_20_d50": {
        "n_channels": 20,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "require_integer_alignment": True,
    },
    "manifold_straight_ch_24_d50": {
        "n_channels": 24,
        "duty_cycle": 0.5,
        "family": "manifold_straight_channel",
        "require_integer_alignment": False,
    },
}

_TPMS_PERIOD_SPECS: Dict[str, Dict[str, Any]] = {
    "primitive_p4_t00": {"family": "tpms_primitive", "periods_xy": 4, "periods_z": 1},
    "gyroid_p3_t00": {"family": "tpms_gyroid", "periods_xy": 3, "periods_z": 1},
    "diamond_p3_t00": {"family": "tpms_diamond", "periods_xy": 3, "periods_z": 1},
    "diamond_p4_t00": {"family": "tpms_diamond", "periods_xy": 4, "periods_z": 1},
}


def _normalize_grid(grid: Sequence[int], label: str) -> Tuple[int, int, int]:
    """Validate and normalize a 3D cell-count tuple (nx, ny, nz)."""
    if not isinstance(grid, (tuple, list)) or len(grid) != 3:
        raise ValueError(f"{label} must be a 3-tuple of positive integers (nx, ny, nz), got {grid!r}.")
    normalized = []
    for axis, val in zip(("x", "y", "z"), grid):
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValueError(
                f"{label} axis '{axis}' must be a positive integer cell count, got {val!r}."
            )
        normalized.append(int(val))
    return (normalized[0], normalized[1], normalized[2])


def compute_grid_spacing_mm(
    grid: Sequence[int],
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, float]:
    """Compute per-axis uniform cell spacing (mm) from cell counts and domain size."""
    nx, ny, nz = _normalize_grid(grid, "grid")
    lx, ly, lz = (float(domain_size_mm[0]), float(domain_size_mm[1]), float(domain_size_mm[2]))
    return {
        "x": lx / nx,
        "y": ly / ny,
        "z": lz / nz,
    }


def _inspect_candidate_resolution(
    candidate_id: str,
    grid: Tuple[int, int, int],
    spacing_mm: Dict[str, float],
    domain_size_mm: Tuple[float, float, float],
    grid_label: str,
    min_cells_per_feature: int,
) -> Dict[str, Any]:
    """Inspect and validate feature resolution for a single candidate on a uniform grid."""
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported CHT protocol candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )

    nx, ny, nz = grid
    lx, ly, lz = domain_size_mm
    dx, dy, dz = spacing_mm["x"], spacing_mm["y"], spacing_mm["z"]

    # Baseplate (z = 0..Lz/4), fluid core (z = Lz/4..3*Lz/4), top cap (z = 3*Lz/4..Lz)
    baseplate_mm = lz / 4.0
    fluid_core_z_mm = lz / 2.0

    if candidate_id in _STRAIGHT_CHANNEL_SPECS:
        spec = _STRAIGHT_CHANNEL_SPECS[candidate_id]
        n_channels = int(spec["n_channels"])
        duty_cycle = float(spec["duty_cycle"])
        pitch_mm = ly / n_channels
        fluid_channel_y_mm = pitch_mm * duty_cycle
        solid_fin_y_mm = pitch_mm * (1.0 - duty_cycle)

        cells_per_channel_y = fluid_channel_y_mm / dy
        cells_per_fin_y = solid_fin_y_mm / dy
        cells_per_baseplate_z = baseplate_mm / dz
        cells_per_fluid_z = fluid_core_z_mm / dz

        # Check integer channel and fin alignment along y
        half_periods = int(round(n_channels / duty_cycle))
        is_exact_integer = (
            math.isclose(duty_cycle, 0.5, rel_tol=1e-12, abs_tol=1e-12)
            and (ny % half_periods == 0)
        ) or (
            math.isclose(cells_per_channel_y, round(cells_per_channel_y), rel_tol=1e-9, abs_tol=1e-9)
            and math.isclose(cells_per_fin_y, round(cells_per_fin_y), rel_tol=1e-9, abs_tol=1e-9)
        )
        require_int_align = bool(spec.get("require_integer_alignment", True))
        if require_int_align and not is_exact_integer:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} violates integer channel "
                f"alignment on axis 'y': ny={ny} across {n_channels} channels (50% duty cycle) "
                f"yields {cells_per_channel_y:.4f} cells/channel and {cells_per_fin_y:.4f} cells/fin "
                f"(ny must be a multiple of {half_periods})."
            )

        if cells_per_channel_y + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves fluid channel "
                f"width ({fluid_channel_y_mm:.4f} mm) on axis 'y': {cells_per_channel_y:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if cells_per_fin_y + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves solid fin "
                f"width ({solid_fin_y_mm:.4f} mm) on axis 'y': {cells_per_fin_y:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if cells_per_baseplate_z + 1e-9 < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves solid baseplate "
                f"thickness ({baseplate_mm:.4f} mm) on axis 'z': {cells_per_baseplate_z:.2f} cells "
                f"< required minimum {min_cells_per_feature}."
            )
        if nx < min_cells_per_feature:
            raise ValueError(
                f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves streamwise "
                f"domain length ({lx:.4f} mm) on axis 'x': {nx} cells "
                f"< required minimum {min_cells_per_feature}."
            )

        cells_by_axis = {
            "x": float(nx),
            "y": float(min(cells_per_channel_y, cells_per_fin_y)),
            "z": float(min(cells_per_baseplate_z, cells_per_fluid_z)),
        }
        return {
            "family": str(spec.get("family", "straight_channel")),
            "min_fluid_channel_mm": float(min(fluid_channel_y_mm, fluid_core_z_mm)),
            "min_solid_fin_mm": float(min(solid_fin_y_mm, baseplate_mm)),
            "cells_per_fluid_channel": float(cells_per_channel_y),
            "cells_per_solid_fin": float(cells_per_fin_y),
            "cells_per_feature_by_axis": cells_by_axis,
            "min_cells_per_feature": float(min(cells_by_axis.values())),
            "integer_channel_aligned": bool(is_exact_integer),
        }

    if candidate_id in _TPMS_PERIOD_SPECS:
        spec = _TPMS_PERIOD_SPECS[candidate_id]
        periods_xy = int(spec["periods_xy"])
        periods_z = int(spec["periods_z"])
        half_period_x_mm = lx / (2.0 * periods_xy)
        half_period_y_mm = ly / (2.0 * periods_xy)
        half_period_z_mm = min(fluid_core_z_mm / (2.0 * periods_z), baseplate_mm)

        cells_x = half_period_x_mm / dx
        cells_y = half_period_y_mm / dy
        cells_z = half_period_z_mm / dz

        for axis, feature_mm, cells in (
            ("x", half_period_x_mm, cells_x),
            ("y", half_period_y_mm, cells_y),
            ("z", half_period_z_mm, cells_z),
        ):
            if cells + 1e-9 < min_cells_per_feature:
                raise ValueError(
                    f"Candidate '{candidate_id}' on {grid_label} {grid} under-resolves TPMS "
                    f"half-period feature ({feature_mm:.4f} mm) on axis '{axis}': {cells:.2f} cells "
                    f"< required minimum {min_cells_per_feature}."
                )

        min_feature_mm = float(min(half_period_x_mm, half_period_y_mm, half_period_z_mm))
        cells_by_axis = {
            "x": float(cells_x),
            "y": float(cells_y),
            "z": float(cells_z),
        }
        min_cells = float(min(cells_by_axis.values()))
        return {
            "family": str(spec["family"]),
            "min_fluid_channel_mm": min_feature_mm,
            "min_solid_fin_mm": min_feature_mm,
            "cells_per_fluid_channel": min_cells,
            "cells_per_solid_fin": min_cells,
            "cells_per_feature_by_axis": cells_by_axis,
            "min_cells_per_feature": min_cells,
            "integer_channel_aligned": None,
        }

    raise ValueError(f"No feature-resolution specification registered for candidate '{candidate_id}'.")


def validate_grid_for_candidates(
    grid: Sequence[int],
    candidates: Sequence[str],
    *,
    grid_label: str = "grid",
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, Any]:
    """
    Validate a uniform 3D grid against every candidate geometry in ``candidates``.

    Enforces:
    - Positive integer cell counts ``(nx, ny, nz)``
    - At least ``min_cells_per_feature`` cells across the smallest fluid channel
      and solid fin/wall on every candidate
    - Exact integer cells per fluid channel and solid fin along ``y`` for all
      straight-channel candidates (``straight_ch_20_d50``, ``straight_ch_10_d50``,
      ``straight_ch_12_d50``)
    """
    if not candidates:
        raise ValueError("At least one CHT protocol candidate must be provided.")
    norm_grid = _normalize_grid(grid, grid_label)
    domain = (float(domain_size_mm[0]), float(domain_size_mm[1]), float(domain_size_mm[2]))
    spacing_mm = compute_grid_spacing_mm(norm_grid, domain)

    candidate_resolutions: Dict[str, Dict[str, Any]] = {}
    for cid in candidates:
        candidate_resolutions[cid] = _inspect_candidate_resolution(
            candidate_id=cid,
            grid=norm_grid,
            spacing_mm=spacing_mm,
            domain_size_mm=domain,
            grid_label=grid_label,
            min_cells_per_feature=min_cells_per_feature,
        )

    dx, dy, dz = spacing_mm["x"], spacing_mm["y"], spacing_mm["z"]
    is_isotropic = math.isclose(dx, dy, rel_tol=1e-9, abs_tol=1e-12) and math.isclose(
        dx, dz, rel_tol=1e-9, abs_tol=1e-12
    )
    voxel_mm = dx if is_isotropic else max(dx, dy, dz)

    return {
        "grid": list(norm_grid),
        "cell_spacing_mm": spacing_mm,
        "voxel_mm": float(voxel_mm),
        "is_isotropic": bool(is_isotropic),
        "candidates": candidate_resolutions,
    }


def validate_openfoam_grid_pair(
    coarse_grid: Sequence[int],
    fine_grid: Sequence[int],
    candidates: Sequence[str],
    *,
    min_cells_per_feature: int = MIN_CELLS_PER_FEATURE,
    min_refinement_ratio: float = MIN_REFINEMENT_RATIO,
    domain_size_mm: Sequence[float] = cht_gate.DOMAIN_SIZE_MM,
) -> Dict[str, Any]:
    """
    Validate a coarse/fine OpenFOAM grid pair against all candidates and enforce
    the minimum per-axis refinement ratio (default ``>= 1.5x`` on x, y, and z).
    """
    coarse_info = validate_grid_for_candidates(
        coarse_grid,
        candidates,
        grid_label="coarse_grid",
        min_cells_per_feature=min_cells_per_feature,
        domain_size_mm=domain_size_mm,
    )
    fine_info = validate_grid_for_candidates(
        fine_grid,
        candidates,
        grid_label="fine_grid",
        min_cells_per_feature=min_cells_per_feature,
        domain_size_mm=domain_size_mm,
    )

    refinement_ratio_by_axis: Dict[str, float] = {}
    for idx, axis in enumerate(("x", "y", "z")):
        c_n = coarse_info["grid"][idx]
        f_n = fine_info["grid"][idx]
        ratio = float(f_n) / float(c_n)
        if ratio + 1e-12 < min_refinement_ratio:
            raise ValueError(
                f"Grid refinement ratio on axis '{axis}' is too small: "
                f"fine_grid[{idx}]={f_n} / coarse_grid[{idx}]={c_n} = {ratio:.4f}x "
                f"< required minimum {min_refinement_ratio:.2f}x "
                f"(candidates={list(candidates)})."
            )
        refinement_ratio_by_axis[axis] = ratio

    return {
        "coarse": coarse_info,
        "fine": fine_info,
        "refinement_ratio_by_axis": refinement_ratio_by_axis,
        "min_cells_per_feature": int(min_cells_per_feature),
        "min_refinement_ratio": float(min_refinement_ratio),
    }

# Reynolds-regime turbulence selection constants (canonical thresholds shared with cht_gate)
RE_TRANSITIONAL_MIN = cht_gate.EXTERNAL_CHT_RE_TRANSITIONAL_MIN  # 2100.0
RE_TURBULENT_MIN = cht_gate.EXTERNAL_CHT_RE_TURBULENT_MIN        # 4000.0
TURBULENCE_MODEL_LAMINAR = "laminar"
TURBULENCE_MODEL_KOMEGA_SST = "kOmegaSST"
VALID_TURBULENCE_MODELS = cht_gate.EXTERNAL_CHT_VALID_TURBULENCE_MODELS
MAX_WALL_Y_PLUS_TURBULENT = cht_gate.EXTERNAL_CHT_MAX_WALL_Y_PLUS  # 1.0

# Calibrated bulk Reynolds numbers at P_pump = 0.15 W grounded in OpenFOAM CHT audits
# (straight_ch_10_d50: 4,551-5,317; straight_ch_20_d50: 1,941-2,197; diamond_p3_t00: 1,046-1,048).
_REFERENCE_RE_AT_0P15W: Dict[str, float] = {
    "straight_ch_10_d50": 4713.0,
    "straight_ch_12_d50": 3800.0,
    "straight_ch_16_d50": 2800.0,
    "straight_ch_20_d50": 2197.0,
    "straight_ch_24_d50": 1780.0,
    "straight_ch_28_d50": 1490.0,
    "straight_ch_32_d50": 1280.0,
    "manifold_straight_ch_16_d50": 3300.0,
    "manifold_straight_ch_20_d50": 2600.0,
    "manifold_straight_ch_24_d50": 2150.0,
    "primitive_p4_t00": 1480.0,
    "gyroid_p3_t00": 1250.0,
    "diamond_p3_t00": 1047.0,
    "diamond_p4_t00": 820.0,
}
_REFERENCE_POWER_W = 0.15
_RE_POWER_SCALING_EXPONENT = 0.42


def estimate_candidate_reynolds_number(
    candidate_id: str,
    target_pumping_power_w: float,
) -> float:
    """
    Deterministically estimate bulk Reynolds number for a supported CHT candidate
    at ``target_pumping_power_w`` (W) on the locked 20 mm x 20 mm x 4 mm domain.
    """
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(
            f"Unsupported CHT protocol candidate '{candidate_id}'. "
            f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
        )
    if (
        not stage4_compare.is_finite_number(target_pumping_power_w)
        or float(target_pumping_power_w) <= 0.0
    ):
        raise ValueError(
            f"target_pumping_power_w must be a finite positive number, got {target_pumping_power_w!r}"
        )

    re_ref = _REFERENCE_RE_AT_0P15W[candidate_id]
    scale = (float(target_pumping_power_w) / _REFERENCE_POWER_W) ** _RE_POWER_SCALING_EXPONENT
    return round(float(re_ref * scale), 2)


def select_turbulence_model(reynolds_number: float) -> Dict[str, Any]:
    """
    Deterministic Reynolds-regime turbulence model selector for OpenFOAM CHT:
    - ``Re < 2100`` -> ``laminar``, ``transitional_sensitivity_required = False``, ``max_wall_y_plus_target = None``
    - ``2100 <= Re < 4000`` -> ``kOmegaSST``, ``transitional_sensitivity_required = True``, ``max_wall_y_plus_target = 1.0``
    - ``Re >= 4000`` -> ``kOmegaSST``, ``transitional_sensitivity_required = False``, ``max_wall_y_plus_target = 1.0``
    """
    if not stage4_compare.is_finite_number(reynolds_number) or float(reynolds_number) < 0.0:
        raise ValueError(
            f"reynolds_number must be a finite non-negative number, got {reynolds_number!r}"
        )

    re_val = float(reynolds_number)
    if re_val < RE_TRANSITIONAL_MIN:
        return {
            "estimated_reynolds_number": re_val,
            "flow_regime": "laminar",
            "turbulence_model": TURBULENCE_MODEL_LAMINAR,
            "max_wall_y_plus_target": None,
            "transitional_sensitivity_required": False,
        }
    if re_val < RE_TURBULENT_MIN:
        return {
            "estimated_reynolds_number": re_val,
            "flow_regime": "transitional",
            "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
            "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
            "transitional_sensitivity_required": True,
        }
    return {
        "estimated_reynolds_number": re_val,
        "flow_regime": "turbulent",
        "turbulence_model": TURBULENCE_MODEL_KOMEGA_SST,
        "max_wall_y_plus_target": float(MAX_WALL_Y_PLUS_TURBULENT),
        "transitional_sensitivity_required": False,
    }


def build_openfoam_cht_protocol(
    include_high_power_0p50w: bool = False,
    candidates: tuple[str, ...] = cht_gate.CHT_FALSIFICATION_CANDIDATES,
    coarse_grid: tuple[int, int, int] = DEFAULT_COARSE_CELLS,
    fine_grid: tuple[int, int, int] = DEFAULT_FINE_CELLS,
) -> dict[str, Any]:
    """
    Build the reproducible OpenFOAM ``chtMultiRegionFoam`` 2-regime
    (0.03 W and 0.15 W, with optional 0.50 W check) falsification protocol
    on the locked 20 mm x 20 mm x 4 mm copper/water domain.
    """
    for cid in candidates:
        if cid not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
            raise ValueError(
                f"Unsupported CHT protocol candidate '{cid}'. "
                f"Expected one of {cht_gate.SUPPORTED_CHT_GEOMETRIES}."
            )

    grid_validation = validate_openfoam_grid_pair(
        coarse_grid=coarse_grid,
        fine_grid=fine_grid,
        candidates=candidates,
    )

    regime_keys = ["low_power_0p03w", "nominal_0p15w"]
    if include_high_power_0p50w:
        regime_keys.append("high_power_0p50w")

    regimes: dict[str, dict[str, Any]] = {}
    for key in regime_keys:
        cfg = stage5_compare.POWER_REGIME_DEFAULTS[key]
        target_p_w = float(cfg["target_pumping_power_w"])
        candidate_turbulence_specs = {
            cid: select_turbulence_model(estimate_candidate_reynolds_number(cid, target_p_w))
            for cid in candidates
        }
        regimes[key] = {
            "regime_id": key,
            "target_pumping_power_w": target_p_w,
            "pumping_power_tolerance": float(cfg["pumping_power_tolerance"]),
            "max_pressure_drop_pa": float(cfg["max_pressure_drop_pa"]),
            "reference_candidate_id": str(cfg["reference_candidate_id"]),
            "candidates": list(candidates),
            "candidate_turbulence_specs": candidate_turbulence_specs,
            "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
            "n_simulations_per_grid": len(candidates) * len(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_simulations_two_grid": 2 * len(candidates) * len(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
            "n_simulations_with_fresh_two_grid": 2 * len(candidates) * len(load_cases.ALL_LOCKED_HEAT_MAP_NAMES),
        }

    return {
        "protocol_version": "1.1.0",
        "protocol_id": "openfoam_chtMultiRegionFoam_2regime_falsification",
        "solver": OPENFOAM_SOLVER,
        "evidence_tier": stage5_compare.EVIDENCE_TIER_CHT,
        "locked_envelope": {
            "size_mm": list(cht_gate.DOMAIN_SIZE_MM),
            "solid_material": "copper",
            "k_solid_w_m_k": cht_gate.COPPER_K_W_M_K,
            "fluid": "water",
            "inlet_temperature_c": cht_gate.INLET_TEMP_C,
            "fluid_rho_kg_m3": cht_gate.WATER_RHO_KG_M3,
            "fluid_cp_j_kg_k": cht_gate.WATER_CP_J_KG_K,
            "fluid_mu_pa_s": cht_gate.WATER_MU_PA_S,
            "fluid_k_w_m_k": cht_gate.WATER_K_W_M_K,
            "total_heat_load_w": 100.0,
            "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
            "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
            "max_grid_independence_error_pct": stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
        },
        "tpms_drag_gate": {
            "max_E_f": cht_gate.CHT_TPMS_MAX_DRAG_RATIO_EF,
            "reference_candidate_id": stage5_compare.DEFAULT_REFERENCE_CANDIDATE,
            "policy": "BLOCK_UNIFORM_TPMS_ABOVE_MAX_EF",
        },
        "regions": {
            "fluid": {
                "type": "fluid",
                "thermophysical_model": "heRhoThermo<pureMixture<constTransport<hConstThermo<rhoConst>>>>",
                "turbulence_model": "reynolds_regime_selected",
                "turbulence_selection_rule": {
                    "laminar_max_re_exclusive": float(RE_TRANSITIONAL_MIN),
                    "transitional_re_range": [float(RE_TRANSITIONAL_MIN), float(RE_TURBULENT_MIN)],
                    "turbulent_min_re_inclusive": float(RE_TURBULENT_MIN),
                    "laminar_model": TURBULENCE_MODEL_LAMINAR,
                    "transitional_model": TURBULENCE_MODEL_KOMEGA_SST,
                    "turbulent_model": TURBULENCE_MODEL_KOMEGA_SST,
                    "transitional_sensitivity_required": True,
                    "max_wall_y_plus_turbulent": float(MAX_WALL_Y_PLUS_TURBULENT),
                },
                "inlet_bc": {"U": "flowRateInletVelocity_or_fixedPressure", "T": "fixedValue 298.15 K"},
                "outlet_bc": {"p_rgh": "fixedValue 0 Pa", "U": "zeroGradient", "T": "zeroGradient"},
                "interface_bc": {"T": "compressible::turbulentTemperatureCoupledBaffleMixed"},
            },
            "solid": {
                "type": "solid",
                "thermophysical_model": "heSolidThermo<pureMixture<constIsoSolidTransport<hConstThermo<rhoConst>>>>",
                "bottom_wall_bc": {
                    "T": "externalWallHeatFluxTemperature (mapped 2D q''(x,y) integrating to 100.0 W)",
                },
                "top_and_side_walls_bc": {"T": "zeroGradient (adiabatic)"},
                "interface_bc": {"T": "compressible::turbulentTemperatureCoupledBaffleMixed"},
            },
        },
        "pumping_power_matching": {
            "method": "secant_iteration_on_inlet_pressure_or_flow_rate",
            "objective": "|dP * Q - P_target| / P_target <= 0.02",
            "pressure_ceiling": "dP <= 30000 Pa",
            "convergence_residuals": {"p_rgh": 1e-6, "U": 1e-6, "h": 1e-7},
        },
        "mesh_independence": {
            "coarse_grid": list(grid_validation["coarse"]["grid"]),
            "fine_grid": list(grid_validation["fine"]["grid"]),
            "coarse_voxel_mm": grid_validation["coarse"]["voxel_mm"],
            "fine_voxel_mm": grid_validation["fine"]["voxel_mm"],
            "coarse_cell_spacing_mm": grid_validation["coarse"]["cell_spacing_mm"],
            "fine_cell_spacing_mm": grid_validation["fine"]["cell_spacing_mm"],
            "refinement_ratio": grid_validation["refinement_ratio_by_axis"],
            "min_refinement_ratio": MIN_REFINEMENT_RATIO,
            "min_cells_per_feature": MIN_CELLS_PER_FEATURE,
            "integer_channel_alignment_required": True,
            "candidate_resolution": {
                "coarse": grid_validation["coarse"]["candidates"],
                "fine": grid_validation["fine"]["candidates"],
            },
            "max_allowed_error_pct": stage5_compare.DEFAULT_MAX_CHT_GRID_INDEPENDENCE_ERR_PCT,
            "metric": "max_m |DeltaT_peak_fine(m) - DeltaT_peak_coarse(m)| / DeltaT_peak_fine(m) * 100%",
        },
        "candidates": list(candidates),
        "unseen_heat_maps": list(load_cases.UNSEEN_SHIFTING_HEAT_MAP_NAMES),
        "fresh_confirmation_heat_maps": list(load_cases.FRESH_CONFIRMATION_HEAT_MAP_NAMES),
        "regimes": regimes,
        "required_report_fields": [
            "per_map_peak_temp_rise_k",
            "W_reference_minus_candidate_k",
            "W_fresh_k",
            "E_f",
            "drag_screen_verdict",
            "pumping_power_error_pct",
            "grid_independence_error_pct",
            "turbulence_model",
            "reynolds_number",
            "max_wall_y_plus",
            "per_map_decisions",
            "cht_falsification_verdict",
        ],
    }


def _default_grid_for_candidate(candidate_id: str, grid_level: str) -> tuple[int, int, int]:
    """Return the default coarse or fine uniform grid for a candidate, scaling up
    along x/y when fine-pitch or integer-aligned channels require it."""
    base = DEFAULT_FINE_CELLS if grid_level == "fine" else DEFAULT_COARSE_CELLS
    if candidate_id not in _STRAIGHT_CHANNEL_SPECS:
        return base
    spec = _STRAIGHT_CHANNEL_SPECS[candidate_id]
    half_periods = round(int(spec["n_channels"]) / float(spec["duty_cycle"]))
    require_int_align = bool(spec.get("require_integer_alignment", True))
    min_coarse_ny = MIN_CELLS_PER_FEATURE * half_periods

    def _align_up(ny_val: int) -> int:
        if not require_int_align or ny_val % half_periods == 0:
            return ny_val
        return math.ceil(ny_val / half_periods) * half_periods

    if grid_level == "coarse":
        ny = _align_up(max(base[1], min_coarse_ny))
        if ny == base[1]:
            return base
        return (max(base[0], ny), ny, base[2])

    coarse_ny = _align_up(max(DEFAULT_COARSE_CELLS[1], min_coarse_ny))
    min_fine_ny = max(
        min_coarse_ny,
        math.ceil(coarse_ny * MIN_REFINEMENT_RATIO / half_periods) * half_periods
        if coarse_ny > DEFAULT_COARSE_CELLS[1]
        else base[1],
    )
    ny = _align_up(max(base[1], min_fine_ny))
    if ny == base[1]:
        return base
    return (max(base[0], ny), ny, base[2])


def generate_openfoam_case_spec(
    candidate_id: str,
    target_pumping_power_w: float,
    heat_map_name: str,
    grid_level: str = "fine",
    estimated_reynolds_number: Optional[float] = None,
    grid_cells: Optional[Tuple[int, int, int]] = None,
) -> Dict[str, Any]:
    """Generate a single-case OpenFOAM ``chtMultiRegionFoam`` run specification."""
    if candidate_id not in cht_gate.SUPPORTED_CHT_GEOMETRIES:
        raise ValueError(f"Unsupported candidate '{candidate_id}'")
    if heat_map_name not in load_cases.ALL_LOCKED_HEAT_MAP_NAMES:
        raise ValueError(f"Unsupported heat map '{heat_map_name}'")
    if grid_level not in ("coarse", "fine"):
        raise ValueError(f"grid_level must be 'coarse' or 'fine', got '{grid_level}'")

    regime_id, ref_id = stage5_compare.select_power_regime_reference(target_pumping_power_w)
    selected_grid = (
        grid_cells
        if grid_cells is not None
        else _default_grid_for_candidate(candidate_id, grid_level)
    )
    grid_info = validate_grid_for_candidates(
        selected_grid,
        (candidate_id,),
        grid_label=f"{grid_level}_grid",
    )
    re_est = (
        float(estimated_reynolds_number)
        if estimated_reynolds_number is not None
        else estimate_candidate_reynolds_number(candidate_id, float(target_pumping_power_w))
    )
    turb_spec = select_turbulence_model(re_est)

    return {
        "case_id": f"{candidate_id}_{regime_id}_{heat_map_name}_{grid_level}",
        "solver": OPENFOAM_SOLVER,
        "candidate_id": candidate_id,
        "regime_id": regime_id,
        "reference_candidate_id": ref_id,
        "target_pumping_power_w": float(target_pumping_power_w),
        "max_pressure_drop_pa": stage4_compare.DEFAULT_MAX_PRESSURE_DROP_PA,
        "pumping_power_tolerance": stage4_compare.DEFAULT_PUMPING_POWER_TOLERANCE,
        "heat_map_name": heat_map_name,
        "grid_level": grid_level,
        "grid_cells": list(grid_info["grid"]),
        "voxel_mm": grid_info["voxel_mm"],
        "cell_spacing_mm": grid_info["cell_spacing_mm"],
        "feature_resolution": grid_info["candidates"][candidate_id],
        "estimated_reynolds_number": turb_spec["estimated_reynolds_number"],
        "flow_regime": turb_spec["flow_regime"],
        "turbulence_model": turb_spec["turbulence_model"],
        "max_wall_y_plus_target": turb_spec["max_wall_y_plus_target"],
        "transitional_sensitivity_required": turb_spec["transitional_sensitivity_required"],
        "conditions": {
            **dict(load_cases.LOCKED_BENCHMARK_CONDITIONS),
            "pumping_power_w": float(target_pumping_power_w),
        },
    }


def write_openfoam_protocol_manifest(
    output_path: str,
    include_high_power_0p50w: bool = False,
    candidates: Tuple[str, ...] = cht_gate.CHT_FALSIFICATION_CANDIDATES,
    coarse_grid: Tuple[int, int, int] = DEFAULT_COARSE_CELLS,
    fine_grid: Tuple[int, int, int] = DEFAULT_FINE_CELLS,
) -> Path:
    """Write the OpenFOAM 2-regime CHT falsification protocol manifest to JSON."""
    protocol = build_openfoam_cht_protocol(
        include_high_power_0p50w=include_high_power_0p50w,
        candidates=candidates,
        coarse_grid=coarse_grid,
        fine_grid=fine_grid,
    )
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(protocol, indent=2), encoding="utf-8")
    return path
