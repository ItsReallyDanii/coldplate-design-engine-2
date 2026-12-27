"""Unit tests for Stage 3 CLI commands (run_smoke and run_promote)."""

import argparse
import csv
import json
import struct
from pathlib import Path
from typing import Dict, List

import numpy as np

from stage3_geometry import cli, promote

CSV_FIELDNAMES = [
    "rank",
    "method",
    "family",
    "total_score",
    "total_objective",
    "total_penalty",
    "is_valid",
    "evaluation_num",
    "seed",
    "mask_id",
    "param_threshold",
    "param_wavelength_px",
    "param_num_channels",
    "param_channel_width_fraction",
    "param_channel_width_px",
    "param_num_passes",
    "porosity",
]


def _write_stage2_csv(csv_path: Path, rows: List[Dict[str, object]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            full_row = {field: "" for field in CSV_FIELDNAMES}
            full_row.update(row)
            writer.writerow(full_row)


def _diamond_row(rank: int = 1, seed: int = 42) -> Dict[str, object]:
    return {
        "rank": rank,
        "method": "random",
        "family": "diamond_2d",
        "total_score": 120.0,
        "total_objective": 120.0,
        "total_penalty": 0.0,
        "is_valid": "True",
        "evaluation_num": rank,
        "seed": seed,
        "mask_id": f"mask_{rank}",
        "param_threshold": "-0.1",
        "param_wavelength_px": "15.0",
        "porosity": "0.5",
    }


def _straight_row(rank: int = 2, seed: int = 43) -> Dict[str, object]:
    return {
        "rank": rank,
        "method": "random",
        "family": "straight_channel",
        "total_score": 100.0,
        "total_objective": 100.0,
        "total_penalty": 0.0,
        "is_valid": "True",
        "evaluation_num": rank,
        "seed": seed,
        "mask_id": f"mask_{rank}",
        "param_num_channels": "3",
        "param_channel_width_fraction": "0.4",
        "porosity": "0.4",
    }


def _serpentine_row(rank: int = 1, seed: int = 99) -> Dict[str, object]:
    return {
        "rank": rank,
        "method": "random",
        "family": "serpentine_channel",
        "total_score": 110.0,
        "total_objective": 110.0,
        "total_penalty": 0.0,
        "is_valid": "True",
        "evaluation_num": rank,
        "seed": seed,
        "mask_id": f"mask_{rank}",
        "param_channel_width_px": "10",
        "param_num_passes": "3",
        "porosity": "0.35",
    }


def _unsupported_row(rank: int = 2, seed: int = 77) -> Dict[str, object]:
    return {
        "rank": rank,
        "method": "random",
        "family": "unsupported_family",
        "total_score": 50.0,
        "total_objective": 50.0,
        "total_penalty": 0.0,
        "is_valid": "True",
        "evaluation_num": rank,
        "seed": seed,
        "mask_id": f"mask_{rank}",
        "porosity": "0.5",
    }


def _disconnected_serpentine_promoter(candidate, height_mm=2.0, resolution=20):
    """Return a disconnected serpentine volume that fails single-continuous-path gating."""
    vol = np.zeros((resolution, resolution, resolution), dtype=np.uint8)
    vol[2:6, 2:6, 0:4] = 1
    vol[10:14, 10:14, -4:] = 1
    metadata = {
        "type": "3d_serpentine_channel",
        "porosity": float(np.mean(vol)),
        "height_mm": height_mm,
        "resolution": resolution,
        "candidate_rank": candidate["rank"],
        "candidate_seed": candidate["seed"],
        "candidate_family": candidate["family"],
        "candidate_score": candidate["total_score"],
        "stage2_params": candidate["params"],
    }
    return vol, metadata, None


def _assert_valid_binary_stl(stl_path: Path) -> int:
    """Assert that stl_path is a valid little-endian binary STL and return triangle count."""
    raw = stl_path.read_bytes()
    assert len(raw) >= 84
    header = raw[:80]
    assert len(header) == 80
    assert not header.lstrip().lower().startswith(b"solid")
    n_triangles = struct.unpack("<I", raw[80:84])[0]
    assert n_triangles > 0
    assert len(raw) == 84 + 50 * n_triangles
    return n_triangles


class TestRunSmoke:
    """Unit tests for stage3_geometry.cli.run_smoke."""

    def test_missing_stage2_csv_returns_error(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)

        rc = cli.run_smoke(argparse.Namespace())
        out = capsys.readouterr().out

        assert rc == 1
        assert "ERROR: Stage 2 results not found" in out
        assert "Run Stage 2 first: python src/stage2_inverse/cli.py smoke" in out

    def test_smoke_promotion_manifest_provenance_and_summary(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.chdir(tmp_path)
        csv_path = tmp_path / "results/stage2_inverse/best_candidates.csv"
        _write_stage2_csv(
            csv_path, [_diamond_row(1, 42), _straight_row(2, 43), _diamond_row(3, 44)]
        )

        rc = cli.run_smoke(argparse.Namespace())
        out = capsys.readouterr().out

        assert rc == 0
        out_dir = tmp_path / "results/stage3_geometry_smoke"

        # Manifest created with top 2 candidates
        manifest = json.loads((out_dir / "run_manifest.json").read_text())
        assert manifest["num_candidates"] == 2
        assert manifest["candidate_ranks"] == [1, 2]
        assert manifest["candidate_families"] == ["diamond_2d", "straight_channel"]
        assert manifest["config"]["top_k"] == 2
        assert "remediation" in manifest["config"]

        # Candidate artifacts exported; validation_report.json omitted in smoke mode
        cand1_dir = out_dir / "candidate_01_diamond_2d_s42"
        cand1_stl = cand1_dir / "geometry/geometry.stl"
        assert cand1_stl.exists()
        _assert_valid_binary_stl(cand1_stl)
        assert (cand1_dir / "geometry/volume.npy").exists()
        assert (cand1_dir / "provenance.json").exists()
        assert not (cand1_dir / "validation/validation_report.json").exists()

        cand2_stl = out_dir / "candidate_02_straight_channel_s43/geometry/geometry.stl"
        assert cand2_stl.exists()
        _assert_valid_binary_stl(cand2_stl)

        # Summary markdown and JSON created
        assert (out_dir / "summary.md").exists()
        summary_json = json.loads((out_dir / "summary.json").read_text())
        assert len(summary_json["provenance_records"]) == 2

        # Smoke-specific stdout lines preserved
        assert "=== Stage 3 Smoke Test ===" in out
        assert "Porosity:" in out
        assert "=== Smoke Test Complete ===" in out
        assert "Summary: results/stage3_geometry_smoke/summary.md" in out

    def test_smoke_serpentine_gating_and_failed_promotion(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.chdir(tmp_path)
        csv_path = tmp_path / "results/stage2_inverse/best_candidates.csv"
        _write_stage2_csv(csv_path, [_serpentine_row(1, 99), _unsupported_row(2, 77)])

        real_promote = promote.promote_candidate_to_3d

        def fake_promote(candidate, height_mm=2.0, resolution=20):
            if candidate["family"] == "serpentine_channel":
                return _disconnected_serpentine_promoter(
                    candidate, height_mm, resolution
                )
            return real_promote(candidate, height_mm=height_mm, resolution=resolution)

        monkeypatch.setattr(promote, "promote_candidate_to_3d", fake_promote)

        rc = cli.run_smoke(argparse.Namespace())
        out = capsys.readouterr().out

        assert rc == 0
        out_dir = tmp_path / "results/stage3_geometry_smoke"
        serp_dir = out_dir / "candidate_01_serpentine_channel_s99"

        assert (
            "FAILED: Serpentine volume failed single continuous inlet-to-outlet path check; skipping artifact export"
            in out
        )
        assert "FAILED: Unsupported family: unsupported_family" in out
        assert "  - " in out  # Per-error validation lines printed in smoke mode

        # Artifacts skipped for gated serpentine candidate
        assert not (serp_dir / "geometry/geometry.stl").exists()
        assert not (serp_dir / "geometry/volume.npy").exists()
        assert not (serp_dir / "provenance.json").exists()

        summary_json = json.loads((out_dir / "summary.json").read_text())
        assert len(summary_json["provenance_records"]) == 2
        assert summary_json["provenance_records"][0]["exports"] == {}
        assert summary_json["provenance_records"][0]["promotion"]["success"] is False
        assert summary_json["provenance_records"][1]["promotion"]["success"] is False


class TestRunPromote:
    """Unit tests for stage3_geometry.cli.run_promote."""

    def test_missing_stage2_csv_returns_error(self, tmp_path, capsys):
        cfg_path = tmp_path / "promote.yaml"
        cfg_path.write_text(f"stage2_results: {tmp_path / 'missing.csv'}\n")

        rc = cli.run_promote(argparse.Namespace(config=str(cfg_path)))
        out = capsys.readouterr().out

        assert rc == 1
        assert "ERROR: Stage 2 results not found" in out
        assert "Run Stage 2 first" not in out

    def test_promote_manifest_validation_report_provenance_and_summary(
        self, tmp_path, capsys
    ):
        csv_path = tmp_path / "stage2/best_candidates.csv"
        out_dir = tmp_path / "stage3_out"
        _write_stage2_csv(csv_path, [_diamond_row(1, 42), _straight_row(2, 43)])

        cfg_path = tmp_path / "promote.yaml"
        cfg_path.write_text(
            f"stage2_results: {csv_path}\n"
            f"output_dir: {out_dir}\n"
            "top_k: 2\n"
            "resolution: 20\n"
            "height_mm: 2.0\n"
            "voxel_size_mm: 0.25\n"
        )

        rc = cli.run_promote(argparse.Namespace(config=str(cfg_path)))
        out = capsys.readouterr().out

        assert rc == 0

        # Manifest created with remediation metadata
        manifest = json.loads((out_dir / "run_manifest.json").read_text())
        assert manifest["num_candidates"] == 2
        assert manifest["candidate_families"] == ["diamond_2d", "straight_channel"]
        assert "remediation" in manifest["config"]

        # Candidate artifacts including validation_report.json written by run_promote
        cand1_dir = out_dir / "candidate_01_diamond_2d_s42"
        cand1_stl = cand1_dir / "geometry/geometry.stl"
        assert cand1_stl.exists()
        _assert_valid_binary_stl(cand1_stl)
        assert (cand1_dir / "geometry/volume.npy").exists()
        assert (cand1_dir / "provenance.json").exists()
        val_report_path = cand1_dir / "validation/validation_report.json"
        assert val_report_path.exists()
        val_report = json.loads(val_report_path.read_text())
        assert "results" in val_report and "errors" in val_report

        cand2_stl = out_dir / "candidate_02_straight_channel_s43/geometry/geometry.stl"
        assert cand2_stl.exists()
        _assert_valid_binary_stl(cand2_stl)

        # Summary markdown and JSON created
        assert (out_dir / "summary.md").exists()
        summary_json = json.loads((out_dir / "summary.json").read_text())
        assert len(summary_json["provenance_records"]) == 2

        # Promote-specific stdout lines preserved (omits Porosity and Summary path)
        assert "=== Stage 3 Full Promotion ===" in out
        assert "=== Promotion Complete ===" in out
        assert f"Results saved to {out_dir}" in out
        assert "Porosity:" not in out
        assert f"Summary: {out_dir}/summary.md" not in out

    def test_promote_serpentine_gating_and_family_filter(
        self, tmp_path, monkeypatch, capsys
    ):
        csv_path = tmp_path / "stage2/best_candidates.csv"
        out_dir = tmp_path / "stage3_serp"
        _write_stage2_csv(csv_path, [_diamond_row(1, 42), _serpentine_row(2, 99)])

        cfg_path = tmp_path / "promote.yaml"
        cfg_path.write_text(
            f"stage2_results: {csv_path}\n"
            f"output_dir: {out_dir}\n"
            "top_k: 5\n"
            "family_filter: serpentine_channel\n"
            "resolution: 20\n"
            "height_mm: 2.0\n"
            "voxel_size_mm: 0.25\n"
        )

        monkeypatch.setattr(
            promote, "promote_candidate_to_3d", _disconnected_serpentine_promoter
        )

        rc = cli.run_promote(argparse.Namespace(config=str(cfg_path)))
        out = capsys.readouterr().out

        assert rc == 0
        assert "Selected 1 candidates" in out
        assert (
            "FAILED: Serpentine volume failed single continuous inlet-to-outlet path check; skipping artifact export"
            in out
        )

        serp_dir = out_dir / "candidate_02_serpentine_channel_s99"
        assert not (serp_dir / "geometry/geometry.stl").exists()
        assert not (serp_dir / "geometry/volume.npy").exists()
        assert not (serp_dir / "validation/validation_report.json").exists()
        assert not (serp_dir / "provenance.json").exists()

        summary_json = json.loads((out_dir / "summary.json").read_text())
        assert len(summary_json["provenance_records"]) == 1
        assert (
            summary_json["provenance_records"][0]["stage2_source"]["family"]
            == "serpentine_channel"
        )
        assert summary_json["provenance_records"][0]["exports"] == {}

    def test_promote_stl_binary_false_writes_ascii_stl(self, tmp_path):
        csv_path = tmp_path / "stage2/best_candidates.csv"
        out_dir = tmp_path / "stage3_ascii"
        _write_stage2_csv(csv_path, [_diamond_row(1, 42)])

        cfg_path = tmp_path / "promote_ascii.yaml"
        cfg_path.write_text(
            f"stage2_results: {csv_path}\n"
            f"output_dir: {out_dir}\n"
            "top_k: 1\n"
            "resolution: 20\n"
            "height_mm: 2.0\n"
            "voxel_size_mm: 0.25\n"
            "stl_binary: false\n"
        )

        rc = cli.run_promote(argparse.Namespace(config=str(cfg_path)))
        assert rc == 0

        stl_path = out_dir / "candidate_01_diamond_2d_s42/geometry/geometry.stl"
        assert stl_path.exists()
        text = stl_path.read_text()
        assert text.startswith("solid geometry\n")
        assert text.strip().endswith("endsolid geometry")

    def test_promote_stl_binary_true_writes_binary_stl(self, tmp_path):
        csv_path = tmp_path / "stage2/best_candidates.csv"
        out_dir = tmp_path / "stage3_binary"
        _write_stage2_csv(csv_path, [_diamond_row(1, 42)])

        cfg_path = tmp_path / "promote_binary.yaml"
        cfg_path.write_text(
            f"stage2_results: {csv_path}\n"
            f"output_dir: {out_dir}\n"
            "top_k: 1\n"
            "resolution: 20\n"
            "height_mm: 2.0\n"
            "voxel_size_mm: 0.25\n"
            "stl_binary: true\n"
        )

        rc = cli.run_promote(argparse.Namespace(config=str(cfg_path)))
        assert rc == 0

        stl_path = out_dir / "candidate_01_diamond_2d_s42/geometry/geometry.stl"
        assert stl_path.exists()
        _assert_valid_binary_stl(stl_path)
