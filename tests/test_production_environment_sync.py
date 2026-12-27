"""Tests for gated Azure deploy workflow and production environment sync script."""

import json
import subprocess
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_production_environment.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "main_coldplate-design-engine.yml"
DRIFT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "production-environment-drift-audit.yml"
RUNBOOK = REPO_ROOT / "docs" / "azure_deployment_oidc.md"
AGENTS_MD = REPO_ROOT / "AGENTS.md"

EXPECTED_ISSUER = "https://token.actions.githubusercontent.com"
EXPECTED_AUDIENCE = "api://AzureADTokenExchange"
EXPECTED_SUBJECT = (
    "repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production"
)


def test_local_production_environment_check_passes():
    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert EXPECTED_ISSUER in result.stdout
    assert EXPECTED_AUDIENCE in result.stdout
    assert EXPECTED_SUBJECT in result.stdout


def test_local_check_fails_when_deploy_gate_is_removed(tmp_path):
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    wf["jobs"]["deploy"].pop("if", None)
    bad_workflow = tmp_path / "main_coldplate-design-engine.yml"
    bad_workflow.write_text(yaml.safe_dump(wf, sort_keys=False), encoding="utf-8")

    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(bad_workflow)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "AZURE_DEPLOY_ENABLED" in result.stderr


def test_local_check_fails_when_build_does_not_depend_on_test(tmp_path):
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    wf["jobs"]["build"].pop("needs", None)
    bad_workflow = tmp_path / "main_coldplate-design-engine.yml"
    bad_workflow.write_text(yaml.safe_dump(wf, sort_keys=False), encoding="utf-8")

    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(bad_workflow)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "needs: test" in result.stderr


def test_local_check_fails_when_test_job_is_missing(tmp_path):
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    wf["jobs"].pop("test", None)
    bad_workflow = tmp_path / "main_coldplate-design-engine.yml"
    bad_workflow.write_text(yaml.safe_dump(wf, sort_keys=False), encoding="utf-8")

    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(bad_workflow)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "missing 'test' job" in result.stderr


def test_local_check_fails_when_timeout_minutes_is_missing(tmp_path):
    for job_name in ("test", "build", "deploy"):
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        wf["jobs"][job_name].pop("timeout-minutes", None)
        bad_workflow = tmp_path / f"missing_timeout_{job_name}.yml"
        bad_workflow.write_text(yaml.safe_dump(wf, sort_keys=False), encoding="utf-8")

        result = subprocess.run(
            ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(bad_workflow)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert "timeout-minutes" in result.stderr


def test_local_check_fails_when_artifact_name_is_static_or_mismatched(tmp_path):
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for step in wf["jobs"]["build"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
            step["with"]["name"] = "python-app"
    static_wf = tmp_path / "static_artifact.yml"
    static_wf.write_text(yaml.safe_dump(wf, sort_keys=False), encoding="utf-8")

    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(static_wf)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "github.sha" in result.stderr

    wf_mismatch = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for step in wf_mismatch["jobs"]["deploy"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/download-artifact@"):
            step["with"]["name"] = "other-app-${{ github.sha }}-${{ github.run_id }}"
    mismatch_wf = tmp_path / "mismatch_artifact.yml"
    mismatch_wf.write_text(yaml.safe_dump(wf_mismatch, sort_keys=False), encoding="utf-8")

    result_mismatch = subprocess.run(
        ["bash", str(SCRIPT), "--check-local", "--workflow-file", str(mismatch_wf)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result_mismatch.returncode != 0
    assert "does not match" in result_mismatch.stderr


def test_live_audit_passes_for_protected_production_environment(tmp_path):
    live_env = {
        "name": "production",
        "can_admins_bypass": False,
        "protection_rules": [
            {
                "id": 1,
                "type": "required_reviewers",
                "reviewers": [{"type": "User", "reviewer": {"id": 56597633, "login": "ItsReallyDanii"}}],
            }
        ],
        "deployment_branch_policy": {
            "protected_branches": False,
            "custom_branch_policies": True,
        },
    }
    live_policies = {
        "total_count": 1,
        "branch_policies": [{"id": 10, "name": "main", "type": "branch"}],
    }
    live_oidc = {
        "use_immutable_subject": True,
        "sub_claim_prefix": "repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630",
    }

    env_path = tmp_path / "env.json"
    policies_path = tmp_path / "policies.json"
    oidc_path = tmp_path / "oidc.json"
    env_path.write_text(json.dumps(live_env), encoding="utf-8")
    policies_path.write_text(json.dumps(live_policies), encoding="utf-8")
    oidc_path.write_text(json.dumps(live_oidc), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-env-file",
            str(env_path),
            "--live-policies-file",
            str(policies_path),
            "--live-oidc-file",
            str(oidc_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert EXPECTED_SUBJECT in result.stdout
    assert "can_admins_bypass=false" in result.stdout


def test_live_audit_detects_unprotected_production_environment(tmp_path):
    unprotected_env = {
        "name": "production",
        "can_admins_bypass": True,
        "protection_rules": [],
        "deployment_branch_policy": None,
    }
    empty_policies = {"total_count": 0, "branch_policies": []}
    live_oidc = {
        "use_immutable_subject": True,
        "sub_claim_prefix": "repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630",
    }

    env_path = tmp_path / "env.json"
    policies_path = tmp_path / "policies.json"
    oidc_path = tmp_path / "oidc.json"
    env_path.write_text(json.dumps(unprotected_env), encoding="utf-8")
    policies_path.write_text(json.dumps(empty_policies), encoding="utf-8")
    oidc_path.write_text(json.dumps(live_oidc), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-env-file",
            str(env_path),
            "--live-policies-file",
            str(policies_path),
            "--live-oidc-file",
            str(oidc_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "required_reviewers" in result.stderr
    assert "can_admins_bypass" in result.stderr
    assert "deployment_branch_policy" in result.stderr
    assert EXPECTED_SUBJECT in result.stdout


def test_live_audit_rejects_non_main_branch_policy(tmp_path):
    live_env = {
        "name": "production",
        "can_admins_bypass": False,
        "protection_rules": [
            {
                "id": 1,
                "type": "required_reviewers",
                "reviewers": [{"type": "User", "reviewer": {"id": 56597633}}],
            }
        ],
        "deployment_branch_policy": {
            "protected_branches": False,
            "custom_branch_policies": True,
        },
    }
    broad_policies = {
        "total_count": 2,
        "branch_policies": [
            {"id": 10, "name": "main", "type": "branch"},
            {"id": 11, "name": "release/*", "type": "branch"},
        ],
    }

    env_path = tmp_path / "env.json"
    policies_path = tmp_path / "policies.json"
    env_path.write_text(json.dumps(live_env), encoding="utf-8")
    policies_path.write_text(json.dumps(broad_policies), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-env-file",
            str(env_path),
            "--live-policies-file",
            str(policies_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "custom deployment branch policies must be restricted" in result.stderr


def test_production_drift_audit_workflow_is_read_only_and_scheduled():
    assert DRIFT_WORKFLOW.is_file(), f"Missing {DRIFT_WORKFLOW}"
    text = DRIFT_WORKFLOW.read_text(encoding="utf-8")

    assert "schedule:" in text
    assert "workflow_dispatch:" in text
    assert "pull_request:" in text
    assert "push:" in text
    assert "contents: read" in text
    assert "./scripts/sync_production_environment.sh --check-local" in text
    assert './scripts/sync_production_environment.sh --check --repo "${GITHUB_REPOSITORY}"' in text
    assert "./scripts/sync_production_environment.sh --apply" in text
    assert "GH_TOKEN: ${{ github.token }}" in text

    parsed = yaml.safe_load(text)
    assert isinstance(parsed, dict)
    triggers = parsed.get("on", parsed.get(True))
    assert isinstance(triggers, dict)
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    assert "pull_request" in triggers
    assert "push" in triggers
    expected_paths = {
        ".github/workflows/main_coldplate-design-engine.yml",
        ".github/workflows/production-environment-drift-audit.yml",
        "scripts/sync_production_environment.sh",
    }
    for event_name in ("pull_request", "push"):
        event_cfg = triggers[event_name]
        assert isinstance(event_cfg, dict)
        assert "main" in event_cfg.get("branches", [])
        assert expected_paths.issubset(set(event_cfg.get("paths", [])))
    assert parsed.get("permissions") == {"contents": "read"}
    concurrency = parsed.get("concurrency", {})
    assert isinstance(concurrency, dict)
    assert concurrency.get("cancel-in-progress") == "${{ github.event_name == 'pull_request' }}"
    jobs = parsed.get("jobs", {})
    assert isinstance(jobs, dict) and jobs
    for job_cfg in jobs.values():
        assert isinstance(job_cfg.get("timeout-minutes"), int) and job_cfg["timeout-minutes"] > 0

    audit_steps = jobs["audit-production-environment"]["steps"]
    local_steps = [
        s for s in audit_steps
        if isinstance(s, dict) and "--check-local" in str(s.get("run", ""))
    ]
    live_steps = [
        s for s in audit_steps
        if isinstance(s, dict) and '--check --repo "${GITHUB_REPOSITORY}"' in str(s.get("run", ""))
    ]
    assert len(local_steps) == 1
    assert local_steps[0].get("if") == "github.event_name == 'pull_request'"
    assert len(live_steps) == 1
    assert live_steps[0].get("if") == "github.event_name != 'pull_request'"


def test_runbook_and_agents_document_oidc_and_audit_script():
    runbook_text = RUNBOOK.read_text(encoding="utf-8")
    assert EXPECTED_ISSUER in runbook_text
    assert EXPECTED_AUDIENCE in runbook_text
    assert EXPECTED_SUBJECT in runbook_text
    assert "sync_production_environment.sh" in runbook_text
    assert "needs: test" in runbook_text
    assert "production-environment-drift-audit.yml" in runbook_text

    agents_text = AGENTS_MD.read_text(encoding="utf-8")
    assert "./scripts/sync_production_environment.sh --check-local" in agents_text
    assert "./scripts/sync_production_environment.sh --check" in agents_text
    assert "AZURE_DEPLOY_ENABLED" in agents_text
    assert "docs/azure_deployment_oidc.md" in agents_text
    assert "needs: test" in agents_text
    assert "production-environment-drift-audit.yml" in agents_text
    assert "Production Environment Drift Audit" in agents_text
    for trigger in ("pull_request", "push", "schedule", "workflow_dispatch"):
        assert trigger in agents_text
