# Repository Guidelines for Contributors and Coding Agents

## Development Setup

Install runtime and development dependencies (including pinned `ruff` and `pre-commit`):

```bash
pip install -r requirements-dev.txt
```

Optionally install the package in editable mode with dev extras:

```bash
pip install -e ".[dev]"
```

Install the local Git pre-commit hooks:

```bash
pre-commit install
```

## Lint, Format, and Pre-commit Checks

All pull requests and pushes to `main` run Ruff in strict mode via `.github/workflows/lint.yml`. Run the exact same commands locally before committing or opening a pull request:

```bash
ruff check src tests scripts
ruff format --check src tests scripts
pre-commit run --all-files
```

To auto-fix safe lint issues and reformat code locally:

```bash
ruff check --fix src tests scripts
ruff format src tests scripts
```

## Notes

- Ruff configuration lives in `pyproject.toml` with `target-version = "py38"` to preserve Python `>=3.8` compatibility declared in `setup.py`.
- Do not disable configured lint rules globally, add blanket `# noqa` suppressions, or bypass pre-commit hooks.
- Baseline formatting and lint cleanup commits are recorded in `.git-blame-ignore-revs` so `git blame` remains readable (`git config blame.ignoreRevsFile .git-blame-ignore-revs`).
