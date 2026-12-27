"""Tests for Stage 4 geometry loading."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from common.path_safety import resolve_confined_path
from stage4_sim import load_geometry


class TestGeometryLoading:
    """Test loading Stage 3 outputs."""

    def create_mock_stage3_output(self, tmpdir):
        """Create mock Stage 3 output structure."""
        stage3_dir = Path(tmpdir) / "stage3_test"
        stage3_dir.mkdir()

        # Create summary.json
        summary = {
            "provenance_records": [
                {
                    "timestamp": "2026-03-06T10:00:00+00:00",
                    "stage": "stage3_geometry",
                    "schema_version": "1.0",
                    "stage2_source": {
                        "rank": 1,
                        "family": "diamond_2d",
                        "seed": 1001,
                        "mask_id": "diamond_2d_s1001_eval1",
                        "total_score": 2000.0,
                        "is_valid": True,
                        "params": {"threshold": -0.15, "wavelength_px": 15.5},
                        "metrics": {
                            "porosity": 0.65,
                            "heat_exchange_area_proxy": 2000.0,
                            "hydraulic_resistance_proxy": 0.5,
                            "flow_connectivity_score": 1.0,
                            "dead_zone_fraction": 0.0,
                        },
                    },
                    "promotion": {
                        "volume_metadata": {
                            "type": "3d_diamond_tpms",
                            "threshold": -0.15,
                            "wavelength_px": 15.5,
                            "porosity": 0.60,
                            "height_mm": 2.0,
                            "resolution": 20,
                            "dimensions": {"nx": 20, "ny": 20, "nz": 20},
                        },
                        "success": True,
                        "errors": [],
                    },
                    "validation": {
                        "porosity": 0.60,
                        "connectivity": {"is_connected": True},
                    },
                    "exports": {
                        "stl": str(
                            stage3_dir
                            / "candidate_01_diamond_2d_s1001/geometry/geometry.stl"
                        ),
                        "raw": str(
                            stage3_dir
                            / "candidate_01_diamond_2d_s1001/geometry/volume.npy"
                        ),
                    },
                },
                {
                    "timestamp": "2026-03-06T10:01:00+00:00",
                    "stage": "stage3_geometry",
                    "schema_version": "1.0",
                    "stage2_source": {
                        "rank": 2,
                        "family": "gyroid_2d",
                        "seed": 1002,
                        "mask_id": "gyroid_2d_s1002_eval2",
                        "total_score": 1900.0,
                        "is_valid": True,
                        "params": {"threshold": -0.10, "wavelength_px": 16.0},
                        "metrics": {
                            "porosity": 0.70,
                            "heat_exchange_area_proxy": 1900.0,
                            "hydraulic_resistance_proxy": 0.45,
                            "flow_connectivity_score": 1.0,
                            "dead_zone_fraction": 0.0,
                        },
                    },
                    "promotion": {
                        "volume_metadata": {
                            "type": "3d_gyroid_tpms",
                            "threshold": -0.10,
                            "wavelength_px": 16.0,
                            "porosity": 0.65,
                            "height_mm": 2.0,
                            "resolution": 20,
                            "dimensions": {"nx": 20, "ny": 20, "nz": 20},
                        },
                        "success": True,
                        "errors": [],
                    },
                    "validation": {
                        "porosity": 0.65,
                        "connectivity": {"is_connected": True},
                    },
                    "exports": {
                        "stl": str(
                            stage3_dir
                            / "candidate_02_gyroid_2d_s1002/geometry/geometry.stl"
                        ),
                        "raw": str(
                            stage3_dir
                            / "candidate_02_gyroid_2d_s1002/geometry/volume.npy"
                        ),
                    },
                },
            ]
        }

        with open(stage3_dir / "summary.json", "w") as f:
            json.dump(summary, f)

        # Create candidate directories and volume files
        rng = np.random.default_rng(42)
        for _i, prov in enumerate(summary["provenance_records"]):
            candidate_dir = Path(prov["exports"]["raw"]).parent.parent
            candidate_dir.mkdir(parents=True, exist_ok=True)
            geometry_dir = candidate_dir / "geometry"
            geometry_dir.mkdir(parents=True, exist_ok=True)

            # Create mock volume (20x20x20 with ~60% porosity)
            volume = rng.random((20, 20, 20)) < 0.6
            volume = volume.astype(np.uint8)
            np.save(geometry_dir / "volume.npy", volume)

            # Create provenance.json
            with open(candidate_dir / "provenance.json", "w") as f:
                json.dump(prov, f)

        return stage3_dir

    def test_load_stage3_summary(self, tmpdir):
        """Test loading Stage 3 summary file."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)

        summary = load_geometry.load_stage3_summary(stage3_dir)

        assert "provenance_records" in summary
        assert len(summary["provenance_records"]) == 2

    def test_load_stage3_summary_missing(self, tmpdir):
        """Test error when summary.json is missing."""
        stage3_dir = Path(tmpdir) / "empty"
        stage3_dir.mkdir()

        with pytest.raises(FileNotFoundError):
            load_geometry.load_stage3_summary(stage3_dir)

    def test_select_top_k_candidates(self, tmpdir):
        """Test selecting top k candidates."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)
        summary = load_geometry.load_stage3_summary(stage3_dir)

        top_1 = load_geometry.select_top_k_candidates(summary, k=1)
        assert len(top_1) == 1
        assert top_1[0]["stage2_source"]["rank"] == 1

        top_2 = load_geometry.select_top_k_candidates(summary, k=2)
        assert len(top_2) == 2

    def test_load_candidate_geometry(self, tmpdir):
        """Test loading a single candidate's geometry."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)

        candidate_dir = stage3_dir / "candidate_01_diamond_2d_s1001"

        candidate = load_geometry.load_candidate_geometry(candidate_dir)

        assert "volume" in candidate
        assert "provenance" in candidate
        assert "metadata" in candidate
        assert isinstance(candidate["volume"], np.ndarray)
        assert candidate["volume"].shape == (20, 20, 20)

    def test_load_candidates_for_simulation(self, tmpdir):
        """Test loading all candidates for simulation."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)

        # Load all
        candidates = load_geometry.load_candidates_for_simulation(stage3_dir)
        assert len(candidates) == 2

        # Load top 1
        candidates = load_geometry.load_candidates_for_simulation(stage3_dir, top_k=1)
        assert len(candidates) == 1

    def test_get_candidate_identifier(self, tmpdir):
        """Test getting candidate identifier."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)
        candidates = load_geometry.load_candidates_for_simulation(stage3_dir, top_k=1)

        candidate_id = load_geometry.get_candidate_identifier(candidates[0])
        assert candidate_id == "candidate_01_diamond_2d_s1001"

    def test_get_candidate_score(self, tmpdir):
        """Test getting candidate score."""
        stage3_dir = self.create_mock_stage3_output(tmpdir)
        candidates = load_geometry.load_candidates_for_simulation(stage3_dir, top_k=1)

        score = load_geometry.get_candidate_score(candidates[0])
        assert score == 2000.0


class TestPathConfinement:
    """Regression tests for shared path confinement and Stage 4 bundle isolation."""

    def test_resolve_confined_path_allows_in_root_variants(self, tmp_path, monkeypatch):
        """Absolute, CWD-relative, and root-relative in-bundle paths are accepted."""
        root = tmp_path / "results" / "stage3_smoke"
        target = root / "candidate_01" / "geometry" / "volume.npy"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"")

        # Absolute path inside root
        assert resolve_confined_path(str(target), root) == target.resolve()

        # CWD-relative path (matches Stage 3 default export format)
        monkeypatch.chdir(tmp_path)
        assert (
            resolve_confined_path(
                "results/stage3_smoke/candidate_01/geometry/volume.npy", root
            )
            == target.resolve()
        )

        # Root-relative path
        assert (
            resolve_confined_path("candidate_01/geometry/volume.npy", root)
            == target.resolve()
        )

    def test_resolve_confined_path_rejects_escapes_and_symlinks(self, tmp_path):
        """Outside absolute paths, ../ traversals, escaping symlinks, and empty paths raise ValueError."""
        root = tmp_path / "stage3"
        root.mkdir()
        outside = tmp_path / "outside.npy"
        outside.write_bytes(b"")

        symlink_file = root / "escape.npy"
        symlink_file.symlink_to(outside)

        broken_symlink = root / "broken_escape.npy"
        broken_symlink.symlink_to(tmp_path / "nonexistent_outside.npy")

        for bad_path in [
            "",
            "   ",
            None,
            str(outside),
            str(root / ".." / "outside.npy"),
            "../outside.npy",
            str(symlink_file),
            str(broken_symlink),
        ]:
            with pytest.raises(ValueError):
                resolve_confined_path(bad_path, root)

    def test_stage4_accepts_cwd_relative_in_bundle_raw_path(
        self, tmp_path, monkeypatch
    ):
        """Stage 4 continues to accept CWD-relative exports.raw paths inside stage3_dir."""
        stage3_dir = tmp_path / "results" / "stage3_geometry_smoke"
        cand_dir = stage3_dir / "candidate_01_diamond_2d_s1001"
        geom_dir = cand_dir / "geometry"
        geom_dir.mkdir(parents=True)

        rel_raw = "results/stage3_geometry_smoke/candidate_01_diamond_2d_s1001/geometry/volume.npy"
        vol = np.ones((8, 8, 8), dtype=np.uint8)
        np.save(geom_dir / "volume.npy", vol)

        prov = {
            "stage2_source": {
                "rank": 1,
                "family": "diamond_2d",
                "seed": 1001,
                "total_score": 100.0,
            },
            "promotion": {"volume_metadata": {"porosity": 1.0}},
            "exports": {"raw": rel_raw},
        }
        with open(cand_dir / "provenance.json", "w") as f:
            json.dump(prov, f)
        with open(stage3_dir / "summary.json", "w") as f:
            json.dump({"provenance_records": [prov]}, f)

        monkeypatch.chdir(tmp_path)
        candidates = load_geometry.load_candidates_for_simulation(
            Path("results/stage3_geometry_smoke")
        )
        assert len(candidates) == 1
        assert candidates[0]["volume"].shape == (8, 8, 8)

    def test_stage4_rejects_outside_absolute_traversal_and_symlink_exports(
        self, tmp_path
    ):
        """Outside absolute paths, ../ traversals, shallow paths, and escaping symlinks raise ValueError."""
        stage3_dir = tmp_path / "stage3_bundle"
        stage3_dir.mkdir()

        outside_cand = tmp_path / "outside_s4"
        (outside_cand / "geometry").mkdir(parents=True)
        np.save(
            outside_cand / "geometry" / "volume.npy", np.ones((4, 4, 4), dtype=np.uint8)
        )
        with open(outside_cand / "provenance.json", "w") as f:
            json.dump({"canary": "OUTSIDE_STAGE3_CANARY_9821"}, f)

        # Symlink inside stage3_dir pointing to outside candidate directory
        symlink_cand = stage3_dir / "candidate_symlink"
        symlink_cand.symlink_to(outside_cand)

        attack_raw_paths = [
            str(outside_cand / "geometry" / "volume.npy"),
            str(stage3_dir / ".." / "outside_s4" / "geometry" / "volume.npy"),
            "../outside_s4/geometry/volume.npy",
            str(symlink_cand / "geometry" / "volume.npy"),
            # Shallow path whose parent.parent equals stage3_dir itself
            str(stage3_dir / "geometry" / "volume.npy"),
        ]

        for raw_path in attack_raw_paths:
            with open(stage3_dir / "summary.json", "w") as f:
                json.dump({"provenance_records": [{"exports": {"raw": raw_path}}]}, f)
            with pytest.raises(ValueError):
                load_geometry.load_candidates_for_simulation(stage3_dir)

    def test_load_candidate_geometry_rejects_internal_escaping_symlinks(self, tmp_path):
        """Symlinks for provenance.json or geometry/volume.npy escaping candidate_dir raise ValueError."""
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        outside_prov = outside_dir / "provenance.json"
        outside_prov.write_text(json.dumps({"canary": "SECRET"}))
        outside_vol = outside_dir / "volume.npy"
        np.save(outside_vol, np.ones((4, 4, 4), dtype=np.uint8))

        # Case 1: provenance.json symlink escapes candidate_dir
        cand1 = tmp_path / "cand_prov_symlink"
        (cand1 / "geometry").mkdir(parents=True)
        (cand1 / "provenance.json").symlink_to(outside_prov)
        np.save(cand1 / "geometry" / "volume.npy", np.ones((4, 4, 4), dtype=np.uint8))
        with pytest.raises(ValueError):
            load_geometry.load_candidate_geometry(cand1)

        # Case 2: geometry/volume.npy symlink escapes candidate_dir
        cand2 = tmp_path / "cand_vol_symlink"
        (cand2 / "geometry").mkdir(parents=True)
        (cand2 / "provenance.json").write_text(
            json.dumps({"promotion": {"volume_metadata": {}}})
        )
        (cand2 / "geometry" / "volume.npy").symlink_to(outside_vol)
        with pytest.raises(ValueError):
            load_geometry.load_candidate_geometry(cand2)

    def test_stage4_cli_rejects_outside_canary_provenance(self, tmp_path):
        """CLI run fails and never leaks outside canary provenance.json into stage4 output."""
        stage3_dir = tmp_path / "stage3_poisoned"
        stage3_dir.mkdir()
        stage4_out = tmp_path / "stage4_out"

        outside_s4 = tmp_path / "outside_s4"
        (outside_s4 / "geometry").mkdir(parents=True)
        np.save(
            outside_s4 / "geometry" / "volume.npy", np.ones((6, 6, 6), dtype=np.uint8)
        )
        with open(outside_s4 / "provenance.json", "w") as f:
            json.dump(
                {
                    "canary": "OUTSIDE_STAGE3_CANARY_9821",
                    "stage2_source": {
                        "rank": 1,
                        "family": "diamond_2d",
                        "seed": 999,
                        "total_score": 1.0,
                    },
                    "promotion": {"volume_metadata": {}},
                },
                f,
            )

        with open(stage3_dir / "summary.json", "w") as f:
            json.dump(
                {
                    "provenance_records": [
                        {
                            "exports": {
                                "raw": str(outside_s4 / "geometry" / "volume.npy")
                            }
                        }
                    ]
                },
                f,
            )

        cli_path = os.path.join(
            os.path.dirname(__file__), "..", "src", "stage4_sim", "cli.py"
        )
        src_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{src_path}{os.pathsep}{existing}" if existing else src_path
        )
        proc = subprocess.run(
            [sys.executable, cli_path, "run", str(stage3_dir), str(stage4_out)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode != 0
        assert "ValueError" in proc.stderr
        leaked_files = (
            list(stage4_out.rglob("provenance.json")) if stage4_out.exists() else []
        )
        assert leaked_files == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
