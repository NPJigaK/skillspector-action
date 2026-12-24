from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from copy import deepcopy
from typing import Any

from .report_paths import ReportPaths

SEVERITIES = ("critical", "high", "medium", "low", "info")
SEVERITY_ALIASES = {"note": "info", "warning": "low", "error": "medium"}

SEVERITY_RANK = {
    "none": 0,
    "info": 1,
    "note": 1,
    "low": 2,
    "warning": 2,
    "medium": 3,
    "error": 3,
    "high": 4,
    "critical": 5,
}


def highest_severity(severities: Iterable[str]) -> str:
    highest = "none"
    for severity in severities:
        normalized = normalize_severity(severity)
        if SEVERITY_RANK.get(normalized, 0) > SEVERITY_RANK[highest]:
            highest = normalized
    return highest


def normalize_severity(severity: Any) -> str:
    normalized = str(severity or "none").strip().lower()
    return normalized if normalized in SEVERITY_RANK else "none"


def canonical_severity(value: Any) -> str:
    severity = normalize_severity(value)
    return SEVERITY_ALIASES.get(severity, severity)


def severity_counts(findings: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(SEVERITIES, 0)
    for finding in findings:
        # Report validation rejects unknown levels and "none" for findings.
        counts[canonical_severity(finding["severity"])] += 1
    return counts


def original_assessment(target: str, report: dict[str, Any], sarif: dict[str, Any]) -> dict[str, Any]:
    """Capture each skill's assessment before baseline processing can rewrite it."""
    severity = canonical_severity(report.get("risk_assessment", {}).get("severity"))
    sources = [report.get("analysis_completeness", {})]
    sources.extend(
        invocation.get("properties", {}).get("analysisCompleteness", {})
        for run in sarif["runs"]
        for invocation in run.get("invocations", [])
    )
    percentages = []
    incomplete = False
    for source in sources:
        percent = source.get("coverage_percent", source.get("coveragePercent"))
        if type(percent) in (int, float) and 0 <= percent <= 100:
            percentages.append(percent)
            incomplete |= percent < 100
        incomplete |= source.get("is_complete", source.get("isComplete")) is False
        incomplete |= str(source.get("status", "")).lower() in {"partial", "incomplete"}
    return {
        "target": target,
        "severity": severity if severity != "none" else None,
        "incomplete": incomplete,
        "coverage_percent": min(percentages, default=None),
    }


def summarize_assessments(assessments: list[dict[str, Any]]) -> dict[str, Any]:
    reported = [item["severity"] for item in assessments if item["severity"]]
    percentages = [item["coverage_percent"] for item in assessments if item["coverage_percent"] is not None]
    return {
        "assessments": assessments,
        "assessment_severity": highest_severity(reported) if reported else None,
        "coverage": {
            "incomplete_count": sum(item["incomplete"] for item in assessments),
            "reported_count": len(percentages),
            "percent": min(percentages) if percentages and len(percentages) == len(assessments) else None,
        },
    }


def merge_json_reports(
    reports: list[dict[str, Any]],
    suppressed_findings: list[dict[str, Any]] | None = None,
    *,
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    suppressed = suppressed_findings or []
    if findings is None:
        findings = [finding for report in reports for finding in extract_findings(report)]
    scores = [_risk_score(report) for report in reports]
    severities = [_risk_severity(report) for report in reports]

    finding_severities = [finding.get("severity", "none") for finding in findings]
    severity = highest_severity([*severities, *finding_severities])
    return {
        "version": 1,
        "generated_by": "skillspector-action",
        "scanned_count": len(reports),
        "findings_count": len(findings),
        "severity_counts": severity_counts(findings),
        "suppressed_count": len(suppressed),
        "risk_score": max(scores, default=0),
        "risk_severity": severity,
        "findings": findings,
        "suppressed_findings": suppressed,
        "reports": reports,
    }


def merge_sarif_reports(
    reports: list[dict[str, Any]], *, paths: list[ReportPaths] | None = None
) -> dict[str, Any]:
    rules_by_id: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    driver = {"name": "SkillSpector", "rules": []}

    report_paths = paths if paths is not None else [None] * len(reports)
    for report, path_resolver in zip(reports, report_paths, strict=True):
        for run in report.get("runs", []):
            run_driver = run.get("tool", {}).get("driver", {})
            if run_driver.get("name") and driver["name"] == "SkillSpector":
                driver["name"] = run_driver["name"]
            for rule in run_driver.get("rules", []):
                rule_id = str(rule.get("id") or rule.get("ruleId") or "")
                if rule_id and rule_id not in rules_by_id:
                    rules_by_id[rule_id] = deepcopy(rule)
            scan_results = deepcopy(run.get("results", []))
            if path_resolver is not None:
                for result in scan_results:
                    path_resolver.rebase_result_locations(result)
            results.extend(scan_results)

    driver["rules"] = [rules_by_id[rule_id] for rule_id in sorted(rules_by_id)]
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": driver},
                "results": results,
            }
        ],
    }


def format_policy_failure(failure: dict[str, Any]) -> str:
    return _format_check(failure, passed=False)


def _format_check(failure: dict[str, Any], *, passed: bool) -> str:
    check = failure["check"]
    actual = failure["actual"]
    limit = failure["limit"]
    if check == "on-empty":
        return f"`on-empty` requires at least {limit} skill. Scanned {actual}."
    if check == "max-findings":
        severity = failure["count_severity"]
        scope = "all" if severity == "all" else f"{severity} and above"
        return f"`{check}` ({scope}): {actual} {'<=' if passed else '>'} {limit}"
    if check == "fail-on-assessment":
        target = _markdown_path(failure["target"])
        if actual == "missing":
            return f"`{check}` for {target} requires an assessment. None was reported (threshold {limit})."
        if actual == "incomplete":
            observed = failure["assessment"] or "not reported"
            return f"`{check}` for {target} requires a complete scan (assessment {observed}, threshold {limit})."
        return f"`{check}` for {target}: {actual} {'<' if passed else '>='} {limit}"
    return f"`{check}`: {actual} {'<' if passed else '>='} {limit}"


def _empty_scan_message(summary: dict[str, Any]) -> str:
    reason = {
        "no-matching-skills": "No skills matched the scan path and exclusions.",
        "no-changed-skills": "The resolved pull request diff selected no matching skills.",
        "no-matching-skills-after-fallback": (
            "Changed-only scanning fell back to a full scan, which found no matching skills."
        ),
    }[summary["scan_reason"]]
    mode = summary["policy"].get("on_empty")
    if not mode:
        decision = "No `on-empty` policy was set. The v1 thresholds still apply."
    elif summary["scan_status"] == "skipped":
        decision = f"`on-empty: {mode}` skipped this scan."
    else:
        decision = f"`on-empty: {mode}` failed this scan."
    return f"**No skills were scanned.** {reason} {decision}"


def render_markdown_summary(summary: dict[str, Any], *, scanner_assessments: Sequence[str] = ()) -> str:
    findings = summary.get("findings", [])
    finding_severity = highest_severity(finding.get("severity", "none") for finding in findings)
    policy_severity = summary.get("risk_severity", "none")
    if "assessments" in summary:
        scanner_assessments = [item["severity"] for item in summary["assessments"] if item["severity"]]
    assessment = highest_severity(scanner_assessments) if scanner_assessments else "not reported"
    scanned = summary.get("scanned_count", 0)
    if 0 < len(scanner_assessments) < scanned:
        assessment += f" ({len(scanner_assessments)} of {scanned} skills reported)"

    lines = ["# SkillSpector Summary", ""]
    if summary.get("scan_status") in {"empty", "skipped"}:
        lines.extend([_empty_scan_message(summary), ""])
    if "scan_scope" in summary:
        lines.append(f"- Scan scope: {summary['scan_scope']}")
        if summary["scan_reason"] == "full-scan-fallback":
            lines.append("- Changed-only scanning fell back to a full scan.")
    lines.append(f"- Scanned skills: {scanned}")
    if scanned:
        lines.extend(
            [
                f"- Findings: {summary.get('findings_count', 0)}",
                f"- Suppressed: {summary.get('suppressed_count', 0)}",
                f"- Risk score: {summary.get('risk_score', 0)}",
                f"- Overall scanner assessment (before baseline): {assessment}",
                f"- Highest active finding severity: {finding_severity}",
            ]
        )
        if policy_severity != finding_severity:
            lines.append(f"- Severity used for `fail-on`: {policy_severity}")
        if coverage := summary.get("coverage"):
            percent = coverage["percent"]
            if coverage["incomplete_count"]:
                lines.append(f"- **Incomplete scan** for {coverage['incomplete_count']} of {scanned} skills.")
            if percent is None:
                lines.append(f"- Coverage reported for {coverage['reported_count']} of {scanned} skills.")
            else:
                lines.append(f"- Minimum reported coverage: {percent:g}%")
        if counts := summary.get("severity_counts"):
            lines.append("- Active findings: " + " · ".join(f"{counts[level]} {level}" for level in SEVERITIES))
    lines.append("")
    policy = summary.get("policy", {})
    if scanned and policy.get("mode") == "report-only":
        lines.extend(["**Report only.** No finding, assessment or score thresholds were enabled.", ""])
    if checks := policy.get("checks"):
        lines.extend(["## Policy checks", ""])
        for check in checks:
            result = "Pass" if check["passed"] else "Fail"
            lines.append(f"- **{result}** {_format_check(check, passed=check['passed'])}")
        lines.append("")
    if findings:
        lines.extend(["## Findings", ""])
        for finding in findings:
            rule_id = finding.get("rule_id") or finding.get("ruleId") or "unknown"
            severity = normalize_severity(finding.get("severity"))
            message = finding.get("message") or finding.get("description") or ""
            path = _markdown_path(str(finding.get("path") or ""))
            lines.append(f"- **{severity}** `{rule_id}` {path} - {message}")
        lines.append("")
    return "\n".join(lines)


def _markdown_path(path: str) -> str:
    if not path:
        return ""
    text = path.replace("\r", "\\r").replace("\n", "\\n")
    backticks = max((len(run) for run in re.findall(r"`+", text)), default=0)
    delimiter = "`" * (backticks + 1)
    if text.startswith((" ", "`")) or text.endswith((" ", "`")):
        text = f" {text} "
    return f"{delimiter}{text}{delimiter}"


def _risk_score(report: dict[str, Any]) -> int:
    value = report.get("risk_score")
    if value is None:
        value = report.get("score")
    if value is None:
        assessment = report.get("risk_assessment")
        value = assessment.get("score", 0) if isinstance(assessment, dict) else 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _risk_severity(report: dict[str, Any]) -> Any:
    value = report.get("risk_severity") or report.get("severity")
    if value:
        return value
    assessment = report.get("risk_assessment")
    if isinstance(assessment, dict):
        return assessment.get("max_issue_severity") or assessment.get("severity") or "none"
    return "none"


def extract_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    field = findings_field(report)
    findings = report[field] if field is not None else None
    return [_normalize_finding(finding) for finding in findings or [] if isinstance(finding, dict)]


def findings_field(report: dict[str, Any]) -> str | None:
    return next((key for key in ("filtered_findings", "findings", "issues") if report.get(key) is not None), None)


def finding_rule_id(finding: dict[str, Any]) -> Any:
    return finding.get("rule_id") or finding.get("ruleId") or finding.get("rule") or finding.get("id") or ""


def _normalize_finding(finding: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(finding)
    normalized["rule_id"] = finding_rule_id(finding)
    if not normalized.get("message"):
        normalized["message"] = (
            finding.get("description")
            or finding.get("pattern")
            or finding.get("finding")
            or finding.get("explanation")
            or ""
        )
    if not normalized.get("path"):
        normalized["path"] = _finding_path(finding)
    return normalized


def _finding_path(finding: dict[str, Any]) -> str:
    if finding.get("path"):
        return str(finding["path"])
    location = finding.get("location")
    if isinstance(location, dict):
        path = location.get("path") or location.get("file")
        if path:
            return str(path)
    occurrences = finding.get("occurrences")
    if isinstance(occurrences, list) and occurrences and isinstance(occurrences[0], dict):
        path = occurrences[0].get("path") or occurrences[0].get("file")
        if path:
            return str(path)
    return ""
