"""Tests for gated Azure deploy workflow and production environment sync script."""

import json
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_production_environment.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "main_coldplate-design-engine.yml"
RUNBOOK = REPO_ROOT / "docs" / "azure_deployment_oidc.md"
AGENTS_MD = REPO_ROOT / "AGENTS.md"

EXPECTED_ISSUER = "https://token.actions.githubusercontent.com"
EXPECTED_AUDIENCE = "api://AzureADTokenExchange"
EXPECTED_SUBJECT = "repo:ItsReallyDanii@56597633/coldplate-design-engine-2@1174213630:environment:production"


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


def test_live_audit_passes_for_protected_production_environment(tmp_path):
    live_env = {
        "name": "production",
        "can_admins_bypass": False,
        "protection_rules": [
            {
                "id": 1,
                "type": "required_reviewers",
                "reviewers": [
                    {
                        "type": "User",
                        "reviewer": {"id": 56597633, "login": "ItsReallyDanii"},
                    }
                ],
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


def test_runbook_and_agents_document_oidc_and_audit_script():
    runbook_text = RUNBOOK.read_text(encoding="utf-8")
    assert EXPECTED_ISSUER in runbook_text
    assert EXPECTED_AUDIENCE in runbook_text
    assert EXPECTED_SUBJECT in runbook_text
    assert "sync_production_environment.sh" in runbook_text

    agents_text = AGENTS_MD.read_text(encoding="utf-8")
    assert "./scripts/sync_production_environment.sh --check-local" in agents_text
    assert "./scripts/sync_production_environment.sh --check" in agents_text
    assert "AZURE_DEPLOY_ENABLED" in agents_text
    assert "docs/azure_deployment_oidc.md" in agents_text
