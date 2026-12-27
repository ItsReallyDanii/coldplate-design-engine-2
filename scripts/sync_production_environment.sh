#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="check"
WORKFLOW_FILE="${REPO_ROOT}/.github/workflows/main_coldplate-design-engine.yml"
ENVIRONMENT="production"
BRANCH="main"
REPO="${GITHUB_REPO:-}"
LIVE_ENV_FILE=""
LIVE_POLICIES_FILE=""
LIVE_OIDC_FILE=""
REVIEWER_USERS=()
REVIEWER_IDS=()
REVIEWER_TEAM_IDS=()

DEFAULT_OIDC_ISSUER="https://token.actions.githubusercontent.com"
DEFAULT_OIDC_AUDIENCE="api://AzureADTokenExchange"
DEFAULT_OIDC_SUBJECT="repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production"

usage() {
  cat <<'EOF'
Usage: scripts/sync_production_environment.sh [MODE] [OPTIONS]

Modes:
  --check, check              Validate deploy workflow AND audit live GitHub production environment + OIDC subject (default)
  --check-local, check-local  Validate .github/workflows/main_coldplate-design-engine.yml and print required environment/OIDC settings without GitHub API calls
  --apply, apply              Configure GitHub production environment (required_reviewers, main-only deployment_branch_policy, can_admins_bypass=false) via gh api, then verify

Options:
  --repo OWNER/REPO             GitHub repository in owner/repo format (auto-detected from git remote origin)
  --environment NAME            Target GitHub Actions environment name (default: production)
  --branch BRANCH               Allowed deployment branch name (default: main)
  --workflow-file PATH          Path to Azure deploy workflow YAML (default: .github/workflows/main_coldplate-design-engine.yml)
  --reviewer-user LOGIN         GitHub username to add as required reviewer in --apply mode (repeatable; defaults to repo owner if a User)
  --reviewer-id USER_ID         GitHub numeric user ID to add as required reviewer in --apply mode (repeatable)
  --reviewer-team-id TEAM_ID    GitHub numeric team ID to add as required reviewer in --apply mode (repeatable)
  --live-env-file PATH          Optional local JSON file simulating `gh api repos/<repo>/environments/<env>` (for testing)
  --live-policies-file PATH     Optional local JSON file simulating `gh api repos/<repo>/environments/<env>/deployment-branch-policies` (for testing)
  --live-oidc-file PATH         Optional local JSON file simulating `gh api repos/<repo>/actions/oidc/customization/sub` (for testing)
  -h, --help                    Show this help message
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
    --environment)
      ENVIRONMENT="${2:?--environment requires a value}"
      shift 2
      ;;
    --branch)
      BRANCH="${2:?--branch requires a value}"
      shift 2
      ;;
    --workflow-file)
      WORKFLOW_FILE="${2:?--workflow-file requires a value}"
      shift 2
      ;;
    --reviewer-user)
      REVIEWER_USERS+=("${2:?--reviewer-user requires a value}")
      shift 2
      ;;
    --reviewer-id)
      REVIEWER_IDS+=("${2:?--reviewer-id requires a value}")
      shift 2
      ;;
    --reviewer-team-id)
      REVIEWER_TEAM_IDS+=("${2:?--reviewer-team-id requires a value}")
      shift 2
      ;;
    --live-env-file)
      LIVE_ENV_FILE="${2:?--live-env-file requires a value}"
      shift 2
      ;;
    --live-policies-file)
      LIVE_POLICIES_FILE="${2:?--live-policies-file requires a value}"
      shift 2
      ;;
    --live-oidc-file)
      LIVE_OIDC_FILE="${2:?--live-oidc-file requires a value}"
      shift 2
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

print_oidc_guidance() {
  local subject="${1:-${DEFAULT_OIDC_SUBJECT}}"
  cat <<EOF
Required Microsoft Entra ID Federated Identity Credential:
  Issuer:   ${DEFAULT_OIDC_ISSUER}
  Audience: ${DEFAULT_OIDC_AUDIENCE}
  Subject:  ${subject}

Required GitHub '${ENVIRONMENT}' Environment Policy:
  protection_rules:         required_reviewers (at least 1 reviewer)
  deployment_branch_policy: custom_branch_policies=true, allowed branch='${BRANCH}' only
  can_admins_bypass:        false
EOF
}

validate_local() {
  python3 - "${WORKFLOW_FILE}" "${ENVIRONMENT}" "${DEFAULT_OIDC_SUBJECT}" <<'PY'
import sys
from pathlib import Path

workflow_path = Path(sys.argv[1])
expected_env = sys.argv[2]
expected_subject = sys.argv[3]

if not workflow_path.is_file():
    print(f"ERROR: workflow file not found: {workflow_path}", file=sys.stderr)
    sys.exit(1)

text = workflow_path.read_text(encoding="utf-8")
errors = []

try:
    import yaml  # type: ignore
except ImportError:
    print("ERROR: PyYAML is required to validate workflow YAML.", file=sys.stderr)
    sys.exit(1)

wf = yaml.safe_load(text)
if not isinstance(wf, dict):
    print(f"ERROR: invalid YAML mapping in {workflow_path}", file=sys.stderr)
    sys.exit(1)

# YAML 1.1 parses bare `on:` as boolean True
triggers = wf.get("on", wf.get(True))
if not isinstance(triggers, dict):
    errors.append("workflow 'on' triggers must be a mapping")
else:
    push_cfg = triggers.get("push")
    if not isinstance(push_cfg, dict) or "main" not in (push_cfg.get("branches") or []):
        errors.append("workflow must trigger on push to 'main'")
    if "workflow_dispatch" not in triggers:
        errors.append("workflow must support 'workflow_dispatch'")

if wf.get("permissions") != {}:
    errors.append(f"top-level permissions must be '{{}}' (least privilege), got {wf.get('permissions')!r}")

jobs = wf.get("jobs", {})
if not isinstance(jobs, dict):
    errors.append("workflow must define 'jobs'")
    jobs = {}

def _check_timeout(job_name: str, job_cfg: dict) -> None:
    timeout = job_cfg.get("timeout-minutes")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        errors.append(
            f"'{job_name}' job must define a positive integer 'timeout-minutes', got {timeout!r}"
        )

test_job = jobs.get("test")
if not isinstance(test_job, dict):
    errors.append("workflow is missing 'test' job")
else:
    if "if" in test_job:
        errors.append("'test' job must remain ungated so pytest runs on every push to main")
    _check_timeout("test", test_job)
    t_perms = test_job.get("permissions", {})
    if t_perms != {"contents": "read"}:
        errors.append(f"'test' job permissions must be {{'contents': 'read'}}, got {t_perms!r}")
    t_steps = test_job.get("steps", [])
    t_runs = "\n".join(str(s.get("run", "")) for s in t_steps if isinstance(s, dict))
    if "requirements-dev.txt" not in t_runs:
        errors.append("'test' job must install requirements-dev.txt")
    if "pip install -e . --no-deps" not in t_runs:
        errors.append("'test' job must run 'pip install -e . --no-deps'")
    if "python -m pytest tests/ -v --tb=short" not in t_runs:
        errors.append("'test' job must execute 'python -m pytest tests/ -v --tb=short'")

build_artifact_name = None
build_job = jobs.get("build")
if not isinstance(build_job, dict):
    errors.append("workflow is missing 'build' job")
else:
    if "if" in build_job:
        errors.append("'build' job must remain ungated so build verification runs after tests pass")
    b_needs = build_job.get("needs")
    if b_needs != "test" and (not isinstance(b_needs, list) or "test" not in b_needs):
        errors.append("'build' job must depend on 'test' via needs: test")
    _check_timeout("build", build_job)
    b_perms = build_job.get("permissions", {})
    for key, val in (("contents", "read"), ("id-token", "write"), ("attestations", "write")):
        if b_perms.get(key) != val:
            errors.append(f"'build' job permissions.{key} must be '{val}', got {b_perms.get(key)!r}")
    b_steps = build_job.get("steps", [])
    if not any(isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/attest-build-provenance@") for s in b_steps):
        errors.append("'build' job must retain actions/attest-build-provenance step")
    upload_steps = [
        s for s in b_steps
        if isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    if not upload_steps:
        errors.append("'build' job is missing actions/upload-artifact step")
    else:
        upload_with = upload_steps[0].get("with") or {}
        build_artifact_name = str(upload_with.get("name", ""))
        if "${{ github.sha }}" not in build_artifact_name or "${{ github.run_id }}" not in build_artifact_name:
            errors.append(
                "'build' job upload-artifact name must be commit- and run-scoped "
                f"(contain '${{{{ github.sha }}}}' and '${{{{ github.run_id }}}}'), got {build_artifact_name!r}"
            )

deploy_job = jobs.get("deploy")
if not isinstance(deploy_job, dict):
    errors.append("workflow is missing 'deploy' job")
else:
    needs = deploy_job.get("needs")
    if needs != "build" and (not isinstance(needs, list) or "build" not in needs):
        errors.append("'deploy' job must depend on 'build' via needs")
    _check_timeout("deploy", deploy_job)

    deploy_if = str(deploy_job.get("if", ""))
    if "workflow_dispatch" not in deploy_if or "vars.AZURE_DEPLOY_ENABLED" not in deploy_if or "'true'" not in deploy_if:
        errors.append(
            "'deploy' job must be gated with 'if' checking github.event_name == 'workflow_dispatch' "
            "or vars.AZURE_DEPLOY_ENABLED == 'true'"
        )

    env_cfg = deploy_job.get("environment")
    env_name = env_cfg.get("name") if isinstance(env_cfg, dict) else env_cfg
    if env_name != expected_env:
        errors.append(f"'deploy' job environment must be '{expected_env}', got {env_name!r}")

    concurrency = deploy_job.get("concurrency")
    if not isinstance(concurrency, dict) or concurrency.get("cancel-in-progress") is not False:
        errors.append("'deploy' job must preserve concurrency with cancel-in-progress: false")

    d_perms = deploy_job.get("permissions", {})
    if d_perms != {"id-token": "write"}:
        errors.append(f"'deploy' job permissions must be {{'id-token': 'write'}}, got {d_perms!r}")

    d_steps = deploy_job.get("steps", [])
    download_steps = [
        s for s in d_steps
        if isinstance(s, dict) and str(s.get("uses", "")).startswith("actions/download-artifact@")
    ]
    if not download_steps:
        errors.append("'deploy' job is missing actions/download-artifact step")
    else:
        download_with = download_steps[0].get("with") or {}
        deploy_artifact_name = str(download_with.get("name", ""))
        if "${{ github.sha }}" not in deploy_artifact_name or "${{ github.run_id }}" not in deploy_artifact_name:
            errors.append(
                "'deploy' job download-artifact name must be commit- and run-scoped "
                f"(contain '${{{{ github.sha }}}}' and '${{{{ github.run_id }}}}'), got {deploy_artifact_name!r}"
            )
        elif build_artifact_name and deploy_artifact_name != build_artifact_name:
            errors.append(
                f"'deploy' job download-artifact name {deploy_artifact_name!r} does not match "
                f"'build' job upload-artifact name {build_artifact_name!r}"
            )

    step_runs = "\n".join(str(s.get("run", "")) for s in d_steps if isinstance(s, dict))
    if "sha256sum -c SHA256SUMS.txt" not in step_runs:
        errors.append("'deploy' job must retain SHA-256 checksum verification (sha256sum -c SHA256SUMS.txt)")
    if expected_subject not in step_runs:
        errors.append(f"'deploy' job remediation output must reference immutable OIDC subject '{expected_subject}'")

    login_idx = None
    secret_check_idx = None
    remediation_idx = None
    for idx, step in enumerate(d_steps):
        if not isinstance(step, dict):
            continue
        uses = str(step.get("uses", ""))
        run = str(step.get("run", ""))
        step_if = str(step.get("if", ""))
        if uses.startswith("azure/login@"):
            login_idx = idx
        if "AZUREAPPSERVICE_CLIENTID_" in run and "missing" in run:
            secret_check_idx = idx
        if "failure()" in step_if and expected_subject in run:
            remediation_idx = idx

    if login_idx is None:
        errors.append("'deploy' job is missing azure/login step")
    if secret_check_idx is None or (login_idx is not None and secret_check_idx >= login_idx):
        errors.append("'deploy' job must check required Azure secrets before azure/login")
    if remediation_idx is None or (login_idx is not None and remediation_idx <= login_idx):
        errors.append("'deploy' job must print OIDC remediation guidance when azure/login fails")

if errors:
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    sys.exit(1)

print(
    f"OK: local workflow {workflow_path.name} gates 'build' on 'test' (pytest), gates 'deploy' behind "
    f"workflow_dispatch / vars.AZURE_DEPLOY_ENABLED, sets job timeouts, uses commit/run-scoped artifacts, "
    f"and preserves least-privilege permissions, checksums, and attestation."
)
PY
}

resolve_reviewers_json() {
  local entries=()
  local uid

  for uid in "${REVIEWER_IDS[@]+"${REVIEWER_IDS[@]}"}"; do
    entries+=("User:${uid}")
  done
  for uid in "${REVIEWER_TEAM_IDS[@]+"${REVIEWER_TEAM_IDS[@]}"}"; do
    entries+=("Team:${uid}")
  done
  for login in "${REVIEWER_USERS[@]+"${REVIEWER_USERS[@]}"}"; do
    uid="$(gh api "users/${login}" --jq '.id')"
    entries+=("User:${uid}")
  done

  if [[ "${#entries[@]}" -eq 0 ]]; then
    local owner="${REPO%%/*}"
    local owner_json owner_type owner_id
    owner_json="$(gh api "users/${owner}")"
    owner_type="$(python3 -c 'import json, sys; print(json.load(sys.stdin).get("type", ""))' <<< "${owner_json}")"
    owner_id="$(python3 -c 'import json, sys; print(json.load(sys.stdin).get("id", ""))' <<< "${owner_json}")"
    if [[ "${owner_type}" != "User" || -z "${owner_id}" ]]; then
      echo "Error: repository owner '${owner}' is not a GitHub User; pass --reviewer-user, --reviewer-id, or --reviewer-team-id." >&2
      exit 1
    fi
    entries+=("User:${owner_id}")
  fi

  python3 - "${entries[@]}" <<'PY'
import json
import sys

reviewers = []
seen = set()
for item in sys.argv[1:]:
    rtype, rid_str = item.split(":", 1)
    rid = int(rid_str)
    key = (rtype, rid)
    if key not in seen:
        seen.add(key)
        reviewers.append({"type": rtype, "id": rid})
print(json.dumps(reviewers))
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
  local reviewers_json payload
  reviewers_json="$(resolve_reviewers_json)"
  payload="$(python3 - "${reviewers_json}" <<'PY'
import json
import sys

reviewers = json.loads(sys.argv[1])
body = {
    "prevent_self_review": False,
    "reviewers": reviewers,
    "deployment_branch_policy": {
        "protected_branches": False,
        "custom_branch_policies": True,
    },
    "can_admins_bypass": False,
}
print(json.dumps(body))
PY
  )"

  echo "Configuring GitHub environment '${ENVIRONMENT}' on ${REPO}..."
  gh api --method PUT "repos/${REPO}/environments/${ENVIRONMENT}" --input - <<< "${payload}" >/dev/null

  local existing_policies
  existing_policies="$(gh api "repos/${REPO}/environments/${ENVIRONMENT}/deployment-branch-policies")"

  local has_target_branch="false"
  while IFS=$'\t' read -r policy_id policy_type policy_name; do
    [[ -z "${policy_id}" ]] && continue
    if [[ "${policy_type}" == "branch" && "${policy_name}" == "${BRANCH}" ]]; then
      has_target_branch="true"
    else
      echo "Removing non-'${BRANCH}' deployment branch policy (id=${policy_id}, type=${policy_type}, name=${policy_name})..."
      gh api --method DELETE "repos/${REPO}/environments/${ENVIRONMENT}/deployment-branch-policies/${policy_id}" >/dev/null
    fi
  done < <(python3 - <<< "${existing_policies}" <<'PY'
import json
import sys

data = json.load(sys.stdin)
for pol in data.get("branch_policies", []):
    print(f"{pol.get('id', '')}\t{pol.get('type', 'branch')}\t{pol.get('name', '')}")
PY
  )

  if [[ "${has_target_branch}" != "true" ]]; then
    echo "Adding '${BRANCH}' deployment branch policy to '${ENVIRONMENT}'..."
    gh api --method POST "repos/${REPO}/environments/${ENVIRONMENT}/deployment-branch-policies" \
      -f name="${BRANCH}" -f type="branch" >/dev/null
  fi

  echo "OK: configured '${ENVIRONMENT}' environment on ${REPO} with required_reviewers, '${BRANCH}'-only deployment_branch_policy, and can_admins_bypass=false."
}

fetch_gh_api_or_404_default() {
  local endpoint="$1"
  local default_json="$2"
  local stdout_buf=""
  local stderr_buf=""
  local stderr_file
  local rc=0

  stderr_file="$(mktemp)"
  if stdout_buf="$(gh api "${endpoint}" 2>"${stderr_file}")"; then
    rc=0
  else
    rc=$?
  fi
  stderr_buf="$(cat "${stderr_file}")"
  rm -f "${stderr_file}"

  if [[ "${rc}" -eq 0 ]]; then
    printf '%s\n' "${stdout_buf}"
    return 0
  fi

  if python3 - "${stdout_buf}" "${stderr_buf}" <<'PY'
import json
import re
import sys

stdout_text = sys.argv[1]
stderr_text = sys.argv[2]

status_from_json = None
message_from_json = None
try:
    payload = json.loads(stdout_text)
    if isinstance(payload, dict):
        if payload.get("status") is not None:
            status_from_json = str(payload["status"]).strip()
        if isinstance(payload.get("message"), str):
            message_from_json = payload["message"].strip()
except Exception:
    pass

if status_from_json is not None and status_from_json != "404":
    sys.exit(1)

if status_from_json == "404":
    sys.exit(0)

if re.search(r"\bHTTP\s+404\b", stderr_text):
    sys.exit(0)

if message_from_json == "Not Found" and not re.search(r"\bHTTP\s+[1-5]\d\d\b", stderr_text):
    sys.exit(0)

sys.exit(1)
PY
  then
    printf '%s\n' "${default_json}"
    return 0
  fi

  echo "Error: gh api '${endpoint}' failed with exit code ${rc}." >&2
  if [[ -n "${stderr_buf}" ]]; then
    printf '%s\n' "${stderr_buf}" >&2
  elif [[ -n "${stdout_buf}" ]]; then
    printf '%s\n' "${stdout_buf}" >&2
  fi
  return "${rc}"
}

check_live() {
  local live_env_json live_policies_json live_oidc_json

  if [[ -n "${LIVE_ENV_FILE}" ]]; then
    live_env_json="$(cat "${LIVE_ENV_FILE}")"
  else
    if ! command -v gh >/dev/null 2>&1; then
      echo "Error: gh CLI is required for live audit (or use --check-local)." >&2
      exit 1
    fi
    if ! gh auth status >/dev/null 2>&1; then
      echo "Error: gh CLI is not authenticated. Run 'gh auth login' or use --check-local." >&2
      exit 1
    fi
    detect_repo
    live_env_json="$(gh api "repos/${REPO}/environments/${ENVIRONMENT}")"
  fi

  if [[ -n "${LIVE_POLICIES_FILE}" ]]; then
    live_policies_json="$(cat "${LIVE_POLICIES_FILE}")"
  elif [[ -n "${LIVE_ENV_FILE}" ]]; then
    live_policies_json='{"total_count": 0, "branch_policies": []}'
  else
    detect_repo
    # Endpoint returns 404 if custom_branch_policies is not yet enabled.
    live_policies_json="$(fetch_gh_api_or_404_default "repos/${REPO}/environments/${ENVIRONMENT}/deployment-branch-policies" '{"total_count": 0, "branch_policies": []}')"
  fi

  if [[ -n "${LIVE_OIDC_FILE}" ]]; then
    live_oidc_json="$(cat "${LIVE_OIDC_FILE}")"
  elif [[ -n "${LIVE_ENV_FILE}" ]]; then
    live_oidc_json="{}"
  else
    detect_repo
    live_oidc_json="$(fetch_gh_api_or_404_default "repos/${REPO}/actions/oidc/customization/sub" '{}')"
  fi

  python3 - "${ENVIRONMENT}" "${BRANCH}" "${DEFAULT_OIDC_ISSUER}" "${DEFAULT_OIDC_AUDIENCE}" "${DEFAULT_OIDC_SUBJECT}" "${live_env_json}" "${live_policies_json}" "${live_oidc_json}" <<'PY'
import json
import sys

env_name = sys.argv[1]
branch = sys.argv[2]
issuer = sys.argv[3]
audience = sys.argv[4]
default_subject = sys.argv[5]
live_env = json.loads(sys.argv[6])
live_policies = json.loads(sys.argv[7])
live_oidc = json.loads(sys.argv[8])

errors = []

protection_rules = live_env.get("protection_rules") or []
reviewer_rules = [r for r in protection_rules if isinstance(r, dict) and r.get("type") == "required_reviewers"]
reviewers = []
for rr in reviewer_rules:
    reviewers.extend(rr.get("reviewers") or [])

can_admins_bypass = live_env.get("can_admins_bypass")
branch_policy = live_env.get("deployment_branch_policy")
branch_policies = live_policies.get("branch_policies") or []

sub_prefix = live_oidc.get("sub_claim_prefix")
use_immutable = live_oidc.get("use_immutable_subject")
if sub_prefix:
    effective_subject = f"{sub_prefix}:environment:{env_name}"
else:
    effective_subject = default_subject

print(f"Environment '{env_name}' audit summary:")
print(f"  protection_rules:         {[r.get('type') for r in protection_rules if isinstance(r, dict)]}")
print(f"  required_reviewers count: {len(reviewers)}")
print(f"  can_admins_bypass:        {can_admins_bypass}")
print(f"  deployment_branch_policy: {branch_policy}")
print(f"  custom branch policies:   {[(p.get('type', 'branch'), p.get('name')) for p in branch_policies if isinstance(p, dict)]}")
if live_oidc:
    print(f"  oidc use_immutable_sub:   {use_immutable}")
print("Required Microsoft Entra ID Federated Identity Credential:")
print(f"  Issuer:   {issuer}")
print(f"  Audience: {audience}")
print(f"  Subject:  {effective_subject}")

if not reviewer_rules or not reviewers:
    errors.append(
        f"environment '{env_name}' is missing 'required_reviewers' protection rule with at least one reviewer"
    )

if can_admins_bypass is not False:
    errors.append(
        f"environment '{env_name}' has can_admins_bypass={can_admins_bypass!r}, expected false"
    )

if not isinstance(branch_policy, dict):
    errors.append(
        f"environment '{env_name}' has deployment_branch_policy={branch_policy!r}, expected custom_branch_policies=true restricted to '{branch}'"
    )
else:
    if branch_policy.get("custom_branch_policies") is not True or branch_policy.get("protected_branches") is not False:
        errors.append(
            f"environment '{env_name}' deployment_branch_policy must set protected_branches=false and custom_branch_policies=true, got {branch_policy!r}"
        )
    else:
        policy_tuples = [
            (p.get("type", "branch"), p.get("name"))
            for p in branch_policies
            if isinstance(p, dict)
        ]
        if policy_tuples != [("branch", branch)]:
            errors.append(
                f"environment '{env_name}' custom deployment branch policies must be restricted to [('branch', '{branch}')], got {policy_tuples!r}"
            )

if errors:
    for err in errors:
        print(f"DRIFT: {err}", file=sys.stderr)
    sys.exit(1)

print(
    f"OK: environment '{env_name}' enforces required_reviewers ({len(reviewers)}), "
    f"'{branch}'-only deployment_branch_policy, and can_admins_bypass=false."
)
PY
}

validate_local

case "${MODE}" in
  check-local)
    print_oidc_guidance "${DEFAULT_OIDC_SUBJECT}"
    ;;
  check)
    check_live
    ;;
  apply)
    apply_live
    check_live
    ;;
esac
