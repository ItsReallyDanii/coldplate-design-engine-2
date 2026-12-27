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

Install the package in editable mode without re-resolving dependencies (required before running stage CLIs, emitter scripts, or tests because `src/` and `scripts/` rely on standard package imports rather than `sys.path` shims; alternatively set `PYTHONPATH=src`):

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

Verify local Azure deploy workflow gating and print required `production` environment / Entra ID OIDC settings:

```bash
./scripts/sync_production_environment.sh --check-local
```

## Merge Gate and Branch Ruleset

- Merges to `main` are gated by the strict GitHub branch ruleset defined in `.github/rulesets/main.json`: pull requests are required, force pushes and branch deletion are blocked, and the required CI status check `pytest` must report `success` before merging.
- Strict up-to-date branch enforcement (`strict_required_status_checks_policy: true`) is enabled: if `main` advances while a pull request is open, update the PR branch against `main` and wait for `pytest` to pass on the updated head before merging (or enable GitHub auto-merge so GitHub lands the PR automatically once checks pass).
- Repository admins can apply the declarative ruleset, enable GitHub auto-merge, and audit live `rules/branches/main` drift (including `allow_auto_merge`) using an admin-scoped `gh` CLI session (bare `--check` requires an admin-scoped token because GitHub omits `allow_auto_merge` from `GET /repos/{owner}/{repo}` for read-only tokens):

```bash
./scripts/sync_main_ruleset.sh --apply
./scripts/sync_main_ruleset.sh --check
```

- Read-only tokens (such as `.github/workflows/ruleset-drift-audit.yml` with `permissions: contents: read`) can audit live `rules/branches/main` drift while warning when `allow_auto_merge` is omitted by passing `--allow-unverified-auto-merge` (an explicit `allow_auto_merge: false` still fails):

```bash
./scripts/sync_main_ruleset.sh --check --allow-unverified-auto-merge
```

- `Ruleset Drift Audit` (`.github/workflows/ruleset-drift-audit.yml`) runs the read-only `audit-main-ruleset` job (`permissions: contents: read`, `GH_TOKEN: ${{ github.token }}`) automatically on `pull_request` targeting `main` (`--check-local`) and on `push` to `main` (`--check --allow-unverified-auto-merge`) when `.github/rulesets/main.json`, `.github/workflows/ci.yml`, `.github/workflows/ruleset-drift-audit.yml`, or `scripts/sync_main_ruleset.sh` changes, as well as on its daily `schedule` and default manual `workflow_dispatch` (`apply_ruleset=false`) triggers. When live drift is detected, `audit-main-ruleset` also checks whether the `ruleset-admin` environment is configured or still requires one-time admin bootstrap and prints tailored remediation steps.
- Maintainers can also apply `.github/rulesets/main.json` and enable `allow_auto_merge=true` without local admin CLI setup via the gated `workflow_dispatch` apply path (`apply_ruleset=true`). One-time admin bootstrap requires creating the `ruleset-admin` GitHub environment with required reviewer approval and a `main`-only deployment branch policy, and storing `RULESET_ADMIN_TOKEN` (a least-privilege GitHub App installation token or fine-grained PAT scoped strictly to repository Administration read/write on this repository) as an environment secret. Before mutating live settings, the `apply-main-ruleset` job runs a preflight check that verifies `RULESET_ADMIN_TOKEN` presence and repository Administration access (`GET /repos/{owner}/{repo}` metadata and `GET /repos/{owner}/{repo}/rulesets`), failing fast with exact bootstrap steps if the environment, secret, or permission is missing, and then runs `./scripts/sync_main_ruleset.sh --apply --repo "${GITHUB_REPOSITORY}"` to apply `.github/rulesets/main.json` and verify `allow_auto_merge=true`:

```bash
gh workflow run ruleset-drift-audit.yml --ref main -f apply_ruleset=true
```

## Azure Deployment and Production Environment

- In `.github/workflows/main_coldplate-design-engine.yml`, the read-only `test` job runs `python -m pytest tests/ -v --tb=short` on every push to `main` and on `workflow_dispatch`. The `build` job (`needs: test`) runs only after `pytest` passes to verify core package imports, generate `SHA256SUMS.txt`, attest build provenance, and upload the commit- and run-scoped `python-app-${{ github.sha }}-${{ github.run_id }}` artifact. All jobs (`test`, `build`, `deploy`) enforce explicit `timeout-minutes` limits.
- The `deploy` job is gated and runs only on manual `workflow_dispatch` or when repository variable `AZURE_DEPLOY_ENABLED` equals `'true'`.
- `Production Environment Drift Audit` (`.github/workflows/production-environment-drift-audit.yml`) runs automatically on `pull_request` targeting `main` (running `--check-local`) and on `push` to `main` (running `./scripts/sync_production_environment.sh --check --repo "${GITHUB_REPOSITORY}"`) when `.github/workflows/main_coldplate-design-engine.yml`, `.github/workflows/production-environment-drift-audit.yml`, or `scripts/sync_production_environment.sh` changes, in addition to its daily `schedule` (`cron: "0 13 * * *"`) and manual `workflow_dispatch` triggers, printing repository admin remediation commands if live `production` protections drift.
- Maintainers can audit live `production` environment protections (`required_reviewers`, `main`-only `deployment_branch_policy`, `can_admins_bypass: false`) and apply them using an authenticated `gh` CLI session:

```bash
./scripts/sync_production_environment.sh --check
./scripts/sync_production_environment.sh --apply
```

- To trigger a gated deployment manually after configuring the immutable Entra ID federated credential (see `docs/azure_deployment_oidc.md`):

```bash
gh workflow run main_coldplate-design-engine.yml --ref main
```

## Guardrails

- Keep `.github/workflows/ci.yml`, `.github/workflows/lint.yml`, `.github/rulesets/main.json`, and this file in sync whenever CI job names, dependency installation, test, or lint commands change.
- Ruff configuration lives in `pyproject.toml` with `target-version = "py38"` to preserve Python `>=3.8` compatibility declared in `setup.py`.
- Do not disable configured lint rules globally, add blanket `# noqa` suppressions, or bypass pre-commit hooks.
- Baseline formatting and lint cleanup commits are recorded in `.git-blame-ignore-revs` so `git blame` remains readable (`git config blame.ignoreRevsFile .git-blame-ignore-revs`).
- Do not modify `.github/workflows/main_coldplate-design-engine.yml` unless explicitly working on Azure deployment.
- Do not suppress test failures or weaken existing test assertions.
- Follow the claim policy in `README.md`: keep simulation, analytical screening, and hardware validation claims strictly scoped.
