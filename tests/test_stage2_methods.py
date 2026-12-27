"""Tests for Stage 2 sampler and optimization."""

import sys
import os
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from stage1_2d.schemas import GridConfig
from stage2_inverse import _evaluation
from stage2_inverse.search_space import create_default_search_space
from stage2_inverse.objectives import create_default_objective
from stage2_inverse.sampler import RandomSearchSampler
from stage2_inverse.optimize import GeneticOptimizer


class TestRandomSearchSampler:
    """Test random search baseline."""
    
    def test_sampler_creation(self):
        """Test sampler can be created."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        sampler = RandomSearchSampler(search_space, objective, seed=42)
        assert sampler is not None
        assert sampler.seed == 42
    
    def test_sample_candidate_deterministic(self):
        """Test deterministic sampling with seed."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        sampler1 = RandomSearchSampler(search_space, objective, seed=42)
        family1, params1, seed1 = sampler1.sample_candidate()
        
        sampler2 = RandomSearchSampler(search_space, objective, seed=42)
        family2, params2, seed2 = sampler2.sample_candidate()
        
        assert family1 == family2
        assert seed1 == seed2
        # Params should be the same
        for key in params1.keys():
            assert key in params2
    
    def test_run_smoke(self):
        """Test running sampler with small budget."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        sampler = RandomSearchSampler(search_space, objective, seed=42)
        results = sampler.run(budget=3)
        
        assert len(results) == 3
        assert sampler.evaluation_count == 3
    
    def test_get_best(self):
        """Test getting best candidates."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        sampler = RandomSearchSampler(search_space, objective, seed=42)
        sampler.run(budget=5)
        
        best = sampler.get_best(k=3)
        
        assert len(best) <= 3
        # Check sorted descending
        if len(best) >= 2:
            for i in range(len(best) - 1):
                assert best[i]["total_score"] >= best[i+1]["total_score"]
    
    def test_evaluation_result_structure(self):
        """Test that evaluation results have expected structure."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        sampler = RandomSearchSampler(search_space, objective, seed=42)
        results = sampler.run(budget=1)
        
        result = results[0]
        
        # Check expected fields
        assert "family" in result
        assert "params" in result
        assert "seed" in result
        assert "evaluation_num" in result
        assert "total_score" in result
        assert "is_valid" in result
        assert "objective_breakdown" in result
        assert "metrics" in result


class TestGeneticOptimizer:
    """Test genetic algorithm optimizer."""
    
    def test_optimizer_creation(self):
        """Test optimizer can be created."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(
            search_space, objective, seed=42,
            population_size=5
        )
        
        assert optimizer is not None
        assert optimizer.seed == 42
        assert optimizer.population_size == 5
    
    def test_create_individual(self):
        """Test creating random individual."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=5)
        individual = optimizer.create_individual()
        
        assert "family" in individual
        assert "params" in individual
        assert "score" in individual
        assert "evaluated" in individual
    
    def test_run_smoke(self):
        """Test running optimizer with small budget."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(
            search_space, objective, seed=42,
            population_size=3
        )
        
        results = optimizer.run(budget=5)
        
        assert len(results) == 5
        assert optimizer.evaluation_count == 5
    
    def test_get_best(self):
        """Test getting best candidates from optimizer."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(
            search_space, objective, seed=42,
            population_size=3
        )
        
        optimizer.run(budget=5)
        best = optimizer.get_best(k=3)
        
        assert len(best) <= 3
        # Check sorted
        if len(best) >= 2:
            for i in range(len(best) - 1):
                assert best[i]["total_score"] >= best[i+1]["total_score"]
    
    def test_crossover(self):
        """Test crossover operation."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=5)
        
        parent1 = optimizer.create_individual()
        parent2 = optimizer.create_individual()
        
        child = optimizer.crossover(parent1, parent2)
        
        assert "family" in child
        assert "params" in child
    
    def test_mutate(self):
        """Test mutation operation."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=5)
        
        individual = optimizer.create_individual()
        
        mutated = optimizer.mutate(individual)
        
        assert mutated["evaluated"] is False
        # At least one param might have changed (probabilistic)
    
    def test_deterministic_with_seed(self):
        """Test deterministic behavior with same seed."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        optimizer1 = GeneticOptimizer(search_space, objective, seed=42, population_size=3)
        results1 = optimizer1.run(budget=3)
        
        optimizer2 = GeneticOptimizer(search_space, objective, seed=42, population_size=3)
        results2 = optimizer2.run(budget=3)
        
        # Should produce same results with same seed
        assert len(results1) == len(results2)
        for r1, r2 in zip(results1, results2):
            assert r1["family"] == r2["family"]
            assert r1["seed"] == r2["seed"]


class TestComparisonFairness:
    """Test that comparison between methods is fair."""
    
    def test_equal_budgets(self):
        """Test that both methods use equal budgets."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        budget = 10
        
        # Run random search
        random_sampler = RandomSearchSampler(search_space, objective, seed=42)
        random_results = random_sampler.run(budget)
        
        # Run genetic algorithm
        genetic_opt = GeneticOptimizer(search_space, objective, seed=43, population_size=5)
        genetic_results = genetic_opt.run(budget)
        
        # Check equal budgets
        assert len(random_results) == budget
        assert len(genetic_results) == budget
    
    def test_both_methods_runnable(self):
        """Test that both methods can run successfully."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        
        budget = 5
        
        # Both should complete without errors
        random_sampler = RandomSearchSampler(search_space, objective, seed=42)
        random_results = random_sampler.run(budget)
        
        genetic_opt = GeneticOptimizer(search_space, objective, seed=43, population_size=3)
        genetic_results = genetic_opt.run(budget)
        
        assert len(random_results) > 0
        assert len(genetic_results) > 0


class TestEvaluationErrorHandlingAndRanking:
    """Test shared evaluation exception handling, error-record ranking, and schema parity."""

    EXPECTED_ERROR_KEYS = {
        "family",
        "params",
        "seed",
        "evaluation_num",
        "is_valid",
        "error",
        "timestamp",
    }

    EXPECTED_SUCCESS_KEYS = {
        "family",
        "params",
        "seed",
        "evaluation_num",
        "mask_id",
        "total_score",
        "total_objective",
        "total_penalty",
        "is_valid",
        "objective_breakdown",
        "constraint_violations",
        "metrics",
        "warnings",
        "timestamp",
    }

    @pytest.mark.parametrize("failing_stage", ["generate", "evaluate", "objective"])
    def test_sampler_evaluate_candidate_catches_all_stage_exceptions(
        self, monkeypatch, failing_stage
    ):
        """RandomSearchSampler.evaluate_candidate catches errors from generation, evaluation, and scoring."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        sampler = RandomSearchSampler(search_space, objective, seed=42)
        family, params, sample_seed = sampler.sample_candidate()

        def boom(*args, **kwargs):
            raise RuntimeError(f"boom in {failing_stage}")

        if failing_stage == "generate":
            monkeypatch.setattr(_evaluation, "generate_baseline_mask", boom)
        elif failing_stage == "evaluate":
            monkeypatch.setattr(_evaluation, "evaluate_mask", boom)
        else:
            monkeypatch.setattr(objective, "evaluate", boom)

        result = sampler.evaluate_candidate(family, params, sample_seed)

        assert set(result.keys()) == self.EXPECTED_ERROR_KEYS
        assert result["is_valid"] is False
        assert f"boom in {failing_stage}" in result["error"]
        assert result["evaluation_num"] == 0
        assert sampler.evaluation_count == 1
        assert sampler.history[-1] is result

    @pytest.mark.parametrize("failing_stage", ["generate", "evaluate", "objective"])
    def test_optimizer_evaluate_individual_catches_all_stage_exceptions(
        self, monkeypatch, failing_stage
    ):
        """GeneticOptimizer.evaluate_individual catches errors and updates individual in-place."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()
        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=3)
        optimizer.generation = 2
        individual = optimizer.create_individual()

        def boom(*args, **kwargs):
            raise RuntimeError(f"boom in {failing_stage}")

        if failing_stage == "generate":
            monkeypatch.setattr(_evaluation, "generate_baseline_mask", boom)
        elif failing_stage == "evaluate":
            monkeypatch.setattr(_evaluation, "evaluate_mask", boom)
        else:
            monkeypatch.setattr(objective, "evaluate", boom)

        result = optimizer.evaluate_individual(individual)

        assert set(result.keys()) == self.EXPECTED_ERROR_KEYS | {"generation"}
        assert result["generation"] == 2
        assert result["is_valid"] is False
        assert f"boom in {failing_stage}" in result["error"]
        assert individual["score"] == float("-inf")
        assert individual["is_valid"] is False
        assert individual["evaluated"] is True
        assert optimizer.evaluation_count == 1
        assert optimizer.history[-1] is result

    def test_get_best_valid_only_false_handles_error_records_without_keyerror(self):
        """Both sampler and optimizer rank error records safely when valid_only=False."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()

        mixed_history = [
            {"family": "straight_channel", "is_valid": False, "error": "gen failed"},
            {"family": "straight_channel", "is_valid": True, "total_score": 12.5},
            {"family": "serpentine", "is_valid": False, "total_score": 3.0},
            {"family": "pin_fin", "is_valid": True, "total_score": 25.0},
        ]

        sampler = RandomSearchSampler(search_space, objective, seed=42)
        sampler.history = list(mixed_history)
        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=3)
        optimizer.history = list(mixed_history)

        for method in (sampler, optimizer):
            all_ranked = method.get_best(k=10, valid_only=False)
            assert len(all_ranked) == 4
            assert all_ranked[0]["total_score"] == 25.0
            assert all_ranked[1]["total_score"] == 12.5
            assert all_ranked[2]["total_score"] == 3.0
            assert "error" in all_ranked[3]

            valid_ranked = method.get_best(k=10, valid_only=True)
            assert [c["total_score"] for c in valid_ranked] == [25.0, 12.5]

    def test_sampler_and_optimizer_success_schema_parity(self):
        """Both methods emit identical 14-key success schemas (plus generation for GA)."""
        grid = GridConfig(50, 50, 0.0001, 0.0001)
        search_space = create_default_search_space(grid)
        objective = create_default_objective()

        sampler = RandomSearchSampler(search_space, objective, seed=42)
        family, params, sample_seed = sampler.sample_candidate()
        sampler_result = sampler.evaluate_candidate(family, params, sample_seed)

        optimizer = GeneticOptimizer(search_space, objective, seed=42, population_size=3)
        individual = {
            "family": family,
            "params": params,
            "score": None,
            "is_valid": None,
            "evaluated": False,
        }
        optimizer_result = optimizer.evaluate_individual(individual)

        assert set(sampler_result.keys()) == self.EXPECTED_SUCCESS_KEYS
        assert set(optimizer_result.keys()) == self.EXPECTED_SUCCESS_KEYS | {"generation"}
        assert optimizer_result["generation"] == 0
        assert optimizer_result["mask_id"] == f"{sampler_result['mask_id']}_gen0"
        assert optimizer_result["total_score"] == sampler_result["total_score"]
        assert individual["score"] == optimizer_result["total_score"]
        assert individual["is_valid"] == optimizer_result["is_valid"]
        assert individual["evaluated"] is True
