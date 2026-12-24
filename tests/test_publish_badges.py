import json
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

from skillspector_action.badges import write_badges

WORKFLOW = Path("examples/publish-badges/skillspector-badges.yml")
CONFIG = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
JOBS = CONFIG["jobs"]


def step(job, step_id):
    return next(item for item in JOBS[job]["steps"] if item.get("id") == step_id)


def script(job, step_id):
    # Run the exact Python heredoc from the copyable workflow on every platform.
    lines = step(job, step_id)["run"].splitlines()
    assert lines[0] == "python3 - <<'PY'" and lines[-1] == "PY"
    return "\n".join(lines[1:-1])


def scan(tmp_path, target, *, policy_failed=False, incomplete=False):
    config = step("scan", target)["with"]
    report = {
        "scan_scope": "full",
        "scan_status": "completed",
        "scanned_count": 1,
        "coverage": {"incomplete_count": int(incomplete), "reported_count": 0, "percent": None},
        "policy": {"passed": not policy_failed},
        "severity_counts": {"critical": 0, "high": int(policy_failed), "medium": 0, "low": 0, "info": 0},
        "findings_count": int(policy_failed),
        "suppressed_count": 0,
        "evidence": "private report data",
    }
    folder = tmp_path / target
    svg, endpoint = write_badges(folder, report, label=config["badge-label"], format=config["badge-format"])
    results = folder / "results.json"
    results.write_text(json.dumps(report), encoding="utf-8")
    return {
        "outcome": "failure" if policy_failed else "success",
        "outputs": {
            "scan-scope": "full",
            "scan-status": "completed",
            "scanned-count": "1",
            "policy-failed": str(policy_failed).lower(),
            "json": str(results),
            "badge-svg": str(svg),
            "badge-json": str(endpoint),
        },
    }


def bundle(tmp_path, repository, archive):
    output = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, "-c", script("scan", "bundle")],
        env={
            **os.environ,
            "PYTHONUTF8": "1",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_OUTPUT": str(output),
            "REPOSITORY": json.dumps(repository),
            "ARCHIVE": json.dumps(archive),
        },
        capture_output=True,
        check=False,
    )
    if not output.exists():
        return result.returncode, {}
    assert output.read_text().strip() == "ready=true"
    site = tmp_path / "badge-site"
    assert {path.name for path in site.iterdir()} == {"repository.svg", "release-archive.svg"}
    return result.returncode, {path.stem: path.read_bytes() for path in site.iterdir()}


def test_workflow_has_separate_permissions_and_full_scan_guards():
    assert CONFIG["on"] == {"push": {"branches": ["main"]}}
    assert CONFIG["permissions"] == {}
    assert JOBS["scan"]["permissions"] == {"contents": "read"}
    assert JOBS["publish"]["permissions"] == {
        "contents": "read",
        "actions": "read",
        "pages": "write",
        "id-token": "write",
    }
    for job in JOBS.values():
        assert "github.event_name == 'push'" in job["if"]
        assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "needs.scan.outputs.uploaded == 'success'" in JOBS["publish"]["if"]
    assert JOBS["publish"]["concurrency"]["queue"] == "max"
    assert step("scan", "checkout")["with"]["persist-credentials"] == "false"
    for target in ("repository", "archive"):
        config = step("scan", target)["with"]
        assert config["changed-only"] == "false" and config["badge"] == "true"
        assert config["on-empty"] == "auto"
    assert "!cancelled()" in step("scan", "archive")["if"]
    assert "!cancelled()" in step("scan", "upload")["if"]
    assert not any("continue-on-error" in item for job in JOBS.values() for item in job["steps"])
    assert step("scan", "upload")["with"]["path"] == "${{ runner.temp }}/badge-site"
    assert step("scan", "upload")["with"]["name"] == step("publish", "deploy")["with"]["artifact_name"]
    assert step("publish", "deploy")["if"] == "steps.current.outputs.deploy == 'true'"


def test_clean_then_policy_failure_then_execution_error_and_unrelated_pr(tmp_path):
    published = {}
    for name, event in [("clean", "push"), ("policy", "push"), ("error", "push"), ("unrelated", "pull_request")]:
        if event not in CONFIG["on"]:
            assert name == "unrelated"
            assert b"scan error" in published["repository"]
            continue
        run = tmp_path / name
        repo = scan(run, "repository", policy_failed=name == "policy")
        archive = scan(run, "archive")
        if name == "error":
            repo = {"outcome": "failure", "outputs": {}}
        status, published = bundle(run, repo, archive)
        assert status == int(name == "error")
        assert published["release-archive"] == Path(archive["outputs"]["badge-svg"]).read_bytes()
        assert b"private report data" not in published["repository"]
        expected = {"clean": "0 findings", "policy": "fail · 1 high", "error": "scan error"}
        assert expected[name].encode() in published["repository"]
        assert (repo["outcome"] == "failure") == (name != "clean")


@pytest.mark.parametrize(
    "case", ["empty", "skipped", "incomplete", "missing", "corrupt", "step-failure", "mismatch"]
)
def test_uncertain_result_replaces_green_badge(tmp_path, case):
    repo = scan(tmp_path, "repository")
    archive = scan(tmp_path, "archive", incomplete=case == "incomplete")
    outputs = archive["outputs"]
    if case in {"empty", "skipped"}:
        outputs["scan-status"] = case
    elif case == "missing":
        Path(outputs["badge-svg"]).unlink()
    elif case == "corrupt":
        Path(outputs["badge-json"]).write_text("{")
    elif case == "step-failure":
        archive["outcome"] = "failure"
    elif case == "mismatch":
        Path(outputs["badge-svg"]).write_bytes(Path(repo["outputs"]["badge-svg"]).read_bytes())
    status, site = bundle(tmp_path, repo, archive)
    assert status == 1
    assert site["repository"] == Path(repo["outputs"]["badge-svg"]).read_bytes()
    badge = ElementTree.fromstring(site["release-archive"])
    assert badge.find("{*}rect").get("fill") == "#4b5563"
    expected = {"empty": "not scanned", "skipped": "not scanned", "incomplete": "incomplete"}
    assert badge.find("{*}title").text == "Release archive: " + expected.get(case, "scan error")


def test_partial_scan_cannot_replace_either_badge(tmp_path):
    repo = scan(tmp_path, "repository")
    archive = scan(tmp_path, "archive")
    archive["outputs"]["scan-scope"] = "changed-only"
    assert bundle(tmp_path, repo, archive) == (1, {})


def test_late_deployment_and_old_retry_cannot_overwrite_newer_run(monkeypatch, tmp_path):
    sha = "a" * 40
    runs = [
        {"id": 30, "run_number": 3, "run_attempt": 2},
        {"id": 20, "run_number": 2, "run_attempt": 1},
    ]

    def api(command):
        assert command[:2] == ["gh", "api"]
        if command[2] == "repos/owner/repo/git/ref/heads/main":
            return json.dumps({"object": {"sha": sha}})
        assert command[2] == f"repos/owner/repo/actions/workflows/{WORKFLOW.name}/runs?branch=main&event=push"
        return json.dumps({"workflow_runs": runs})

    monkeypatch.setattr(subprocess, "check_output", api)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    for run_id, attempt, commit, deploy in [
        (30, 2, sha, True),
        (20, 1, sha, False),
        (30, 1, sha, False),
        (30, 2, "b" * 40, False),
    ]:
        monkeypatch.setenv("GITHUB_RUN_ID", str(run_id))
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", str(attempt))
        monkeypatch.setenv("GITHUB_SHA", commit)
        output.unlink(missing_ok=True)
        exec(script("publish", "current"), {})  # noqa: S102 - exercise the repository's workflow with a stubbed API
        assert output.exists() == deploy
    runs.clear()
    with pytest.raises(ValueError):
        exec(script("publish", "current"), {})  # noqa: S102 - same local workflow and API stub
