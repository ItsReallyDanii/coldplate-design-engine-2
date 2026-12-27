# AGENTS.md

Instructions for contributors and coding agents working in `coldplate-design-engine-2`.

## Environment and Setup

- **Python version:** `3.12` (matches `.github/workflows/ci.yml`)

Run all commands from the **repository root** so committed smoke fixtures in `results/stage4_sim_smoke` and `results/stage5_thermal_smoke` resolve correctly.

### Install Dependencies

Install runtime, test, and development dependencies (including pinned `ruff` and `pre-commit`):

```bash
pip install -r requirements-dev.txt
```

Install the package in editable mode without re-resolving dependencies (verifies `setup.py` metadata):

```bash
pip install -e . --no-deps
```

Install the local Git pre-commit hooks:

```bash
pre-commit install
```

## Verification

### Test Suite

Run the full test suite from the repository root using the exact command executed by CI (`.github/workflows/ci.yml`):

```bash
python -m pytest tests/ -v --tb=short
```

All tests in `tests/` must pass with zero skips and a zero exit code before opening or updating a pull request.

### Lint, Format, and Pre-commit Checks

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

Verify local alignment between `.github/rulesets/main.json` and `.github/workflows/ci.yml`:

```bash
./scripts/sync_main_ruleset.sh --check-local
```

## Merge Gate and Branch Ruleset

- Merges to `main` are gated by the strict GitHub branch ruleset defined in `.github/rulesets/main.json`: pull requests are required, force pushes and branch deletion are blocked, and the required CI status check `pytest` must report `success` before merging.
- Strict up-to-date branch enforcement (`strict_required_status_checks_policy: true`) is enabled: if `main` advances while a pull request is open, update the PR branch against `main` and wait for `pytest` to pass on the updated head before merging (or enable GitHub auto-merge so GitHub lands the PR automatically once checks pass).
- Repository admins can apply the declarative ruleset, enable GitHub auto-merge, and audit live `rules/branches/main` drift using an authenticated `gh` CLI session:

```bash
./scripts/sync_main_ruleset.sh --apply
./scripts/sync_main_ruleset.sh --check
```

## Guardrails

- Keep `.github/workflows/ci.yml`, `.github/workflows/lint.yml`, `.github/rulesets/main.json`, and this file in sync whenever CI job names, dependency installation, test, or lint commands change.
- Ruff configuration lives in `pyproject.toml` with `target-version = "py38"` to preserve Python `>=3.8` compatibility declared in `setup.py`.
- Do not disable configured lint rules globally, add blanket `# noqa` suppressions, or bypass pre-commit hooks.
- Baseline formatting and lint cleanup commits are recorded in `.git-blame-ignore-revs` so `git blame` remains readable (`git config blame.ignoreRevsFile .git-blame-ignore-revs`).
- Do not modify `.github/workflows/main_coldplate-design-engine.yml` unless explicitly working on Azure deployment.
- Do not suppress test failures or weaken existing test assertions.
- Follow the claim policy in `README.md`: keep simulation, analytical screening, and hardware validation claims strictly scoped.
