"""
I/O functions for Stage 6 structural screening.
"""

import os
from typing import Dict, Any

from common.io import save_json as _common_save_json, save_text as _common_save_text
from common.path_safety import safe_child_dir


def _save_output_json(
    output_dir: str,
    filename: str,
    payload: Dict[str, Any],
) -> None:
    """Save a Stage 6 JSON payload into output_dir without logging or creating parents."""
    filepath = os.path.join(output_dir, filename)
    _common_save_json(payload, filepath, log_label=None, create_parent=False)


def save_candidate_metrics(
    output_dir: str,
    candidate_id: str,
    metrics: Dict[str, Any]
) -> None:
    """
    Save candidate metrics to JSON file.
    
    Args:
        output_dir: Output directory path
        candidate_id: Candidate identifier
        metrics: Metrics dictionary
    """
    cand_dir = safe_child_dir(output_dir, candidate_id)
    cand_dir.mkdir(parents=True, exist_ok=True)
    
    filepath = cand_dir / 'structural_metrics.json'
    _common_save_json(metrics, filepath, log_label=None, create_parent=False)


def save_comparison_summary(
    output_dir: str,
    comparison: Dict[str, Any]
) -> None:
    """
    Save comparison summary to JSON file.
    
    Args:
        output_dir: Output directory path
        comparison: Comparison summary dictionary
    """
    _save_output_json(output_dir, 'structural_comparison.json', comparison)


def save_comparison_markdown(
    output_dir: str,
    markdown_text: str
) -> None:
    """
    Save comparison summary as Markdown file.
    
    Args:
        output_dir: Output directory path
        markdown_text: Markdown formatted text
    """
    filepath = os.path.join(output_dir, 'structural_comparison_summary.md')
    _common_save_text(markdown_text, filepath, log_label=None, create_parent=False)


def save_stage6_summary(
    output_dir: str,
    summary: Dict[str, Any]
) -> None:
    """
    Save Stage 6 overall summary.
    
    Args:
        output_dir: Output directory path
        summary: Summary dictionary
    """
    _save_output_json(output_dir, 'stage6_summary.json', summary)


def save_run_manifest(
    output_dir: str,
    manifest: Dict[str, Any]
) -> None:
    """
    Save run manifest with execution metadata.
    
    Args:
        output_dir: Output directory path
        manifest: Manifest dictionary
    """
    _save_output_json(output_dir, 'run_manifest.json', manifest)
