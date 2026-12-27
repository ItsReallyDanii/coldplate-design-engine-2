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

## Guardrails

- Keep `.github/workflows/ci.yml` and this file in sync whenever dependency installation or test commands change.
- Do not modify `.github/workflows/main_coldplate-design-engine.yml` unless explicitly working on Azure deployment.
- Do not suppress test failures or weaken existing test assertions.
- Follow the claim policy in `README.md`: keep simulation, analytical screening, and hardware validation claims strictly scoped.
