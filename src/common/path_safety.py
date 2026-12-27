"""Path safety helpers for validating candidate IDs and containing stage directories."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Union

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


def resolve_confined_path(
    raw_path: Union[str, Path],
    allowed_root: Union[str, Path],
) -> Path:
    """Resolve ``raw_path`` and verify it stays within ``allowed_root``.

    Supports absolute paths, paths relative to the current working directory
    (such as Stage 3's ``results/stage3_.../candidate_.../geometry/volume.npy``),
    and paths relative to ``allowed_root``. Symlinks and ``..`` segments are
    resolved via ``Path.resolve(strict=False)`` before checking containment.

    Args:
        raw_path: Untrusted path string or Path object to resolve.
        allowed_root: Trusted root directory that the resolved path must remain inside.

    Returns:
        Resolved ``Path`` guaranteed to satisfy
        ``resolved.is_relative_to(Path(allowed_root).resolve(strict=False))``.

    Raises:
        ValueError: If ``raw_path`` or ``allowed_root`` is invalid/empty, or if
            ``raw_path`` resolves outside ``allowed_root``.
    """
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        raise ValueError("Path must be a non-empty string or Path")
    if not isinstance(allowed_root, (str, Path)) or not str(allowed_root).strip():
        raise ValueError("Allowed root directory must be a non-empty string or Path")

    root_resolved = Path(allowed_root).resolve(strict=False)
    candidate = Path(raw_path)

    # First resolve directly (handles absolute paths and CWD-relative paths).
    direct_resolved = candidate.resolve(strict=False)
    if direct_resolved.is_relative_to(root_resolved):
        return direct_resolved

    # For relative paths, also allow paths written relative to allowed_root.
    if not candidate.is_absolute():
        root_relative_resolved = (root_resolved / candidate).resolve(strict=False)
        if root_relative_resolved.is_relative_to(root_resolved):
            return root_relative_resolved

    raise ValueError(
        f"Path '{raw_path}' resolves outside allowed root '{root_resolved}'"
    )
