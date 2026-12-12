import json
from collections import Counter
from copy import deepcopy
from pathlib import Path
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


def test_baseline_matches_scanner_paths_before_reports_use_repository_paths(tmp_path: Path) -> None:
    target = tmp_path / "skills/alpha"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    source = _source_reports(["SKILL.md", "SKILL.md"])
    original = deepcopy(source)
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({
        "version": 1,
        "findings": [{"rule_id": "RULE1", "path": "SKILL.md", "message_hash": message_hash("Finding 1")}],
    }), encoding="utf-8")
    output = tmp_path / "out"
    config = Config(path=target, output_dir=output, workspace=tmp_path, baseline=baseline)

    assert run_action(config, scanner=lambda *_: source) == 0

    report, results, _ = _read_reports(output)
    assert [finding["rule_id"] for finding in report["findings"]] == ["RULE2"]
    assert [finding["rule_id"] for finding in report["suppressed_findings"]] == ["RULE1"]
    assert report["suppressed_findings"][0]["path"] == "skills/alpha/SKILL.md"
    assert _result_uris(results) == ["skills/alpha/SKILL.md"]
    assert source == original
