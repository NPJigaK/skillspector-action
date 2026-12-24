import re
from pathlib import Path

import yaml


def test_readme_documents_core_usage_and_security_notes() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")

    assert "github/actions/workflow/status/NPJigaK/skillspector-action/ci.yml" in readme
    assert "github/v/release/NPJigaK/skillspector-action" in readme
    assert "bundled%20SkillSpector-v2.14.0" in readme
    assert "github/v/release/NVIDIA/SkillSpector" in readme
    assert "display_name=tag&sort=date&label=upstream%20latest" in readme
    assert "pinned to its full upstream commit" in readme
    assert "507556b02a3025923859f9e6bc3b539d46ef8c4e" in readme
    assert "NPJigaK/skillspector-action@v1" in readme
    assert "permissions:" in readme
    assert "security-events: write" in readme
    assert "fail-on: none" in readme
    assert "changed-only" in readme
    assert "pull_request_target" in readme
    assert "LLM" in readme
    assert "baseline" in readme
    assert "## Status badge" in readme
    assert "actions/workflows/skillspector.yml/badge.svg?branch=main" in readme
    assert "not a security certification" in readme
    assert "## Version and update policy" in readme
    assert "`@v1` reference is a moving major tag" in readme
    assert "After the maintenance PR is merged and CI passes on `main`" in readme
    assert "updates `@v1`, and verifies the published scanner version" in readme
    assert re.search(r"NPJigaK/skillspector-action@v1\.\d+\.\d+", readme)
    assert "NPJigaK/skillspector-action@<full-commit-sha>" in readme
    assert "docs/advanced-usage.md" in readme
    assert "docs/maintainer.md" in readme


def test_quick_start_uses_read_only_permissions_and_fails_on_critical_finding() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    example = readme.split("## Quick start", 1)[1].split("```yaml\n", 1)[1].split("```", 1)[0]
    workflow = yaml.load(example, Loader=yaml.BaseLoader)

    assert set(workflow["on"]) == {"pull_request", "push"}
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["scan"]["steps"]
    assert len(steps) == 2
    assert steps[0]["uses"].startswith("actions/checkout@")
    assert steps[1] == {
        "uses": "NPJigaK/skillspector-action@v1",
        "with": {"fail-on": "critical"},
    }


def test_readme_links_to_example_repositories_and_workflows() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")

    for repo in ("deadlock-uradori", "jq-cli-skill", "minecraft-modeling-skill"):
        url = f"https://github.com/NPJigaK/{repo}"
        assert f"]({url})" in readme
        assert f"]({url}/blob/main/.github/workflows/skillspector.yml)" in readme


def test_readme_documents_inputs_and_outputs() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    action = yaml.safe_load(Path("action.yml").read_text(encoding="utf-8"))

    for section in ("inputs", "outputs"):
        table = readme.split(f"## {section.title()}\n", 1)[1].split("\n## ", 1)[0]
        documented = set(re.findall(r"^\| `([^`]+)` \|", table, re.MULTILINE))
        expected = set(action[section])
        if section == "inputs":
            expected.remove("image")  # Development override documented in the maintainer guide.
        assert documented == expected


def test_readme_excludes_maintainer_and_internal_runtime_details() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")

    assert "Release process" not in readme
    assert "ghcr.io/npjigak/skillspector-action" not in readme
    assert "`image`" not in readme
    assert "public packages" not in readme


def test_advanced_usage_doc_contains_power_user_details() -> None:
    doc = Path("docs/advanced-usage.md").read_text(encoding="utf-8")

    for text in ["baseline", "exclude", "LLM", "pin", "message_hash"]:
        assert text in doc


def test_maintainer_doc_contains_release_and_runtime_details() -> None:
    doc = Path("docs/maintainer.md").read_text(encoding="utf-8")

    for text in ["Release process", "GHCR", "ghcr.io/npjigak/skillspector-action", "sha-<commit>", "`image`"]:
        assert text in doc
