"""Provenance tracking for Stage 2 inverse design.

Tracks git status and metadata for reproducibility.
"""

from typing import Optional

from common.provenance import (
    get_git_sha as _get_git_sha,
)
from common.provenance import (
    get_git_status as _get_git_status,
)


def get_git_sha() -> Optional[str]:
    """Get current git commit SHA.

    Returns:
        Git SHA string or None if not in git repo
    """
    return _get_git_sha(default=None)


def get_git_status() -> str:
    """Get git status (clean or dirty).

    Returns:
        'clean', 'dirty', or 'unknown'
    """
    return _get_git_status(default="unknown")
