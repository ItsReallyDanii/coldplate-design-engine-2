"""Provenance tracking for Stage 3 geometry promotion.

Records full traceability from Stage 2 candidates through 3D geometry.
"""

import json
import os
import numpy as np
from typing import Any
from datetime import datetime, UTC


class NumpyEncoder(json.JSONEncoder):
    """JSON encoder that handles numpy types."""
    def default(self, obj):
        if isinstance(obj, np.integer):
            return int(obj)
        elif isinstance(obj, np.floating):
            return float(obj)
        elif isinstance(obj, np.ndarray):
            return obj.tolist()
        return super().default(obj)


def create_promotion_manifest(
    candidates: list[dict[str, Any]],
    config: dict[str, Any],
    git_sha: str = None
) -> dict[str, Any]:
    """Create manifest for Stage 3 promotion run.
    
    Args:
        candidates: List of candidates being promoted
        config: Configuration used for promotion
        git_sha: Git commit SHA
        
    Returns:
        Manifest dictionary
    """
    manifest = {
        'timestamp': datetime.now(UTC).isoformat(),
        'git_sha': git_sha or 'unknown',
        'stage': 'stage3_geometry',
        'schema_version': '1.0',
        'num_candidates': len(candidates),
        'config': config,
        'candidate_ranks': [c['rank'] for c in candidates],
        'candidate_families': [c['family'] for c in candidates],
    }
    
    return manifest


def create_candidate_provenance(
    candidate: dict[str, Any],
    volume_metadata: dict[str, Any],
    validation_results: dict[str, Any],
    export_paths: dict[str, str],
    errors: list[str] = None
) -> dict[str, Any]:
    """Create provenance record for a single promoted candidate.
    
    Args:
        candidate: Original Stage 2 candidate
        volume_metadata: Metadata from 3D generation
        validation_results: Results from validation checks
        export_paths: Paths to exported files
        errors: List of errors if any
        
    Returns:
        Provenance dictionary
    """
    provenance = {
        'timestamp': datetime.now(UTC).isoformat(),
        'stage': 'stage3_geometry',
        'schema_version': '1.0',
        
        # Stage 2 source
        'stage2_source': {
            'rank': candidate['rank'],
            'family': candidate['family'],
            'seed': candidate['seed'],
            'mask_id': candidate['mask_id'],
            'total_score': candidate['total_score'],
            'is_valid': candidate['is_valid'],
            'params': candidate['params'],
            'metrics': candidate.get('metrics', {}),
        },
        
        # 3D promotion
        'promotion': {
            'volume_metadata': volume_metadata,
            'success': errors is None or len(errors) == 0,
            'errors': errors or [],
        },
        
        # Validation
        'validation': validation_results,
        
        # Exports
        'exports': export_paths,
    }
    
    return provenance


def save_provenance(provenance: dict[str, Any], filepath: str):
    """Save provenance record to JSON file.
    
    Args:
        provenance: Provenance dictionary
        filepath: Output file path
    """
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    
    with open(filepath, 'w') as f:
        json.dump(provenance, f, indent=2, cls=NumpyEncoder)
    
    print(f"Saved provenance to {filepath}")


def create_summary_report(
    manifest: dict[str, Any],
    provenance_records: list[dict[str, Any]]
) -> str:
    """Create human-readable summary report.
    
    Args:
        manifest: Run manifest
        provenance_records: List of candidate provenance records
        
    Returns:
        Markdown-formatted summary text
    """
    lines = [
        "# Stage 3 Geometry Promotion Summary",
        "",
        f"**Timestamp:** {manifest['timestamp']}",
        f"**Git SHA:** {manifest['git_sha']}",
        f"**Candidates Processed:** {manifest['num_candidates']}",
        "",
        "## Configuration",
        "",
        f"- Resolution: {manifest['config'].get('resolution', 'N/A')}",
        f"- Height: {manifest['config'].get('height_mm', 'N/A')} mm",
        f"- Top-K: {manifest['config'].get('top_k', 'N/A')}",
        "",
        "## Promotion Results",
        "",
    ]
    
    successful = 0
    failed = 0
    
    for prov in provenance_records:
        if prov['promotion']['success']:
            successful += 1
        else:
            failed += 1
    
    lines.extend([
        f"- **Successful:** {successful}/{len(provenance_records)}",
        f"- **Failed:** {failed}/{len(provenance_records)}",
        "",
        "## Candidate Details",
        "",
        "| Rank | Family | Seed | Status | Porosity | Connected | Min Feature (mm) |",
        "|------|--------|------|--------|----------|-----------|------------------|",
    ])
    
    for prov in provenance_records:
        rank = prov['stage2_source']['rank']
        family = prov['stage2_source']['family']
        seed = prov['stage2_source']['seed']
        status = "PASS" if prov['promotion']['success'] else "FAIL"
        
        if 'validation' in prov and 'porosity' in prov['validation']:
            porosity = f"{prov['validation']['porosity']:.3f}"
        else:
            porosity = "N/A"
        
        if 'validation' in prov and 'connectivity' in prov['validation']:
            connected = "Yes" if prov['validation']['connectivity'].get('is_connected', False) else "No"
        else:
            connected = "N/A"
        
        if 'validation' in prov and 'feature_sizes' in prov['validation']:
            min_feat = f"{prov['validation']['feature_sizes'].get('min_channel_diameter_mm', 0):.3f}"
        else:
            min_feat = "N/A"
        
        lines.append(f"| {rank} | {family} | {seed} | {status} | {porosity} | {connected} | {min_feat} |")
    
    lines.extend([
        "",
        "## Validation Summary",
        "",
    ])
    
    # Count validation results
    connected_count = sum(1 for p in provenance_records 
                         if p.get('validation', {}).get('connectivity', {}).get('is_connected', False))
    
    lines.extend([
        f"- **Connected fluid regions:** {connected_count}/{len(provenance_records)}",
        "",
        "## Stage 3 Gate Assessment",
        "",
        "Stage 3 SUCCESS if:",
        "- [ ] Top Stage 2 candidates loaded successfully",
        "- [ ] At least one channel family promoted to 3D",
        "- [ ] At least one TPMS family promoted to 3D",
        "- [ ] Geometry exports created (STL/raw)",
        "- [ ] Validation checks executed",
        "- [ ] Results reproducible from provenance",
        "",
    ])
    
    return "\n".join(lines)
