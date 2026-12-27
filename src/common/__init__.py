"""Shared internal utilities across pipeline stages."""

from .io import ensure_output_dir, save_json, save_text
from .path_safety import (
    CANDIDATE_ID_PATTERN,
    resolve_confined_path,
    safe_child_dir,
    validate_candidate_id,
)
from .provenance import get_git_sha, get_git_status
from .serialization import NumpyEncoder, to_json_safe
from .volume_metrics import compute_connectivity_stats, compute_mask_edt_stats

__all__ = [
    "ensure_output_dir",
    "save_json",
    "save_text",
    "CANDIDATE_ID_PATTERN",
    "validate_candidate_id",
    "safe_child_dir",
    "resolve_confined_path",
    "get_git_sha",
    "get_git_status",
    "NumpyEncoder",
    "to_json_safe",
    "compute_mask_edt_stats",
    "compute_connectivity_stats",
]
