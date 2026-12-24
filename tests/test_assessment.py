import json
from pathlib import Path

import pytest

from skillspector_action.baseline import message_hash
from skillspector_action.config import Config, ConfigError
from skillspector_action.runner import ScanResult, run_action


def _skill(assessment: str | None, *levels: str, coverage: float | None = 100) -> dict:
    report = {
        "risk_assessment": {"score": 81, "recommendation": "DO_NOT_INSTALL"},
        "issues": [
            {"id": "SC2", "severity": level, "pattern": "private evidence", "location": {"file": "SKILL.md"}}
            for level in levels
        ],
    }
    if assessment:
        report["risk_assessment"]["severity"] = assessment
    if coverage is not None:
        report["analysis_completeness"] = {"coverage_percent": coverage}
    return report


@pytest.fixture
def scan(tmp_path, monkeypatch):
    def run(skills, expected, **settings):
        for name in skills:
            directory = tmp_path / name
            directory.mkdir()
            (directory / "SKILL.md").write_text("# Skill", encoding="utf-8")
        output = tmp_path / "outputs"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "step.md"))
        config = Config.from_env({f"INPUT_{key}": value for key, value in settings.items()}, workspace=tmp_path)

        def scanner(target, *_):
            sarif = {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "SkillSpector"}}, "results": []}]}
            return ScanResult(skills[target.name], sarif)

        assert run_action(config, scanner) == expected
        result = json.loads((config.output_dir / "results.json").read_text(encoding="utf-8"))
        outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        markdown = (tmp_path / "step.md").read_text(encoding="utf-8")
        assert outputs["policy-failed"] == str(bool(expected)).lower()
        assert json.loads(outputs["feedback-json"])["policy"]["passed"] is (expected == 0)
        return result, outputs, markdown

    return run


@pytest.mark.parametrize(
    ("overall", "finding", "threshold", "expected"),
    [
        ("CRITICAL", "HIGH", " Critical ", 1),
        ("HIGH", "CRITICAL", "critical", 0),
        ("LOW", "CRITICAL", "none", 0),
        ("CRITICAL", "LOW", "none", 0),
        ("MEDIUM", "LOW", "medium", 1),
        ("LOW", "INFO", "low", 1),
    ],
)
def test_assessment_is_independent(scan, overall, finding, threshold, expected):
    result, outputs, markdown = scan({"alpha": _skill(overall, finding)}, expected, FAIL_ON_ASSESSMENT=threshold)
    assert outputs["assessment-severity"] == overall.lower()
    assert outputs["risk-severity"] == finding.lower()
    assert outputs["risk-score"] == "81"
    if threshold == "none":
        assert result["policy"]["mode"] == "report-only" and "Report only" in markdown
    else:
        assert result["policy"]["checks"][0]["target"] == "alpha"
        assert result["policy"]["checks"][0]["passed"] is (expected == 0)


def test_approval_cannot_lower_the_original_assessment(tmp_path, scan):
    approval = {"path": "alpha/SKILL.md", "rule_id": "SC2", "message_hash": message_hash("private evidence")}
    (tmp_path / "baseline.json").write_text(json.dumps({"version": 1, "findings": [approval]}), encoding="utf-8")
    result, outputs, markdown = scan(
        {"alpha": _skill("critical", "high")},
        1,
        BASELINE="baseline.json",
        FAIL_ON="high",
        FAIL_ON_ASSESSMENT="critical",
        MAX_FINDINGS="0",
    )
    assert result["reports"][0]["risk_assessment"]["severity"] == "LOW"
    assert outputs["risk-severity"] == "none" and outputs["assessment-severity"] == "critical"
    assert outputs["high-count"] == outputs["findings-count"] == "0"
    assert result["suppressed_count"] == 1
    (failure,) = result["policy"]["failures"]
    assert failure["target"] == "alpha" and failure["actual"] == failure["limit"] == "critical"
    assert "`fail-on-assessment` for `alpha`: critical >= critical" in markdown
    assert "`max-findings` (all): 0 <= 0" in markdown
    assert "private evidence" not in outputs["feedback-json"]


@pytest.mark.parametrize("enabled", [False, True])
def test_unavailable_assessments_and_partial_coverage(scan, enabled):
    result, outputs, markdown = scan(
        {"alpha": _skill(None, coverage=None), "beta": _skill("low", coverage=79.5)},
        int(enabled),
        FAIL_ON_ASSESSMENT="high" if enabled else "",
    )
    assert result["coverage"] == {"incomplete_count": 1, "reported_count": 1, "percent": None}
    assert outputs["assessment-severity"] == "low"
    assert "1 of 2 skills reported" in markdown and "Incomplete scan" in markdown
    assert [f["actual"] for f in result["policy"]["failures"]] == (["missing", "incomplete"] if enabled else [])
    if enabled:
        assert "None was reported" in markdown and "requires a complete scan" in markdown


def test_no_assessment_available(scan):
    _, outputs, markdown = scan({"no-assessment": _skill(None)}, 1, FAIL_ON_ASSESSMENT="high")
    assert outputs["assessment-severity"] == ""
    assert "not reported" in markdown


def test_active_counts_and_feedback_are_shared_across_checks(scan):
    result, outputs, markdown = scan(
        {
            "private-skill": _skill("critical", "ERROR", "WARNING", "Note", "high"),
            "second": _skill("medium", "critical", "low", "medium", "info"),
        },
        1,
        FAIL_ON_ASSESSMENT="high",
        FAIL_ON="critical",
        MIN_SCORE="80",
        MAX_FINDINGS="1",
        COUNT_SEVERITY="high",
        BADGE="true",
    )
    counts = {"critical": 1, "high": 1, "medium": 2, "low": 2, "info": 2}
    assert result["severity_counts"] == counts
    assert int(outputs["findings-count"]) == sum(counts.values()) == 8
    for level, count in counts.items():
        assert int(outputs[f"{level}-count"]) == count
        assert f"{count} {level}" in markdown
    feedback = json.loads(outputs["feedback-json"])
    assert feedback["severity_counts"] == counts
    assert "private" not in outputs["feedback-json"] and "second" not in outputs["feedback-json"]
    failures = {f["check"]: f["actual"] for f in feedback["policy"]["failures"]}
    assert failures == {
        "fail-on": "critical",
        "min-score": 81,
        "max-findings": 2,
        "fail-on-assessment": "critical",
    }
    assert (
        json.loads(Path(outputs["badge-json"]).read_text(encoding="utf-8"))["message"]
        == "fail · 1 critical · 8 total"
    )


@pytest.mark.parametrize("name", ["INPUT_FAIL_ON_ASSESSMENT", "INPUT_BADGE_FORMAT"])
def test_invalid_input(name):
    with pytest.raises(ConfigError, match=name):
        Config.from_env({name: "unknown"})
