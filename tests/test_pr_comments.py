import io
import json
import runpy
import zipfile
from pathlib import Path
from urllib.error import HTTPError

import pytest
import yaml

from skillspector_action.policy import evaluate_policy, feedback_json
from skillspector_action.reports import merge_json_reports, summarize_assessments

EXAMPLE = Path("examples/pr-comment")
SCRIPT = runpy.run_path(str(EXAMPLE / "skillspector-comment.py"))
publish = SCRIPT["publish"]
SHA = "a" * 40


def result():
    summary = merge_json_reports([{"risk_score": 62, "findings": [{"severity": "high"}]}])
    summary.update(
        summarize_assessments(
            [
                {"target": "private/path", "severity": "high", "coverage_percent": 75, "incomplete": True},
            ]
        )
    )
    summary.update(scan_scope="changed-only", scan_status="completed", scan_reason="skills-scanned")
    summary["policy"] = evaluate_policy(summary, "high", 60, 0, "high", fail_on_assessment="high")
    return json.loads(feedback_json(summary))


def run(number=1, attempt=1, sha=SHA):
    return {
        "id": 100 + number,
        "run_number": number,
        "run_attempt": attempt,
        "workflow_id": 42,
        "event": "pull_request",
        "path": SCRIPT["SCAN_PATH"],
        "head_repository": {"id": 1},
        "head_sha": sha,
        "pull_requests": [{"number": 17, "head": {"sha": sha}}],
        "conclusion": "failure",
    }


def archive(payload, name="feedback.json"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(name, payload)
    return buffer.getvalue()


class MockGitHub:
    repository = "owner/project"

    def __init__(self):
        self.runs = [run()]
        self.head = SHA
        self.comments = []
        self.writes = []
        self.archive = archive(json.dumps(result()))

    def request(self, path, method="GET", body=None):
        if method != "GET":
            self.writes.append((method, path))
            if method == "POST":
                assert path == "/issues/17/comments"
                self.comments.append(
                    {"id": len(self.comments) + 1, "user": {"login": "github-actions[bot]"}, "body": body}
                )
            else:
                assert method == "PATCH"
                self.comments[int(path.split("/")[-1]) - 1]["body"] = body
            return
        if path == "/pulls/17":
            return {"state": "open", "head": {"repo": {"id": 1}, "sha": self.head}}
        if path.startswith("/actions/workflows/42/runs?"):
            return {"total_count": len(self.runs), "workflow_runs": self.runs}
        if path.startswith("/issues/17/comments?"):
            return self.comments
        if path.startswith("/actions/runs/"):
            if self.archive is None:
                return {"artifacts": []}
            return {"artifacts": [{"name": path.split("name=")[1], "id": 12, "size_in_bytes": len(self.archive)}]}
        raise AssertionError(path)

    def download(self, artifact):
        assert artifact == 12
        return self.archive

    def publish(self, trigger=None):
        publish(self, {"repository": {"id": 1}, "workflow_run": trigger or self.runs[-1]})


def test_workflows_separate_read_only_scan_and_trusted_publisher():
    scan, comment = [
        yaml.load((EXAMPLE / f"skillspector-{name}.yml").read_text(), Loader=yaml.BaseLoader)
        for name in ("scan", "comment")
    ]
    assert scan["on"] == {"pull_request": ""}
    assert scan["permissions"] == {"contents": "read"}
    assert "steps.scan.outputs.feedback-json" in scan["jobs"]["scan"]["steps"][2]["env"]["FEEDBACK"]
    assert comment["on"] == {"workflow_run": {"workflows": [scan["name"]], "types": ["completed"]}}
    assert comment["permissions"] == {}
    job = comment["jobs"]["publish"]
    assert job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "write",
        "pull-requests": "read",
    }
    assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": "false"}
    assert "pull_requests[0].number" in job["concurrency"]["group"]
    assert job["concurrency"]["group"].endswith("-" + SCRIPT["SCOPE"])
    assert job["concurrency"]["cancel-in-progress"] == "false"


def test_policy_failure_and_partial_coverage():
    api = MockGitHub()
    api.publish()
    body = api.comments[0]["body"]
    for expected in (
        "Partial scan",
        "changed-only",
        "75.00%",
        "Active findings **1**",
        "High 1",
        "Critical 0",
        "Policy (enforced) **failed**",
        "min-score",
        "max-findings",
        "fail-on-assessment",
        "incomplete",
        "/actions/runs/101/attempts/1",
    ):
        assert expected in body
    assert "new findings" not in body and "resolved findings" not in body and "private/path" not in body


def test_reruns_and_reversed_completions_update_only_the_own_scope():
    api = MockGitHub()
    api.comments = [
        {"id": 1, "user": {"login": "someone"}, "body": "<!-- skillspector:skills -->\nFake"},
        {"id": 2, "user": {"login": "github-actions[bot]"}, "body": "<!-- skillspector:other -->\nOther"},
    ]
    api.publish()
    api.runs = [run(attempt=2)]
    api.publish()
    api.runs.append(run(2))
    api.publish(run(attempt=2))
    api.publish(run(2))
    api.publish(run())
    assert [method for method, path in api.writes] == ["POST", "PATCH", "PATCH"]
    assert "Fake" in api.comments[0]["body"] and "Other" in api.comments[1]["body"]
    assert "/actions/runs/102/attempts/1" in api.comments[2]["body"]


def test_late_completion_selects_current_head_only():
    api = MockGitHub()
    api.head = "b" * 40
    api.publish()
    assert not api.writes
    api.runs.append(run(2, sha=api.head))
    api.publish(run())
    assert "/actions/runs/102/" in api.comments[0]["body"]


@pytest.mark.parametrize(
    "change",
    [
        {"head_repository": {"id": 2}},
        {"pull_requests": []},
        {"event": "push"},
        {"path": ".github/workflows/unrelated.yml"},
    ],
)
def test_untrusted_or_ambiguous_association_skips_all_writes(change):
    api = MockGitHub()
    api.publish({**run(), **change})
    assert not api.writes


@pytest.mark.parametrize(
    "payload",
    [
        None,
        b"",
        b"{}",
        b"bad zip",
        pytest.param(b"x" * 8193, id="oversize"),
        b'{"scan_scope":"full","scan_scope":"full"}',
    ],
)
def test_missing_and_malformed_outputs_are_scan_errors(payload):
    api = MockGitHub()
    api.archive = None if payload is None else archive(payload)
    api.publish()
    assert "**Scan error**" in api.comments[0]["body"]
    assert "Active findings" not in api.comments[0]["body"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("scan_reason", "![image](https://attacker.invalid)"),
        ("risk_severity", "@everyone"),
        ("scanned_count", True),
        ("risk_score", 1000000),
        ("severity_counts", {"raw": "@everyone"}),
        ("evidence", "@everyone"),
        ("coverage", {"incomplete_count": 0, "reported_count": 1, "percent": float("nan")}),
        (
            "policy",
            {"mode": "enforced", "passed": False, "failures": [{"check": "@everyone", "actual": 1, "limit": 0}]},
        ),
    ],
)
def test_reject_untrusted_values_and_unknown_fields(field, value):
    api = MockGitHub()
    api.archive = archive(json.dumps({**result(), field: value}))
    api.publish()
    assert "Scan error" in api.comments[0]["body"]
    assert "@everyone" not in api.comments[0]["body"] and "attacker.invalid" not in api.comments[0]["body"]


def test_skipped_scan_and_non_policy_execution_failure():
    api = MockGitHub()
    summary = merge_json_reports([])
    summary.update(summarize_assessments([]))
    summary.update(scan_scope="changed-only", scan_status="skipped", scan_reason="no-changed-skills")
    summary["policy"] = evaluate_policy(summary, "high", None, on_empty="auto")
    api.archive = archive(feedback_json(summary))
    api.runs[0]["conclusion"] = "success"
    api.publish()
    assert "**Skipped**" in api.comments[0]["body"]
    assert "Risk none" not in api.comments[0]["body"]
    api.runs.append(run(2))
    api.publish()
    assert "**Scan error**" in api.comments[0]["body"]


def test_report_only_does_not_claim_policy_passed():
    summary = result()
    summary["policy"] = {"mode": "report-only", "passed": True, "failures": []}
    lines = SCRIPT["feedback_lines"](json.dumps(summary).encode(), "success")
    assert "**Report only**" in lines and "passed" not in " ".join(lines)


@pytest.mark.parametrize(
    "payload",
    [b"not a zip", archive("{}", "../feedback.json"), pytest.param(b"x" * 65537, id="oversized-archive")],
)
def test_reject_invalid_archives(payload):
    api = MockGitHub()
    api.archive = payload
    api.publish()
    assert "**Scan error**" in api.comments[0]["body"]


def test_permissions_error_leaves_scan_result_available(monkeypatch, capsys, tmp_path):
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"repository": {"id": 1}, "workflow_run": run()}))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/project")
    monkeypatch.setenv("GH_TOKEN", "secret")

    def denied(*args, **kwargs):
        raise HTTPError("https://api.github.com", 403, "secret", {}, None)

    monkeypatch.setattr("urllib.request.OpenerDirector.open", denied)
    runpy.run_path(str(EXAMPLE / "skillspector-comment.py"), run_name="__main__")
    warning = capsys.readouterr().err
    assert "::warning::" in warning and "job summary" in warning and "secret" not in warning
