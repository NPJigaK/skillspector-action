from __future__ import annotations

import json
from typing import Any

from .reports import (
    SEVERITY_RANK,
    canonical_severity,
    normalize_severity,
    severity_counts,
)


def evaluate_policy(
    summary: dict[str, Any],
    fail_on: str,
    min_score: int | None,
    max_findings: int | None = None,
    count_severity: str = "all",
    on_empty: str | None = None,
    fail_on_assessment: str = "none",
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    def record(name: str, actual: int | str, limit: int | str, passed: bool, **details: Any) -> None:
        check = {"check": name, "actual": actual, "limit": limit, **details}
        checks.append({**check, "passed": passed})
        if not passed:
            failures.append(check)

    # An explicit empty policy takes precedence over thresholds on a synthetic
    # score of zero. Without it, v1 still evaluates min-score on empty scans.
    if on_empty and summary.get("scanned_count") == 0:
        skip = on_empty == "skip" or (on_empty == "auto" and summary.get("scan_scope") == "changed-only")
        if not skip:
            record("on-empty", 0, 1, False)
        return {
            "passed": skip,
            "failures": failures,
            "checks": checks,
            "on_empty": on_empty,
            "mode": "skipped" if skip else "enforced",
        }

    if fail_on != "none":
        severity = normalize_severity(summary.get("risk_severity"))
        record("fail-on", severity, fail_on, SEVERITY_RANK[severity] < SEVERITY_RANK[fail_on])
    if min_score is not None:
        score = int(summary.get("risk_score", 0) or 0)
        record("min-score", score, min_score, score < min_score)
    if max_findings is not None:
        counts = summary.get("severity_counts") or severity_counts(summary["findings"])
        minimum = 0 if count_severity == "all" else SEVERITY_RANK[count_severity]
        count = sum(n for level, n in counts.items() if SEVERITY_RANK[level] >= minimum)
        record("max-findings", count, max_findings, count <= max_findings, count_severity=count_severity)

    if fail_on_assessment != "none":
        for item in summary["assessments"]:
            severity = item["severity"]
            if item["incomplete"]:
                actual = "incomplete"
            else:
                actual = severity or "missing"
            passed = actual in SEVERITY_RANK and SEVERITY_RANK[actual] < SEVERITY_RANK[fail_on_assessment]
            record(
                "fail-on-assessment",
                actual,
                fail_on_assessment,
                passed,
                target=item["target"],
                assessment=severity,
            )

    return {
        "mode": "enforced" if checks else "report-only",
        "passed": not failures,
        "checks": checks,
        "failures": failures,
    }


def should_fail(
    summary: dict[str, Any],
    fail_on: str,
    min_score: int | None,
    max_findings: int | None = None,
    count_severity: str = "all",
    on_empty: str | None = None,
    fail_on_assessment: str = "none",
) -> bool:
    return not evaluate_policy(
        summary, fail_on, min_score, max_findings, count_severity, on_empty, fail_on_assessment
    )["passed"]


def feedback_json(summary: dict[str, Any]) -> str:
    """Serialize only aggregate values. Never pass paths or evidence to a comment job."""
    result = {
        key: summary[key]
        for key in (
            "scan_scope",
            "scan_status",
            "scan_reason",
            "scanned_count",
            "findings_count",
            "suppressed_count",
            "severity_counts",
            "coverage",
            "risk_score",
        )
    }
    result["risk_severity"] = canonical_severity(summary["risk_severity"])
    policy = summary["policy"]
    by_check = {}
    for failure in policy["failures"]:
        check = failure["check"]
        if check in by_check:
            continue
        detail = {key: failure[key] for key in ("check", "actual", "limit", "count_severity") if key in failure}
        if check == "fail-on":
            detail["actual"] = canonical_severity(detail["actual"])
        by_check[check] = detail
    result["policy"] = {"mode": policy["mode"], "passed": policy["passed"], "failures": list(by_check.values())}
    return json.dumps(result, separators=(",", ":"))
