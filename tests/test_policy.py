import pytest

from skillspector_action.reports import merge_json_reports
from skillspector_action.runner import evaluate_policy, should_fail


def test_fail_on_none_never_fails_for_findings() -> None:
    assert not should_fail({"risk_severity": "critical", "risk_score": 100}, "none", None)


def test_fail_on_high_fails_for_high_and_critical() -> None:
    assert should_fail({"risk_severity": "high", "risk_score": 80}, "high", None)
    assert should_fail({"risk_severity": "critical", "risk_score": 90}, "high", None)


def test_fail_on_critical_only_fails_for_critical() -> None:
    assert not should_fail({"risk_severity": "high", "risk_score": 80}, "critical", None)
    assert should_fail({"risk_severity": "critical", "risk_score": 90}, "critical", None)


def test_min_score_threshold_can_fail() -> None:
    assert should_fail({"risk_severity": "low", "risk_score": 70}, "none", 70)
    assert not should_fail({"risk_severity": "low", "risk_score": 69}, "none", 70)


@pytest.mark.parametrize(
    ("severities", "failed_checks"),
    [
        (["MEDIUM"] * 100, []),
        (["HIGH", "HIGH"] + ["MEDIUM"] * 100, []),
        (["HIGH"] * 3, ["max-findings"]),
        (["CRITICAL"], ["fail-on"]),
        (["HIGH", "HIGH", "CRITICAL"], ["fail-on", "max-findings"]),
    ],
)
def test_count_limit_example(severities: list[str], failed_checks: list[str]) -> None:
    summary = merge_json_reports([], findings=[{"severity": value} for value in severities])
    decision = evaluate_policy(summary, "critical", None, max_findings=2, count_severity="high")
    assert decision["passed"] == (not failed_checks)
    assert [failure["check"] for failure in decision["failures"]] == failed_checks
    assert summary["findings_count"] == len(severities)


@pytest.mark.parametrize(
    ("minimum", "expected"),
    [("all", 8), ("info", 8), ("low", 6), ("medium", 4), ("high", 2), ("critical", 1)],
)
def test_count_severity_includes_aliases_at_the_same_rank(minimum: str, expected: int) -> None:
    severities = ["note", "info", "LOW", " Warning ", "error", "Medium", " HIGH", "critical"]
    summary = merge_json_reports([], findings=[{"severity": value} for value in severities])
    assert not should_fail(summary, "none", None, max_findings=expected, count_severity=minimum)
    assert should_fail(summary, "none", None, max_findings=expected - 1, count_severity=minimum)


@pytest.mark.parametrize(
    ("fail_on", "below", "at", "above"),
    [("low", "note", "warning", "medium"), ("medium", "warning", "error", "high")],
)
def test_direct_severity_thresholds(fail_on: str, below: str, at: str, above: str) -> None:
    assert not should_fail({"risk_severity": below}, fail_on, None)
    assert should_fail({"risk_severity": at}, fail_on, None)
    assert should_fail({"risk_severity": above}, fail_on, None)


def test_count_check_uses_only_active_entries() -> None:
    empty = merge_json_reports([{"risk_severity": "critical", "findings": []}])
    assert not should_fail(empty, "none", None, max_findings=0)
    assert should_fail(empty, "critical", None, max_findings=0)
    assert should_fail(empty, "none", 0, max_findings=0)

    summary = merge_json_reports([], findings=[{"severity": "info", "occurrences": [{}, {}]}])
    assert not should_fail(summary, "none", None, count_severity="info")
    assert not should_fail(summary, "none", None, max_findings=1)
    assert should_fail(summary, "none", None, max_findings=0)


def test_auto_requires_a_resolved_changed_only_scope_to_skip() -> None:
    summary = merge_json_reports([])
    assert should_fail(summary, "none", None, on_empty="auto")
    summary["scan_scope"] = "changed-only"
    assert not should_fail(summary, "none", 0, on_empty="auto")
