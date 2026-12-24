import json
from pathlib import Path

import pytest

from skillspector_action.config import Config
from skillspector_action.runner import ScanResult, run_action


@pytest.fixture
def scan(tmp_path: Path, monkeypatch):
    skill = tmp_path / "skills"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# Skill", encoding="utf-8")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def run(name, report, expected_code=0, **inputs):
        output = tmp_path / f"{name}.outputs"
        monkeypatch.setenv("GITHUB_OUTPUT", str(output))
        config = Config.from_env(
            {"INPUT_PATH": "skills", "INPUT_OUTPUT_DIR": name, "INPUT_BADGE": "true", **inputs},
            workspace=tmp_path,
        )
        sarif = {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "SkillSpector"}}, "results": []}]}
        assert run_action(config, scanner=lambda *_: ScanResult(report, sarif)) == expected_code
        outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
        return config.output_dir, outputs

    return run


def _badge(directory, outputs):
    assert outputs["badge-svg"] == (directory / "badge.svg").as_posix()
    assert outputs["badge-json"] == (directory / "badge.json").as_posix()
    assert (directory / "badge.svg").is_file()
    return json.loads((directory / "badge.json").read_text(encoding="utf-8"))


def test_multiple_runs_have_independent_badges(scan):
    report = {"risk_score": 72, "issues": [{"id": "SS1", "severity": "high"}]}
    first, outputs = scan("first", report, INPUT_BADGE_LABEL="ZIP", INPUT_BADGE_FORMAT="score")
    second, failed = scan("second", report, expected_code=1, INPUT_FAIL_ON="high")
    assert outputs["policy-failed"] == "false"
    assert failed["policy-failed"] == "true"
    badge = _badge(first, outputs)
    assert (badge["label"], badge["message"]) == ("ZIP", "score 72")
    assert _badge(second, failed)["message"] == "fail · 1 high"


def test_empty_scan_has_badge_without_scanning(tmp_path, scan):
    (tmp_path / "skills" / "SKILL.md").unlink()
    directory, outputs = scan("empty", {})
    assert outputs["scan-status"] == "empty"
    assert _badge(directory, outputs)["message"] == "not scanned"


def test_incomplete_report_has_incomplete_badge(scan):
    report = {"risk_score": 0, "issues": [], "analysis_completeness": {"is_complete": False}}
    directory, outputs = scan("partial", report)
    assert _badge(directory, outputs)["message"] == "incomplete"


def test_invalid_report_publishes_only_error_badges(scan):
    directory, outputs = scan("invalid", {}, expected_code=2)
    assert outputs.keys() == {"badge-svg", "badge-json"}
    assert {path.name for path in directory.iterdir()} == {"badge.svg", "badge.json"}
    assert _badge(directory, outputs)["message"] == "scan error"


def test_disabled_badge_has_no_files_or_outputs(scan):
    directory, outputs = scan("disabled", {"risk_score": 0, "issues": []}, INPUT_BADGE="false")
    assert outputs["scan-status"] == "completed"
    assert not {"badge-svg", "badge-json"} & outputs.keys()
    assert not list(directory.glob("badge.*"))
