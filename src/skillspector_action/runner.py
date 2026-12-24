from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .badges import write_badges
from .baseline import RepositoryBaseline
from .config import Config
from .discovery import discover_skill_targets, targets_for_changed_files
from .gitdiff import changed_files_from_git, decode_changed_paths, fetch_ref
from .policy import evaluate_policy, feedback_json, should_fail
from .report_paths import ReportPaths
from .report_validation import ScanReportError, validate_scan_reports
from .reports import (
    extract_findings,
    findings_field,
    format_policy_failure,
    highest_severity,
    merge_json_reports,
    merge_sarif_reports,
    normalize_severity,
    original_assessment,
    render_markdown_summary,
    summarize_assessments,
)

__all__ = ["ScanResult", "evaluate_policy", "run_action", "run_skillspector", "should_fail"]

Scanner = Callable[[Path, Path, bool], "ScanResult"]


@dataclass(frozen=True)
class ScanResult:
    json_report: dict[str, Any]
    sarif_report: dict[str, Any]


@dataclass(frozen=True)
class ScanSelection:
    targets: list[Path]
    scope: str
    reason: str


def run_action(config: Config, scanner: Scanner | None = None) -> int:
    config.validate_scan_path()
    scanner = scanner or run_skillspector
    config.output_dir.mkdir(parents=True, exist_ok=True)
    selection = _discover_targets(config)
    workspace = (config.workspace or Path.cwd()).absolute()
    try:
        baseline = RepositoryBaseline(config.baseline if selection.targets else None)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        return _scan_error(config, f"Could not read SkillSpector baseline: {exc}")

    json_reports: list[dict[str, Any]] = []
    assessments: list[dict[str, Any]] = []
    sarif_reports: list[dict[str, Any]] = []
    sarif_paths: list[ReportPaths] = []
    active_findings: list[dict[str, Any]] = []
    suppressed_findings: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="skillspector-action-") as temp:
        work_dir = Path(temp)
        for target in selection.targets:
            try:
                result = scanner(target, work_dir, config.llm)
                # The default scanner validates its reports before returning.
                if scanner is not run_skillspector:
                    validate_scan_reports(result.json_report, result.sarif_report, target)
            except ScanReportError as exc:
                return _scan_error(config, str(exc))
            except subprocess.CalledProcessError as exc:
                return _scan_error(config, f"SkillSpector scan failed for {str(target)!r} (exit code {exc.returncode})")
            except OSError as exc:
                return _scan_error(config, f"Could not run SkillSpector for {str(target)!r}: {exc}")
            paths = ReportPaths(workspace, target)
            report = dict(result.json_report)
            # Keep the scanner's assessment independent of approved findings.
            absolute = target.absolute()
            root = workspace if absolute.is_relative_to(workspace) else config.path.absolute().parent
            label = absolute.relative_to(root).as_posix() if absolute.is_relative_to(root) else target.name
            assessments.append(original_assessment(label, report, result.sarif_report))
            findings = extract_findings(report)
            active: list[dict[str, Any]] = []
            for finding in findings:
                path = paths.path_for_finding(finding)
                exported = {**finding, "path": path} if path is not None else finding
                if baseline.matches(finding, path, scanner_path=finding["path"]):
                    suppressed_findings.append(exported)
                else:
                    active.append(finding)
                    active_findings.append(exported)
            _replace_findings(report, active, had_original_findings=bool(findings))
            json_reports.append(report)
            sarif_reports.append(_filter_sarif_report(result.sarif_report, baseline, paths))
            sarif_paths.append(paths)

    for warning in baseline.migration_warnings():
        print(f"WARNING {warning}", file=sys.stderr)

    summary = merge_json_reports(json_reports, suppressed_findings=suppressed_findings, findings=active_findings)
    summary.update(summarize_assessments(assessments))
    summary["scan_scope"] = selection.scope
    summary["scan_reason"] = selection.reason
    policy = evaluate_policy(
        summary,
        config.fail_on,
        config.min_score,
        max_findings=config.max_findings,
        count_severity=config.count_severity,
        on_empty=config.on_empty,
        fail_on_assessment=config.fail_on_assessment,
    )
    summary["policy"] = policy
    if selection.targets:
        summary["scan_status"] = "completed"
    elif config.on_empty and policy["passed"]:
        summary["scan_status"] = "skipped"
        print(f"Skipping scan (on-empty: {config.on_empty}, scope: {selection.scope}).")
    else:
        summary["scan_status"] = "empty"
    sarif = merge_sarif_reports(sarif_reports, paths=sarif_paths)
    markdown = render_markdown_summary(summary)

    json_path = config.output_dir / "results.json"
    sarif_path = config.output_dir / "results.sarif"
    markdown_path = config.output_dir / "summary.md"
    json_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    sarif_path.write_text(json.dumps(sarif, indent=2, sort_keys=True), encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")

    _write_badge_outputs(config, summary)
    _write_outputs(summary, json_path, sarif_path, markdown_path)
    _append_step_summary(markdown)

    for failure in policy["failures"]:
        print(f"Policy failed: {format_policy_failure(failure)}", file=sys.stderr)
    return 0 if policy["passed"] else 1


def run_skillspector(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
    with tempfile.TemporaryDirectory(dir=work_dir) as scan_dir:
        json_path = Path(scan_dir) / "scan.json"
        sarif_path = Path(scan_dir) / "scan.sarif"

        command = ["skillspector", "scan", str(target)]
        if not use_llm:
            command.append("--no-llm")
        command.extend(["--format", "json", "--output", str(json_path), "--report", f"sarif={sarif_path}"])
        completed = subprocess.run(command, check=False)
        if completed.returncode not in {0, 1}:
            completed.check_returncode()

        json_report = _read_scan_report(json_path, target)
        sarif_report = _read_scan_report(sarif_path, target)
        validate_scan_reports(json_report, sarif_report, target)
        return ScanResult(json_report=json_report, sarif_report=sarif_report)


def _read_scan_report(path: Path, target: Path) -> Any:
    label = f"{path.suffix[1:].upper()} report for {str(target)!r}"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ScanReportError(f"Could not read SkillSpector {label}: {exc}") from exc


def _scan_error(config: Config, message: str) -> int:
    print(message, file=sys.stderr)
    _write_badge_outputs(config, None)
    return 2


def _write_badge_outputs(config: Config, summary: dict[str, Any] | None) -> None:
    if not config.badge:
        return
    svg, endpoint = write_badges(config.output_dir, summary, label=config.badge_label, format=config.badge_format)
    _append_outputs({"badge-svg": svg.as_posix(), "badge-json": endpoint.as_posix()})


def _discover_targets(config: Config) -> ScanSelection:
    changed_files = _changed_files_for_event(config) if config.changed_only else None
    if changed_files is None:
        targets = discover_skill_targets(config.path, excludes=config.excludes)
        # The shell resolves PRs on the host. Python can also resolve them directly.
        fallback = config.changed_only_fallback or config.changed_only
        reason = "full-scan-fallback" if fallback else "skills-scanned"
        if not targets:
            print(f"No skills matched the scan path {str(config.path)!r} and exclusions.")
            reason = "no-matching-skills-after-fallback" if fallback else "no-matching-skills"
        return ScanSelection(targets, "full", reason)

    targets = targets_for_changed_files(
        config.path, changed_files, excludes=config.excludes, workspace=config.workspace or Path.cwd()
    )
    if not targets:
        print(f"No changed skills matched the scan path {str(config.path)!r} and exclusions.")
    return ScanSelection(targets, "changed-only", "skills-scanned" if targets else "no-changed-skills")


def _changed_files_for_event(config: Config) -> list[str] | None:
    if config.changed_paths_file is not None:
        try:
            return decode_changed_paths(config.changed_paths_file.read_bytes())
        except (OSError, ValueError):
            return _changed_only_fallback("The prepared changed-path list is missing or invalid.")
    if config.event_name not in {"pull_request", "pull_request_target"} or not config.event_path:
        return _changed_only_fallback("A pull request event is unavailable.")
    workspace = config.workspace or Path.cwd()
    try:
        event = json.loads(config.event_path.read_text(encoding="utf-8"))
        base_sha = event["pull_request"]["base"]["sha"]
        if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha):
            return _changed_only_fallback("The pull request base commit is missing or invalid.")
    except (OSError, KeyError, TypeError, ValueError):
        return _changed_only_fallback("The pull request event could not be read.")

    try:
        try:
            return changed_files_from_git(workspace, base_sha)
        except subprocess.CalledProcessError:
            if not fetch_ref(workspace, "origin", base_sha):
                raise
            return changed_files_from_git(workspace, base_sha)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return _changed_only_fallback("Git could not compare the pull request commits.")


def _changed_only_fallback(reason: str) -> None:
    print(f"Changed-only fallback. {reason} Scanning all matching skills.", file=sys.stderr)


def _replace_findings(
    report: dict[str, Any],
    findings: list[dict[str, Any]],
    had_original_findings: bool = False,
) -> None:
    report[findings_field(report) or "findings"] = findings
    if had_original_findings and not findings:
        report["risk_score"] = 0
        report["risk_severity"] = "none"
        _update_risk_assessment(report, score=0, severity="none")
    elif findings:
        severity = highest_severity([finding.get("severity", "none") for finding in findings])
        report["risk_severity"] = severity
        scores = [_finding_score(finding) for finding in findings]
        if any(score is not None for score in scores):
            score = max(score for score in scores if score is not None)
            report["risk_score"] = score
            _update_risk_assessment(report, score=score, severity=severity)
        else:
            _update_risk_assessment(report, severity=severity)


def _update_risk_assessment(
    report: dict[str, Any],
    *,
    score: int | None = None,
    severity: str | None = None,
) -> None:
    assessment = report.get("risk_assessment")
    if not isinstance(assessment, dict):
        return
    assessment = assessment.copy()
    report["risk_assessment"] = assessment
    if score is not None:
        assessment["score"] = score
    if severity is not None:
        normalized = normalize_severity(severity)
        assessment["max_issue_severity"] = normalized.upper()
        if score == 0:
            assessment["severity"] = "LOW"
            assessment["recommendation"] = "SAFE"


def _finding_score(finding: dict[str, Any]) -> int | None:
    value = finding.get("risk_score", finding.get("score"))
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _filter_sarif_report(report: dict[str, Any], baseline: RepositoryBaseline, paths: ReportPaths) -> dict[str, Any]:
    if not baseline:
        return report
    runs = []
    for run in report.get("runs", []):
        results = [
            result
            for result in run.get("results", [])
            if not _sarif_result_is_baselined(result, baseline, paths)
        ]
        runs.append({**run, "results": results})
    return {**report, "runs": runs}


def _sarif_result_is_baselined(result: dict[str, Any], baseline: RepositoryBaseline, paths: ReportPaths) -> bool:
    locations = result.get("locations")
    if not isinstance(locations, list) or not locations:
        return False
    finding = _finding_from_sarif_result(result)
    all_approved = True
    for location in locations:
        resolved = paths.paths_for_sarif_location(location)
        if resolved is None:
            all_approved = False
            continue
        scanner_path, path = resolved
        if not baseline.matches(finding, path, scanner_path=scanner_path):
            all_approved = False
    return all_approved


def _finding_from_sarif_result(result: dict[str, Any]) -> dict[str, Any]:
    message = result.get("message", {})
    text = message.get("text", "") if isinstance(message, dict) else ""
    properties = result.get("properties", {})
    if isinstance(properties, dict):
        text = (
            properties.get("description")
            or properties.get("pattern")
            or properties.get("finding")
            or properties.get("explanation")
            or text
        )
    return {
        "rule_id": result.get("ruleId", ""),
        "message": str(text),
    }


def _write_outputs(summary: dict[str, Any], json_path: Path, sarif_path: Path, markdown_path: Path) -> None:
    values = {
        "sarif": sarif_path.as_posix(),
        "json": json_path.as_posix(),
        "markdown": markdown_path.as_posix(),
        "risk-score": str(summary.get("risk_score", 0)),
        "risk-severity": str(summary.get("risk_severity", "none")),
        "findings-count": str(summary.get("findings_count", 0)),
        "scanned-count": str(summary.get("scanned_count", 0)),
        "scan-scope": summary["scan_scope"],
        "scan-status": summary["scan_status"],
        "scan-reason": summary["scan_reason"],
        "policy-failed": str(not summary["policy"]["passed"]).lower(),
        "assessment-severity": summary["assessment_severity"] or "",
        "feedback-json": feedback_json(summary),
    }
    values.update({f"{name}-count": str(count) for name, count in summary["severity_counts"].items()})
    _append_outputs(values)


def _append_outputs(values: dict[str, str]) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with Path(output_path).open("a", encoding="utf-8") as output:
        output.writelines(f"{key}={value}\n" for key, value in values.items())


def _append_step_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as summary_file:
            summary_file.write(markdown)
            summary_file.write("\n")
