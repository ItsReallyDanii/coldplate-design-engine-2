"""Provenance tracking utilities."""

from typing import Optional

from common.provenance import (
    get_git_sha as _get_git_sha,
)
from common.provenance import (
    get_git_status as _get_git_status,
)


def get_git_sha() -> Optional[str]:
    """Get current git SHA if available.

    Returns:
        Git SHA string or None if not in a git repo
    """
    return _get_git_sha(default=None)


def get_git_status() -> Optional[str]:
    """Get git status (clean or dirty).

    Returns:
        "clean" or "dirty" or None if not in a git repo
    """
    return _get_git_status(default=None)
