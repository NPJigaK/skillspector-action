import json
from pathlib import Path

import pytest

from skillspector_action.__main__ import main
from skillspector_action.config import Config, ConfigError
from skillspector_action.runner import ScanResult


@pytest.mark.parametrize(
    ("value", "expected"),
    [("", None), ("  ", None), (" AUTO ", "auto"), ("Fail", "fail"), ("skip", "skip")],
)
def test_on_empty_input(tmp_path: Path, value: str, expected: str | None) -> None:
    assert Config.from_env({"INPUT_ON_EMPTY": value}, workspace=tmp_path).on_empty == expected


def test_invalid_on_empty_input(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("INPUT_ON_EMPTY", "ignore")
    with pytest.raises(ConfigError, match="INPUT_ON_EMPTY"):
        Config.from_env()
    assert main() == 2
    assert "INPUT_ON_EMPTY" in capsys.readouterr().err


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("INPUT_PATH", ".")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", "results")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "step.md"))
    for name in (
        "INPUT_ON_EMPTY",
        "INPUT_MIN_SCORE",
        "INPUT_EXCLUDE",
        "INPUT_CHANGED_ONLY",
        "SKILLSPECTOR_CHANGED_ONLY_FALLBACK",
        "SKILLSPECTOR_CHANGED_PATHS_FILE",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def set_diff(workspace: Path, monkeypatch, diff: bytes | None) -> None:
    if diff is not None:
        changed = workspace / "changed"
        changed.write_bytes(diff)
        monkeypatch.setenv("INPUT_CHANGED_ONLY", "true")
        monkeypatch.setenv("SKILLSPECTOR_CHANGED_PATHS_FILE", str(changed))


def assert_reports(
    workspace: Path, scope: str, status: str, reason: str, count: int, failures: list[dict]
) -> str:
    results = workspace / "results"
    report = json.loads((results / "results.json").read_text(encoding="utf-8"))
    assert report["scan_scope"] == scope
    assert report["scan_status"] == status
    assert report["scan_reason"] == reason
    assert report["scanned_count"] == count
    assert report["policy"]["passed"] is (not failures)
    assert report["policy"]["failures"] == failures
    outputs = dict(line.split("=", 1) for line in (workspace / "outputs").read_text(encoding="utf-8").splitlines())
    assert outputs["scan-scope"] == scope
    assert outputs["scan-status"] == status
    assert outputs["scan-reason"] == reason
    assert outputs["scanned-count"] == str(count)
    assert outputs["policy-failed"] == str(bool(failures)).lower()
    markdown = (results / "summary.md").read_text(encoding="utf-8")
    assert (workspace / "step.md").read_text(encoding="utf-8").strip() == markdown.strip()
    assert f"Scanned skills: {count}" in markdown
    assert f"Scan scope: {scope}" in markdown
    if reason in {"full-scan-fallback", "no-matching-skills-after-fallback"}:
        assert "fell back to a full scan" in markdown
    elif reason == "no-changed-skills":
        assert "resolved pull request diff" in markdown
    elif reason == "no-matching-skills":
        assert "No skills matched" in markdown
    return markdown


@pytest.mark.parametrize(
    ("policy", "diff", "exclude", "min_score", "scope", "status", "reason", "failure"),
    [
        ("auto", None, False, "", "full", "empty", "no-matching-skills", "on-empty"),
        ("fail", None, True, "0", "full", "empty", "no-matching-skills", "on-empty"),
        ("skip", None, False, "0", "full", "skipped", "no-matching-skills", None),
        ("auto", b"", False, "0", "changed-only", "skipped", "no-changed-skills", None),
        ("auto", b"README.md\0", False, "", "changed-only", "skipped", "no-changed-skills", None),
        ("fail", b"README.md\0", False, "", "changed-only", "empty", "no-changed-skills", "on-empty"),
        ("skip", b"alpha/SKILL.md\0", True, "0", "changed-only", "skipped", "no-changed-skills", None),
        ("auto", b"invalid", False, "", "full", "empty", "no-matching-skills-after-fallback", "on-empty"),
        (None, None, False, "", "full", "empty", "no-matching-skills", None),
        (None, None, False, "0", "full", "empty", "no-matching-skills", "min-score"),
        (None, b"", False, "0", "changed-only", "empty", "no-changed-skills", "min-score"),
    ],
)
def test_empty_scan(
    workspace: Path,
    monkeypatch,
    policy: str | None,
    diff: bytes | None,
    exclude: bool,
    min_score: str,
    scope: str,
    status: str,
    reason: str,
    failure: str | None,
) -> None:
    if policy is not None:
        monkeypatch.setenv("INPUT_ON_EMPTY", policy)
    monkeypatch.setenv("INPUT_MIN_SCORE", min_score)
    set_diff(workspace, monkeypatch, diff)
    if exclude or scope == "changed-only":
        skill = workspace / "alpha"
        skill.mkdir()
        (skill / "SKILL.md").write_text("# Alpha", encoding="utf-8")
    if exclude:
        monkeypatch.setenv("INPUT_EXCLUDE", "alpha")
    monkeypatch.setattr("skillspector_action.runner.run_skillspector", lambda *_: pytest.fail("unexpected scan"))

    assert main() == int(failure is not None)
    failures = []
    if failure == "on-empty":
        failures.append({"check": "on-empty", "actual": 0, "limit": 1})
    elif failure == "min-score":
        failures.append({"check": "min-score", "actual": 0, "limit": 0})
    markdown = assert_reports(workspace, scope, status, reason, 0, failures)
    assert "No skills were scanned" in markdown
    assert "Risk score:" not in markdown
    assert "Overall scanner assessment" not in markdown
    assert "Highest active finding severity" not in markdown
    if policy:
        assert f"on-empty: {policy}" in markdown
    if status == "skipped":
        assert "skipped this scan" in markdown
    if failure:
        assert f"`{failure}`" in markdown


@pytest.mark.parametrize(
    ("policy", "diff", "scope", "reason", "min_score"),
    [
        ("fail", None, "full", "skills-scanned", None),
        ("skip", b"SKILL.md\0", "changed-only", "skills-scanned", "0"),
        ("auto", b"invalid", "full", "full-scan-fallback", None),
    ],
)
def test_scanned_skill_without_findings(
    workspace: Path, monkeypatch, policy: str, diff: bytes | None, scope: str, reason: str, min_score: str | None
) -> None:
    (workspace / "SKILL.md").write_text("# Skill", encoding="utf-8")
    monkeypatch.setenv("INPUT_ON_EMPTY", policy)
    if min_score is not None:
        monkeypatch.setenv("INPUT_MIN_SCORE", min_score)
    set_diff(workspace, monkeypatch, diff)
    scan = ScanResult(
        json_report={"issues": [], "risk_assessment": {"score": 0}},
        sarif_report={"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "SkillSpector"}}, "results": []}]},
    )
    monkeypatch.setattr("skillspector_action.runner.run_skillspector", lambda *_: scan)

    assert main() == int(min_score is not None)
    failures = [{"check": "min-score", "actual": 0, "limit": 0}] if min_score is not None else []
    markdown = assert_reports(workspace, scope, "completed", reason, 1, failures)
    assert "Findings: 0" in markdown
    assert "Risk score: 0" in markdown
    assert "No skills were scanned" not in markdown
