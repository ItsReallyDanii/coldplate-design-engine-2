"""Tests for Stage 3 export functionality."""

import os
import struct
import sys
import time
import warnings
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stage3_geometry import export


def _legacy_write_ascii_stl(
    filepath: str, verts: np.ndarray, faces: np.ndarray
) -> None:
    """Reference legacy per-triangle Python loop implementation."""
    with open(filepath, "w") as f:
        f.write("solid geometry\n")
        for face in faces:
            v0, v1, v2 = verts[face[0]], verts[face[1]], verts[face[2]]
            edge1 = v1 - v0
            edge2 = v2 - v0
            normal = np.cross(edge1, edge2)
            norm = np.linalg.norm(normal)
            if norm > 1e-10:
                normal = normal / norm
            else:
                normal = np.array([0, 0, 1])

            f.write(f"  facet normal {normal[0]:.6e} {normal[1]:.6e} {normal[2]:.6e}\n")
            f.write("    outer loop\n")
            f.write(f"      vertex {v0[0]:.6e} {v0[1]:.6e} {v0[2]:.6e}\n")
            f.write(f"      vertex {v1[0]:.6e} {v1[1]:.6e} {v1[2]:.6e}\n")
            f.write(f"      vertex {v2[0]:.6e} {v2[1]:.6e} {v2[2]:.6e}\n")
            f.write("    endloop\n")
            f.write("  endfacet\n")
        f.write("endsolid geometry\n")


def _parse_ascii_stl(filepath: str):
    """Parse an ASCII STL file into header, footer, normals, and vertices."""
    with open(filepath) as f:
        lines = [line.strip() for line in f if line.strip()]

    header = lines[0]
    footer = lines[-1]
    body = lines[1:-1]
    assert len(body) % 7 == 0

    normals = []
    vertices = []
    for i in range(0, len(body), 7):
        facet_line = body[i].split()
        assert facet_line[:2] == ["facet", "normal"]
        normals.append([float(x) for x in facet_line[2:5]])

        assert body[i + 1] == "outer loop"
        tri = []
        for j in range(3):
            v_line = body[i + 2 + j].split()
            assert v_line[0] == "vertex"
            tri.append([float(x) for x in v_line[1:4]])
        vertices.append(tri)
        assert body[i + 5] == "endloop"
        assert body[i + 6] == "endfacet"

    return (
        header,
        footer,
        np.asarray(normals, dtype=np.float64),
        np.asarray(vertices, dtype=np.float64),
    )


class TestExport:
    """Test geometry export functions."""

    def create_test_volume(self, shape=(20, 20, 20)):
        """Create a simple test volume with a channel."""
        volume = np.zeros(shape, dtype=np.uint8)
        nz, ny, nx = shape
        # Create a channel through the middle
        volume[:, ny // 3 : 2 * ny // 3, nx // 3 : 2 * nx // 3] = 1
        return volume

    def test_export_stl(self, tmp_path):
        """Test STL export."""
        volume = self.create_test_volume((20, 20, 20))
        stl_path = tmp_path / "test.stl"

        success = export.export_stl_from_volume(volume, str(stl_path), voxel_size=0.1)

        assert success is True
        assert os.path.exists(stl_path)

        # Check file is not empty
        assert os.path.getsize(stl_path) > 0

        # Check it's ASCII STL format
        with open(stl_path) as f:
            first_line = f.readline()
            assert first_line.startswith("solid")

    def test_export_raw_volume(self, tmp_path):
        """Test raw volume export."""
        volume = self.create_test_volume((20, 20, 20))
        raw_path = tmp_path / "test.npy"

        metadata = {"type": "test", "resolution": 20}

        success = export.export_raw_volume(volume, str(raw_path), metadata)

        assert success is True
        assert os.path.exists(raw_path)

        # Load and verify
        loaded_volume = np.load(raw_path)
        assert np.array_equal(loaded_volume, volume)

        # Check metadata file
        metadata_path = str(raw_path).replace(".npy", "_metadata.json")
        assert os.path.exists(metadata_path)

    def test_get_volume_info(self):
        """Test getting volume info."""
        volume = self.create_test_volume((30, 30, 30))

        info = export.get_volume_info(volume)

        assert info["shape"] == (30, 30, 30)
        assert info["dtype"] == "uint8"
        assert 0 < info["porosity"] < 1
        assert info["fluid_voxels"] > 0
        assert info["solid_voxels"] > 0
        assert info["total_voxels"] == 30 * 30 * 30
        assert info["fluid_voxels"] + info["solid_voxels"] == info["total_voxels"]

    def test_export_stl_empty_volume(self, tmp_path):
        """Test STL export with empty volume."""
        volume = np.zeros((10, 10, 10), dtype=np.uint8)
        stl_path = tmp_path / "empty.stl"

        # Should handle gracefully (might fail or create empty STL)
        # Just ensure it doesn't crash
        try:
            export.export_stl_from_volume(volume, str(stl_path))
        except (ValueError, RuntimeError, OSError) as exc:
            assert isinstance(exc, (ValueError, RuntimeError, OSError))

    def test_export_stl_full_volume(self, tmp_path):
        """Test STL export with full volume."""
        volume = np.ones((10, 10, 10), dtype=np.uint8)
        stl_path = tmp_path / "full.stl"

        # Should handle gracefully
        try:
            success = export.export_stl_from_volume(volume, str(stl_path))
            # If succeeds, file should exist
            if success:
                assert os.path.exists(stl_path)
        except (ValueError, RuntimeError, OSError) as exc:
            assert isinstance(exc, (ValueError, RuntimeError, OSError))

    def test_export_stl_ascii_matches_legacy(self, tmp_path):
        """Verify default ASCII STL structure, vertices, and normals match legacy math."""
        from skimage import measure

        volume = self.create_test_volume((20, 20, 20))
        voxel_size = 0.25
        verts, faces, _, _ = measure.marching_cubes(
            volume, level=0.5, spacing=(voxel_size, voxel_size, voxel_size)
        )

        new_stl = tmp_path / "vectorized.stl"
        legacy_stl = tmp_path / "legacy.stl"

        assert (
            export.export_stl_from_volume(volume, str(new_stl), voxel_size=voxel_size)
            is True
        )
        _legacy_write_ascii_stl(str(legacy_stl), verts, faces)

        new_header, new_footer, new_normals, new_verts = _parse_ascii_stl(str(new_stl))
        leg_header, leg_footer, leg_normals, leg_verts = _parse_ascii_stl(
            str(legacy_stl)
        )

        assert new_header == "solid geometry"
        assert new_footer == "endsolid geometry"
        assert new_header == leg_header
        assert new_footer == leg_footer
        assert len(new_normals) == len(faces)
        np.testing.assert_allclose(new_verts, leg_verts, rtol=1e-6, atol=1e-6)
        np.testing.assert_allclose(new_normals, leg_normals, rtol=1e-5, atol=1e-6)

    def test_export_stl_degenerate_zero_area_normal_fallback(self, tmp_path):
        """Degenerate zero-area triangles fall back to [0, 0, 1] without warnings."""
        verts = np.array(
            [
                [0.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [2.0, 0.0, 0.0],  # collinear with v0, v1
                [0.0, 0.0, 0.0],  # duplicate
                [1e-12, 0.0, 0.0],  # tiny norm <= 1e-10
                [0.0, 1e-12, 0.0],
            ],
            dtype=np.float32,
        )
        faces = np.array(
            [
                [0, 1, 2],  # valid -> normal [0, 0, 1]
                [0, 2, 1],  # valid -> normal [0, 0, -1]
                [0, 1, 3],  # collinear -> zero area -> fallback [0, 0, 1]
                [0, 0, 4],  # identical vertices -> zero area -> fallback [0, 0, 1]
                [0, 5, 6],  # norm = 1e-24 <= 1e-10 -> fallback [0, 0, 1]
            ],
            dtype=np.int32,
        )
        dummy_volume = np.zeros((4, 4, 4), dtype=np.uint8)
        expected_normals = np.array(
            [
                [0.0, 0.0, 1.0],
                [0.0, 0.0, -1.0],
                [0.0, 0.0, 1.0],
                [0.0, 0.0, 1.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )

        ascii_path = tmp_path / "degen_ascii.stl"
        binary_path = tmp_path / "degen_binary.stl"

        with patch(
            "skimage.measure.marching_cubes",
            return_value=(verts, faces, np.zeros_like(verts), np.zeros(len(verts))),
        ):
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                assert (
                    export.export_stl_from_volume(
                        dummy_volume, str(ascii_path), binary=False
                    )
                    is True
                )
                assert (
                    export.export_stl_from_volume(
                        dummy_volume, str(binary_path), binary=True
                    )
                    is True
                )

        _, _, ascii_normals, ascii_verts = _parse_ascii_stl(str(ascii_path))
        np.testing.assert_allclose(ascii_normals, expected_normals, atol=1e-6)
        assert np.all(np.isfinite(ascii_normals))
        np.testing.assert_allclose(ascii_verts, verts[faces], atol=1e-6)

        with open(binary_path, "rb") as f:
            raw = f.read()
        count = struct.unpack("<I", raw[80:84])[0]
        assert count == len(faces)
        records = np.frombuffer(raw[84:], dtype=export._BINARY_STL_DTYPE)
        np.testing.assert_allclose(records["normal"], expected_normals, atol=1e-6)
        assert np.all(np.isfinite(records["normal"]))

    def test_export_stl_binary(self, tmp_path):
        """Verify binary=True header, uint32 triangle count, record layout, and accuracy."""
        volume = self.create_test_volume((20, 20, 20))
        ascii_path = tmp_path / "mesh_ascii.stl"
        binary_path = tmp_path / "mesh_binary.stl"

        assert (
            export.export_stl_from_volume(
                volume, str(ascii_path), voxel_size=0.25, binary=False
            )
            is True
        )
        assert (
            export.export_stl_from_volume(
                volume, str(binary_path), voxel_size=0.25, binary=True
            )
            is True
        )

        _, _, ascii_normals, ascii_verts = _parse_ascii_stl(str(ascii_path))
        n_faces = len(ascii_normals)
        assert n_faces > 0

        with open(binary_path, "rb") as f:
            raw = f.read()

        # Exact binary STL size: 80-byte header + 4-byte count + 50 bytes per triangle
        assert len(raw) == 84 + 50 * n_faces

        # 80-byte header must NOT start with "solid" so parsers treat it as binary
        header = raw[:80]
        assert len(header) == 80
        assert not header.lstrip().lower().startswith(b"solid")

        tri_count = struct.unpack("<I", raw[80:84])[0]
        assert tri_count == n_faces

        records = np.frombuffer(raw[84:], dtype=export._BINARY_STL_DTYPE)
        assert len(records) == n_faces
        assert np.all(records["attr"] == 0)
        np.testing.assert_allclose(
            records["normal"], ascii_normals, rtol=1e-5, atol=1e-6
        )
        np.testing.assert_allclose(records["verts"], ascii_verts, rtol=1e-5, atol=1e-6)

    def test_export_stl_empty_faces(self, tmp_path):
        """Empty face arrays produce valid header+footer ASCII and 84-byte binary STL files."""
        empty_verts = np.empty((0, 3), dtype=np.float32)
        empty_faces = np.empty((0, 3), dtype=np.int32)
        dummy_volume = np.zeros((4, 4, 4), dtype=np.uint8)

        ascii_path = tmp_path / "empty_faces_ascii.stl"
        binary_path = tmp_path / "empty_faces_binary.stl"

        with patch(
            "skimage.measure.marching_cubes",
            return_value=(
                empty_verts,
                empty_faces,
                empty_verts,
                np.empty((0,), dtype=np.float32),
            ),
        ):
            assert (
                export.export_stl_from_volume(
                    dummy_volume, str(ascii_path), binary=False
                )
                is True
            )
            assert (
                export.export_stl_from_volume(
                    dummy_volume, str(binary_path), binary=True
                )
                is True
            )

        with open(ascii_path) as f:
            assert f.read() == "solid geometry\nendsolid geometry\n"

        with open(binary_path, "rb") as f:
            raw = f.read()
        assert len(raw) == 84
        assert not raw[:80].lstrip().lower().startswith(b"solid")
        assert struct.unpack("<I", raw[80:84])[0] == 0

    def test_export_stl_vectorized_faster_than_legacy(self, tmp_path):
        """Vectorized ASCII and binary STL exports outperform the legacy loop on multi-thousand-triangle meshes."""
        rng = np.random.default_rng(42)
        n_tris = 10_000
        verts = rng.random((n_tris * 3, 3), dtype=np.float32)
        faces = np.arange(n_tris * 3, dtype=np.int32).reshape(n_tris, 3)

        legacy_path = tmp_path / "bench_legacy.stl"
        ascii_path = tmp_path / "bench_ascii.stl"
        binary_path = tmp_path / "bench_binary.stl"

        t0 = time.perf_counter()
        _legacy_write_ascii_stl(str(legacy_path), verts, faces)
        legacy_elapsed = time.perf_counter() - t0

        t0 = time.perf_counter()
        tris, normals = export._compute_triangles_and_normals(verts, faces)
        export._write_ascii_stl(str(ascii_path), tris, normals)
        ascii_elapsed = time.perf_counter() - t0

        t0 = time.perf_counter()
        tris, normals = export._compute_triangles_and_normals(verts, faces)
        export._write_binary_stl(str(binary_path), tris, normals)
        binary_elapsed = time.perf_counter() - t0

        assert ascii_elapsed < legacy_elapsed
        assert binary_elapsed < ascii_elapsed
        assert os.path.getsize(binary_path) == 84 + 50 * n_tris
