"""Tests for Stage 2 CLI subcommands and output contracts."""

import csv
import json
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from stage2_inverse import cli
from stage2_inverse import io as stage2_io


class TestStage2CLI:
    """Verify run_smoke_test, run_optimize, and run_compare output contracts."""

    def test_run_smoke_test_output_contract(self, tmp_path, monkeypatch):
        """Smoke test preserves seed+1, pop=5, top_k=3, filenames, and manifest."""
        monkeypatch.chdir(tmp_path)

        captured_ga_kwargs = {}
        real_ga_cls = cli.GeneticOptimizer

        class SpyGeneticOptimizer(real_ga_cls):
            def __init__(self, *args, **kwargs):
                captured_ga_kwargs.update(kwargs)
                super().__init__(*args, **kwargs)

        captured_compare_kwargs = {}
        real_compare = cli.compare_methods

        def spy_compare(*args, **kwargs):
            captured_compare_kwargs.update(kwargs)
            return real_compare(*args, **kwargs)

        monkeypatch.setattr(cli, "GeneticOptimizer", SpyGeneticOptimizer)
        monkeypatch.setattr(cli, "compare_methods", spy_compare)

        cli.run_smoke_test()

        out_dir = tmp_path / "results" / "stage2_inverse_smoke"
        assert (out_dir / "random_search.jsonl").is_file()
        assert (out_dir / "genetic_algorithm.jsonl").is_file()
        assert (out_dir / "comparison.json").is_file()
        assert (out_dir / "comparison_summary.md").is_file()
        assert (out_dir / "run_manifest.json").is_file()
        assert not (out_dir / "best_candidates.csv").exists()

        # Verify GA seed offset and population size
        assert captured_ga_kwargs["seed"] == 43  # seed (42) + 1
        assert captured_ga_kwargs["population_size"] == 5
        assert captured_compare_kwargs["top_k"] == 3

        random_records = stage2_io.load_jsonl(str(out_dir / "random_search.jsonl"))
        genetic_records = stage2_io.load_jsonl(str(out_dir / "genetic_algorithm.jsonl"))
        assert len(random_records) == 10
        assert len(genetic_records) == 10
        assert random_records[0]["seed"] == 42
        assert genetic_records[0]["seed"] == 43

        # Verify top_k=3 cap on CSV outputs if valid candidates exist
        for csv_name in ("random_best.csv", "genetic_best.csv"):
            csv_path = out_dir / csv_name
            if csv_path.exists():
                with open(csv_path) as f:
                    rows = list(csv.DictReader(f))
                assert len(rows) <= 3

        with open(out_dir / "run_manifest.json") as f:
            manifest = json.load(f)

        assert manifest["stage"] == "stage2_inverse"
        assert manifest["method"] == "smoke_test"
        assert manifest["budget"] == 10
        assert manifest["seed"] == 42
        assert manifest["num_evaluations"] == 20
        assert "methods" not in manifest
        assert "budget_per_method" not in manifest

    @pytest.mark.parametrize(
        "method,expected_method_name",
        [
            ("random", "random_search"),
            ("genetic", "genetic_algorithm"),
        ],
    )
    def test_run_optimize_methods(self, tmp_path, method, expected_method_name):
        """run_optimize writes expected JSONL, CSV, and manifest for each method."""
        out_dir = tmp_path / f"opt_{method}"
        config_path = tmp_path / f"config_{method}.yaml"
        config = {
            "grid": {"nx": 50, "ny": 50, "dx": 0.0001, "dy": 0.0001},
            "budget": 4,
            "seed": 17,
            "population_size": 3,
            "method": method,
            "output_dir": str(out_dir),
        }
        config_path.write_text(yaml.safe_dump(config))

        cli.run_optimize(str(config_path))

        jsonl_path = out_dir / f"{expected_method_name}_results.jsonl"
        manifest_path = out_dir / "run_manifest.json"
        assert jsonl_path.is_file()
        assert manifest_path.is_file()

        records = stage2_io.load_jsonl(str(jsonl_path))
        assert len(records) == 4
        assert records[0]["seed"] == 17

        if any(r.get("is_valid") for r in records):
            assert (out_dir / f"{expected_method_name}_best.csv").is_file()

        with open(manifest_path) as f:
            manifest = json.load(f)

        assert manifest["method"] == expected_method_name
        assert manifest["budget"] == 4
        assert manifest["seed"] == 17
        assert manifest["num_evaluations"] == 4

    def test_run_optimize_unknown_method_raises(self, tmp_path):
        """run_optimize raises ValueError for unsupported method names."""
        config_path = tmp_path / "bad_config.yaml"
        config = {
            "grid": {"nx": 50, "ny": 50, "dx": 0.0001, "dy": 0.0001},
            "budget": 2,
            "seed": 42,
            "method": "simulated_annealing",
            "output_dir": str(tmp_path / "out"),
        }
        config_path.write_text(yaml.safe_dump(config))

        with pytest.raises(ValueError, match="Unknown method"):
            cli.run_optimize(str(config_path))

    def test_run_compare_output_contract(self, tmp_path, monkeypatch):
        """run_compare preserves seed+1000, config pop size, top_k=10, and manifest."""
        out_dir = tmp_path / "compare_out"
        config_path = tmp_path / "compare_config.yaml"
        config = {
            "grid": {"nx": 50, "ny": 50, "dx": 0.0001, "dy": 0.0001},
            "budget": 6,
            "seed": 100,
            "population_size": 4,
            "output_dir": str(out_dir),
        }
        config_path.write_text(yaml.safe_dump(config))

        captured_ga_kwargs = {}
        real_ga_cls = cli.GeneticOptimizer

        class SpyGeneticOptimizer(real_ga_cls):
            def __init__(self, *args, **kwargs):
                captured_ga_kwargs.update(kwargs)
                super().__init__(*args, **kwargs)

        captured_compare_kwargs = {}
        real_compare = cli.compare_methods

        def spy_compare(*args, **kwargs):
            captured_compare_kwargs.update(kwargs)
            return real_compare(*args, **kwargs)

        monkeypatch.setattr(cli, "GeneticOptimizer", SpyGeneticOptimizer)
        monkeypatch.setattr(cli, "compare_methods", spy_compare)

        cli.run_compare(str(config_path))

        assert captured_ga_kwargs["seed"] == 1100  # seed (100) + 1000
        assert captured_ga_kwargs["population_size"] == 4
        assert captured_compare_kwargs["top_k"] == 10

        assert (out_dir / "random_search_results.jsonl").is_file()
        assert (out_dir / "genetic_algorithm_results.jsonl").is_file()
        assert (out_dir / "comparison.json").is_file()
        assert (out_dir / "comparison_summary.md").is_file()
        assert (out_dir / "run_manifest.json").is_file()

        random_records = stage2_io.load_jsonl(
            str(out_dir / "random_search_results.jsonl")
        )
        genetic_records = stage2_io.load_jsonl(
            str(out_dir / "genetic_algorithm_results.jsonl")
        )
        assert len(random_records) == 6
        assert len(genetic_records) == 6
        assert random_records[0]["seed"] == 100
        assert genetic_records[0]["seed"] == 1100

        if any(r.get("is_valid") for r in random_records + genetic_records):
            assert (out_dir / "best_candidates.csv").is_file()

        with open(out_dir / "run_manifest.json") as f:
            manifest = json.load(f)

        assert manifest["stage"] == "stage2_inverse"
        assert manifest["method"] == "comparison"
        assert manifest["budget"] == 12  # budget * 2
        assert manifest["seed"] == 100
        assert manifest["num_evaluations"] == 12
        assert manifest["methods"] == ["random_search", "genetic_algorithm"]
        assert manifest["budget_per_method"] == 6
