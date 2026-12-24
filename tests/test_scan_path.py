import json
import os
import subprocess
from pathlib import Path

import pytest

from skillspector_action.__main__ import main
from skillspector_action.config import Config
from skillspector_action.runner import ScanResult, run_action


def _set_scan_inputs(monkeypatch, workspace: Path, path: str, changed_only: bool = False) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(workspace))
    monkeypatch.setenv("INPUT_PATH", path)
    monkeypatch.setenv("INPUT_OUTPUT_DIR", "skillspector-results")
    monkeypatch.setenv("INPUT_CHANGED_ONLY", str(changed_only).lower())
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request" if changed_only else "push")
    monkeypatch.setenv("INPUT_FAIL_ON", "high")
    monkeypatch.setenv("INPUT_MIN_SCORE", "")
    monkeypatch.setenv("INPUT_ON_EMPTY", "skip")
    monkeypatch.setenv("INPUT_LLM", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(workspace / "github-output.txt"))


@pytest.mark.parametrize("changed_only", [False, True])
@pytest.mark.parametrize(
    ("path", "diagnostic"),
    [("skillspector-results", "does not exist"), ("notes.txt", "must be a directory or a SKILL.md file")],
)
def test_cli_rejects_invalid_path_before_discovery(
    tmp_path: Path, monkeypatch, capsys, path: str, diagnostic: str, changed_only: bool
) -> None:
    if path == "notes.txt":
        (tmp_path / path).write_text("notes\n", encoding="utf-8")
    _set_scan_inputs(monkeypatch, tmp_path, path, changed_only=changed_only)
    monkeypatch.setattr(
        "skillspector_action.runner._discover_targets", lambda _: pytest.fail("invalid path reached discovery")
    )

    assert main() == 2

    error = capsys.readouterr().err
    assert path in error and diagnostic in error
    assert "Traceback" not in error
    assert not (tmp_path / "skillspector-results").exists()
    assert not (tmp_path / "github-output.txt").exists()


@pytest.mark.parametrize("kind", ["directory", "manifest"])
def test_cli_rejects_unreadable_scan_target(tmp_path: Path, monkeypatch, capsys, kind: str) -> None:
    if kind == "directory":
        target = tmp_path / "skills"
        target.mkdir()
        scan_directory = os.scandir

        def refuse_directory(path):
            if path == target:
                raise PermissionError("permission denied")
            return scan_directory(path)

        monkeypatch.setattr(os, "scandir", refuse_directory)
    else:
        target = tmp_path / "SKILL.md"
        target.write_text("# Skill\n", encoding="utf-8")
        open_file = Path.open

        def refuse_manifest(path, *args, **kwargs):
            if path == target:
                raise PermissionError("permission denied")
            return open_file(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", refuse_manifest)
    _set_scan_inputs(monkeypatch, tmp_path, target.name)
    monkeypatch.setattr(
        "skillspector_action.runner.run_skillspector", lambda *_: pytest.fail("unreadable path reached the scanner")
    )

    assert main() == 2

    error = capsys.readouterr().err
    assert target.name in error and "Cannot read" in error
    assert not (tmp_path / "skillspector-results").exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="requires a non-root POSIX user")
def test_cli_rejects_directory_without_search_permission(tmp_path: Path, monkeypatch, capsys) -> None:
    target = tmp_path / "restricted"
    target.mkdir()
    _set_scan_inputs(monkeypatch, tmp_path, target.name)
    target.chmod(0o600)
    try:
        assert main() == 2
    finally:
        target.chmod(0o700)

    assert "Cannot read" in capsys.readouterr().err


@pytest.mark.parametrize("changed_only", [False, True])
def test_valid_scan_with_no_targets_succeeds_and_explains_why(
    tmp_path: Path, monkeypatch, capsys, changed_only: bool
) -> None:
    target = tmp_path / "skills"
    target.mkdir()
    if changed_only:
        (target / "SKILL.md").write_text("# Unchanged skill\n", encoding="utf-8")
        monkeypatch.setattr("skillspector_action.runner._changed_files_for_event", lambda _: [])
    output = tmp_path / "results"
    config = Config(path=target, output_dir=output, workspace=tmp_path, changed_only=changed_only, fail_on="high")

    assert run_action(config, scanner=lambda *_: pytest.fail("empty selection called the scanner")) == 0

    reports = json.loads((output / "results.json").read_text(encoding="utf-8"))
    assert reports["scanned_count"] == 0
    expected = "No changed skills matched" if changed_only else "No skills matched"
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("changed_only", [False, True])
@pytest.mark.parametrize("file_input", [False, True])
def test_valid_path_selects_a_skill(tmp_path: Path, monkeypatch, changed_only: bool, file_input: bool) -> None:
    skill = tmp_path / "skills"
    skill.mkdir()
    manifest = skill / "SKILL.md"
    manifest.write_text("# Skill\n", encoding="utf-8")
    selection = manifest if file_input else skill
    calls = []

    def scanner(target: Path, temporary: Path, use_llm: bool) -> ScanResult:
        calls.append(target)
        return ScanResult(
            json_report={"issues": [], "risk_assessment": {"score": 0}},
            sarif_report={
                "version": "2.1.0",
                "runs": [{"tool": {"driver": {"name": "skillspector"}}, "results": []}],
            },
        )

    if changed_only:
        monkeypatch.setattr("skillspector_action.runner._changed_files_for_event", lambda _: ["skills/SKILL.md"])
    config = Config(
        path=selection, output_dir=tmp_path / "results", workspace=tmp_path, changed_only=changed_only
    )

    assert run_action(config, scanner=scanner) == 0
    assert len(calls) == 1


@pytest.mark.skipif(os.name == "nt", reason="the composite runs its Docker wrapper on Linux")
@pytest.mark.parametrize("kind", ["missing", "unsupported-file", "directory", "manifest", "unreadable", "unsearchable"])
@pytest.mark.parametrize("temp_variable", ["RUNNER_TEMP", "TMPDIR"])
def test_wrapper_checks_the_path_before_creating_the_output_mount(
    tmp_path: Path, kind: str, temp_variable: str
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    output_root = tmp_path / "runner temp"
    output_root.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DOCKER_MARKER"\n', encoding="utf-8")
    docker.chmod(0o755)
    marker = tmp_path / "docker-called"
    old_output = workspace / "skillspector-results"
    input_path = old_output.name
    if kind == "unsupported-file":
        old_output.write_text("caller file\n", encoding="utf-8")
    elif kind == "directory":
        input_path = "skills to scan"
        (workspace / input_path).mkdir()
    elif kind == "manifest":
        manifest = workspace / "SKILL.md"
        manifest.write_text("# Skill\n", encoding="utf-8")
        input_path = str(manifest)
    elif kind in {"unreadable", "unsearchable"}:
        if os.geteuid() == 0:
            pytest.skip("requires a non-root POSIX user")
        old_output.mkdir()
        old_output.chmod(0o100 if kind == "unreadable" else 0o400)
    env = {
        **os.environ,
        "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
        "DOCKER_MARKER": str(marker),
        "GITHUB_WORKSPACE": str(workspace),
        "INPUT_PATH": input_path,
        "INPUT_ON_EMPTY": "skip",
        "RUNNER_TEMP": "",
        temp_variable: str(output_root),
        "INPUT_LLM": "false",
    }
    wrapper = Path(__file__).resolve().parents[1] / "scripts" / "run-action.sh"

    try:
        result = subprocess.run(["bash", str(wrapper)], cwd=workspace, env=env, capture_output=True, text=True)
    finally:
        if kind in {"unreadable", "unsearchable"}:
            old_output.chmod(0o700)

    if kind in {"directory", "manifest"}:
        assert result.returncode == 0, result.stderr
        output_dir, = output_root.iterdir()
        assert output_dir.is_dir()
        arguments = marker.read_text(encoding="utf-8").splitlines()
        assert f"INPUT_OUTPUT_DIR={output_dir}" in arguments
        assert f"{output_dir}:{output_dir}" in arguments
        assert not old_output.exists()
        return

    assert result.returncode == 2
    assert input_path in result.stderr
    if kind == "unsupported-file":
        assert "must be a directory or a SKILL.md file" in result.stderr
        assert old_output.read_text(encoding="utf-8") == "caller file\n"
    elif kind in {"unreadable", "unsearchable"}:
        assert "Cannot read scan path" in result.stderr
    else:
        assert "Check that it exists" in result.stderr
        assert not old_output.exists()
    assert not list(output_root.iterdir())
    assert not marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="the composite runs its Docker wrapper on Linux")
def test_wrapper_mounts_explicit_temporary_inputs_without_mounting_the_runner_temp(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner_temp = tmp_path / "runner temp"
    runner_temp.mkdir()
    generated_skill = runner_temp / "generated skill"
    generated_skill.mkdir()
    baseline = runner_temp / "approval baseline.json"
    baseline.write_text('{"findings": []}', encoding="utf-8")
    outputs = runner_temp / "github-output"
    summary = runner_temp / "github-summary"

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    docker.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_OUTPUT": str(outputs),
        "GITHUB_STEP_SUMMARY": str(summary),
        "INPUT_PATH": str(generated_skill),
        "INPUT_BASELINE": f"  {baseline}  ",
        "INPUT_CHANGED_ONLY": "false",
    }
    wrapper = Path(__file__).resolve().parents[1] / "scripts" / "run-action.sh"

    result = subprocess.run(["bash", str(wrapper)], cwd=workspace, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    arguments = result.stdout.splitlines()
    assert f"INPUT_PATH={generated_skill}" in arguments
    assert f"INPUT_BASELINE={baseline}" in arguments
    assert f"{generated_skill}:{generated_skill}:ro" in arguments
    assert f"{baseline}:{baseline}:ro" in arguments
    assert f"{outputs}:{outputs}" in arguments
    assert f"{summary}:{summary}" in arguments
    assert f"{runner_temp}:{runner_temp}" not in arguments
