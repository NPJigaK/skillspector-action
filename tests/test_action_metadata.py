import tomllib
from pathlib import Path

import yaml

from skillspector_action import __version__
from skillspector_action.config import Config


def test_python_package_version_matches_runtime_version() -> None:
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    assert pyproject["project"]["version"] == __version__


def test_action_metadata_declares_inputs_outputs_and_composite_runtime() -> None:
    action = yaml.safe_load(Path("action.yml").read_text(encoding="utf-8"))

    assert action["runs"]["using"] == "composite"
    for input_name in [
        "path",
        "changed-only",
        "on-empty",
        "fail-on",
        "min-score",
        "max-findings",
        "count-severity",
        "upload-sarif",
        "exclude",
        "baseline",
        "llm",
        "artifact-name",
        "image",
    ]:
        assert input_name in action["inputs"]

    scan = next(step for step in action["runs"]["steps"] if step.get("id") == "scan")
    assert scan["env"]["INPUT_ON_EMPTY"] == "${{ inputs.on-empty }}"
    assert scan["env"]["INPUT_MAX_FINDINGS"] == "${{ inputs.max-findings }}"
    assert scan["env"]["INPUT_COUNT_SEVERITY"] == "${{ inputs.count-severity }}"
    for name in ("fail-on-assessment", "badge", "badge-label", "badge-format"):
        env = "INPUT_" + name.replace("-", "_").upper()
        assert scan["env"][env] == "${{ inputs." + name + " }}"
        assert f"-e {env}\n" in Path("scripts/run-action.sh").read_text(encoding="utf-8")

    for output_name in ["sarif", "json", "markdown", "risk-score", "risk-severity", "findings-count", "scanned-count"]:
        assert output_name in action["outputs"]

    assert action["outputs"]["risk-score"]["value"] == "${{ steps.scan.outputs['risk-score'] }}"
    assert action["outputs"]["risk-severity"]["value"] == "${{ steps.scan.outputs['risk-severity'] }}"
    assert action["outputs"]["findings-count"]["value"] == "${{ steps.scan.outputs['findings-count'] }}"
    assert action["outputs"]["scanned-count"]["value"] == "${{ steps.scan.outputs['scanned-count'] }}"
    assert action["outputs"]["scan-scope"]["value"] == "${{ steps.scan.outputs['scan-scope'] }}"
    assert action["outputs"]["scan-status"]["value"] == "${{ steps.scan.outputs['scan-status'] }}"
    assert action["outputs"]["scan-reason"]["value"] == "${{ steps.scan.outputs['scan-reason'] }}"
    assert action["outputs"]["policy-failed"]["value"] == "${{ steps.scan.outputs['policy-failed'] }}"
    for name in (
        "assessment-severity", "critical-count", "high-count", "medium-count", "low-count",
        "info-count", "badge-svg", "badge-json", "feedback-json",
    ):
        assert action["outputs"][name]["value"] == "${{ steps.scan.outputs['" + name + "'] }}"


def test_action_defaults_leave_failure_thresholds_unset(tmp_path: Path) -> None:
    inputs = yaml.safe_load(Path("action.yml").read_text(encoding="utf-8"))["inputs"]
    assert inputs["on-empty"]["default"] == ""
    assert inputs["fail-on"]["default"] == "none"
    assert inputs["min-score"]["default"] == ""
    assert inputs["max-findings"]["default"] == ""
    assert inputs["count-severity"]["default"] == "all"
    assert inputs["fail-on-assessment"]["default"] == "none"
    assert inputs["badge"]["default"] == "false"
    assert inputs["badge-format"]["default"] == "summary"
    assert inputs["badge-label"]["default"] == "SkillSpector"

    config = Config.from_env({"GITHUB_WORKSPACE": str(tmp_path)})
    assert config.fail_on == "none"
    assert config.min_score is None
    assert config.fail_on_assessment == "none"
    assert not config.badge


def test_action_metadata_uploads_artifacts_and_sarif() -> None:
    action_text = Path("action.yml").read_text(encoding="utf-8")

    assert "actions/upload-artifact@v7" in action_text
    assert "github/codeql-action/upload-sarif@v4" in action_text
    assert "docker://ghcr.io/npjigak/skillspector-action:v1" not in action_text
    assert "scripts/run-action.sh" in action_text


def test_artifact_upload_uses_only_the_three_scan_report_outputs() -> None:
    action = yaml.safe_load(Path("action.yml").read_text(encoding="utf-8"))
    upload = next(step for step in action["runs"]["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))

    assert upload["if"] == (
        "${{ always() && inputs.artifact-name != '' && "
        "steps.scan.outputs.json != '' && steps.scan.outputs.sarif != '' && steps.scan.outputs.markdown != '' }}"
    )
    assert upload["with"]["path"].splitlines() == [
        "${{ steps.scan.outputs.json }}",
        "${{ steps.scan.outputs.sarif }}",
        "${{ steps.scan.outputs.markdown }}",
    ]
    assert upload["with"]["if-no-files-found"] == "error"


def test_run_action_script_resolves_sha_pinned_image() -> None:
    script = Path("scripts/run-action.sh").read_text(encoding="utf-8")

    assert "sha-${ACTION_REF}" in script
    assert '${workspace}:${workspace}:ro' in script
    assert '-e "GITHUB_WORKSPACE=${workspace}"' in script
    assert "INPUT_LLM" in script
    assert "-e INPUT_ON_EMPTY" in script
    assert "-e INPUT_MAX_FINDINGS" in script
    assert "-e INPUT_COUNT_SEVERITY" in script
    assert "OPENAI_API_KEY" in script
    assert "NVIDIA_API_KEY" in script


def test_container_entrypoint_uses_isolated_python() -> None:
    entrypoint = Path("scripts/entrypoint.sh").read_text(encoding="utf-8")

    assert "exec python -I -B -u -m skillspector_action" in entrypoint.splitlines()
