import json
from collections import Counter
from copy import deepcopy
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import pytest

from skillspector_action.baseline import message_hash
from skillspector_action.config import Config
from skillspector_action.runner import ScanResult, run_action


def _source_reports(files: list[str]) -> ScanResult:
    issues = []
    results = []
    for line, path in enumerate(files, start=1):
        location = {"file": path, "start_line": line}
        issues.append({
            "id": f"RULE{line}",
            "severity": "HIGH",
            "pattern": f"Finding {line}",
            "location": location,
            "occurrences": [location.copy()],
            "evidence": {"detail": "original evidence"},
        })
        results.append({
            "ruleId": f"RULE{line}",
            "message": {"text": f"Finding {line}"},
            "locations": [{
                "physicalLocation": {
                    "artifactLocation": {"uri": quote(path, safe="/")},
                    "region": {"startLine": line},
                },
            }],
        })
    return ScanResult(
        json_report={"issues": issues, "risk_assessment": {"score": 80, "max_issue_severity": "HIGH"}},
        sarif_report={"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "SkillSpector"}}, "results": results}]},
    )


def _read_reports(output: Path) -> tuple[dict, list[dict], str]:
    report = json.loads((output / "results.json").read_text(encoding="utf-8"))
    sarif = json.loads((output / "results.sarif").read_text(encoding="utf-8"))
    summary = (output / "summary.md").read_text(encoding="utf-8")
    return report, sarif["runs"][0]["results"], summary


def _result_uris(results: list[dict]) -> list[str]:
    return [
        location["physicalLocation"]["artifactLocation"]["uri"]
        for result in results
        for location in result["locations"]
    ]


@pytest.mark.parametrize(("scan_path", "second_name"), [("skills", "beta"), ("nested/skills", "beta review")])
def test_two_skills_have_distinct_repository_paths(tmp_path: Path, scan_path: str, second_name: str) -> None:
    scan_root = tmp_path / scan_path
    targets = [scan_root / "alpha", scan_root / second_name]
    for target in targets:
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (tmp_path / "SKILL.md").write_text("# Unrelated skill\n", encoding="utf-8")
    raw_report = _source_reports(["SKILL.md"] * 4)
    original = deepcopy(raw_report)
    scanned = []

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        scanned.append(target)
        return raw_report

    output = tmp_path / "out"
    status = run_action(Config(path=scan_root, output_dir=output, workspace=tmp_path), scanner=scanner)
    assert status == 0
    assert scanned == targets
    report, results, summary = _read_reports(output)
    expected = {f"{scan_path}/alpha/SKILL.md": 4, f"{scan_path}/{second_name}/SKILL.md": 4}

    assert Counter(finding["path"] for finding in report["findings"]) == expected
    assert Counter(_result_uris(results)) == {path.replace(" ", "%20"): count for path, count in expected.items()}
    for path, count in expected.items():
        assert summary.count(path) == count
    for scan in report["reports"]:
        assert [finding["location"] for finding in scan["issues"]] == [
            finding["location"] for finding in original.json_report["issues"]
        ]
        assert [finding["occurrences"] for finding in scan["issues"]] == [
            finding["occurrences"] for finding in original.json_report["issues"]
        ]
        assert scan["issues"][0]["evidence"] == original.json_report["issues"][0]["evidence"]
    assert raw_report == original
    assert results[-1]["locations"][0]["physicalLocation"]["region"] == {"startLine": 4}


@pytest.mark.parametrize("path_style", ["skill-relative", "repository-relative", "absolute"])
def test_direct_file_uses_repository_path_without_double_prefixing(tmp_path: Path, path_style: str) -> None:
    manifest = tmp_path / "skills/single skill/SKILL.md"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("# Skill\n", encoding="utf-8")
    same_suffix = manifest.parent / manifest.relative_to(tmp_path)
    same_suffix.parent.mkdir(parents=True)
    same_suffix.write_text("# Different skill\n", encoding="utf-8")
    report_path = {
        "skill-relative": manifest.name,
        "repository-relative": manifest.relative_to(tmp_path).as_posix(),
        "absolute": manifest.as_posix(),
    }[path_style]
    source = _source_reports([report_path])
    if path_style == "absolute":
        source.sarif_report["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] = (
            manifest.as_uri()
        )

    def scanner(target: Path, work_dir: Path, use_llm: bool) -> ScanResult:
        assert target == manifest
        return source

    output = tmp_path / "out"
    status = run_action(Config(path=manifest, output_dir=output, workspace=tmp_path), scanner=scanner)
    assert status == 0
    report, results, summary = _read_reports(output)
    assert report["findings"][0]["path"] == "skills/single skill/SKILL.md"
    assert _result_uris(results) == ["skills/single%20skill/SKILL.md"]
    assert "skills/single skill/SKILL.md" in summary


def test_sarif_rebases_encoded_locations_and_preserves_other_sources(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    source = _source_reports(["scripts/説明 [%20](#).py", "remote.py"])
    source.json_report["issues"][1]["source_identity"] = "external/example"
    local_result, external_result = source.sarif_report["runs"][0]["results"]
    external_artifact = external_result["locations"][0]["physicalLocation"]["artifactLocation"]
    external_artifact.update({"uri": "external/example/remote.py", "properties": {"sourceIdentity": "external/example"}})
    local_result["locations"].append({
        "physicalLocation": {"artifactLocation": {"uri": "archive.zip!/helper.py"}},
    })
    local_result["relatedLocations"] = [
        {"physicalLocation": {"artifactLocation": {"uri": "https://example.org/code.py"}}},
        {"physicalLocation": {"artifactLocation": {"uri": "other.py", "uriBaseId": "ALREADY_SCOPED"}}},
    ]
    original = deepcopy(source)
    output = tmp_path / "out"

    assert run_action(Config(path=target, output_dir=output, workspace=tmp_path), scanner=lambda *_: source) == 0

    report, results, summary = _read_reports(output)
    expected = "skills/alpha/scripts/説明 [%20](#).py"
    assert [finding["path"] for finding in report["findings"]] == [expected, "remote.py"]
    assert f"`{expected}`" in summary
    assert _result_uris(results) == [
        "skills/alpha/scripts/%E8%AA%AC%E6%98%8E%20%5B%2520%5D%28%23%29.py",
        "skills/alpha/archive.zip!/helper.py",
        "external/example/remote.py",
    ]
    assert results[0]["relatedLocations"] == original.sarif_report["runs"][0]["results"][0]["relatedLocations"]
    assert results[1] == original.sarif_report["runs"][0]["results"][1]
    assert source == original


def _write_baseline(path: Path, approvals: list[tuple[str, int]]) -> Path:
    path.write_text(
        json.dumps({
            "version": 1,
            "findings": [
                {"rule_id": f"RULE{line}", "path": finding_path, "message_hash": message_hash(f"Finding {line}")[:16]}
                for finding_path, line in approvals
            ],
        }),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(("alpha", "beta"), [("skills/alpha", "skills/beta review"), (".agents", "agents")])
def test_baseline_approvals_apply_only_to_the_named_skill(tmp_path: Path, alpha: str, beta: str) -> None:
    for name in (alpha, beta):
        manifest = tmp_path / name / "SKILL.md"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("# Skill\n", encoding="utf-8")
    source = _source_reports(["SKILL.md"] * 4)
    original = deepcopy(source)
    alpha_path = f"{alpha}/SKILL.md"
    beta_path = f"{beta}/SKILL.md"
    baseline = _write_baseline(tmp_path / "baseline.json", [(alpha_path, line) for line in range(1, 5)])
    output = tmp_path / "out"
    config = Config(path=tmp_path, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high")

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    assert report["scanned_count"] == 2
    assert report["suppressed_count"] == report["findings_count"] == 4
    assert [finding["path"] for finding in report["suppressed_findings"]] == [alpha_path] * 4
    assert [finding["path"] for finding in report["findings"]] == [beta_path] * 4
    assert _result_uris(results) == [quote(beta_path, safe="/")] * 4
    assert report["risk_severity"] == "high"
    assert source == original


@pytest.mark.parametrize("changed_only", [False, True])
def test_skill_relative_baseline_warns_without_suppressing_any_nested_skill(
    tmp_path: Path, monkeypatch, capsys, changed_only: bool
) -> None:
    for name in ("alpha", "beta"):
        target = tmp_path / "skills" / name
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    monkeypatch.setattr("skillspector_action.runner._changed_files_for_event", lambda _: ["skills/beta/SKILL.md"])
    baseline = _write_baseline(tmp_path / "baseline.json", [("SKILL.md", 1)])
    output = tmp_path / "out"
    config = Config(
        path=tmp_path, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high", changed_only=changed_only
    )
    source = _source_reports(["SKILL.md"])

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    warning = capsys.readouterr().err
    expected_paths = ["skills/beta/SKILL.md"] if changed_only else ["skills/alpha/SKILL.md", "skills/beta/SKILL.md"]
    assert report["scanned_count"] == report["findings_count"] == len(expected_paths)
    assert report["suppressed_count"] == 0
    assert _result_uris(results) == expected_paths
    assert warning.count("Baseline path 'SKILL.md'") == 1
    assert all(path in warning for path in expected_paths)


def test_root_baseline_path_matches_only_the_root_skill(tmp_path: Path, capsys) -> None:
    nested = tmp_path / "skills/beta"
    nested.mkdir(parents=True)
    for target in (tmp_path, nested):
        (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    baseline = _write_baseline(tmp_path / "baseline.json", [("SKILL.md", 1)])
    output = tmp_path / "out"
    config = Config(path=tmp_path, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high")
    source = _source_reports(["SKILL.md"])

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    assert report["suppressed_count"] == report["findings_count"] == 1
    assert report["suppressed_findings"][0]["path"] == "SKILL.md"
    assert report["findings"][0]["path"] == "skills/beta/SKILL.md"
    assert _result_uris(results) == ["skills/beta/SKILL.md"]
    warning = capsys.readouterr().err
    assert "Baseline path 'SKILL.md'" in warning
    assert "skills/beta/SKILL.md" in warning


def test_baseline_matches_plain_paths_in_both_report_formats(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    reported_path = "scripts/説明 %20.py"
    source = _source_reports([reported_path, "scripts/説明  .py"])
    original = deepcopy(source)
    approved_path = (PurePosixPath("skills/alpha") / reported_path).as_posix()
    baseline = _write_baseline(tmp_path / "baseline.json", [(approved_path, 1)])
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline)

    assert run_action(config, scanner=lambda *_: source) == 0

    report, results, _ = _read_reports(output)
    assert [finding["rule_id"] for finding in report["findings"]] == ["RULE2"]
    assert [finding["rule_id"] for finding in report["suppressed_findings"]] == ["RULE1"]
    assert report["suppressed_findings"][0]["path"] == approved_path
    assert _result_uris(results) == ["skills/alpha/scripts/%E8%AA%AC%E6%98%8E%20%20.py"]
    assert source == original


def test_sarif_result_remains_when_one_location_is_unapproved(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    source = _source_reports(["SKILL.md"])
    source.sarif_report["runs"][0]["results"][0]["locations"].append({
        "physicalLocation": {"artifactLocation": {"uri": "supporting.md"}},
    })
    baseline = _write_baseline(tmp_path / "baseline.json", [("skills/alpha/SKILL.md", 1)])
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline)

    run_action(config, scanner=lambda *_: source)

    report, results, _ = _read_reports(output)
    assert report["suppressed_count"] == 1
    assert report["findings_count"] == 0
    assert _result_uris(results) == ["skills/alpha/SKILL.md", "skills/alpha/supporting.md"]


def test_local_baseline_does_not_approve_an_external_source(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    source = _source_reports(["SKILL.md"])
    source.json_report["issues"][0]["source_identity"] = "external/example"
    artifact = source.sarif_report["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]
    artifact["properties"] = {"sourceIdentity": "external/example"}
    baseline = _write_baseline(tmp_path / "baseline.json", [("SKILL.md", 1), ("skills/alpha/SKILL.md", 1)])
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high")

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    assert report["suppressed_count"] == 0
    assert report["findings_count"] == len(results) == 1


def test_legacy_backslash_separators_have_a_migration_warning(tmp_path: Path, capsys) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    legacy = r"skills\alpha\SKILL.md"
    baseline = _write_baseline(tmp_path / "baseline.json", [(legacy, 1)])
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high")
    source = _source_reports(["SKILL.md"])

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    assert report["findings_count"] == len(results) == 1
    assert report["suppressed_count"] == 0
    warning = capsys.readouterr().err
    assert f"Baseline path {legacy!r}" in warning
    assert "skills/alpha/SKILL.md" in warning


def test_baseline_distinguishes_members_of_different_archives(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    inner_dir = target / "skills/alpha"
    inner_dir.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    for parent in (target, inner_dir):
        (parent / "guide.zip").touch()
    source = _source_reports(["guide.zip!/sample.md", "skills/alpha/guide.zip!/sample.md"])
    first, second = source.json_report["issues"]
    second.update(id=first["id"], pattern=first["pattern"])
    first_result, second_result = source.sarif_report["runs"][0]["results"]
    second_result.update(ruleId=first_result["ruleId"], message=first_result["message"])
    baseline = _write_baseline(tmp_path / "baseline.json", [("skills/alpha/guide.zip!/sample.md", 1)])
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline, fail_on="high")

    assert run_action(config, scanner=lambda *_: source) == 1

    report, results, _ = _read_reports(output)
    assert report["findings_count"] == report["suppressed_count"] == 1
    expected = "skills/alpha/skills/alpha/guide.zip!/sample.md"
    assert report["findings"][0]["path"] == expected
    assert _result_uris(results) == [expected]
