"""Unit tests for shared src/common provenance and serialization utilities."""

import json
import subprocess
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

import common
from common.provenance import get_git_sha, get_git_status
from common.serialization import NumpyEncoder, to_json_safe
from stage1_2d import provenance as stage1_provenance
from stage2_inverse import provenance as stage2_provenance
from stage3_geometry import cli as stage3_cli
from stage3_geometry import io as stage3_io
from stage3_geometry import provenance as stage3_provenance
from stage4_sim import provenance as stage4_provenance
from stage5_thermal import io as stage5_io
from stage5_thermal import provenance as stage5_provenance
from stage6_structural import provenance as stage6_provenance


class TestCommonExports:
    """Verify top-level package exports and preserved stage symbol re-exports."""

    def test_top_level_common_exports(self):
        assert common.get_git_sha is get_git_sha
        assert common.get_git_status is get_git_status
        assert common.NumpyEncoder is NumpyEncoder
        assert common.to_json_safe is to_json_safe

    def test_stage3_preserves_numpy_encoder_symbols(self):
        assert stage3_io.NumpyEncoder is NumpyEncoder
        assert stage3_provenance.NumpyEncoder is NumpyEncoder


class TestCommonProvenance:
    """Tests for common.provenance.get_git_sha and get_git_status."""

    def test_get_git_sha_success_in_repo(self):
        sha = get_git_sha()
        assert isinstance(sha, str)
        assert sha != "unknown"
        assert len(sha) >= 7

    def test_get_git_status_success_in_repo(self):
        status = get_git_status()
        assert status in ("clean", "dirty")

    def test_get_git_sha_nonzero_returncode_uses_default(self):
        mock_proc = MagicMock(returncode=128, stdout="")
        with patch("common.provenance.subprocess.run", return_value=mock_proc):
            assert get_git_sha() == "unknown"
            assert get_git_sha(default=None) is None
            assert get_git_sha(default="custom-fallback") == "custom-fallback"

    def test_get_git_sha_empty_stdout_uses_default(self):
        mock_proc = MagicMock(returncode=0, stdout="   \n")
        with patch("common.provenance.subprocess.run", return_value=mock_proc):
            assert get_git_sha(default="fallback") == "fallback"

    def test_get_git_sha_timeout_handled(self):
        with patch(
            "common.provenance.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                cmd=["git", "rev-parse", "HEAD"], timeout=1.0
            ),
        ) as mock_run:
            assert get_git_sha(default="timed-out", timeout=1.0) == "timed-out"
            assert mock_run.call_args.kwargs["timeout"] == 1.0

    def test_get_git_sha_oserror_handled(self):
        with patch(
            "common.provenance.subprocess.run",
            side_effect=FileNotFoundError("git not found"),
        ):
            assert get_git_sha() == "unknown"
            assert get_git_sha(default=None) is None

    def test_get_git_sha_cwd_forwarded_and_non_git_dir(self, tmp_path):
        # Running inside a non-git temporary directory returns default
        assert get_git_sha(default="not-a-repo", cwd=tmp_path) == "not-a-repo"

        mock_proc = MagicMock(returncode=0, stdout="abc1234\n")
        with patch(
            "common.provenance.subprocess.run", return_value=mock_proc
        ) as mock_run:
            assert get_git_sha(cwd=tmp_path) == "abc1234"
            assert mock_run.call_args.kwargs["cwd"] == tmp_path

    def test_get_git_status_clean_and_dirty(self):
        with patch(
            "common.provenance.subprocess.run",
            return_value=MagicMock(returncode=0, stdout=""),
        ):
            assert get_git_status() == "clean"
        with patch(
            "common.provenance.subprocess.run",
            return_value=MagicMock(returncode=0, stdout=" M file.py\n"),
        ):
            assert get_git_status() == "dirty"

    def test_get_git_status_failure_timeout_and_cwd(self, tmp_path):
        assert get_git_status(default=None, cwd=tmp_path) is None
        assert get_git_status(default="unknown", cwd=tmp_path) == "unknown"

        with patch(
            "common.provenance.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                cmd=["git", "status", "--porcelain"], timeout=2.0
            ),
        ) as mock_run:
            assert (
                get_git_status(default="timeout-fallback", timeout=2.0)
                == "timeout-fallback"
            )
            assert mock_run.call_args.kwargs["timeout"] == 2.0

        with patch(
            "common.provenance.subprocess.run", side_effect=OSError("missing git")
        ):
            assert get_git_status(default="missing") == "missing"

    def test_stage_provenance_fallback_semantics_preserved(self):
        with patch(
            "common.provenance.subprocess.run", side_effect=FileNotFoundError("no git")
        ):
            assert stage1_provenance.get_git_sha() is None
            assert stage1_provenance.get_git_status() is None

            assert stage2_provenance.get_git_sha() is None
            assert stage2_provenance.get_git_status() == "unknown"

            assert stage3_cli.get_git_sha() == "unknown"
            assert stage4_provenance.get_git_sha() == "unknown"
            assert stage5_provenance.get_git_sha() == "unknown"
            assert stage6_provenance.get_git_sha() == "unknown"


class TestCommonSerialization:
    """Tests for common.serialization.NumpyEncoder and to_json_safe."""

    def test_numpy_encoder_handles_all_numpy_types(self):
        payload = {
            "int": np.int64(42),
            "float": np.float32(3.5),
            "bool_true": np.bool_(True),
            "bool_false": np.bool_(False),
            "array": np.array([[1, 2], [3, 4]], dtype=np.int32),
        }
        encoded = json.dumps(payload, cls=NumpyEncoder)
        decoded = json.loads(encoded)
        assert decoded == {
            "int": 42,
            "float": 3.5,
            "bool_true": True,
            "bool_false": False,
            "array": [[1, 2], [3, 4]],
        }
        assert isinstance(decoded["bool_true"], bool)
        assert isinstance(decoded["bool_false"], bool)

    def test_numpy_encoder_raises_for_unsupported_type(self):
        with pytest.raises(TypeError):
            json.dumps({"bad": object()}, cls=NumpyEncoder)

    def test_to_json_safe_handles_numpy_and_non_string_dict_keys(self):
        payload = {
            1: np.int64(7),
            np.int32(2): np.float64(1.25),
            (3, 4): np.bool_(True),
            "arr": np.array([1.0, 2.0]),
            "nested": (np.bool_(False), {np.int64(9): [np.int16(5)]}),
        }
        safe = to_json_safe(payload)
        assert safe == {
            "1": 7,
            "2": 1.25,
            "(3, 4)": True,
            "arr": [1.0, 2.0],
            "nested": [False, {"9": [5]}],
        }
        # Confirm it round-trips cleanly with standard json.dumps
        assert json.loads(json.dumps(safe)) == safe

    def test_stage5_io_uses_to_json_safe(self, tmp_path):
        thermal_result = {
            "temperature": np.zeros((2, 2, 2), dtype=np.float32),
            "converged": True,
            "solve_time_s": 0.1,
            "residual": 1e-6,
            "solver": "test",
        }
        metrics = {1: np.bool_(True), "val": np.float64(2.5)}
        provenance = {"flag": np.bool_(False)}
        bcs = {"arr": np.array([1, 2])}

        stage5_io.save_candidate_results(
            output_dir=str(tmp_path),
            candidate_id="cand_test",
            thermal_result=thermal_result,
            metrics=metrics,
            provenance=provenance,
            boundary_conditions=bcs,
        )
        saved_metrics = json.loads(
            (tmp_path / "cand_test" / "thermal_metrics.json").read_text()
        )
        assert saved_metrics == {"1": True, "val": 2.5}
