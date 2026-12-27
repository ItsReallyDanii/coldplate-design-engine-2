"""Inverse-design optimizer for Stage 2.

Implements genetic algorithm for parameterized family optimization.
Chosen for simplicity and effectiveness with structured parameter spaces.
"""

import copy
from typing import Any, Dict, List

import numpy as np

from ._evaluation import evaluate_design, rank_candidates, sample_random_candidate
from .objectives import ObjectiveFunction
from .search_space import Stage2SearchSpace


class GeneticOptimizer:
    """Genetic algorithm optimizer for parameterized cold plate design.

    Chosen for Stage 2 because:
    - Works naturally with parameterized families
    - Can explore multiple families simultaneously
    - Simple to implement and understand
    - Effective for mixed continuous/discrete parameters
    """

    def __init__(
        self,
        search_space: Stage2SearchSpace,
        objective_func: ObjectiveFunction,
        seed: int = 42,
        population_size: int = 20,
        elite_fraction: float = 0.2,
        mutation_rate: float = 0.2,
        crossover_rate: float = 0.6,
    ):
        """Initialize genetic optimizer.

        Args:
            search_space: Stage 2 search space
            objective_func: Objective function
            seed: Random seed
            population_size: Size of population
            elite_fraction: Fraction of population to keep as elites
            mutation_rate: Probability of mutation per parameter
            crossover_rate: Probability of crossover
        """
        self.search_space = search_space
        self.objective_func = objective_func
        self.seed = seed
        self.rng = np.random.default_rng(seed)

        self.population_size = population_size
        self.elite_count = max(1, int(population_size * elite_fraction))
        self.mutation_rate = mutation_rate
        self.crossover_rate = crossover_rate

        self.evaluation_count = 0
        self.generation = 0
        self.population = []
        self.history = []

    def create_individual(self) -> Dict[str, Any]:
        """Create a random individual (candidate design).

        Returns:
            Individual dict with family and params
        """
        family, params = sample_random_candidate(self.search_space, self.rng)

        return {
            "family": family,
            "params": params,
            "score": None,
            "is_valid": None,
            "evaluated": False,
        }

    def evaluate_individual(self, individual: Dict[str, Any]) -> Dict[str, Any]:
        """Evaluate an individual.

        Args:
            individual: Individual to evaluate

        Returns:
            Evaluation result (updates individual in-place and returns full result)
        """
        family = individual["family"]
        params = individual["params"]
        sample_seed = self.seed + self.evaluation_count
        evaluation_num = self.evaluation_count
        self.evaluation_count += 1

        result = evaluate_design(
            family=family,
            params=params,
            grid=self.search_space.grid,
            objective_func=self.objective_func,
            sample_seed=sample_seed,
            evaluation_num=evaluation_num,
            generation=self.generation,
        )

        individual["score"] = result.get("total_score", float("-inf"))
        individual["is_valid"] = result["is_valid"]
        individual["evaluated"] = True

        self.history.append(result)
        return result

    def crossover(
        self, parent1: Dict[str, Any], parent2: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Create offspring via crossover.

        If parents are same family: mix parameters
        If different families: randomly choose one parent's family
        """
        if self.rng.random() > self.crossover_rate:
            # No crossover, return copy of parent1
            return copy.deepcopy(parent1)

        # If same family, do parameter crossover
        if parent1["family"] == parent2["family"]:
            child = {
                "family": parent1["family"],
                "params": {},
                "score": None,
                "is_valid": None,
                "evaluated": False,
            }

            # Mix parameters
            for key in parent1["params"].keys():
                if self.rng.random() < 0.5:
                    child["params"][key] = parent1["params"][key]
                else:
                    child["params"][key] = parent2["params"][key]

            return child
        else:
            # Different families - pick one randomly
            parent = parent1 if self.rng.random() < 0.5 else parent2
            return copy.deepcopy(parent)

    def mutate(self, individual: Dict[str, Any]) -> Dict[str, Any]:
        """Mutate an individual.

        Args:
            individual: Individual to mutate (modified in-place)

        Returns:
            Mutated individual (same object)
        """
        family_space = self.search_space.get_family_space(individual["family"])

        for bound in family_space.parameter_bounds:
            if self.rng.random() < self.mutation_rate:
                param_name = bound.name

                if bound.param_type == "discrete":
                    # Flip discrete value
                    individual["params"][param_name] = self.rng.choice(
                        [bound.min_val, bound.max_val]
                    )
                    if param_name == "offset_rows":
                        individual["params"][param_name] = bool(
                            int(individual["params"][param_name])
                        )

                elif bound.param_type == "integer":
                    # Mutate integer with Gaussian noise
                    current = individual["params"][param_name]
                    delta = int(
                        self.rng.normal(0, (bound.max_val - bound.min_val) * 0.2)
                    )
                    new_val = current + delta
                    individual["params"][param_name] = int(
                        np.clip(new_val, bound.min_val, bound.max_val)
                    )

                else:  # continuous
                    # Mutate continuous with Gaussian noise
                    current = individual["params"][param_name]
                    delta = self.rng.normal(0, (bound.max_val - bound.min_val) * 0.1)
                    new_val = current + delta
                    individual["params"][param_name] = np.clip(
                        new_val, bound.min_val, bound.max_val
                    )

        individual["evaluated"] = False
        individual["score"] = None
        individual["is_valid"] = None

        return individual

    def select_parents(
        self, population: List[Dict[str, Any]], k: int
    ) -> List[Dict[str, Any]]:
        """Select k parents via tournament selection.

        Args:
            population: Current population
            k: Number of parents to select

        Returns:
            List of selected parents
        """
        parents = []
        for _ in range(k):
            # Tournament selection with size 3
            tournament = self.rng.choice(
                population, size=min(3, len(population)), replace=False
            )
            winner = max(
                tournament,
                key=lambda x: x["score"] if x["score"] is not None else float("-inf"),
            )
            parents.append(winner)
        return parents

    def evolve_generation(self):
        """Evolve one generation."""
        # Sort population by score
        self.population.sort(
            key=lambda x: x["score"] if x["score"] is not None else float("-inf"),
            reverse=True,
        )

        # Keep elites
        next_population = copy.deepcopy(self.population[: self.elite_count])

        # Generate offspring to fill rest of population
        while len(next_population) < self.population_size:
            # Select parents
            parents = self.select_parents(self.population, 2)

            # Crossover
            child = self.crossover(parents[0], parents[1])

            # Mutate
            child = self.mutate(child)

            next_population.append(child)

        self.population = next_population
        self.generation += 1

    def run(self, budget: int) -> List[Dict[str, Any]]:
        """Run genetic algorithm with evaluation budget.

        Args:
            budget: Total number of evaluations allowed

        Returns:
            List of all evaluation results
        """
        # Initialize population
        print(f"Initializing population of {self.population_size}...")
        self.population = [
            self.create_individual() for _ in range(self.population_size)
        ]

        # Evaluate initial population
        for individual in self.population:
            if self.evaluation_count >= budget:
                break
            self.evaluate_individual(individual)

        valid_count = sum(1 for ind in self.population if ind.get("is_valid", False))
        print(f"Generation 0: {len(self.population)} individuals, {valid_count} valid")

        # Evolution loop
        while self.evaluation_count < budget:
            self.evolve_generation()

            # Evaluate new individuals
            for individual in self.population:
                if self.evaluation_count >= budget:
                    break
                if not individual.get("evaluated", False):
                    self.evaluate_individual(individual)

            # Progress report
            valid_count = sum(
                1 for ind in self.population if ind.get("is_valid", False)
            )
            best_score = max(
                (ind["score"] for ind in self.population if ind["score"] is not None),
                default=float("-inf"),
            )
            print(
                f"Generation {self.generation}: {self.evaluation_count}/{budget} evals, "
                f"{valid_count} valid, best score: {best_score:.3f}"
            )

        return self.history

    def get_best(self, k: int = 1, valid_only: bool = True) -> List[Dict[str, Any]]:
        """Get best k candidates.

        Args:
            k: Number of top candidates
            valid_only: Only consider valid candidates

        Returns:
            Top k candidates sorted by score
        """
        return rank_candidates(self.history, k=k, valid_only=valid_only)
