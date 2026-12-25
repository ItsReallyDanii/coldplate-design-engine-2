"""Provenance tracking utilities."""

import subprocess
from typing import Optional


def get_git_sha() -> Optional[str]:
    """Get current git SHA if available.

    Returns:
        Git SHA string or None if not in a git repo
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        return result.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None


def get_git_status() -> Optional[str]:
    """Get git status (clean or dirty).

    Returns:
        "clean" or "dirty" or None if not in a git repo
    """
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        if result.stdout.strip():
            return "dirty"
        return "clean"
    except (subprocess.SubprocessError, OSError):
        return None
