#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="check"
RULESET_FILE="${REPO_ROOT}/.github/rulesets/main.json"
WORKFLOW_FILE="${REPO_ROOT}/.github/workflows/ci.yml"
BRANCH="main"
REPO="${GITHUB_REPO:-}"
LIVE_RULES_FILE=""
LIVE_REPO_FILE=""
ALLOW_UNVERIFIED_AUTO_MERGE="0"

usage() {
  cat <<'EOF'
Usage: scripts/sync_main_ruleset.sh [MODE] [OPTIONS]

Modes:
  --check, check              Validate local ruleset vs ci.yml AND check live GitHub rules/branches/main + auto-merge (default)
  --check-local, check-local  Validate .github/rulesets/main.json against .github/workflows/ci.yml without GitHub API calls
  --apply, apply              Apply .github/rulesets/main.json and enable auto-merge via gh api (requires repo admin), then verify

Options:
  --repo OWNER/REPO           GitHub repository in owner/repo format (auto-detected from git remote origin)
  --branch BRANCH             Target branch to check via rules/branches/<branch> (default: main)
  --ruleset-file PATH         Path to declarative ruleset JSON (default: .github/rulesets/main.json)
  --workflow-file PATH        Path to CI workflow YAML (default: .github/workflows/ci.yml)
  --live-rules-file PATH      Optional local JSON file simulating `gh api repos/<repo>/rules/branches/<branch>` (for testing)
  --live-repo-file PATH       Optional local JSON file simulating `gh api repos/<repo>` (for testing)
  --allow-unverified-auto-merge
                              Warn instead of failing when allow_auto_merge is omitted from repos/<repo>
                              (e.g. read-only tokens); explicit false or non-boolean values still fail
  -h, --help                  Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --check|check)
      MODE="check"
      shift
      ;;
    --check-local|check-local)
      MODE="check-local"
      shift
      ;;
    --apply|apply)
      MODE="apply"
      shift
      ;;
    --repo)
      REPO="${2:?--repo requires a value}"
      shift 2
      ;;
    --branch)
      BRANCH="${2:?--branch requires a value}"
      shift 2
      ;;
    --ruleset-file)
      RULESET_FILE="${2:?--ruleset-file requires a value}"
      shift 2
      ;;
    --workflow-file)
      WORKFLOW_FILE="${2:?--workflow-file requires a value}"
      shift 2
      ;;
    --live-rules-file)
      LIVE_RULES_FILE="${2:?--live-rules-file requires a value}"
      shift 2
      ;;
    --live-repo-file)
      LIVE_REPO_FILE="${2:?--live-repo-file requires a value}"
      shift 2
      ;;
    --allow-unverified-auto-merge)
      ALLOW_UNVERIFIED_AUTO_MERGE="1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

detect_repo() {
  if [[ -n "${REPO}" ]]; then
    return 0
  fi
  local remote_url
  remote_url="$(git -C "${REPO_ROOT}" remote get-url origin 2>/dev/null || true)"
  if [[ -z "${remote_url}" ]]; then
    echo "Error: could not detect GitHub repository from git remote origin; pass --repo OWNER/REPO." >&2
    exit 1
  fi
  REPO="$(python3 - "${remote_url}" <<'PY'
import re
import sys

url = sys.argv[1].strip()
m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
if not m:
    sys.exit(1)
print(m.group(1))
PY
  )" || {
    echo "Error: could not parse owner/repo from origin URL: ${remote_url}" >&2
    exit 1
  }
}

validate_local() {
  python3 - "${RULESET_FILE}" "${WORKFLOW_FILE}" <<'PY'
import json
import re
import sys
from pathlib import Path

ruleset_path = Path(sys.argv[1])
workflow_path = Path(sys.argv[2])

errors = []

if not ruleset_path.is_file():
    print(f"ERROR: ruleset file not found: {ruleset_path}", file=sys.stderr)
    sys.exit(1)
if not workflow_path.is_file():
    print(f"ERROR: workflow file not found: {workflow_path}", file=sys.stderr)
    sys.exit(1)

try:
    ruleset = json.loads(ruleset_path.read_text(encoding="utf-8"))
except json.JSONDecodeError as exc:
    print(f"ERROR: invalid JSON in {ruleset_path}: {exc}", file=sys.stderr)
    sys.exit(1)

if ruleset.get("target") != "branch":
    errors.append(f"ruleset target must be 'branch', got {ruleset.get('target')!r}")
if ruleset.get("enforcement") != "active":
    errors.append(f"ruleset enforcement must be 'active', got {ruleset.get('enforcement')!r}")

includes = ruleset.get("conditions", {}).get("ref_name", {}).get("include", [])
if "~DEFAULT_BRANCH" not in includes:
    errors.append("ruleset conditions.ref_name.include must contain '~DEFAULT_BRANCH'")

rules = ruleset.get("rules", [])
rule_types = {r.get("type") for r in rules if isinstance(r, dict)}
for required_type in ("deletion", "non_fast_forward", "pull_request", "required_status_checks"):
    if required_type not in rule_types:
        errors.append(f"ruleset is missing required rule type '{required_type}'")
if "merge_queue" in rule_types:
    errors.append("ruleset must not require 'merge_queue' (unsupported on personal accounts)")

status_rules = [r for r in rules if isinstance(r, dict) and r.get("type") == "required_status_checks"]
required_contexts = []
for sr in status_rules:
    params = sr.get("parameters", {})
    if params.get("strict_required_status_checks_policy") is not True:
        errors.append("required_status_checks.parameters.strict_required_status_checks_policy must be true")
    checks = params.get("required_status_checks", [])
    if not checks:
        errors.append("required_status_checks.parameters.required_status_checks must be non-empty")
    for chk in checks:
        ctx = chk.get("context") if isinstance(chk, dict) else None
        if not ctx or not isinstance(ctx, str):
            errors.append(f"invalid required status check entry: {chk!r}")
        else:
            required_contexts.append(ctx)

# Extract job check names from GitHub Actions workflow YAML
workflow_text = workflow_path.read_text(encoding="utf-8")
workflow_contexts = set()
try:
    import yaml  # type: ignore
    wf = yaml.safe_load(workflow_text)
    jobs = wf.get("jobs", {}) if isinstance(wf, dict) else {}
    if isinstance(jobs, dict):
        for job_id, job_cfg in jobs.items():
            if isinstance(job_cfg, dict) and job_cfg.get("name"):
                workflow_contexts.add(str(job_cfg["name"]))
            else:
                workflow_contexts.add(str(job_id))
except ImportError:
    # Minimal stdlib fallback parser for top-level `jobs:` and per-job `name:`
    in_jobs = False
    jobs_indent = None
    current_job = None
    job_indent = None
    has_explicit_name = False
    for raw_line in workflow_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if not in_jobs:
            if stripped == "jobs:":
                in_jobs = True
                jobs_indent = indent
            continue
        if indent <= jobs_indent:
            break
        if job_indent is None or indent == job_indent:
            m_job = re.match(r"^([A-Za-z0-9_-]+):\s*$", stripped)
            if m_job:
                if current_job is not None and not has_explicit_name:
                    workflow_contexts.add(current_job)
                current_job = m_job.group(1)
                job_indent = indent
                has_explicit_name = False
            continue
        if current_job is not None and indent > job_indent:
            m_name = re.match(r"^name:\s*(.+?)\s*$", stripped)
            if m_name and indent == job_indent + 2:
                val = m_name.group(1).strip()
                if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                    val = val[1:-1]
                workflow_contexts.add(val)
                has_explicit_name = True
    if current_job is not None and not has_explicit_name:
        workflow_contexts.add(current_job)

if not workflow_contexts:
    errors.append(f"could not find any CI jobs in {workflow_path}")

for ctx in required_contexts:
    if ctx not in workflow_contexts:
        errors.append(
            f"required status check '{ctx}' in {ruleset_path} does not match any job name in "
            f"{workflow_path} (found: {sorted(workflow_contexts)})"
        )

if errors:
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    sys.exit(1)

print(
    f"OK: local ruleset {ruleset_path.name} is valid and aligned with {workflow_path.name} "
    f"(required checks: {required_contexts})"
)
PY
}

apply_live() {
  if ! command -v gh >/dev/null 2>&1; then
    echo "Error: gh CLI is required for --apply." >&2
    exit 1
  fi
  if ! gh auth status >/dev/null 2>&1; then
    echo "Error: gh CLI is not authenticated. Run 'gh auth login' as a repository admin first." >&2
    exit 1
  fi

  detect_repo
  local ruleset_name existing_id
  ruleset_name="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["name"])' "${RULESET_FILE}")"

  existing_id="$(gh api "repos/${REPO}/rulesets" | python3 - "${ruleset_name}" <<'PY'
import json
import sys

name = sys.argv[1]
rulesets = json.load(sys.stdin)
for rs in rulesets:
    if rs.get("name") == name:
        print(rs["id"])
        break
PY
  )"

  if [[ -n "${existing_id}" ]]; then
    echo "Updating existing ruleset '${ruleset_name}' (id=${existing_id}) on ${REPO}..."
    gh api --method PUT "repos/${REPO}/rulesets/${existing_id}" --input "${RULESET_FILE}" >/dev/null
  else
    echo "Creating ruleset '${ruleset_name}' on ${REPO}..."
    gh api --method POST "repos/${REPO}/rulesets" --input "${RULESET_FILE}" >/dev/null
  fi

  echo "Enabling GitHub auto-merge on ${REPO}..."
  gh api --method PATCH "repos/${REPO}" -F allow_auto_merge=true >/dev/null
  echo "OK: applied ruleset '${ruleset_name}' and enabled auto-merge on ${REPO}."
}

check_live() {
  local live_rules_json live_repo_json

  if [[ -n "${LIVE_RULES_FILE}" ]]; then
    live_rules_json="$(cat "${LIVE_RULES_FILE}")"
  else
    if ! command -v gh >/dev/null 2>&1; then
      echo "Error: gh CLI is required for live drift check (or use --check-local)." >&2
      exit 1
    fi
    if ! gh auth status >/dev/null 2>&1; then
      echo "Error: gh CLI is not authenticated. Run 'gh auth login' or use --check-local." >&2
      exit 1
    fi
    detect_repo
    live_rules_json="$(gh api "repos/${REPO}/rules/branches/${BRANCH}")"
  fi

  if [[ -n "${LIVE_REPO_FILE}" ]]; then
    live_repo_json="$(cat "${LIVE_REPO_FILE}")"
  elif [[ -n "${LIVE_RULES_FILE}" ]]; then
    live_repo_json='{"allow_auto_merge": true}'
  else
    detect_repo
    live_repo_json="$(gh api "repos/${REPO}")"
  fi

  python3 - "${RULESET_FILE}" "${BRANCH}" "${live_rules_json}" "${live_repo_json}" "${ALLOW_UNVERIFIED_AUTO_MERGE}" <<'PY'
import json
import sys
from pathlib import Path

ruleset_path = Path(sys.argv[1])
branch = sys.argv[2]
live_rules_raw = sys.argv[3]
live_repo_raw = sys.argv[4]
allow_unverified_auto_merge = sys.argv[5] == "1"

expected = json.loads(ruleset_path.read_text(encoding="utf-8"))
live_rules = json.loads(live_rules_raw)
live_repo = json.loads(live_repo_raw)

errors = []
warnings = []

if not isinstance(live_rules, list) or not live_rules:
    errors.append(f"live rules/branches/{branch} returned no active rules")
    live_rules = []

live_types = {r.get("type") for r in live_rules if isinstance(r, dict)}
for required_type in ("deletion", "non_fast_forward", "pull_request", "required_status_checks"):
    if required_type not in live_types:
        errors.append(f"live rules/branches/{branch} is missing rule type '{required_type}'")

expected_contexts = []
for rule in expected.get("rules", []):
    if rule.get("type") == "required_status_checks":
        for chk in rule.get("parameters", {}).get("required_status_checks", []):
            expected_contexts.append(chk["context"])

live_status_rules = [
    r for r in live_rules if isinstance(r, dict) and r.get("type") == "required_status_checks"
]
if live_status_rules:
    strict_contexts = set()
    any_strict = False
    for rule in live_status_rules:
        params = rule.get("parameters", {})
        if params.get("strict_required_status_checks_policy") is True:
            any_strict = True
            for chk in params.get("required_status_checks", []):
                if isinstance(chk, dict) and chk.get("context"):
                    strict_contexts.add(chk["context"])
    if not any_strict:
        errors.append(
            f"live rules/branches/{branch} does not enforce strict_required_status_checks_policy=true"
        )
    missing_contexts = [ctx for ctx in expected_contexts if ctx not in strict_contexts]
    if missing_contexts:
        errors.append(
            f"live rules/branches/{branch} is missing strict required status checks: {missing_contexts} "
            f"(found: {sorted(strict_contexts)})"
        )

auto_merge_unverified = False
if not isinstance(live_repo, dict):
    errors.append(f"repository payload is not a JSON object: {type(live_repo).__name__}")
elif "allow_auto_merge" not in live_repo:
    if allow_unverified_auto_merge:
        auto_merge_unverified = True
        warnings.append(
            "repository allow_auto_merge was omitted from repos/<repo> response "
            "(read-only tokens cannot inspect allow_auto_merge); skipping auto-merge "
            "verification because --allow-unverified-auto-merge is set"
        )
    else:
        errors.append(
            "repository allow_auto_merge was omitted from repos/<repo> response "
            "(inspecting allow_auto_merge requires an admin-scoped token; pass "
            "--allow-unverified-auto-merge for read-only audits)"
        )
elif live_repo["allow_auto_merge"] is not True:
    errors.append(
        f"repository allow_auto_merge is {live_repo['allow_auto_merge']!r}, expected true"
    )

for warn in warnings:
    print(f"WARNING: {warn}", file=sys.stderr)

if errors:
    for err in errors:
        print(f"DRIFT: {err}", file=sys.stderr)
    sys.exit(1)

if auto_merge_unverified:
    print(
        f"OK: live rules/branches/{branch} matches {ruleset_path.name} with strict status checks "
        f"{expected_contexts} (allow_auto_merge unverified: omitted from read-only token response)."
    )
else:
    print(
        f"OK: live rules/branches/{branch} matches {ruleset_path.name} with strict status checks "
        f"{expected_contexts} and allow_auto_merge=true."
    )
PY
}

validate_local

case "${MODE}" in
  check-local)
    ;;
  check)
    check_live
    ;;
  apply)
    apply_live
    check_live
    ;;
esac
