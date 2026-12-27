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
            rule["parameters"]["required_status_checks"] = [
                {"context": "wrong-check-name"}
            ]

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


def test_live_drift_check_explicit_false_or_non_bool_auto_merge_fails_with_flag(
    tmp_path,
):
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
    assert "preflight" in agents_md.lower()
    assert "bootstrap" in agents_md.lower()


def _write_fake_gh(bin_dir: Path, body: str) -> None:
    gh_path = bin_dir / "gh"
    gh_path.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n" + body + "\n", encoding="utf-8"
    )
    gh_path.chmod(0o755)


def test_drift_audit_workflow_preflight_and_env_diagnostics(tmp_path):
    audit_workflow = REPO_ROOT / ".github" / "workflows" / "ruleset-drift-audit.yml"
    text = audit_workflow.read_text(encoding="utf-8")

    try:
        import yaml  # type: ignore
    except ImportError:
        return

    parsed = yaml.safe_load(text)
    jobs = parsed["jobs"]

    # Validate bash syntax of every run step in the workflow
    for job in jobs.values():
        for step in job.get("steps", []):
            run_script = step.get("run")
            if run_script:
                syntax = subprocess.run(
                    ["bash", "-n"],
                    input=run_script,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert syntax.returncode == 0, (
                    f"Invalid bash in step {step.get('name')}: {syntax.stderr}"
                )

    audit_steps = jobs["audit-main-ruleset"]["steps"]
    live_audit_step = next(
        s
        for s in audit_steps
        if s.get("name") == "Check live main branch ruleset and auto-merge"
    )
    audit_run = live_audit_step["run"]
    assert "environments/ruleset-admin" in audit_run
    assert "one-time admin bootstrap" in audit_run
    assert "is configured on" in audit_run

    apply_steps = jobs["apply-main-ruleset"]["steps"]
    step_names = [s.get("name", "") for s in apply_steps]
    preflight_idx = next(i for i, n in enumerate(step_names) if "Preflight" in n)
    apply_idx = next(i for i, n in enumerate(step_names) if "Apply and verify" in n)
    assert preflight_idx < apply_idx

    preflight_step = apply_steps[preflight_idx]
    assert (
        preflight_step.get("env", {}).get("GH_TOKEN")
        == "${{ secrets.RULESET_ADMIN_TOKEN }}"
    )
    preflight_script = preflight_step["run"]

    import os

    base_env = os.environ.copy()
    base_env["GITHUB_REPOSITORY"] = "ItsReallyDanii/coldplate-design-engine-2"

    # 1. Missing token fails fast with bootstrap remediation
    env_missing = dict(base_env, GH_TOKEN="")
    res_missing = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", preflight_script],
        env=env_missing,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_missing.returncode != 0
    assert (
        "missing required environment secret RULESET_ADMIN_TOKEN" in res_missing.stdout
    )
    assert "ruleset-admin" in res_missing.stdout

    # 2. Read-only token (allow_auto_merge omitted) fails fast
    ro_bin = tmp_path / "ro_bin"
    ro_bin.mkdir()
    _write_fake_gh(
        ro_bin,
        'if [[ "$2" == "repos/ItsReallyDanii/coldplate-design-engine-2" ]]; then\n'
        '  echo \'{"full_name": "ItsReallyDanii/coldplate-design-engine-2"}\'\n'
        "  exit 0\n"
        "fi\n"
        "exit 1",
    )
    env_ro = dict(base_env, GH_TOKEN="dummy-token", PATH=f"{ro_bin}:{base_env['PATH']}")
    res_ro = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", preflight_script],
        env=env_ro,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ro.returncode != 0
    assert "lacks repository Administration" in res_ro.stdout

    # 3. Token without rulesets API access (403) fails fast
    no_rs_bin = tmp_path / "no_rs_bin"
    no_rs_bin.mkdir()
    _write_fake_gh(
        no_rs_bin,
        'if [[ "$2" == "repos/ItsReallyDanii/coldplate-design-engine-2" ]]; then\n'
        "  echo '{\"allow_auto_merge\": false}'\n"
        "  exit 0\n"
        "fi\n"
        'echo "gh: Resource not accessible by integration (HTTP 403)" >&2\n'
        "exit 1",
    )
    env_no_rs = dict(
        base_env, GH_TOKEN="dummy-token", PATH=f"{no_rs_bin}:{base_env['PATH']}"
    )
    res_no_rs = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", preflight_script],
        env=env_no_rs,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_no_rs.returncode != 0
    assert (
        "cannot access repos/ItsReallyDanii/coldplate-design-engine-2/rulesets"
        in res_no_rs.stdout
    )

    # 4. Valid admin token (even when allow_auto_merge is initially false) passes preflight
    ok_bin = tmp_path / "ok_bin"
    ok_bin.mkdir()
    _write_fake_gh(
        ok_bin,
        'if [[ "$2" == "repos/ItsReallyDanii/coldplate-design-engine-2" ]]; then\n'
        '  echo \'{"allow_auto_merge": false, "permissions": {"admin": true}}\'\n'
        "  exit 0\n"
        'elif [[ "$2" == "repos/ItsReallyDanii/coldplate-design-engine-2/rulesets" ]]; then\n'
        '  echo "[]"\n'
        "  exit 0\n"
        "fi\n"
        "exit 1",
    )
    env_ok = dict(base_env, GH_TOKEN="dummy-token", PATH=f"{ok_bin}:{base_env['PATH']}")
    res_ok = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", preflight_script],
        env=env_ok,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_ok.returncode == 0, res_ok.stdout + res_ok.stderr
    assert "OK: preflight verified RULESET_ADMIN_TOKEN" in res_ok.stdout
