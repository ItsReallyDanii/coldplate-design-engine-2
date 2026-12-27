"""Random baseline sampler for Stage 2 inverse design.

Provides random search baseline for fair comparison.
"""

import numpy as np
from typing import List, Dict, Any, Tuple
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from stage1_2d.schemas import BaselineFamily
from ._evaluation import evaluate_design, rank_candidates, sample_random_candidate
from .search_space import Stage2SearchSpace
from .objectives import ObjectiveFunction


class RandomSearchSampler:
    """Random search baseline sampler."""
    
    def __init__(
        self,
        search_space: Stage2SearchSpace,
        objective_func: ObjectiveFunction,
        seed: int = 42
    ):
        """Initialize random sampler.
        
        Args:
            search_space: Stage 2 search space definition
            objective_func: Objective function for scoring
            seed: Random seed for reproducibility
        """
        self.search_space = search_space
        self.objective_func = objective_func
        self.seed = seed
        self.rng = np.random.default_rng(seed)
        
        self.evaluation_count = 0
        self.history = []
    
    def sample_candidate(self) -> Tuple[BaselineFamily, Dict[str, Any], int]:
        """Sample a random candidate from search space.
        
        Returns:
            (family, params, seed)
        """
        family, params = sample_random_candidate(self.search_space, self.rng)
        sample_seed = self.seed + self.evaluation_count
        return family, params, sample_seed
    
    def evaluate_candidate(
        self,
        family: BaselineFamily,
        params: Dict[str, Any],
        sample_seed: int
    ) -> Dict[str, Any]:
        """Evaluate a candidate design.
        
        Args:
            family: Baseline family
            params: Parameters for the family
            sample_seed: Seed for generation
            
        Returns:
            Evaluation result dictionary
        """
        evaluation_num = self.evaluation_count
        self.evaluation_count += 1
        
        result = evaluate_design(
            family=family,
            params=params,
            grid=self.search_space.grid,
            objective_func=self.objective_func,
            sample_seed=sample_seed,
            evaluation_num=evaluation_num,
        )
        
        self.history.append(result)
        return result
    
    def run(self, budget: int) -> List[Dict[str, Any]]:
        """Run random search with given budget.
        
        Args:
            budget: Number of evaluations to perform
            
        Returns:
            List of all evaluation results
        """
        results = []
        
        for i in range(budget):
            family, params, sample_seed = self.sample_candidate()
            result = self.evaluate_candidate(family, params, sample_seed)
            results.append(result)
            
            # Progress logging
            if (i + 1) % 10 == 0 or (i + 1) == budget:
                valid_count = sum(1 for r in results if r["is_valid"])
                print(f"Random search: {i+1}/{budget} evaluations, "
                      f"{valid_count} valid candidates")
        
        return results
    
    def get_best(self, k: int = 1, valid_only: bool = True) -> List[Dict[str, Any]]:
        """Get best k candidates.
        
        Args:
            k: Number of top candidates to return
            valid_only: Only consider valid candidates
            
        Returns:
            List of top k candidates sorted by score (descending)
        """
        return rank_candidates(self.history, k=k, valid_only=valid_only)
