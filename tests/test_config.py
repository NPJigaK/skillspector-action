from pathlib import Path

import pytest

from skillspector_action.__main__ import main
from skillspector_action.config import Config


@pytest.mark.parametrize("inputs", [{}, {"INPUT_MAX_FINDINGS": " ", "INPUT_COUNT_SEVERITY": "", "INPUT_FAIL_ON": " "}])
def test_threshold_defaults(tmp_path: Path, inputs: dict[str, str]) -> None:
    config = Config.from_env({"GITHUB_WORKSPACE": str(tmp_path), **inputs})

    assert config.max_findings is None
    assert config.count_severity == "all"
    assert config.fail_on == "none"


@pytest.mark.parametrize(("value", "expected"), [("0", 0), ("  0012\t", 12)])
def test_max_findings(value: str, expected: int) -> None:
    assert Config.from_env({"INPUT_MAX_FINDINGS": value}).max_findings == expected


@pytest.mark.parametrize("severity", ["all", "info", "low", "medium", "high", "critical"])
def test_count_severity_without_limit(severity: str) -> None:
    config = Config.from_env({"INPUT_COUNT_SEVERITY": f" {severity.upper()} "})

    assert config.count_severity == severity
    assert config.max_findings is None


@pytest.mark.parametrize("severity", ["none", "low", "medium", "high", "critical"])
def test_fail_on(severity: str) -> None:
    config = Config.from_env({"INPUT_FAIL_ON": f" {severity.upper()} "})

    assert config.fail_on == severity


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *[("INPUT_MAX_FINDINGS", value) for value in ("-1", "+1", "1.0", "1_000", "1 2", "１２", "abc")],
        *[("INPUT_COUNT_SEVERITY", value) for value in ("none", "note", "warning", "error")],
        *[("INPUT_FAIL_ON", value) for value in ("all", "info", "note", "warning", "error")],
    ],
)
def test_cli_rejects_invalid_threshold_before_scan(monkeypatch, capsys, name: str, value: str) -> None:
    monkeypatch.delenv("INPUT_MAX_FINDINGS", raising=False)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr("skillspector_action.__main__.run_action", lambda _: pytest.fail("invalid input reached runner"))

    assert main() == 2

    error = capsys.readouterr().err
    assert name in error
    assert "Traceback" not in error
