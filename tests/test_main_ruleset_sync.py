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


def _build_live_rules(*, strict: bool = True) -> list[dict]:
    pull_request_rule = (
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}}
        if strict
        else {"type": "pull_request"}
    )
    return [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        pull_request_rule,
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": strict,
                "required_status_checks": [{"context": "pytest"}],
            },
        },
    ]


def _run_live_drift_check(
    tmp_path: Path,
    live_rules: list[dict],
    live_repo: dict,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    live_rules_path = tmp_path / "live_rules.json"
    live_rules_path.write_text(json.dumps(live_rules), encoding="utf-8")
    live_repo_path = tmp_path / "live_repo.json"
    live_repo_path.write_text(json.dumps(live_repo), encoding="utf-8")

    return subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--check",
            *extra_args,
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


def test_live_drift_check_passes_for_active_strict_ruleset(tmp_path):
    result = _run_live_drift_check(
        tmp_path,
        _build_live_rules(),
        {"allow_auto_merge": True},
    )
    assert result.returncode == 0, result.stderr


def test_live_drift_check_fails_when_non_strict_or_empty(tmp_path):
    result = _run_live_drift_check(tmp_path, [], {"allow_auto_merge": True})
    assert result.returncode != 0

    result_non_strict = _run_live_drift_check(
        tmp_path,
        _build_live_rules(strict=False),
        {"allow_auto_merge": True},
    )
    assert result_non_strict.returncode != 0
    assert "strict_required_status_checks_policy" in result_non_strict.stderr


def test_live_drift_check_omitted_auto_merge_fails_without_flag(tmp_path):
    result = _run_live_drift_check(
        tmp_path,
        _build_live_rules(),
        {"full_name": "ItsReallyDanii/coldplate-design-engine-2"},
    )
    assert result.returncode != 0
    assert "DRIFT:" in result.stderr
    assert "allow_auto_merge" in result.stderr
    assert "--allow-unverified-auto-merge" in result.stderr


def test_live_drift_check_omitted_auto_merge_warns_and_passes_with_flag(tmp_path):
    result = _run_live_drift_check(
        tmp_path,
        _build_live_rules(),
        {"full_name": "ItsReallyDanii/coldplate-design-engine-2"},
        "--allow-unverified-auto-merge",
    )
    assert result.returncode == 0, result.stderr
    assert "WARNING:" in result.stderr
    assert "allow_auto_merge" in result.stderr
    assert "OK:" in result.stdout


def test_live_drift_check_explicit_false_or_non_bool_auto_merge_fails_with_flag(tmp_path):
    live_rules = _build_live_rules()

    for payload in ({"allow_auto_merge": False}, {"allow_auto_merge": None}):
        result = _run_live_drift_check(
            tmp_path,
            live_rules,
            payload,
            "--allow-unverified-auto-merge",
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

