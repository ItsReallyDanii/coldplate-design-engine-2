"""Path confinement helpers to prevent directory traversal via bundle metadata."""

from pathlib import Path
from typing import Union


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
