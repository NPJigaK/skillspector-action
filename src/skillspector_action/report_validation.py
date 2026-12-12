from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any, Callable

from .reports import SEVERITY_RANK, finding_rule_id, findings_field


class ScanReportError(RuntimeError):
    pass


ReportError = Callable[[str, str], ScanReportError]


def _report_error(target: Path, format_name: str, field: str, detail: str) -> ScanReportError:
    return ScanReportError(f"Invalid SkillSpector {format_name} report for {str(target)!r}: {field}: {detail}")


def validate_scan_reports(json_report: object, sarif_report: object, target: Path) -> None:
    json_error = partial(_report_error, target, "JSON")
    sarif_error = partial(_report_error, target, "SARIF")
    _validate_json_report(json_report, json_error)
    _validate_sarif_report(sarif_report, sarif_error)
    _validate_json_values(json_report, json_error)
    _validate_json_values(sarif_report, sarif_error)


def _validate_json_values(report: object, error: ReportError) -> None:
    try:
        json.dumps(report, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise error("root", f"expected valid UTF-8 JSON data ({exc})") from exc


def _validate_json_report(report: object, error: ReportError) -> None:
    if not isinstance(report, dict):
        raise error("root", "expected an object")

    _validate_execution(report, "execution_successful", "execution_successful", error)
    completeness = _validate_completeness(report.get("analysis_completeness", {}), "analysis_completeness", error)
    _validate_execution(completeness, "execution_successful", "analysis_completeness.execution_successful", error)

    field = findings_field(report)
    if field is None:
        raise error("filtered_findings, findings or issues", "expected a findings array")
    if not isinstance(report[field], list):
        raise error(field, "expected a findings array")
    for index, finding in enumerate(report[field]):
        location = f"{field}[{index}]"
        if not isinstance(finding, dict):
            raise error(location, "expected an object")
        if not _nonempty_string(finding_rule_id(finding)):
            raise error(f"{location}.rule_id", "expected a nonempty rule ID (rule_id, ruleId, rule or id)")
        severity = finding.get("severity")
        if not _known_severity(severity) or severity.strip().lower() == "none":
            raise error(f"{location}.severity", "expected a recognized finding severity")
        for key in ("risk_score", "score"):
            if key in finding:
                _validate_score(finding[key], f"{location}.{key}", error)

    assessment = report.get("risk_assessment", {})
    if not isinstance(assessment, dict):
        raise error("risk_assessment", "expected an object")
    score_fields = [
        (container[key], path)
        for container, key, path in (
            (report, "risk_score", "risk_score"),
            (report, "score", "score"),
            (assessment, "score", "risk_assessment.score"),
        )
        if key in container
    ]
    if not score_fields:
        raise error("risk_score, score or risk_assessment.score", "missing risk score")
    for value, path in score_fields:
        _validate_score(value, path, error)

    for container, key, path in (
        (report, "risk_severity", "risk_severity"),
        (report, "severity", "severity"),
        (assessment, "max_issue_severity", "risk_assessment.max_issue_severity"),
        (assessment, "severity", "risk_assessment.severity"),
    ):
        if key in container and not _known_severity(container[key]):
            raise error(path, "expected a recognized risk severity")


def _validate_score(value: object, path: str, error: ReportError) -> None:
    # Older JSON reports can contain scores as decimal strings.
    if isinstance(value, str):
        digits = value.strip()
        if digits.isascii() and digits.isdecimal():
            try:
                value = int(digits)
            except ValueError:
                pass
    if type(value) is not int or not 0 <= value <= 100:
        raise error(path, "expected an integer from 0 to 100")


def _known_severity(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() in SEVERITY_RANK


def _nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_execution(report: dict[str, Any], key: str, path: str, error: ReportError) -> None:
    if key not in report:
        return
    if not isinstance(report[key], bool):
        raise error(path, "expected a boolean")
    if not report[key]:
        raise error(path, "scan execution was unsuccessful")


def _validate_completeness(value: object, path: str, error: ReportError) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise error(path, "expected an object")
    if value.get("status") == "failed":
        raise error(f"{path}.status", "scan execution was unsuccessful")
    return value


def _validate_sarif_report(report: object, error: ReportError) -> None:
    if not isinstance(report, dict):
        raise error("root", "expected an object")
    if report.get("version") != "2.1.0":
        raise error("version", "expected SARIF 2.1.0")
    runs = report.get("runs")
    if not isinstance(runs, list) or not runs:
        raise error("runs", "expected a nonempty array")
    for index, run in enumerate(runs):
        _validate_sarif_run(run, f"runs[{index}]", error)


def _validate_sarif_run(run: object, path: str, error: ReportError) -> None:
    if not isinstance(run, dict):
        raise error(path, "expected an object")
    tool = run.get("tool")
    driver = tool.get("driver") if isinstance(tool, dict) else None
    if not isinstance(driver, dict) or not _nonempty_string(driver.get("name")):
        raise error(f"{path}.tool.driver.name", "expected a nonempty tool name")
    rules = driver.get("rules", [])
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise error(f"{path}.tool.driver.rules", "expected an array of objects")

    invocations = run.get("invocations", [])
    if not isinstance(invocations, list):
        raise error(f"{path}.invocations", "expected an array")
    for index, invocation in enumerate(invocations):
        location = f"{path}.invocations[{index}]"
        if not isinstance(invocation, dict):
            raise error(location, "expected an object")
        _validate_execution(invocation, "executionSuccessful", f"{location}.executionSuccessful", error)
        properties = invocation.get("properties", {})
        if not isinstance(properties, dict):
            raise error(f"{location}.properties", "expected an object")
        if "analysisCompleteness" in properties:
            _validate_completeness(
                properties["analysisCompleteness"], f"{location}.properties.analysisCompleteness", error
            )

    results = run.get("results")
    if not isinstance(results, list):
        raise error(f"{path}.results", "expected a results array")
    for index, result in enumerate(results):
        location = f"{path}.results[{index}]"
        if not isinstance(result, dict):
            raise error(location, "expected an object")
        if not _nonempty_string(result.get("ruleId")):
            raise error(f"{location}.ruleId", "expected a nonempty rule ID")
        message = result.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("text"), str):
            raise error(f"{location}.message.text", "expected message text")
        if "level" in result and result["level"] not in ("none", "note", "warning", "error"):
            raise error(f"{location}.level", "expected a recognized SARIF level")
