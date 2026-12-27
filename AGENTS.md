# AGENTS.md

Instructions for contributors and coding agents working in `coldplate-design-engine-2`.

## Environment and Setup

- **Python version:** `3.12` (matches `.github/workflows/ci.yml`)

Run all commands from the **repository root** so committed smoke fixtures in `results/stage4_sim_smoke` and `results/stage5_thermal_smoke` resolve correctly.

### Install Dependencies

Install runtime and test dependencies:

```bash
pip install -r requirements-dev.txt
```

Install the package in editable mode without re-resolving dependencies (required before running stage CLIs, emitter scripts, or tests because `src/` and `scripts/` rely on standard package imports rather than `sys.path` shims; alternatively set `PYTHONPATH=src`):

```bash
pip install -e . --no-deps
```

## Verification

Run the full test suite from the repository root using the exact command executed by CI:

```bash
python -m pytest tests/ -v --tb=short
```

All tests in `tests/` must pass with zero skips and a zero exit code before opening or updating a pull request.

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

- Keep `.github/workflows/ci.yml`, `.github/rulesets/main.json`, and this file in sync whenever CI job names, dependency installation, or test commands change.
- Do not modify `.github/workflows/main_coldplate-design-engine.yml` unless explicitly working on Azure deployment.
- Do not suppress test failures or weaken existing test assertions.
- Follow the claim policy in `README.md`: keep simulation, analytical screening, and hardware validation claims strictly scoped.
