"""Tests for declarative main branch ruleset and drift-check script."""

import json
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "sync_main_ruleset.sh"
RULESET = REPO_ROOT / ".github" / "rulesets" / "main.json"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def test_local_ruleset_matches_ci_workflow():
    result = subprocess.run(
        ["bash", str(SCRIPT), "--check-local"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "pytest" in result.stdout


def test_local_ruleset_fails_when_check_name_diverges(tmp_path):
    bad_ruleset = json.loads(RULESET.read_text(encoding="utf-8"))
    for rule in bad_ruleset["rules"]:
        if rule["type"] == "required_status_checks":
            rule["parameters"]["required_status_checks"] = [{"context": "wrong-check-name"}]

    bad_path = tmp_path / "main.json"
    bad_path.write_text(json.dumps(bad_ruleset), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check-local",
            "--ruleset-file",
            str(bad_path),
            "--workflow-file",
            str(WORKFLOW),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "wrong-check-name" in result.stderr


def test_live_drift_check_passes_for_active_strict_ruleset(tmp_path):
    live_rules = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]
    live_rules_path = tmp_path / "live_rules.json"
    live_rules_path.write_text(json.dumps(live_rules), encoding="utf-8")
    live_repo_path = tmp_path / "live_repo.json"
    live_repo_path.write_text(json.dumps({"allow_auto_merge": True}), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-rules-file",
            str(live_rules_path),
            "--live-repo-file",
            str(live_repo_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_live_drift_check_fails_when_non_strict_or_empty(tmp_path):
    empty_rules_path = tmp_path / "empty_rules.json"
    empty_rules_path.write_text("[]", encoding="utf-8")
    live_repo_path = tmp_path / "live_repo.json"
    live_repo_path.write_text(json.dumps({"allow_auto_merge": True}), encoding="utf-8")

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-rules-file",
            str(empty_rules_path),
            "--live-repo-file",
            str(live_repo_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0

    non_strict_rules = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request"},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": False,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]
    non_strict_path = tmp_path / "non_strict_rules.json"
    non_strict_path.write_text(json.dumps(non_strict_rules), encoding="utf-8")

    result_non_strict = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-rules-file",
            str(non_strict_path),
            "--live-repo-file",
            str(live_repo_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result_non_strict.returncode != 0
    assert "strict_required_status_checks_policy" in result_non_strict.stderr


def test_live_drift_check_omitted_auto_merge_fails_without_flag(tmp_path):
    live_rules = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]
    live_rules_path = tmp_path / "live_rules.json"
    live_rules_path.write_text(json.dumps(live_rules), encoding="utf-8")
    live_repo_path = tmp_path / "live_repo.json"
    live_repo_path.write_text(
        json.dumps({"full_name": "ItsReallyDanii/coldplate-design-engine-2"}),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--live-rules-file",
            str(live_rules_path),
            "--live-repo-file",
            str(live_repo_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "DRIFT:" in result.stderr
    assert "allow_auto_merge" in result.stderr
    assert "--allow-unverified-auto-merge" in result.stderr


def test_live_drift_check_omitted_auto_merge_warns_and_passes_with_flag(tmp_path):
    live_rules = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]
    live_rules_path = tmp_path / "live_rules.json"
    live_rules_path.write_text(json.dumps(live_rules), encoding="utf-8")
    live_repo_path = tmp_path / "live_repo.json"
    live_repo_path.write_text(
        json.dumps({"full_name": "ItsReallyDanii/coldplate-design-engine-2"}),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            "--allow-unverified-auto-merge",
            "--live-rules-file",
            str(live_rules_path),
            "--live-repo-file",
            str(live_repo_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING:" in result.stderr
    assert "allow_auto_merge" in result.stderr
    assert "OK:" in result.stdout


def test_live_drift_check_explicit_false_or_non_bool_auto_merge_fails_with_flag(tmp_path):
    live_rules = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]
    live_rules_path = tmp_path / "live_rules.json"
    live_rules_path.write_text(json.dumps(live_rules), encoding="utf-8")

    for payload in ({"allow_auto_merge": False}, {"allow_auto_merge": None}):
        live_repo_path = tmp_path / "live_repo.json"
        live_repo_path.write_text(json.dumps(payload), encoding="utf-8")

        result = subprocess.run(
            [
                "bash",
                str(SCRIPT),
                "--check",
                "--allow-unverified-auto-merge",
                "--live-rules-file",
                str(live_rules_path),
                "--live-repo-file",
                str(live_repo_path),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert "DRIFT:" in result.stderr
        assert "allow_auto_merge" in result.stderr


def test_drift_audit_workflow_is_read_only_and_scheduled():
    audit_workflow = REPO_ROOT / ".github" / "workflows" / "ruleset-drift-audit.yml"
    assert audit_workflow.is_file(), f"Missing {audit_workflow}"
    text = audit_workflow.read_text(encoding="utf-8")

    assert "schedule:" in text
    assert "workflow_dispatch:" in text
    assert "pull_request:" in text
    assert "push:" in text
    assert "contents: read" in text
    assert "./scripts/sync_main_ruleset.sh --check-local" in text
    assert (
        './scripts/sync_main_ruleset.sh --check --repo "${GITHUB_REPOSITORY}" --allow-unverified-auto-merge'
        in text
    )
    assert "GH_TOKEN: ${{ github.token }}" in text

    try:
        import yaml  # type: ignore
    except ImportError:
        return

    parsed = yaml.safe_load(text)
    assert isinstance(parsed, dict)
    triggers = parsed.get("on", parsed.get(True))
    assert isinstance(triggers, dict)
    assert "schedule" in triggers
    assert "workflow_dispatch" in triggers
    assert "pull_request" in triggers
    assert "push" in triggers
    for event_name in ("pull_request", "push"):
        event_cfg = triggers[event_name]
        assert isinstance(event_cfg, dict)
        assert "main" in event_cfg.get("branches", [])
        paths = set(event_cfg.get("paths", []))
        assert ".github/rulesets/main.json" in paths
        assert ".github/workflows/ci.yml" in paths
        assert "scripts/sync_main_ruleset.sh" in paths
    assert parsed.get("permissions") == {"contents": "read"}


def test_drift_audit_workflow_gated_apply_dispatch():
    audit_workflow = REPO_ROOT / ".github" / "workflows" / "ruleset-drift-audit.yml"
    text = audit_workflow.read_text(encoding="utf-8")

    try:
        import yaml  # type: ignore
    except ImportError:
        return

    parsed = yaml.safe_load(text)
    triggers = parsed.get("on", parsed.get(True))
    dispatch = triggers["workflow_dispatch"]
    assert isinstance(dispatch, dict)
    apply_input = dispatch["inputs"]["apply_ruleset"]
    assert apply_input["type"] == "boolean"
    assert apply_input["default"] is False
    assert apply_input.get("required") is False

    jobs = parsed["jobs"]
    audit_job = jobs["audit-main-ruleset"]
    assert audit_job.get("permissions") == {"contents": "read"}
    assert "environment" not in audit_job
    assert "inputs.apply_ruleset != true" in audit_job["if"]
    audit_steps_text = json.dumps(audit_job["steps"])
    assert "RULESET_ADMIN_TOKEN" not in audit_steps_text

    apply_job = jobs["apply-main-ruleset"]
    assert (
        apply_job["if"]
        == "github.event_name == 'workflow_dispatch' && inputs.apply_ruleset == true"
    )
    assert apply_job["environment"] == "ruleset-admin"
    assert apply_job.get("permissions") == {"contents": "read"}
    apply_runs = "\n".join(step.get("run", "") for step in apply_job["steps"])
    apply_envs = [step.get("env", {}) for step in apply_job["steps"]]
    assert any(
        env.get("GH_TOKEN") == "${{ secrets.RULESET_ADMIN_TOKEN }}"
        for env in apply_envs
    )
    assert (
        './scripts/sync_main_ruleset.sh --apply --repo "${GITHUB_REPOSITORY}"'
        in apply_runs
    )

    agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "./scripts/sync_main_ruleset.sh --apply" in agents_md
    assert "apply_ruleset=true" in agents_md
    assert "ruleset-admin" in agents_md
    assert "RULESET_ADMIN_TOKEN" in agents_md


