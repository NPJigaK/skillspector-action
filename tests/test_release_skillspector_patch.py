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
REPOSITORY = "NPJigaK/skillspector-action"


def write_pins(action: str, scanner: str, sha: str) -> None:
    Path("src/skillspector_action").mkdir(parents=True, exist_ok=True)
    Path("Dockerfile").write_text(f"ARG SKILLSPECTOR_VERSION={scanner}\nARG SKILLSPECTOR_REF={sha}\n")
    Path("pyproject.toml").write_text(f'[project]\nversion = "{action}"\n')
    Path("src/skillspector_action/__init__.py").write_text(f'__version__ = "{action}"\n')


def test_candidate_compares_the_entire_merged_pr(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    RELEASE.command("git", "init", "-q")
    RELEASE.command("git", "config", "user.name", "Release Test")
    RELEASE.command("git", "config", "user.email", "release-test@example.com")

    def commit(message: str) -> None:
        RELEASE.command("git", "add", ".")
        RELEASE.command("git", "-c", "commit.gpgsign=false", "commit", "-qm", message)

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


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"head_sha": OLD_COMMIT},
        {"head_branch": "oneoff/candidate"},
        {"event": "pull_request"},
        {"conclusion": "failure"},
        {"head_repository": {"full_name": "fork/skillspector-action"}},
    ],
)
def test_manual_candidate_requires_successful_main_push_ci(tmp_path, monkeypatch, overrides: dict) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    write_pins("1.1.2", "2.13.9", OLD_COMMIT)
    run = {
        "head_sha": NEW_COMMIT,
        "head_branch": "main",
        "event": "push",
        "conclusion": "success",
        "head_repository": {"full_name": REPOSITORY},
        **overrides,
    }

    def command(*args, timeout):
        assert args == (
            "gh", "api", "--method", "GET", f"repos/{REPOSITORY}/actions/workflows/ci.yml/runs",
            "-f", "branch=main", "-f", "event=push", "-f", f"head_sha={NEW_COMMIT}", "-f", "status=success",
        )
        return json.dumps({"workflow_runs": [run]})

    monkeypatch.setattr(RELEASE, "command", command)

    if overrides:
        with pytest.raises(RELEASE.ReleaseError, match="CI must pass"):
            RELEASE.manual_candidate_version(NEW_COMMIT, NEW_COMMIT, "v1.1.2")
    else:
        assert RELEASE.manual_candidate_version(NEW_COMMIT, NEW_COMMIT, "v1.1.2") == (
            "v1.1.2", "2.13.9", OLD_COMMIT,
        )


def test_manual_candidate_matches_the_requested_commit_and_package_version(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    write_pins("1.1.2", "2.13.9", OLD_COMMIT)
    with pytest.raises(RELEASE.ReleaseError, match="does not match the checkout"):
        RELEASE.manual_candidate_version(NEW_COMMIT, OLD_COMMIT, "v1.1.2")
    with pytest.raises(RELEASE.ReleaseError, match="does not match the Action version"):
        RELEASE.manual_candidate_version(NEW_COMMIT, NEW_COMMIT, "v1.1.3")

    Path("src/skillspector_action/__init__.py").write_text('__version__ = "1.1.1"\n')
    with pytest.raises(RELEASE.ReleaseError, match="must match"):
        RELEASE.manual_candidate_version(NEW_COMMIT, NEW_COMMIT, "v1.1.2")


@pytest.mark.parametrize(
    ("publish", "expected_digest", "error"),
    [
        ("false", "", None),
        ("true", "", "requires the verified candidate"),
        ("true", OLD_DIGEST, "Verify the candidate again"),
        ("true", NEW_DIGEST, None),
    ],
)
def test_manual_verification_checks_digest_before_smoke(tmp_path, monkeypatch, publish, expected_digest, error) -> None:
    output = tmp_path / "workflow-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("EXPECTED_COMMIT", NEW_COMMIT)
    monkeypatch.setenv("EXPECTED_TAG", "v1.1.2")
    monkeypatch.setenv("PUBLISH_RELEASE", publish)
    monkeypatch.setenv("EXPECTED_IMAGE_DIGEST", expected_digest)
    monkeypatch.setattr(RELEASE, "manual_candidate_version", lambda *_: ("v1.1.2", "2.13.9", OLD_COMMIT))
    image = f"{RELEASE.IMAGE}@{NEW_DIGEST}"
    smoke_commands = []

    class CandidateRegistry:
        def digest(self, ref: str) -> str | None:
            assert ref in {"v1.1.2", f"sha-{NEW_COMMIT}"}
            return NEW_DIGEST if ref.startswith("sha-") else None

    def command(*args):
        if args[:2] == ("git", "rev-parse") or args[:3] == ("docker", "image", "inspect"):
            return NEW_COMMIT
        assert args[:2] == ("docker", "run") and image in args
        return '1.1.2\n' + json.dumps({"vcs_info": {"commit_id": OLD_COMMIT}})

    def run(args, check):
        assert check
        smoke_commands.append(args)

    monkeypatch.setattr(RELEASE, "command", command)
    monkeypatch.setattr(RELEASE.subprocess, "run", run)

    if error:
        with pytest.raises(RELEASE.ReleaseError, match=error):
            RELEASE.verify_candidate(CandidateRegistry())
        assert not smoke_commands
        assert not output.exists()
    else:
        RELEASE.verify_candidate(CandidateRegistry())
        assert smoke_commands == [["docker", "pull", image], ["bash", "scripts/smoke-test-image.sh", image]]
        assert output.read_text().splitlines() == [
            "tag=v1.1.2", "skillspector_version=2.13.9", f"digest={NEW_DIGEST}",
        ]


class ReleaseState:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.latest = "v1.1.1"
        self.git_tags = {"v1": OLD_COMMIT, self.latest: OLD_COMMIT}
        self.image_tags = {tag: OLD_DIGEST for tag in (*RELEASE.MAJOR_ALIASES, self.latest)}
        self.verification_error: Exception | None = None
        self.release_request_fails = False
        self.accept_failed_request = False
        self.verified = False
        self.set_candidate("v1.1.2", NEW_COMMIT, NEW_DIGEST, "2.14.0")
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

    def point_to(self, tag: str, digest: str, *, previous: str | None) -> None:
        RELEASE.Registry.point_to(self, tag, digest, previous=previous)

    def set_candidate(self, tag: str, commit: str, digest: str, scanner: str) -> None:
        self.tag = tag
        self.commit = commit
        self.image_digest = digest
        self.scanner = scanner
        self.verified = False

    def verify(self, commit: str, version: str, digest: str) -> str:
        assert (commit, version, digest) == (self.commit, self.scanner, self.image_digest)
        assert self.git_tags["v1"] == self.git_tags[self.tag] == commit
        assert all(self.image_tags[tag] == digest for tag in (*RELEASE.MAJOR_ALIASES, self.tag, self.tag[1:]))
        if self.verification_error is not None:
            raise self.verification_error
        self.verified = True
        return "https://github.com/NPJigaK/skillspector-action/actions/runs/42"

    def command(self, *args: str, timeout: int | None = None) -> str:
        if args[:2] == ("git", "rev-parse"):
            return self.commit
        if args[:2] == ("git", "fetch"):
            assert args[-1] == self.git_tags[self.latest]
            return ""
        if args[:4] == ("docker", "buildx", "imagetools", "create"):
            image = RELEASE.IMAGE
            tag = args[args.index("--tag") + 1].removeprefix(f"{image}:")
            self.image_tags[tag] = args[-1].removeprefix(f"{image}@")
            return ""
        if args[:3] == ("gh", "release", "view"):
            return self.latest
        if args[:3] == ("gh", "release", "create"):
            assert self.verified
            assert "https://github.com/NPJigaK/skillspector-action/actions/runs/42" in args[-1]
            assert self.commit in args[-1] and self.image_digest in args[-1]
            if not self.release_request_fails or self.accept_failed_request:
                self.latest = args[3]
            if self.release_request_fails:
                raise subprocess.CalledProcessError(1, args)
            return ""
        raise AssertionError(args)

    def publish(self, pr: str | None = "97") -> None:
        RELEASE.publish(self, self.tag, self.scanner, self.image_digest, pr)


@pytest.mark.parametrize("error_type", [RELEASE.ReleaseError, TypeError])
def test_verification_failure_restores_moving_tags_and_retry_reuses_patch(monkeypatch, error_type) -> None:
    state = ReleaseState(monkeypatch)
    state.verification_error = error_type("Could not verify the public Action")
    with pytest.raises(error_type, match="Could not verify"):
        state.publish()

    assert state.latest == "v1.1.1"
    assert state.git_tags == {"v1": OLD_COMMIT, "v1.1.1": OLD_COMMIT, "v1.1.2": NEW_COMMIT}
    assert all(state.image_tags[tag] == OLD_DIGEST for tag in RELEASE.MAJOR_ALIASES)
    assert state.image_tags["v1.1.2"] == NEW_DIGEST

    state.verification_error = None
    state.publish()
    assert state.latest == "v1.1.2"

    state.verified = False
    state.publish()
    assert not state.verified


@pytest.mark.parametrize(
    ("problem", "error"),
    [
        ("", ""),
        ("ancestor", "must be an ancestor"),
        ("git", "Staged Git tag"),
        ("v1.1.2", "Staged GHCR tag v1.1.2"),
        ("1.1.2", "Staged GHCR tag 1.1.2"),
    ],
)
def test_resume_preserves_the_staged_release(monkeypatch, problem, error) -> None:
    state = ReleaseState(monkeypatch)
    controller = "c" * 40
    monkeypatch.setenv("RELEASE_CONTROLLER_COMMIT", controller)
    state.git_tags[state.tag] = NEW_COMMIT
    state.image_tags.update({state.tag: NEW_DIGEST, state.tag[1:]: NEW_DIGEST})
    if problem == "git":
        del state.git_tags[state.tag]
    elif problem in state.image_tags:
        state.image_tags[problem] = OLD_DIGEST
    point_to = state.point_to

    def command(*args, timeout=None):
        if args[:2] == ("git", "merge-base"):
            assert args == ("git", "merge-base", "--is-ancestor", NEW_COMMIT, controller)
            if problem == "ancestor":
                raise subprocess.CalledProcessError(1, args)
            return ""
        return state.command(*args, timeout=timeout)

    def move_alias(tag, digest, *, previous):
        assert tag in RELEASE.MAJOR_ALIASES
        point_to(tag, digest, previous=previous)

    monkeypatch.setattr(RELEASE, "command", command)
    monkeypatch.setattr(state, "point_to", move_alias)
    if error:
        with pytest.raises(RELEASE.ReleaseError, match=error):
            state.publish(pr=None)
        assert state.latest == "v1.1.1"
        assert state.git_tags["v1"] == OLD_COMMIT
        assert all(state.image_tags[tag] == OLD_DIGEST for tag in RELEASE.MAJOR_ALIASES)
    else:
        state.publish(pr=None)
        assert state.latest == state.tag
        assert state.git_tags[state.tag] == NEW_COMMIT
        assert state.verified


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


@pytest.mark.parametrize("legacy_incomplete", [False, True])
def test_manual_release_allows_the_next_automatic_patch(monkeypatch, legacy_incomplete: bool) -> None:
    state = ReleaseState(monkeypatch)
    next_commit = "c" * 40
    next_digest = "sha256:" + "c" * 64

    if legacy_incomplete:
        # The old manual process left tags on v1.1.2 and the latest GitHub Release on v1.1.1.
        state.git_tags.update({"v1": NEW_COMMIT, "v1.1.2": NEW_COMMIT})
        state.image_tags.update({tag: NEW_DIGEST for tag in ("v1.1.2", "1.1.2", *RELEASE.MAJOR_ALIASES)})
        state.set_candidate("v1.1.3", next_commit, next_digest, "2.14.1")
        with pytest.raises(RELEASE.ReleaseError, match="outside the previous and candidate releases"):
            state.publish()
        assert state.latest == "v1.1.1"
        assert state.git_tags["v1"] == NEW_COMMIT
        assert "v1.1.3" not in state.image_tags

        # Reconcile the old publication by recording the already verified tags in GitHub Releases.
        RELEASE.assert_release_refs(state, "v1.1.2", NEW_COMMIT, NEW_DIGEST)
        state.latest = "v1.1.2"
    else:
        state.set_candidate("v1.1.2", NEW_COMMIT, NEW_DIGEST, "2.13.9")
        state.publish(pr=None)
    assert state.latest == "v1.1.2"
    assert state.git_tags["v1"] == NEW_COMMIT
    assert state.image_tags["latest"] == NEW_DIGEST

    state.set_candidate("v1.1.3", next_commit, next_digest, "2.14.1")
    state.publish()
    assert state.latest == "v1.1.3"
    assert state.git_tags["v1"] == next_commit
    assert state.image_tags["v1"] == next_digest

    state.set_candidate("v1.1.2", NEW_COMMIT, NEW_DIGEST, "2.13.9")
    state.publish(pr=None)
    assert not state.verified
    assert state.latest == "v1.1.3"
    assert state.git_tags["v1"] == next_commit
    assert state.image_tags["v1"] == next_digest


def test_retry_of_published_release_reports_alias_drift(monkeypatch) -> None:
    state = ReleaseState(monkeypatch)
    state.publish()
    state.image_tags["v1"] = OLD_DIGEST

    with pytest.raises(RELEASE.ReleaseError, match="GHCR tag v1 does not match verified digest"):
        state.publish()

    assert state.latest == "v1.1.2"
    assert state.image_tags["v1"] == OLD_DIGEST


def test_tag_drift_after_public_verification_blocks_the_release(monkeypatch) -> None:
    state = ReleaseState(monkeypatch)
    outside_digest = "sha256:" + "c" * 64

    def verify(*args):
        url = state.verify(*args)
        state.image_tags["v1"] = outside_digest
        return url

    monkeypatch.setattr(RELEASE, "verify_public_action", verify)
    with pytest.raises(RELEASE.ReleaseError, match="GHCR tag v1 does not match verified digest"):
        state.publish()

    assert state.latest == "v1.1.1"
    assert state.git_tags["v1"] == OLD_COMMIT
    assert state.image_tags["v1"] == outside_digest
    assert state.image_tags["latest"] == OLD_DIGEST


def test_tag_drift_during_promotion_preserves_the_external_image(monkeypatch) -> None:
    state = ReleaseState(monkeypatch)
    outside_digest = "sha256:" + "c" * 64

    def command(*args, **kwargs):
        result = state.command(*args, **kwargs)
        if args[:2] == ("git", "fetch"):
            state.image_tags["v1"] = outside_digest
        return result

    monkeypatch.setattr(RELEASE, "command", command)
    with pytest.raises(RELEASE.ReleaseError, match="GHCR tag v1 changed before it could be updated"):
        state.publish()

    assert state.latest == "v1.1.1"
    assert state.git_tags["v1"] == OLD_COMMIT
    assert state.image_tags["v1"] == outside_digest


@pytest.mark.parametrize("transient", [False, True])
def test_public_verification_is_dispatched_with_exact_release_inputs(monkeypatch, transient) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "NPJigaK/skillspector-action")
    api = "repos/NPJigaK/skillspector-action/actions"
    status_errors = ["gh: Not Found (HTTP 404)", "gh: HTTP 502\n"] if transient else []
    jobs_errors = [404] if transient else []
    job_snapshots = [[], [{"conclusion": None}]] if transient else []
    dispatches = []
    delays = []

    def command(*args, payload=None, timeout=None):
        if args[2] == "--method":
            dispatches.append(args)
            assert f"{api}/workflows/verify-published-v1.yml/dispatches" in args
            assert payload == {"ref": "main", "inputs": {
                "release_commit": NEW_COMMIT, "skillspector_version": "2.14.0", "image_digest": NEW_DIGEST,
            }}
            return json.dumps({"workflow_run_id": 42, "html_url": "https://example.com/actions/runs/42"})
        if args[2] == f"{api}/runs/42":
            if status_errors:
                raise subprocess.CalledProcessError(1, args, stderr=status_errors.pop(0))
            return json.dumps({"status": "completed", "conclusion": "success"})
        assert args[2] == f"{api}/runs/42/jobs"
        if jobs_errors:
            raise subprocess.CalledProcessError(1, args, stderr=f"gh: Not Found (HTTP {jobs_errors.pop(0)})")
        jobs = job_snapshots.pop(0) if job_snapshots else [{"conclusion": "success"}]
        return json.dumps({"jobs": jobs})

    monkeypatch.setattr(RELEASE, "command", command)
    monkeypatch.setattr(RELEASE.time, "sleep", delays.append)
    assert RELEASE.verify_public_action(NEW_COMMIT, "2.14.0", NEW_DIGEST).endswith("/42")
    assert len(dispatches) == 1
    assert len(delays) == (5 if transient else 0)


def test_public_verification_stops_reading_at_the_deadline(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    now = 0
    timeouts = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def command(*args, payload=None, timeout=None):
        if payload is not None:
            return json.dumps({"workflow_run_id": 42, "html_url": "https://example.com/actions/runs/42"})
        assert args[2].endswith("/runs/42")
        timeouts.append(timeout)
        raise subprocess.CalledProcessError(1, args, stderr="gh: Not Found (HTTP 404)")

    monkeypatch.setattr(RELEASE, "command", command)
    monkeypatch.setattr(RELEASE.time, "monotonic", lambda: now)
    monkeypatch.setattr(RELEASE.time, "sleep", sleep)
    with pytest.raises(RELEASE.ReleaseError, match="Timed out waiting for public Action verification"):
        RELEASE.verify_public_action(NEW_COMMIT, "2.14.0", NEW_DIGEST)
    assert now == 420
    assert timeouts[0] == 30 and timeouts[-1] == 5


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
    assert "github.ref == 'refs/heads/main'" in candidate["if"]
    publish = release_workflow["jobs"]["publish"]
    assert publish["needs"] == "candidate"
    assert publish["concurrency"]["group"] == "skillspector-patch-promotion"
    assert "github.event_name == 'workflow_run'" in publish["if"]
    assert "github.event_name == 'workflow_dispatch' && inputs.publish" in publish["if"]
    assert publish["steps"][0]["with"]["ref"] == "${{ needs.candidate.outputs.commit }}"
    assert publish["steps"][0]["with"]["fetch-depth"] == "0"
    for job in (candidate, publish):
        step = job["steps"][-1]
        assert "github.event_name == 'workflow_dispatch' && github.sha" in step["env"]["RELEASE_CONTROLLER_COMMIT"]
        assert 'git show "${RELEASE_CONTROLLER_COMMIT}:scripts/release-skillspector-patch.py"' in step["run"]
    inputs = release_workflow["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"release_commit", "release_tag", "image_digest", "publish"}
    assert inputs["publish"]["default"] == "false"
    assert inputs["publish"]["type"] == "boolean"

    verifier = yaml.load((workflows / "verify-published-v1.yml").read_text(), Loader=yaml.BaseLoader)
    assert verifier["permissions"] == {"contents": "read"}
    assert set(verifier["on"]["workflow_dispatch"]["inputs"]) == {
        "release_commit", "skillspector_version", "image_digest",
    }
    scan = next(step for step in verifier["jobs"]["verify"]["steps"] if step.get("id") == "scan")
    assert scan["uses"] == "NPJigaK/skillspector-action@v1"
    assert "image" not in scan["with"]
