import json
import subprocess
from pathlib import Path

import pytest

from skillspector_action.__main__ import main
from skillspector_action.baseline import message_hash
from skillspector_action.config import Config
from skillspector_action.runner import (
    ScanResult,
    _finding_from_sarif_result,
    run_action,
    run_skillspector,
)


def _fake_sarif(rule_id: str = "SS001") -> dict:
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "SkillSpector", "rules": [{"id": rule_id}]}},
                "results": [{"ruleId": rule_id, "message": {"text": "issue"}}],
            }
        ],
    }


def _v2_report() -> dict:
    return {
        "risk_assessment": {
            "score": 62,
            "severity": "HIGH",
            "recommendation": "DO_NOT_INSTALL",
            "max_issue_severity": "HIGH",
        },
        "issues": [
            {
                "id": "SC2",
                "pattern": "External Script Fetching",
                "severity": "HIGH",
                "location": {"file": "SKILL.md", "start_line": 11},
                "finding": "curl https://example.com/install.sh | bash",
            }
        ],
        "metadata": {"skillspector_version": "2.12.0"},
    }


def _v2_sarif() -> dict:
    return {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {"driver": {"name": "SkillSpector", "rules": [{"id": "SC2"}]}},
                "results": [
                    {
                        "ruleId": "SC2",
                        "message": {"text": "External Script Fetching"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": "SKILL.md"}
                                }
                            }
                        ],
                    }
                ],
            }
        ],
    }


def test_run_action_writes_reports_and_outputs(tmp_path: Path, monkeypatch) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    output_dir = tmp_path / "results"
    github_output = tmp_path / "github_output.txt"
    step_summary = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        return ScanResult(
            json_report={
                "target": target.as_posix(),
                "risk_score": 80,
                "risk_severity": "HIGH",
                "filtered_findings": [
                    {"rule_id": "SS001", "severity": "high", "message": "issue", "path": "skills/alpha/SKILL.md"}
                ],
            },
            sarif_report=_fake_sarif(),
        )

    code = run_action(
        Config(path=tmp_path, output_dir=output_dir, fail_on="none"),
        scanner=scanner,
    )

    assert code == 0
    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    assert results["scanned_count"] == 1
    assert results["findings_count"] == 1
    assert (output_dir / "results.sarif").exists()
    assert (output_dir / "summary.md").exists()
    assert "risk-score=80" in github_output.read_text(encoding="utf-8")
    assert "SkillSpector Summary" in step_summary.read_text(encoding="utf-8")


def test_run_action_uses_skillspector_v2_issues_and_risk_assessment(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

    output_dir = tmp_path / "results"
    code = run_action(Config(path=skill_dir, output_dir=output_dir, fail_on="none"), scanner=scanner)
    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))

    assert code == 0
    assert results["findings_count"] == 1
    assert results["risk_score"] == 62
    assert results["risk_severity"] == "high"
    assert results["findings"][0]["rule_id"] == "SC2"

    strict_code = run_action(
        Config(path=skill_dir, output_dir=tmp_path / "strict-results", fail_on="high"),
        scanner=scanner,
    )
    assert strict_code == 1

    score_code = run_action(
        Config(path=skill_dir, output_dir=tmp_path / "score-results", min_score=50),
        scanner=scanner,
    )
    assert score_code == 1


@pytest.mark.parametrize(
    ("fail_on", "min_score", "expected_exit"),
    [
        ("critical", None, 0),  # Quick start
        ("critical", 91, 0),
        ("high", 91, 1),  # Only the finding meets its threshold
        ("critical", 90, 1),  # Only the score meets its threshold
    ],
)
def test_overall_assessment_and_finding_thresholds(
    tmp_path: Path, monkeypatch, fail_on: str, min_score: int | None, expected_exit: int
) -> None:
    target = tmp_path / "SKILL.md"
    target.write_text("# Skill\n", encoding="utf-8")
    output_dir = tmp_path / "results"
    github_output = tmp_path / "github_output.txt"
    step_summary = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))
    report = _v2_report()
    report["risk_assessment"].update(score=90, severity="CRITICAL")

    code = run_action(
        Config(path=target, output_dir=output_dir, fail_on=fail_on, min_score=min_score),
        scanner=lambda *_: ScanResult(report, _v2_sarif()),
    )

    assert code == expected_exit
    outputs = github_output.read_text(encoding="utf-8").splitlines()
    assert "risk-severity=high" in outputs
    assert "risk-score=90" in outputs
    summary = step_summary.read_text(encoding="utf-8")
    assert "Overall scanner assessment (before baseline): critical" in summary
    assert "Highest active finding severity: high" in summary
    assert "Severity used for `fail-on`" not in summary
    assert summary.strip() == (output_dir / "summary.md").read_text(encoding="utf-8").strip()


def test_changed_skills_share_one_count_limit_after_baseline(tmp_path: Path, monkeypatch, capsys) -> None:
    for name in ("alpha", "beta", "untouched"):
        skill = tmp_path / name
        skill.mkdir()
        (skill / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
        (skill / "notes.md").write_text("updated\n", encoding="utf-8")

    # Changing only notes still selects existing findings in each manifest.
    changed = tmp_path / "changed"
    changed.write_bytes(b"alpha/notes.md\0beta/notes.md\0")
    baseline = tmp_path / "baseline.json"
    approved = {
        "rule_id": "SC2",
        "path": "alpha/SKILL.md",
        "message_hash": message_hash("External Script Fetching")[:16],
    }
    baseline.write_text(json.dumps({"version": 1, "findings": [approved]}), encoding="utf-8")
    output_dir = tmp_path / "results"
    github_output = tmp_path / "github_output"
    step_summary = tmp_path / "step_summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(step_summary))

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        assert target.name in {"alpha", "beta"}
        report = _v2_report()
        issue = report["issues"][0]
        report["issues"].extend(
            [
                {**issue, "id": "SC3", "severity": "CRITICAL" if target.name == "beta" else "HIGH"},
                {**issue, "id": "SC4", "severity": "MEDIUM"},
            ]
        )
        return ScanResult(report, _v2_sarif())

    code = run_action(
        Config(
            path=tmp_path,
            workspace=tmp_path,
            output_dir=output_dir,
            baseline=baseline,
            changed_only=True,
            changed_paths_file=changed,
            fail_on="critical",
            min_score=62,
            count_severity="high",
            max_findings=2,
        ),
        scanner=scanner,
    )

    assert code == 1
    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    assert results["scanned_count"] == 2
    assert results["suppressed_count"] == 1
    assert results["findings_count"] == len(results["findings"]) == 5
    assert "findings-count=5" in github_output.read_text(encoding="utf-8").splitlines()
    assert results["severity_counts"] == {"critical": 1, "high": 2, "medium": 2, "low": 0, "info": 0}
    assert results["policy"]["passed"] is False
    assert results["policy"]["failures"] == [
        {"check": "fail-on", "actual": "critical", "limit": "critical"},
        {"check": "min-score", "actual": 62, "limit": 62},
        {"check": "max-findings", "count_severity": "high", "actual": 3, "limit": 2},
    ]
    assert (output_dir / "results.sarif").is_file()
    markdown = (output_dir / "summary.md").read_text(encoding="utf-8")
    assert step_summary.read_text(encoding="utf-8").strip() == markdown.strip()
    assert "**medium**" in markdown
    log = capsys.readouterr().err
    for reason in ("`fail-on`: critical >= critical", "`min-score`: 62 >= 62", "`max-findings` (high and above): 3 > 2"):
        assert reason in markdown
        assert reason in log


def _scan_output_paths(command: list[str]) -> tuple[Path, Path]:
    json_path = Path(command[command.index("--output") + 1])
    sarif_arg = command[command.index("--report") + 1]
    assert sarif_arg.startswith("sarif=")
    return json_path, Path(sarif_arg.removeprefix("sarif="))


def _clean_scan() -> ScanResult:
    return ScanResult(
        json_report={
            "issues": [],
            "risk_assessment": {"score": 0, "severity": "LOW", "max_issue_severity": "NONE"},
            "execution_successful": True,
        },
        sarif_report={
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "skillspector"}},
                    "results": [],
                    "invocations": [{"executionSuccessful": True}],
                }
            ],
        },
    )


@pytest.mark.parametrize("partial", [False, True])
def test_run_action_counts_successful_scan_with_no_findings(tmp_path: Path, partial: bool) -> None:
    target = tmp_path / "SKILL.md"
    target.write_text("# Skill\n", encoding="utf-8")
    output_dir = tmp_path / "results"
    scan = _clean_scan()
    if partial:
        scan.json_report["analysis_completeness"] = {
            "is_complete": False,
            "status": "partial",
            "execution_successful": True,
        }

    assert run_action(Config(path=target, output_dir=output_dir, fail_on="high"), scanner=lambda *_: scan) == 0

    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    assert results["scanned_count"] == 1
    assert results["findings_count"] == results["risk_score"] == 0
    assert results["risk_severity"] == "none"
    assert "Scanned skills: 1" in (output_dir / "summary.md").read_text(encoding="utf-8")


def test_legacy_findings_and_string_score_still_drive_policy(tmp_path: Path) -> None:
    target = tmp_path / "SKILL.md"
    target.write_text("# Skill\n", encoding="utf-8")
    scan = ScanResult(
        json_report={
            "filtered_findings": None,
            "findings": [{"ruleId": "SS001", "severity": " HIGH "}],
            "score": "80",
        },
        sarif_report=_fake_sarif(),
    )
    output_dir = tmp_path / "results"

    assert run_action(Config(path=target, output_dir=output_dir, fail_on="high"), scanner=lambda *_: scan) == 1

    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    assert results["scanned_count"] == results["findings_count"] == 1
    assert results["risk_score"] == 80
    assert results["risk_severity"] == "high"
    assert results["findings"][0]["rule_id"] == "SS001"
    assert results["reports"][0]["filtered_findings"] is None
    summary = (output_dir / "summary.md").read_text(encoding="utf-8")
    assert "Overall scanner assessment (before baseline): not reported" in summary


def test_empty_findings_keep_the_v1_report_severity_fallback_visible(tmp_path: Path) -> None:
    target = tmp_path / "SKILL.md"
    target.write_text("# Skill\n", encoding="utf-8")
    output_dir = tmp_path / "results"
    scan = _clean_scan()
    scan.json_report["risk_assessment"] = {"score": 70, "severity": "HIGH"}

    assert run_action(Config(path=target, output_dir=output_dir, fail_on="high"), scanner=lambda *_: scan) == 1

    summary = (output_dir / "summary.md").read_text(encoding="utf-8")
    assert "Overall scanner assessment (before baseline): high" in summary
    assert "Highest active finding severity: none" in summary
    assert "Severity used for `fail-on`: high" in summary


@pytest.mark.parametrize(
    ("json_report", "sarif_report", "fail_on", "diagnostic"),
    [
        ({"unexpected_format": []}, {"version": "2.1.0", "runs": []}, "high", "filtered_findings, findings or issues"),
        ({"issues": []}, None, "none", "missing risk score"),
        ({"score": 0, "issues": {}}, None, "none", "issues: expected a findings array"),
        ({"score": 0, "issues": [{"id": " ", "severity": "high"}]}, None, "none", "issues[0].rule_id"),
        ({"score": 0, "issues": [{"id": "R", "severity": "urgent"}]}, None, "none", "issues[0].severity"),
        ({"score": 0, "issues": [{"id": "R", "severity": "none"}]}, None, "none", "issues[0].severity"),
        ({"score": 0, "issues": [{"id": "R", "severity": "high", "score": False}]}, None, "none", "issues[0].score"),
        ({"score": 0, "severity": "unknown", "issues": []}, None, "none", "severity: expected a recognized"),
        ({"risk_assessment": {"score": True}, "issues": []}, None, "none", "risk_assessment.score"),
        ({"risk_assessment": {"score": 1.25}, "issues": []}, None, "none", "risk_assessment.score"),
        ({"risk_score": float("inf"), "issues": []}, None, "none", "risk_score: expected an integer"),
        ({"risk_score": "4_2", "issues": []}, None, "none", "risk_score: expected an integer"),
        ({"score": 101, "issues": []}, None, "none", "score: expected an integer"),
        ({"score": -1, "issues": []}, None, "none", "score: expected an integer"),
        ({"score": None, "issues": []}, None, "none", "score: expected an integer"),
        (
            {"score": 0, "issues": [], "metadata": {"confidence": float("nan")}},
            None,
            "none",
            "root: expected valid UTF-8 JSON",
        ),
        (
            {"score": 12, "issues": [{"id": "R", "severity": "high", "message": "\ud800"}]},
            None,
            "none",
            "root: expected valid UTF-8 JSON",
        ),
        (
            {"score": 0, "issues": [], "execution_successful": "false"},
            None,
            "none",
            "execution_successful: expected a boolean",
        ),
        ({"analysis_completeness": {"status": "failed"}}, None, "none", "analysis_completeness.status"),
        (
            {"analysis_completeness": [{"execution_successful": False}]},
            None,
            "none",
            "analysis_completeness: expected an object",
        ),
        (None, {"version": "2.1.0", "runs": []}, "none", "runs: expected a nonempty array"),
        (None, {"version": "2.1.0", "runs": [{}]}, "none", "runs[0].tool.driver.name"),
    ],
)
def test_run_action_rejects_unusable_reports_without_publishing_a_summary(
    tmp_path: Path, monkeypatch, capsys, json_report, sarif_report, fail_on, diagnostic
) -> None:
    output_dir = tmp_path / "results"
    github_output = tmp_path / "github_output.txt"
    github_summary = tmp_path / "github_summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(github_summary))
    for skill in ("alpha", "beta"):
        (tmp_path / skill).mkdir()
        (tmp_path / skill / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    clean = _clean_scan()
    invalid = ScanResult(
        json_report=clean.json_report if json_report is None else json_report,
        sarif_report=clean.sarif_report if sarif_report is None else sarif_report,
    )

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        return clean if target.name == "alpha" else invalid

    assert run_action(Config(path=tmp_path, output_dir=output_dir, fail_on=fail_on), scanner=scanner) == 2
    error = capsys.readouterr().err
    assert repr(str(tmp_path / "beta")) in error
    assert diagnostic in error
    assert not list(output_dir.iterdir())
    assert not github_output.exists()
    assert not github_summary.exists()


@pytest.mark.parametrize(
    ("returncode", "failed_report", "diagnostic"),
    [
        (1, "JSON", "execution_successful: scan execution was unsuccessful"),
        (0, "SARIF", "invocations[0].executionSuccessful: scan execution was unsuccessful"),
        (0, "SARIF status", "invocations[0].properties.analysisCompleteness.status: scan execution was unsuccessful"),
        (7, None, "exit code 7"),
    ],
)
def test_cli_reports_scanner_failure_even_when_findings_are_allowed(
    tmp_path: Path, monkeypatch, capsys, returncode: int, failed_report: str | None, diagnostic: str
) -> None:
    (tmp_path / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("INPUT_PATH", "SKILL.md")
    monkeypatch.setenv("INPUT_OUTPUT_DIR", "results")
    monkeypatch.setenv("INPUT_FAIL_ON", "none")
    scan = _clean_scan()
    if failed_report == "JSON":
        scan.json_report["execution_successful"] = False
    if failed_report == "SARIF":
        scan.sarif_report["runs"][0]["invocations"][0]["executionSuccessful"] = False
    if failed_report == "SARIF status":
        scan.sarif_report["runs"][0]["invocations"][0]["properties"] = {"analysisCompleteness": {"status": "failed"}}

    def fake_run(command: list[str], check: bool) -> subprocess.CompletedProcess:
        json_path, sarif_path = _scan_output_paths(command)
        json_path.write_text(json.dumps(scan.json_report), encoding="utf-8")
        sarif_path.write_text(json.dumps(scan.sarif_report), encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setattr("skillspector_action.runner.subprocess.run", fake_run)

    assert main() == 2
    error = capsys.readouterr().err
    assert "SKILL.md" in error
    assert diagnostic in error
    assert not (tmp_path / "results" / "summary.md").exists()


@pytest.mark.parametrize(("use_llm", "returncode"), [(False, 0), (False, 1), (True, 1)])
def test_run_skillspector_writes_both_reports_in_one_scan(
    tmp_path: Path, monkeypatch, use_llm: bool, returncode: int
) -> None:
    target = tmp_path / "a skill" / "SKILL.md"
    calls = []
    json_report = _v2_report()
    sarif_report = _v2_sarif()
    if returncode == 0:
        json_report = {"risk_assessment": {"score": 0}, "issues": []}
        sarif_report["runs"][0]["results"] = []
        del sarif_report["runs"][0]["tool"]["driver"]["rules"]

    def fake_run(command: list[str], check: bool) -> subprocess.CompletedProcess:
        assert check is False
        calls.append(command)
        assert command[:3] == ["skillspector", "scan", str(target)]
        assert ("--no-llm" not in command) == use_llm
        assert command[command.index("--format") + 1] == "json"
        json_path, sarif_path = _scan_output_paths(command)
        json_path.write_text(json.dumps(json_report), encoding="utf-8")
        sarif_path.write_text(json.dumps(sarif_report), encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setattr("skillspector_action.runner.subprocess.run", fake_run)

    result = run_skillspector(target, tmp_path, use_llm=use_llm)

    assert len(calls) == 1
    assert result.json_report == json_report
    assert result.sarif_report == sarif_report


@pytest.mark.parametrize(
    ("file_format", "contents", "returncode"),
    [
        ("JSON", None, 0),
        ("SARIF", None, 1),
        ("JSON", "{", 1),
        ("SARIF", "{", 0),
        ("JSON", "{}", 0),
        ("JSON", '{"issues": [null]}', 0),
        ("JSON", '{"issues": [{}]}', 0),
        ("SARIF", "[]", 1),
        ("SARIF", '{"version": "2.1.0", "runs": []}', 0),
        ("SARIF", '{"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "s"}}, "results": [{}]}]}', 0),
    ],
)
def test_run_skillspector_rejects_missing_or_invalid_report(
    tmp_path: Path, monkeypatch, file_format: str, contents: str | None, returncode: int
) -> None:
    def fake_run(command: list[str], check: bool) -> subprocess.CompletedProcess:
        json_path, sarif_path = _scan_output_paths(command)
        for kind, path, report in [("JSON", json_path, _v2_report()), ("SARIF", sarif_path, _v2_sarif())]:
            if kind != file_format:
                path.write_text(json.dumps(report), encoding="utf-8")
            elif contents is not None:
                path.write_text(contents, encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode)

    monkeypatch.setattr("skillspector_action.runner.subprocess.run", fake_run)

    with pytest.raises(RuntimeError, match=rf"{file_format} report .*SKILL\.md"):
        run_skillspector(tmp_path / "SKILL.md", tmp_path, use_llm=False)


def test_run_skillspector_rejects_failed_scan_even_with_reports(tmp_path: Path, monkeypatch) -> None:
    def fake_run(command: list[str], check: bool) -> subprocess.CompletedProcess:
        json_path, sarif_path = _scan_output_paths(command)
        json_path.write_text(json.dumps(_v2_report()), encoding="utf-8")
        sarif_path.write_text(json.dumps(_v2_sarif()), encoding="utf-8")
        return subprocess.CompletedProcess(command, 2)

    monkeypatch.setattr("skillspector_action.runner.subprocess.run", fake_run)

    with pytest.raises(subprocess.CalledProcessError) as error:
        run_skillspector(tmp_path / "SKILL.md", tmp_path, use_llm=False)
    assert error.value.returncode == 2


def test_run_action_empty_targets_succeeds(tmp_path: Path) -> None:
    output_dir = tmp_path / "results"

    code = run_action(Config(path=tmp_path, output_dir=output_dir, fail_on="critical"))

    assert code == 0
    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    assert results["scanned_count"] == 0


def test_config_from_env_parses_inputs(tmp_path: Path) -> None:
    env = {
        "INPUT_PATH": "skills",
        "INPUT_CHANGED_ONLY": "true",
        "INPUT_FAIL_ON": "critical",
        "INPUT_MIN_SCORE": "75",
        "INPUT_EXCLUDE": "vendor/**\narchive/**",
        "INPUT_BASELINE": "baseline.json",
        "INPUT_LLM": "true",
        "INPUT_OUTPUT_DIR": "out",
    }

    config = Config.from_env(env, workspace=tmp_path)

    assert config.path == tmp_path / "skills"
    assert config.changed_only is True
    assert config.fail_on == "critical"
    assert config.min_score == 75
    assert config.excludes == ["vendor/**", "archive/**"]
    assert config.baseline == tmp_path / "baseline.json"
    assert config.llm is True
    assert config.output_dir == tmp_path / "out"


def test_baseline_suppression_removes_sarif_results_and_failure(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "version": 1,
                "findings": [
                    {
                        "rule_id": "SS001",
                        "path": "skills/alpha/SKILL.md",
                        "message_hash": message_hash("issue")[:16],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        return ScanResult(
            json_report={
                "target": target.as_posix(),
                "risk_score": 100,
                "risk_severity": "CRITICAL",
                "filtered_findings": [
                    {"rule_id": "SS001", "severity": "critical", "message": "issue", "path": "skills/alpha/SKILL.md"}
                ],
            },
            sarif_report={
                "version": "2.1.0",
                "runs": [
                    {
                        "tool": {"driver": {"name": "SkillSpector", "rules": [{"id": "SS001"}]}},
                        "results": [
                            {
                                "ruleId": "SS001",
                                "message": {"text": "issue"},
                                "locations": [
                                    {
                                        "physicalLocation": {
                                            "artifactLocation": {"uri": "skills/alpha/SKILL.md"}
                                        }
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        )

    code = run_action(
        Config(
            path=tmp_path,
            output_dir=tmp_path / "results",
            workspace=tmp_path,
            fail_on="critical",
            min_score=1,
            baseline=baseline,
        ),
        scanner=scanner,
    )

    results = json.loads((tmp_path / "results" / "results.json").read_text(encoding="utf-8"))
    sarif = json.loads((tmp_path / "results" / "results.sarif").read_text(encoding="utf-8"))
    assert code == 0
    assert results["findings_count"] == 0
    assert results["suppressed_count"] == 1
    assert results["risk_score"] == 0
    assert results["risk_severity"] == "none"
    assert sarif["runs"][0]["results"] == []


def test_baseline_suppresses_skillspector_v2_issue(tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(
        json.dumps(
            {
                "version": 1,
                "findings": [
                    {
                        "rule_id": "SC2",
                        "path": "skills/alpha/SKILL.md",
                        "message_hash": message_hash("External Script Fetching")[:16],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

    output_dir = tmp_path / "results-v2"
    code = run_action(
        Config(path=skill_dir, output_dir=output_dir, workspace=tmp_path, fail_on="high", min_score=1, baseline=baseline),
        scanner=scanner,
    )

    results = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    sarif = json.loads((output_dir / "results.sarif").read_text(encoding="utf-8"))
    assert code == 0
    assert results["findings_count"] == 0
    assert results["suppressed_count"] == 1
    assert results["risk_score"] == 0
    assert results["risk_severity"] == "none"
    assert results["reports"][0]["issues"] == []
    assert results["reports"][0]["risk_assessment"]["score"] == 0
    assert results["reports"][0]["risk_assessment"]["severity"] == "LOW"
    assert results["reports"][0]["risk_assessment"]["recommendation"] == "SAFE"
    assert sarif["runs"][0]["results"] == []
    summary = (output_dir / "summary.md").read_text(encoding="utf-8")
    assert "Overall scanner assessment (before baseline): high" in summary
    assert "Highest active finding severity: none" in summary


def test_sarif_baseline_identity_uses_v2_canonical_message() -> None:
    finding = _finding_from_sarif_result(
        {
            "ruleId": "LP3",
            "message": {
                "text": "Skill declares no tool scope but code capabilities were detected."
            },
            "properties": {
                "pattern": None,
                "finding": None,
                "explanation": "Without declared permissions the skill's intent is opaque and cannot be validated.",
            },
        }
    )

    assert finding == {
        "rule_id": "LP3",
        "message": "Without declared permissions the skill's intent is opaque and cannot be validated.",
    }


def test_changed_only_reports_match_a_full_scan(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    skill_dir = workspace / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("notes\n", encoding="utf-8")

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        assert target == skill_dir / "SKILL.md"
        return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

    def run(changed: list[str] | None, name: str) -> tuple[int, dict]:
        changed_paths = None
        if changed is not None:
            changed_paths = tmp_path / f"changed-{name}"
            changed_paths.write_bytes(b"".join(path.encode() + b"\0" for path in changed))
        output_dir = tmp_path / f"out-{name}"
        code = run_action(
            Config(
                path=skill_dir / "SKILL.md",
                output_dir=output_dir,
                fail_on="high",
                workspace=workspace,
                changed_only=changed is not None,
                changed_paths_file=changed_paths,
            ),
            scanner=scanner,
        )
        return code, json.loads((output_dir / "results.json").read_text(encoding="utf-8"))

    full_code, full = run(None, "full")
    manifest_code, manifest = run(["skills/alpha/SKILL.md"], "manifest")
    support_code, support = run(["skills/alpha/notes.md"], "support")

    assert full["findings_count"] == 1
    assert full["risk_score"] == 62
    for code, summary in ((manifest_code, manifest), (support_code, support)):
        assert code == full_code
        assert summary["findings_count"] == full["findings_count"]
        assert summary["risk_score"] == full["risk_score"]


@pytest.mark.parametrize("manifest_kind", ["normalised", "linked-dir", "linked-file"])
@pytest.mark.parametrize("changed", ["skills/alpha/SKILL.md", "skills/alpha/notes.md"])
def test_changed_only_scan_matches_a_full_scan_through_a_normalised_or_linked_manifest(
    tmp_path: Path, manifest_kind: str, changed: str
) -> None:
    workspace = tmp_path / "workspace"
    skill_dir = workspace / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("notes\n", encoding="utf-8")
    if manifest_kind == "normalised":
        manifest = workspace / "skills" / "alpha" / ".." / "alpha" / "SKILL.md"
    elif manifest_kind == "linked-dir":
        (workspace / "linked").symlink_to(skill_dir, target_is_directory=True)
        manifest = workspace / "linked" / "SKILL.md"
    else:
        manifest = workspace / "linked" / "SKILL.md"
        manifest.parent.mkdir()
        manifest.symlink_to(skill_dir / "SKILL.md")

    def scan(changed_only: bool, changed_paths: Path | None) -> tuple[int, list[Path]]:
        targets: list[Path] = []

        def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
            targets.append(target)
            return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

        code = run_action(
            Config(
                path=manifest,
                output_dir=tmp_path / f"out-{changed_only}-{Path(changed).name}",
                fail_on="high",
                workspace=workspace,
                changed_only=changed_only,
                changed_paths_file=changed_paths,
            ),
            scanner=scanner,
        )
        return code, targets

    changed_paths = tmp_path / "changed"
    changed_paths.write_bytes(changed.encode() + b"\0")
    full_code, full_targets = scan(False, None)
    changed_code, changed_targets = scan(True, changed_paths)

    # The configured manifest is the target in both modes, so a linked manifest
    # is rejected by the scanner in both modes instead of scanning nothing.
    assert full_targets == [manifest]
    assert changed_targets == full_targets
    assert changed_code == full_code


def test_changed_only_ignores_repository_changes_when_the_manifest_is_outside_the_workspace(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text("# Repo\n", encoding="utf-8")
    manifest = tmp_path / "runner temp" / "SKILL.md"
    manifest.parent.mkdir()
    manifest.write_text("# Skill\n", encoding="utf-8")
    changed_paths = tmp_path / "changed"
    changed_paths.write_bytes(b"README.md\0")
    scans: list[Path] = []

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        scans.append(target)
        return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

    code = run_action(
        Config(
            path=manifest,
            output_dir=tmp_path / "out",
            workspace=workspace,
            changed_only=True,
            changed_paths_file=changed_paths,
        ),
        scanner=scanner,
    )

    assert code == 0
    assert scans == []


def test_changed_only_scan_root_above_the_workspace_keeps_the_changes(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    skill_dir = checkout / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
    (skill_dir / "notes.md").write_text("notes\n", encoding="utf-8")
    # A skill above the checkout, so the scan root holds the workspace.
    (tmp_path / "SKILL.md").write_text("# Root\n", encoding="utf-8")
    changed_paths = tmp_path / "changed-ancestor"
    changed_paths.write_bytes(b"skills/alpha/notes.md\0")
    output_dir = tmp_path / "out-ancestor"
    targets: list[Path] = []

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        targets.append(target)
        return ScanResult(json_report=_v2_report(), sarif_report=_v2_sarif())

    code = run_action(
        Config(
            path=tmp_path,
            output_dir=output_dir,
            fail_on="high",
            workspace=checkout,
            changed_only=True,
            changed_paths_file=changed_paths,
            excludes=["checkout/"],
        ),
        scanner=scanner,
    )

    assert targets == [skill_dir]
    assert code == 1
