"""Package-private evaluation, sampling, and ranking helpers for Stage 2."""

import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from stage1_2d.evaluate import evaluate_mask
from stage1_2d.generators import generate_baseline_mask
from stage1_2d.schemas import BaselineFamily, BaselineParams, GridConfig

from .objectives import ObjectiveFunction
from .search_space import Stage2SearchSpace


def sample_random_candidate(
    search_space: Stage2SearchSpace,
    rng: np.random.Generator,
) -> Tuple[BaselineFamily, Dict[str, Any]]:
    """Sample a random family and parameter dictionary preserving RNG call order."""
    family = rng.choice(search_space.allowed_families)
    family_space = search_space.get_family_space(family)
    params = family_space.sample_random_params(rng)

    if "offset_rows" in params:
        params["offset_rows"] = bool(int(params["offset_rows"]))

    return family, params


def evaluate_design(
    family: BaselineFamily,
    params: Dict[str, Any],
    grid: GridConfig,
    objective_func: ObjectiveFunction,
    sample_seed: int,
    evaluation_num: int,
    generation: Optional[int] = None,
) -> Dict[str, Any]:
    """Generate, evaluate, and score a candidate design inside one try/except block."""
    base_fields: Dict[str, Any] = {
        "family": family.value,
        "params": params,
        "seed": sample_seed,
        "evaluation_num": evaluation_num,
    }
    if generation is not None:
        base_fields["generation"] = generation

    try:
        baseline_params = BaselineParams(
            family=family, grid=grid, seed=sample_seed, params=params
        )
        mask, _metadata = generate_baseline_mask(family, grid, params, sample_seed)
        mask_id = f"{family.value}_s{sample_seed}_eval{evaluation_num}"
        if generation is not None:
            mask_id = f"{mask_id}_gen{generation}"

        eval_result = evaluate_mask(mask, mask_id, baseline_params)
        obj_result = objective_func.evaluate(eval_result.metrics)

        return {
            **base_fields,
            "mask_id": mask_id,
            "total_score": obj_result["total_score"],
            "total_objective": obj_result["total_objective"],
            "total_penalty": obj_result["total_penalty"],
            "is_valid": obj_result["is_valid"],
            "objective_breakdown": obj_result["objective_breakdown"],
            "constraint_violations": obj_result["constraint_violations"],
            "metrics": {k: v.value for k, v in eval_result.metrics.items()},
            "warnings": eval_result.warnings,
            "timestamp": eval_result.timestamp,
        }
    except (
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        ArithmeticError,
        OSError,
    ) as e:
        return {
            **base_fields,
            "is_valid": False,
            "error": str(e),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


def rank_candidates(
    candidates: List[Dict[str, Any]],
    k: int = 1,
    valid_only: bool = True,
) -> List[Dict[str, Any]]:
    """Filter and rank candidate records descending by total_score, handling error records."""
    filtered = (
        [c for c in candidates if c.get("is_valid", False)]
        if valid_only
        else candidates
    )
    if not filtered:
        return []
    return sorted(
        filtered,
        key=lambda x: x.get("total_score", float("-inf")),
        reverse=True,
    )[:k]
