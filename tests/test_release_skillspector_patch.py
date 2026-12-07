import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "release_skillspector_patch", ROOT / "scripts/release-skillspector-patch.py"
)
assert SPEC is not None and SPEC.loader is not None
RELEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELEASE)

OLD_COMMIT = "a" * 40
NEW_COMMIT = "b" * 40
OLD_DIGEST = "sha256:" + "a" * 64
NEW_DIGEST = "sha256:" + "b" * 64


def test_candidate_compares_the_entire_merged_pr(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    RELEASE.command("git", "init", "-q")
    RELEASE.command("git", "config", "user.name", "Release Test")
    RELEASE.command("git", "config", "user.email", "release-test@example.com")

    def commit(message: str) -> None:
        RELEASE.command("git", "add", ".")
        RELEASE.command("git", "-c", "commit.gpgsign=false", "commit", "-qm", message)

    def write_pins(action: str, scanner: str, sha: str) -> None:
        Path("Dockerfile").write_text(f"ARG SKILLSPECTOR_VERSION={scanner}\nARG SKILLSPECTOR_REF={sha}\n")
        Path("pyproject.toml").write_text(f'[project]\nversion = "{action}"\n')
        Path("src/skillspector_action/__init__.py").write_text(f'__version__ = "{action}"\n')

    Path("src/skillspector_action").mkdir(parents=True)
    write_pins("1.1.1", "2.13.9", OLD_COMMIT)
    commit("Previous Action release")
    base = RELEASE.command("git", "rev-parse", "HEAD")

    Path("README.md").write_text("Maintenance notes\n")
    commit("Document the pin")
    assert RELEASE.candidate_version(base) is None

    write_pins("1.1.2", "2.14.0", NEW_COMMIT)
    commit("Update the pin and Action version")
    Path("README.md").write_text("Updated maintenance notes\n")
    commit("Amend the maintenance notes")
    assert RELEASE.candidate_version(base) == ("v1.1.2", "2.14.0", NEW_COMMIT)


class ReleaseState:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.latest = "v1.1.1"
        self.git_tags = {"v1": OLD_COMMIT, self.latest: OLD_COMMIT}
        self.image_tags = {tag: OLD_DIGEST for tag in (*RELEASE.MAJOR_ALIASES, self.latest)}
        self.verification_fails = False
        self.release_request_fails = False
        self.accept_failed_request = False
        self.verified = False
        monkeypatch.setattr(RELEASE, "tag_ref", self.tag_ref)
        monkeypatch.setattr(RELEASE, "push_tag", self.push_tag)
        monkeypatch.setattr(RELEASE, "verify_public_action", self.verify)
        monkeypatch.setattr(RELEASE, "command", self.command)

    def tag_ref(self, tag: str, *, peel: bool = False) -> str | None:
        return self.git_tags.get(tag)

    def push_tag(self, tag: str, commit: str, current: str | None) -> None:
        assert self.git_tags.get(tag) == current
        self.git_tags[tag] = commit

    def digest(self, tag: str) -> str | None:
        return self.image_tags.get(tag)

    def point_to(self, tag: str, digest: str) -> None:
        self.image_tags[tag] = digest

    def verify(self, commit: str, version: str, digest: str) -> str:
        assert (commit, version, digest) == (NEW_COMMIT, "2.14.0", NEW_DIGEST)
        assert self.git_tags["v1"] == self.git_tags["v1.1.2"] == NEW_COMMIT
        assert all(self.image_tags[tag] == NEW_DIGEST for tag in (*RELEASE.MAJOR_ALIASES, "v1.1.2", "1.1.2"))
        if self.verification_fails:
            raise RELEASE.ReleaseError("Fixture reported an unexpected scanner version")
        self.verified = True
        return "https://github.com/NPJigaK/skillspector-action/actions/runs/42"

    def command(self, *args: str, timeout: int | None = None) -> str:
        if args[:2] == ("git", "rev-parse"):
            return NEW_COMMIT
        if args[:2] == ("git", "fetch"):
            assert args[-1] == OLD_COMMIT
            return ""
        if args[:3] == ("gh", "release", "view"):
            return self.latest
        if args[:3] == ("gh", "release", "create"):
            assert self.verified
            assert "https://github.com/NPJigaK/skillspector-action/actions/runs/42" in args[-1]
            if not self.release_request_fails or self.accept_failed_request:
                self.latest = args[3]
            if self.release_request_fails:
                raise subprocess.CalledProcessError(1, args)
            return ""
        raise AssertionError(args)

    def publish(self) -> None:
        RELEASE.publish(self, "v1.1.2", "2.14.0", NEW_DIGEST, "97")


def test_verification_failure_restores_moving_tags_and_retry_reuses_patch(monkeypatch) -> None:
    state = ReleaseState(monkeypatch)
    state.verification_fails = True
    with pytest.raises(RELEASE.ReleaseError, match="unexpected scanner version"):
        state.publish()

    assert state.latest == "v1.1.1"
    assert state.git_tags == {"v1": OLD_COMMIT, "v1.1.1": OLD_COMMIT, "v1.1.2": NEW_COMMIT}
    assert all(state.image_tags[tag] == OLD_DIGEST for tag in RELEASE.MAJOR_ALIASES)
    assert state.image_tags["v1.1.2"] == NEW_DIGEST

    state.verification_fails = False
    state.publish()
    assert state.latest == "v1.1.2"

    state.verified = False
    state.publish()
    assert not state.verified


@pytest.mark.parametrize("accepted", [False, True])
def test_release_request_failure_reconciles_before_rollback(monkeypatch, accepted: bool) -> None:
    state = ReleaseState(monkeypatch)
    state.release_request_fails = True
    state.accept_failed_request = accepted
    if accepted:
        state.publish()
        assert state.latest == "v1.1.2"
        assert state.git_tags["v1"] == NEW_COMMIT
    else:
        with pytest.raises(subprocess.CalledProcessError):
            state.publish()
        assert state.latest == "v1.1.1"
        assert state.git_tags["v1"] == OLD_COMMIT
        assert all(state.image_tags[tag] == OLD_DIGEST for tag in RELEASE.MAJOR_ALIASES)


def test_patch_tag_conflict_leaves_moving_tags_untouched(monkeypatch) -> None:
    state = ReleaseState(monkeypatch)
    state.git_tags["v1.1.2"] = "c" * 40
    with pytest.raises(RELEASE.ReleaseError, match="another commit"):
        state.publish()
    assert state.git_tags["v1"] == OLD_COMMIT
    assert all(state.image_tags[tag] == OLD_DIGEST for tag in RELEASE.MAJOR_ALIASES)


def test_public_verification_is_dispatched_with_exact_release_inputs(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "NPJigaK/skillspector-action")
    api = "repos/NPJigaK/skillspector-action/actions"

    def command(*args, payload=None, timeout=None):
        if args[2] == "--method":
            assert f"{api}/workflows/verify-published-v1.yml/dispatches" in args
            assert payload == {"ref": "main", "inputs": {
                "release_commit": NEW_COMMIT, "skillspector_version": "2.14.0", "image_digest": NEW_DIGEST,
            }}
            return json.dumps({"workflow_run_id": 42, "html_url": "https://example.com/actions/runs/42"})
        if args[2] == f"{api}/runs/42":
            return json.dumps({"status": "completed", "conclusion": "success"})
        assert args[2] == f"{api}/runs/42/jobs"
        return json.dumps({"jobs": [{"conclusion": "success"}]})

    monkeypatch.setattr(RELEASE, "command", command)
    assert RELEASE.verify_public_action(NEW_COMMIT, "2.14.0", NEW_DIGEST).endswith("/42")


def test_release_workflow_runs_after_main_ci_and_smoke_uses_the_public_action() -> None:
    workflows = ROOT / ".github/workflows"
    release_workflow = yaml.load((workflows / "release-skillspector-patch.yml").read_text(), Loader=yaml.BaseLoader)
    assert release_workflow["on"]["workflow_run"] == {
        "workflows": ["CI"], "branches": ["main"], "types": ["completed"],
    }
    candidate = release_workflow["jobs"]["candidate"]
    assert "github.event.workflow_run.conclusion == 'success'" in candidate["if"]
    assert "github.event.workflow_run.event == 'push'" in candidate["if"]
    assert ".head.ref == \"automation/update-skillspector\"" in candidate["steps"][0]["run"]
    assert release_workflow["jobs"]["publish"]["needs"] == "candidate"

    verifier = yaml.load((workflows / "verify-published-v1.yml").read_text(), Loader=yaml.BaseLoader)
    assert verifier["permissions"] == {"contents": "read"}
    assert set(verifier["on"]["workflow_dispatch"]["inputs"]) == {
        "release_commit", "skillspector_version", "image_digest",
    }
    scan = next(step for step in verifier["jobs"]["verify"]["steps"] if step.get("id") == "scan")
    assert scan["uses"] == "NPJigaK/skillspector-action@v1"
    assert "image" not in scan["with"]
