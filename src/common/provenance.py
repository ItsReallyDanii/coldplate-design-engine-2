"""Shared git provenance helpers for all pipeline stages and scripts."""

from pathlib import Path
import subprocess


def get_git_sha(
    default: str | None = "unknown",
    cwd: str | Path | None = None,
    timeout: float = 5.0,
) -> str | None:
    """Return the current git HEAD commit SHA, or ``default`` if unavailable.

    Args:
        default: Fallback value returned when git fails or is unavailable.
        cwd: Optional working directory in which to run ``git rev-parse HEAD``.
        timeout: Subprocess timeout in seconds.

    Returns:
        Stripped git commit SHA string, or ``default`` on error.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
        if result.returncode == 0:
            sha = result.stdout.strip()
            if sha:
                return sha
    except (subprocess.SubprocessError, OSError):
        pass
    return default


def get_git_status(
    default: str | None = "unknown",
    cwd: str | Path | None = None,
    timeout: float = 5.0,
) -> str | None:
    """Return ``'clean'`` or ``'dirty'`` for the git working tree, or ``default`` if unavailable.

    Args:
        default: Fallback value returned when git fails or is unavailable.
        cwd: Optional working directory in which to run ``git status --porcelain``.
        timeout: Subprocess timeout in seconds.

    Returns:
        ``'clean'``, ``'dirty'``, or ``default`` on error.
    """
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            check=False,
        )
        if result.returncode == 0:
            return "dirty" if result.stdout.strip() else "clean"
    except (subprocess.SubprocessError, OSError):
        pass
    return default
