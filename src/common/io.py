"""Shared file I/O and directory creation helpers across pipeline stages."""

import json
import os
from pathlib import Path
from typing import Any, Optional, Type, Union

PathLike = Union[str, os.PathLike]


def ensure_output_dir(output_dir: PathLike) -> Path:
    """Ensure output directory exists and return its Path object.

    Args:
        output_dir: Output directory path

    Returns:
        Path object for output directory
    """
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    return output_path


def _ensure_parent_dir(filepath: PathLike) -> None:
    """Create parent directory for filepath when a directory prefix is present."""
    parent = os.path.dirname(os.fspath(filepath))
    if parent:
        Path(parent).mkdir(parents=True, exist_ok=True)


def save_json(
    data: Any,
    filepath: PathLike,
    *,
    cls: Optional[Type[json.JSONEncoder]] = None,
    log_label: Optional[str] = "JSON",
    create_parent: bool = True,
) -> None:
    """Save data as formatted JSON.

    Args:
        data: JSON-serializable object to save
        filepath: Output file path
        cls: Optional custom JSONEncoder subclass
        log_label: Optional label for console logging (pass None to suppress output)
        create_parent: Whether to create missing parent directories
    """
    if create_parent:
        _ensure_parent_dir(filepath)

    with open(filepath, "w") as f:
        json.dump(data, f, indent=2, cls=cls)

    if log_label is not None:
        print(f"Saved {log_label} to {filepath}")


def save_text(
    text: str,
    filepath: PathLike,
    *,
    log_label: Optional[str] = "text",
    create_parent: bool = True,
) -> None:
    """Save text content to a file.

    Args:
        text: Text content to write
        filepath: Output file path
        log_label: Optional label for console logging (pass None to suppress output)
        create_parent: Whether to create missing parent directories
    """
    if create_parent:
        _ensure_parent_dir(filepath)

    with open(filepath, "w") as f:
        f.write(text)

    if log_label is not None:
        print(f"Saved {log_label} to {filepath}")
