"""Path safety helpers for validating candidate IDs and containing stage directories."""

from __future__ import annotations

import re
from pathlib import Path

CANDIDATE_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def validate_candidate_id(candidate_id: str) -> str:
    """Validate that a candidate identifier is a safe single path segment.

    Enforces ``^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`` so empty strings, ``.``/``..``,
    null bytes, path separators (``/`` or ``\\``), drive prefixes, and overly long
    names are rejected before any filesystem operation.

    Args:
        candidate_id: Candidate identifier string to validate.

    Returns:
        The validated candidate identifier string.

    Raises:
        ValueError: If ``candidate_id`` is not a valid single-segment identifier.
    """
    if not isinstance(candidate_id, str):
        raise ValueError(
            f"Invalid candidate_id {candidate_id!r}: must be a string matching "
            "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
        )

    if not CANDIDATE_ID_PATTERN.fullmatch(candidate_id):
        raise ValueError(
            f"Invalid candidate_id {candidate_id!r}: must match "
            "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
        )

    return candidate_id


def safe_child_dir(base_dir: Path | str, candidate_id: str) -> Path:
    """Resolve a candidate subdirectory and verify it stays strictly inside ``base_dir``.

    Args:
        base_dir: Root directory containing candidate subdirectories.
        candidate_id: Candidate identifier (validated via :func:`validate_candidate_id`).

    Returns:
        Resolved :class:`pathlib.Path` for ``base_dir / candidate_id``.

    Raises:
        ValueError: If ``candidate_id`` is invalid or the resolved path escapes ``base_dir``.
    """
    validated_id = validate_candidate_id(candidate_id)
    base_root = Path(base_dir).resolve()
    candidate_path = (base_root / validated_id).resolve()

    if candidate_path == base_root or not candidate_path.is_relative_to(base_root):
        raise ValueError(
            f"Candidate path for {candidate_id!r} escapes base directory {base_root}"
        )

    return candidate_path
