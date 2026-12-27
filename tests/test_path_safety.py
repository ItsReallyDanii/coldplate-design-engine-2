"""Unit and CLI boundary tests for candidate ID allowlist and output path containment."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from common.path_safety import safe_child_dir, validate_candidate_id
from stage4_sim import io as stage4_io
from stage4_sim import load_geometry as stage4_load
from stage5_thermal import io as stage5_io
from stage5_thermal import load_cases as stage5_load
from stage6_structural import io as stage6_io
from stage6_structural import load_cases as stage6_load

REPO_ROOT = Path(__file__).resolve().parent.parent


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    src_path = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing}" if existing else src_path
    return env


class TestPathSafetyHelper:
    """Unit tests for validate_candidate_id and safe_child_dir."""

    @pytest.mark.parametrize(
        "candidate_id",
        [
            "candidate_01_diamond_2d_s1127",
            "candidate_02_diamond_2d_s1045",
            "candidate_gyroid_3d_s0000",
            "baseline_uniform_channel_ctrl",
            "A",
            "0",
            "cand-1.2_v3",
            "a" * 128,
        ],
    )
    def test_validate_candidate_id_accepts_valid_names(self, candidate_id: str):
        assert validate_candidate_id(candidate_id) == candidate_id

    @pytest.mark.parametrize(
        "candidate_id",
        [
            "",
            ".",
            "..",
            "../",
            "../escaped",
            "/abs/path",
            "a/b",
            "a\\b",
            "C:foo",
            "C:\\foo",
            "cand\x00id",
            "valid_id\n",
            "-leading_dash",
            ".hidden",
            "_leading_underscore",
            "a" * 129,
            None,
            123,
        ],
    )
    def test_validate_candidate_id_rejects_invalid_inputs(self, candidate_id):
        with pytest.raises(ValueError) as exc_info:
            validate_candidate_id(candidate_id)
        assert repr(candidate_id) in str(exc_info.value)

    def test_safe_child_dir_accepts_valid_child(self, tmp_path: Path):
        base = tmp_path / "output"
        result = safe_child_dir(base, "candidate_01_diamond_2d_s1127")
        assert result == (base / "candidate_01_diamond_2d_s1127").resolve()
        assert result.is_relative_to(base.resolve())

    @pytest.mark.parametrize(
        "bad_id",
        ["../", "/abs/path", "a/b", "a\\b", "..", ".", "", "cand\x00x"],
    )
    def test_safe_child_dir_rejects_traversal(self, tmp_path: Path, bad_id: str):
        base = tmp_path / "output"
        base.mkdir()
        with pytest.raises(ValueError):
            safe_child_dir(base, bad_id)

    def test_safe_child_dir_rejects_symlink_escape(self, tmp_path: Path):
        base = tmp_path / "output"
        outside = tmp_path / "outside"
        base.mkdir()
        outside.mkdir()
        link = base / "escaped_link"
        link.symlink_to(outside)

        with pytest.raises(ValueError) as exc_info:
            safe_child_dir(base, "escaped_link")
        assert "escaped_link" in str(exc_info.value)


class TestStage4PathSafety:
    """Unit tests for Stage 4 candidate ID validation and output containment."""

    def test_get_candidate_identifier_valid(self):
        candidate = {
            "provenance": {
                "stage2_source": {"rank": 1, "family": "diamond_2d", "seed": 1127}
            }
        }
        assert (
            stage4_load.get_candidate_identifier(candidate)
            == "candidate_01_diamond_2d_s1127"
        )

    @pytest.mark.parametrize(
        "family,seed",
        [
            ("x/../../escaped_stage4_canary", 1),
            ("diamond\\..\\escape", 1),
            ("diamond", "1/../../escape"),
        ],
    )
    def test_get_candidate_identifier_rejects_traversal(self, family, seed):
        candidate = {
            "provenance": {"stage2_source": {"rank": 1, "family": family, "seed": seed}}
        }
        with pytest.raises(ValueError):
            stage4_load.get_candidate_identifier(candidate)

    @pytest.mark.parametrize("bad_id", ["../escaped", "/abs/path", "a/b", "a\\b", ".."])
    def test_save_candidate_results_rejects_traversal(
        self, tmp_path: Path, bad_id: str
    ):
        out_dir = tmp_path / "stage4_out"
        out_dir.mkdir()
        dummy_result = {
            "metrics": {},
            "simulation_result": {
                "converged": True,
                "iterations": 1,
                "solve_time_s": 0.01,
                "tolerance": 1e-6,
                "pressure": np.zeros((2, 2, 2)),
                "velocity": {
                    "vx": np.zeros((2, 2, 2)),
                    "vy": np.zeros((2, 2, 2)),
                    "vz": np.zeros((2, 2, 2)),
                },
            },
        }
        with pytest.raises(ValueError):
            stage4_io.save_candidate_results(dummy_result, out_dir, bad_id)
        assert list(tmp_path.iterdir()) == [out_dir]
        assert list(out_dir.iterdir()) == []


class TestStage5PathSafety:
    """Unit tests for Stage 5 candidate ID validation and containment."""

    @pytest.mark.parametrize("bad_id", ["../escaped", "/abs/path", "a/b", "a\\b", ".."])
    def test_load_stage4_candidate_rejects_traversal(self, tmp_path: Path, bad_id: str):
        with pytest.raises(ValueError):
            stage5_load.load_stage4_candidate(str(tmp_path), bad_id)

    @pytest.mark.parametrize("bad_id", ["../escaped", "/abs/path", "a/b", "a\\b", ".."])
    def test_create_output_directory_rejects_traversal(
        self, tmp_path: Path, bad_id: str
    ):
        out_dir = tmp_path / "stage5_out"
        out_dir.mkdir()
        with pytest.raises(ValueError):
            stage5_io.create_output_directory(str(out_dir), bad_id)
        assert list(tmp_path.iterdir()) == [out_dir]
        assert list(out_dir.iterdir()) == []

    def test_load_candidates_for_thermal_raises_on_traversal_manifest(
        self, tmp_path: Path
    ):
        stage4_in = tmp_path / "stage4_in"
        stage4_in.mkdir()
        summary = {
            "n_candidates": 1,
            "candidates": [
                {
                    "candidate_id": "../escaped_stage5_canary",
                    "converged": True,
                    "hydraulic_resistance": 1.0,
                }
            ],
        }
        (stage4_in / "stage4_summary.json").write_text(json.dumps(summary))
        with pytest.raises(ValueError, match="escaped_stage5_canary"):
            stage5_load.load_candidates_for_thermal(str(stage4_in))


class TestStage6PathSafety:
    """Unit tests for Stage 6 candidate ID validation and containment."""

    @pytest.mark.parametrize("bad_id", ["../escaped", "/abs/path", "a/b", "a\\b", ".."])
    def test_load_stage5_candidate_rejects_traversal(self, tmp_path: Path, bad_id: str):
        with pytest.raises(ValueError):
            stage6_load.load_stage5_candidate(str(tmp_path), bad_id)

    @pytest.mark.parametrize("bad_id", ["../escaped", "/abs/path", "a/b", "a\\b", ".."])
    def test_save_candidate_metrics_rejects_traversal(
        self, tmp_path: Path, bad_id: str
    ):
        out_dir = tmp_path / "stage6_out"
        out_dir.mkdir()
        with pytest.raises(ValueError):
            stage6_io.save_candidate_metrics(str(out_dir), bad_id, {"ok": True})
        assert list(tmp_path.iterdir()) == [out_dir]
        assert list(out_dir.iterdir()) == []

    def test_load_candidates_for_structural_raises_on_traversal_manifest(
        self, tmp_path: Path
    ):
        stage5_in = tmp_path / "stage5_in"
        stage5_in.mkdir()
        summary = {
            "n_candidates": 1,
            "candidates": [
                {
                    "candidate_id": "../escaped_stage6_canary",
                    "thermal_resistance_k_w": 0.1,
                }
            ],
        }
        (stage5_in / "stage5_summary.json").write_text(json.dumps(summary))
        with pytest.raises(ValueError, match="escaped_stage6_canary"):
            stage6_load.load_candidates_for_structural(str(stage5_in))


class TestCLIBoundaryVerification:
    """End-to-end CLI boundary verification checks for Stages 4, 5, and 6."""

    def test_stage4_cli_blocks_traversal_family(self, tmp_path: Path):
        stage3_dir = tmp_path / "stage3_in"
        cand_dir = stage3_dir / "candidate_01_valid_s1"
        geom_dir = cand_dir / "geometry"
        geom_dir.mkdir(parents=True)

        volume = np.ones((8, 8, 8), dtype=np.uint8)
        raw_path = geom_dir / "volume.npy"
        np.save(raw_path, volume)

        prov = {
            "stage2_source": {
                "rank": 1,
                "family": "x/../../escaped_stage4_canary",
                "seed": 1,
                "total_score": 100.0,
            },
            "promotion": {
                "volume_metadata": {
                    "type": "3d_diamond_tpms",
                    "height_mm": 2.0,
                    "resolution": 8,
                }
            },
            "exports": {"raw": str(raw_path)},
        }
        (cand_dir / "provenance.json").write_text(json.dumps(prov))
        (stage3_dir / "summary.json").write_text(
            json.dumps({"provenance_records": [prov]})
        )

        stage4_out = tmp_path / "stage4_out"
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "src" / "stage4_sim" / "cli.py"),
                "run",
                str(stage3_dir),
                str(stage4_out),
            ],
            cwd=str(REPO_ROOT),
            env=_cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

        assert proc.returncode != 0
        assert "ValueError" in proc.stderr
        assert "escaped_stage4_canary" in proc.stderr
        assert not (tmp_path / "escaped_stage4_canary_s1" / "metrics.json").exists()
        assert not (tmp_path / "escaped_stage4_canary_s1").exists()

    def test_stage5_cli_blocks_traversal_candidate_id(self, tmp_path: Path):
        stage4_in = tmp_path / "stage4_in"
        stage4_in.mkdir()
        canary_src = tmp_path / "escaped_stage5_canary"
        canary_src.mkdir()

        # Even if a directory exists outside stage4_in, Stage 5 must reject the traversal ID.
        (stage4_in / "stage4_summary.json").write_text(
            json.dumps(
                {
                    "n_candidates": 1,
                    "candidates": [
                        {
                            "candidate_id": "../escaped_stage5_canary",
                            "converged": True,
                            "hydraulic_resistance": 1.0,
                        }
                    ],
                }
            )
        )

        stage5_out = tmp_path / "stage5_out"
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "src" / "stage5_thermal" / "cli.py"),
                "run",
                str(stage4_in),
                "--output",
                str(stage5_out),
            ],
            cwd=str(REPO_ROOT),
            env=_cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

        assert proc.returncode != 0
        assert "ValueError" in proc.stderr
        assert "../escaped_stage5_canary" in proc.stderr
        assert not (canary_src / "thermal_metrics.json").exists()

    def test_stage6_cli_blocks_traversal_candidate_id(self, tmp_path: Path):
        stage5_in = tmp_path / "stage5_in"
        stage5_in.mkdir()
        canary_src = tmp_path / "escaped_stage6_canary"
        canary_src.mkdir()

        (stage5_in / "stage5_summary.json").write_text(
            json.dumps(
                {
                    "n_candidates": 1,
                    "candidates": [
                        {
                            "candidate_id": "../escaped_stage6_canary",
                            "thermal_resistance_k_w": 0.1,
                        }
                    ],
                }
            )
        )

        stage6_out = tmp_path / "stage6_out"
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "src" / "stage6_structural" / "cli.py"),
                "run",
                str(stage5_in),
                "--output",
                str(stage6_out),
            ],
            cwd=str(REPO_ROOT),
            env=_cli_env(),
            capture_output=True,
            text=True,
            check=False,
        )

        assert proc.returncode != 0
        assert "ValueError" in proc.stderr
        assert "../escaped_stage6_canary" in proc.stderr
        assert not (canary_src / "structural_metrics.json").exists()
