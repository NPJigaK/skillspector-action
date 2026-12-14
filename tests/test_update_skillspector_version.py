import base64
import importlib.util
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location(
    "update_skillspector_version", SCRIPTS / "update-skillspector-version.py"
)
assert SPEC is not None and SPEC.loader is not None
UPDATER = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = UPDATER
SPEC.loader.exec_module(UPDATER)

SkillSpectorPin = UPDATER.SkillSpectorPin
latest_release = UPDATER.latest_release
resolve_pin = UPDATER.resolve_pin
update_files = UPDATER.update_files


class FakeGitHubClient:
    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.paths: list[str] = []

    def get_json(self, path: str) -> Any:
        self.paths.append(path)
        return self.responses[path]


def _upstream_responses() -> dict[str, Any]:
    release_tag = "v2.13.0"
    annotated_tag_sha = "a" * 40
    commit_sha = "b" * 40
    pyproject = "[project]\nname = 'skillspector'\nversion = '2.13.0'\n"
    encoded_pyproject = base64.b64encode(pyproject.encode("utf-8")).decode("ascii")
    return {
        "/repos/NVIDIA/SkillSpector/releases/latest": {
            "tag_name": release_tag,
            "published_at": "2026-02-01T00:00:00Z",
            "created_at": "2026-02-01T00:00:00Z",
            "draft": False,
            "prerelease": False,
            "html_url": f"https://github.com/NVIDIA/SkillSpector/releases/tag/{release_tag}",
            "id": 2,
        },
        f"/repos/NVIDIA/SkillSpector/git/ref/tags/{release_tag}": {
            "object": {"type": "tag", "sha": annotated_tag_sha}
        },
        f"/repos/NVIDIA/SkillSpector/git/tags/{annotated_tag_sha}": {
            "object": {"type": "commit", "sha": commit_sha}
        },
        f"/repos/NVIDIA/SkillSpector/contents/pyproject.toml?ref={release_tag}": {
            "encoding": "base64",
            "content": encoded_pyproject,
        },
    }


def test_resolve_pin_uses_github_latest_and_peels_annotated_tag() -> None:
    client = FakeGitHubClient(_upstream_responses())

    pin = resolve_pin(client)

    assert pin.tag == "v2.13.0"
    assert pin.version == "2.13.0"
    assert pin.sha == "b" * 40
    assert pin.prerelease is False
    assert "/repos/NVIDIA/SkillSpector/releases/latest" in client.paths


def test_latest_release_rejects_unexpected_prerelease() -> None:
    client = FakeGitHubClient(_upstream_responses())
    client.responses["/repos/NVIDIA/SkillSpector/releases/latest"]["prerelease"] = True

    with pytest.raises(UPDATER.UpdateError, match="unexpectedly draft or prerelease"):
        latest_release(client)


def test_replace_once_rejects_ambiguous_matches() -> None:
    with pytest.raises(UPDATER.UpdateError, match="exactly one test value"):
        UPDATER._replace_once(
            "value=one\nvalue=two\n",
            r"^value=.*$",
            "value=updated",
            "test value",
        )


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.12-slim-bookworm\n"
        "ARG SKILLSPECTOR_VERSION=2.12.0\n"
        "ARG SKILLSPECTOR_REF=" + "c" * 40 + "\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "[![Bundled SkillSpector](https://img.shields.io/badge/bundled%20SkillSpector-v2.12.0-76B900?logo=nvidia&logoColor=white)](https://github.com/NVIDIA/SkillSpector/releases/tag/v2.12.0)\n"
        "The runtime image currently bundles SkillSpector **v2.12.0**, pinned to its full upstream commit for reproducible builds. Compare the badges.\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_workflows.py").write_text(
        'PINNED_SKILLSPECTOR_VERSION = "2.12.0"\n'
        'PINNED_SKILLSPECTOR_REF = "' + "c" * 40 + '"\n\n\n'
        "def test_placeholder() -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "tests" / "test_readme.py").write_text(
        '    assert "bundled%20SkillSpector-v2.12.0" in readme\n'
        f'    assert "{"c" * 40}" in readme\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "1.1.1"\n\n[tool.example]\nversion = "1.1.1"\n',
        encoding="utf-8",
    )
    package = tmp_path / "src" / "skillspector_action"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "1.1.1"\n', encoding="utf-8")
    return tmp_path


def test_update_files_updates_pin_and_action_version_idempotently(checkout: Path) -> None:
    pin = resolve_pin(FakeGitHubClient(_upstream_responses()))

    result = update_files(checkout, pin)
    repeated = update_files(checkout, pin)

    assert result.changed is True
    assert result.action_version == "1.1.2"
    assert repeated.changed is False
    assert repeated.action_version is None

    dockerfile = (checkout / "Dockerfile").read_text(encoding="utf-8")
    readme = (checkout / "README.md").read_text(encoding="utf-8")
    workflow_tests = (checkout / "tests" / "test_workflows.py").read_text(encoding="utf-8")
    readme_tests = (checkout / "tests" / "test_readme.py").read_text(encoding="utf-8")
    pyproject = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))
    package = (checkout / "src" / "skillspector_action" / "__init__.py").read_text(encoding="utf-8")
    assert "ARG SKILLSPECTOR_VERSION=2.13.0" in dockerfile
    assert f"ARG SKILLSPECTOR_REF={'b' * 40}" in dockerfile
    assert "bundled%20SkillSpector-v2.13.0" in readme
    assert "releases/tag/v2.13.0" in readme
    assert f"[`{'b' * 40}`](https://github.com/NVIDIA/SkillSpector/commit/{'b' * 40}). Compare the badges." in readme
    assert 'PINNED_SKILLSPECTOR_VERSION = "2.13.0"' in workflow_tests
    assert f'PINNED_SKILLSPECTOR_REF = "{'b' * 40}"' in workflow_tests
    assert f'PINNED_SKILLSPECTOR_REF = "{'b' * 40}"\n\n\ndef test_placeholder' in workflow_tests
    assert 'bundled%20SkillSpector-v2.13.0' in readme_tests
    assert f'assert "{"b" * 40}" in readme' in readme_tests
    assert pyproject["project"]["version"] == "1.1.2"
    assert pyproject["tool"]["example"]["version"] == "1.1.1"
    assert package == '__version__ = "1.1.2"\n'


@pytest.mark.parametrize("sha", ["c" * 40, "b" * 40])
def test_only_a_changed_docker_pin_bumps_the_action_version(checkout: Path, sha: str) -> None:
    pin = SkillSpectorPin(
        tag="v2.12.0",
        version="2.12.0",
        sha=sha,
        release_url="https://github.com/NVIDIA/SkillSpector/releases/tag/v2.12.0",
        prerelease=False,
    )

    result = update_files(checkout, pin)

    # The README fixture gains a commit link even when the Docker pin matches.
    expected_version = "1.1.1" if sha == "c" * 40 else "1.1.2"
    assert result.changed is True
    assert result.action_version == (None if sha == "c" * 40 else expected_version)
    pyproject = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))
    package = (checkout / "src" / "skillspector_action" / "__init__.py").read_text(encoding="utf-8")
    assert pyproject["project"]["version"] == expected_version
    assert package == f'__version__ = "{expected_version}"\n'


@pytest.mark.parametrize(
    ("project_version", "package_version", "message"),
    [
        ("1.1.1", "1.1.2", "matching project.version"),
        ("1.1.1rc1", "1.1.1rc1", "must be major.minor.patch"),
        ("1.1.01", "1.1.01", "must be major.minor.patch"),
    ],
)
def test_invalid_action_versions_leave_the_checkout_unchanged(
    checkout: Path, project_version: str, package_version: str, message: str
) -> None:
    (checkout / "pyproject.toml").write_text(f'[project]\nversion = "{project_version}"\n', encoding="utf-8")
    (checkout / "src" / "skillspector_action" / "__init__.py").write_text(
        f'__version__ = "{package_version}"\n', encoding="utf-8"
    )
    originals = {path: path.read_bytes() for path in checkout.rglob("*") if path.is_file()}
    pin = resolve_pin(FakeGitHubClient(_upstream_responses()))

    with pytest.raises(UPDATER.UpdateError, match=re.escape(message)):
        update_files(checkout, pin)

    assert all(path.read_bytes() == original for path, original in originals.items())


def test_cli_outputs_action_tag_only_for_a_new_patch(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(UPDATER, "GitHubClient", lambda *_: FakeGitHubClient(_upstream_responses()))
    output = checkout / "github-output"
    args = ["--repo-root", str(checkout), "--github-output", str(output)]

    assert UPDATER.main(args) == 0
    assert "changed=true" in output.read_text(encoding="utf-8").splitlines()
    assert "action_tag=v1.1.2" in output.read_text(encoding="utf-8").splitlines()

    output.unlink()
    assert UPDATER.main(args) == 0
    assert "changed=false" in output.read_text(encoding="utf-8").splitlines()
    assert "action_tag=" not in output.read_text(encoding="utf-8")


def test_update_workflow_is_scheduled_manual_canonical_and_sha_pinned() -> None:
    workflow = (Path(__file__).parents[1] / ".github" / "workflows" / "update-skillspector.yml").read_text(
        encoding="utf-8"
    )
    assert "schedule:" in workflow
    assert "workflow_dispatch:" in workflow
    assert "contents: write" in workflow
    assert "pull-requests: write" in workflow
    assert "github.repository == 'NPJigaK/skillspector-action'" in workflow
    assert "persist-credentials: false" in workflow
    assert "branch: automation/update-skillspector" in workflow
    assert "delete-branch: false" in workflow
    assert "python -m pytest -q" in workflow
    assert "docker build -t skillspector-action:update-test ." in workflow
    assert "scripts/smoke-test-image.sh skillspector-action:update-test" in workflow
    assert "steps.pin.outputs.action_tag" in workflow
    action_refs = re.findall(r"^\s+uses:\s+[^@\s]+@([0-9a-f]+)", workflow, flags=re.MULTILINE)
    assert action_refs
    assert all(len(ref) == 40 for ref in action_refs)
    assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in action_refs)


@pytest.mark.parametrize("bad_version", ["../2.0.0", "2.0.0\nrun: evil", ""])
def test_fixture_versions_cannot_become_shell_or_output_injection(bad_version: str) -> None:
    # This documents the contract enforced before a package version is placed
    # into Dockerfile, README, and the PR title/output.
    assert UPDATER.VERSION_PATTERN.fullmatch(bad_version) is None


@pytest.mark.parametrize(
    ("version", "tag", "expected_badge", "expected_tag_path"),
    [
        ("2.14.0+cu12", "v2.14.0+cu12", "v2.14.0%2Bcu12", "v2.14.0%2Bcu12"),
        ("2.14.0-rc1", "v2.14.0-rc1", "v2.14.0--rc1", "v2.14.0-rc1"),
        ("2.14.0_rc1", "v2.14.0_rc1", "v2.14.0__rc1", "v2.14.0_rc1"),
        ("2.14.0", "release/2.14.0+build", "v2.14.0", "release%2F2.14.0%2Bbuild"),
    ],
)
def test_updated_badge_roundtrips_version_and_release_tag(
    checkout: Path, version: str, tag: str, expected_badge: str, expected_tag_path: str
) -> None:
    from urllib.parse import unquote, urlsplit

    pin = SkillSpectorPin(tag=tag, version=version, sha='b' * 40,
                          release_url='https://github.com/NVIDIA/SkillSpector/releases/tag/x',
                          prerelease=False)
    update_files(checkout, pin)
    readme = (checkout / 'README.md').read_text(encoding='utf-8')
    line = next(line for line in readme.splitlines() if line.startswith('[![Bundled SkillSpector]'))
    badge_url, release_url = re.search(r'\]\((https://img\.shields\.io/[^)]+)\)\]\(([^)]+)\)', line).groups()
    encoded_message = urlsplit(badge_url).path.removeprefix('/badge/bundled%20SkillSpector-').removesuffix('-76B900')
    assert encoded_message == expected_badge
    assert urlsplit(release_url).path == f"/NVIDIA/SkillSpector/releases/tag/{expected_tag_path}"
    # Shields' static path uses doubled hyphens and underscores for literals.
    assert re.fullmatch(r'(?:[^_-]|--|__)*', unquote(encoded_message))
    message = unquote(encoded_message).replace('--', '-').replace('__', '_')
    assert message == f'v{version}'
    assert unquote(urlsplit(release_url).path.removeprefix('/NVIDIA/SkillSpector/releases/tag/')) == tag
    generated_test = (checkout / 'tests' / 'test_readme.py').read_text(encoding='utf-8')
    assert f'bundled%20SkillSpector-{encoded_message}' in generated_test
