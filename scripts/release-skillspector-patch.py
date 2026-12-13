#!/usr/bin/env python3
"""Verify a release image by digest and publish the Action."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

IMAGE = "ghcr.io/npjigak/skillspector-action"
PATCH_TAG = re.compile(r"v1\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MAJOR_ALIASES = ("v1", "1", "latest")
PIN_FILES = {
    "Dockerfile",
    "README.md",
    "pyproject.toml",
    "src/skillspector_action/__init__.py",
    "tests/test_readme.py",
    "tests/test_workflows.py",
}


class ReleaseError(RuntimeError):
    pass


def command(*args: str, payload: dict | None = None, timeout: int | None = None) -> str:
    return subprocess.run(
        args, input=json.dumps(payload) if payload is not None else None,
        capture_output=True, text=True, check=True, timeout=timeout,
    ).stdout.strip()


def version_tuple(tag: str) -> tuple[int, int]:
    match = PATCH_TAG.fullmatch(tag)
    if not match:
        raise ReleaseError(f"Invalid v1 release tag: {tag!r}")
    return int(match[1]), int(match[2])


def scanner_pin(dockerfile: str) -> tuple[str, str]:
    versions = re.findall(r"^ARG SKILLSPECTOR_VERSION=([0-9A-Za-z][0-9A-Za-z.!+_-]*)$", dockerfile, re.M)
    commits = re.findall(r"^ARG SKILLSPECTOR_REF=([0-9a-f]{40})$", dockerfile, re.M)
    if len(versions) != 1 or len(commits) != 1:
        raise ReleaseError("Dockerfile must contain one SkillSpector version and commit.")
    return versions[0], commits[0]


def checked_release_tag() -> str:
    version = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    module = Path("src/skillspector_action/__init__.py").read_text(encoding="utf-8")
    module_versions = re.findall(r"""^__version__[ \t]*=[ \t]*(["'])([0-9.]+)\1[ \t]*$""", module, re.M)
    if [value for _, value in module_versions] != [version]:
        raise ReleaseError("Action versions in pyproject.toml and __init__.py must match.")
    tag = f"v{version}"
    version_tuple(tag)
    return tag


def candidate_version(base: str) -> tuple[str, str, str] | None:
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ReleaseError("Invalid maintenance PR base commit.")
    command("git", "merge-base", "--is-ancestor", base, "HEAD")
    pin = scanner_pin(Path("Dockerfile").read_text(encoding="utf-8"))
    if pin == scanner_pin(command("git", "show", f"{base}:Dockerfile")):
        return None
    changed = set(command("git", "diff", "--name-only", base, "HEAD").splitlines())
    if not {"Dockerfile", "pyproject.toml", "src/skillspector_action/__init__.py"} <= changed <= PIN_FILES:
        raise ReleaseError("The merge must contain only the SkillSpector pin and Action patch changes.")
    tag = checked_release_tag()
    previous = "v" + tomllib.loads(command("git", "show", f"{base}:pyproject.toml"))["project"]["version"]
    minor, patch = version_tuple(previous)
    if version_tuple(tag) != (minor, patch + 1):
        raise ReleaseError(f"Expected one Action patch bump from {previous}, got {tag}.")
    return tag, *pin


def manual_candidate_version(commit: str, expected_commit: str, expected_tag: str) -> tuple[str, str, str]:
    if expected_commit != commit:
        raise ReleaseError(f"The requested release commit {expected_commit!r} does not match the checkout at {commit}.")
    version_tuple(expected_tag)
    tag = checked_release_tag()
    if tag != expected_tag:
        raise ReleaseError(f"The requested tag {expected_tag} does not match the Action version {tag}.")

    repository = os.environ["GITHUB_REPOSITORY"]
    runs = json.loads(command(
        "gh", "api", "--method", "GET", f"repos/{repository}/actions/workflows/ci.yml/runs",
        "-f", "branch=main", "-f", "event=push", "-f", f"head_sha={commit}", "-f", "status=success",
        timeout=30,
    ))["workflow_runs"]
    if not any(
        run["head_sha"] == commit and run["head_branch"] == "main" and run["event"] == "push"
        and run["conclusion"] == "success" and run["head_repository"]["full_name"] == repository
        for run in runs
    ):
        raise ReleaseError(f"CI must pass for the push of {commit} to main before releasing {tag}.")
    return tag, *scanner_pin(Path("Dockerfile").read_text(encoding="utf-8"))


class Registry:
    """Read the same public references used by callers, including index digests."""

    def __init__(self) -> None:
        token_url = "https://ghcr.io/token?service=ghcr.io&scope=repository:npjigak/skillspector-action:pull"
        with urlopen(token_url, timeout=30) as response:
            self.token = json.load(response)["token"]

    def digest(self, tag: str) -> str | None:
        request = Request(
            f"https://ghcr.io/v2/npjigak/skillspector-action/manifests/{tag}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": (
                    "application/vnd.oci.image.index.v1+json, "
                    "application/vnd.docker.distribution.manifest.list.v2+json, "
                    "application/vnd.oci.image.manifest.v1+json, "
                    "application/vnd.docker.distribution.manifest.v2+json"
                ),
            },
            method="HEAD",
        )
        try:
            with urlopen(request, timeout=30) as response:
                digest = response.headers.get("Docker-Content-Digest", "")
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        if not DIGEST.fullmatch(digest):
            raise ReleaseError(f"GHCR did not return an image digest for {tag}.")
        return digest

    def point_to(self, tag: str, digest: str, *, previous: str | None) -> None:
        current = self.digest(tag)
        if current == digest:
            return
        if current != previous:
            raise ReleaseError(f"GHCR tag {tag} changed before it could be updated.")
        command(
            "docker", "buildx", "imagetools", "create", "--prefer-index=false",
            "--tag", f"{IMAGE}:{tag}", f"{IMAGE}@{digest}", timeout=60,
        )
        if self.digest(tag) != digest:
            raise ReleaseError(f"GHCR tag {tag} did not resolve to {digest}.")


def verify_candidate(registry: Registry) -> None:
    commit = command("git", "rev-parse", "HEAD")
    expected_digest = ""
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        expected_digest = os.environ.get("EXPECTED_IMAGE_DIGEST", "")
        if (expected_digest or os.environ.get("PUBLISH_RELEASE") == "true") and not DIGEST.fullmatch(expected_digest):
            raise ReleaseError("Publishing requires the verified candidate's sha256 image digest.")
        candidate = manual_candidate_version(commit, os.environ["EXPECTED_COMMIT"], os.environ["EXPECTED_TAG"])
    else:
        candidate = candidate_version(os.environ["BASE_COMMIT"])
    if candidate is None:
        print("The maintenance PR left the SkillSpector pin unchanged.")
        return
    tag, version, scanner_commit = candidate
    digest = staged_release_digest(registry, tag, commit, expected_digest) or registry.digest(tag)
    if digest is None:
        deadline = time.monotonic() + 360
        while (digest := registry.digest(f"sha-{commit}")) is None:
            if time.monotonic() >= deadline:
                raise ReleaseError(f"Publish Image did not publish the candidate sha-{commit}.")
            time.sleep(8)
    if expected_digest and digest != expected_digest:
        raise ReleaseError(f"Expected candidate digest {expected_digest}, found {digest}. Verify the candidate again.")
    image = f"{IMAGE}@{digest}"
    subprocess.run(["docker", "pull", image], check=True)
    revision = command(
        "docker", "image", "inspect", "--format",
        '{{ index .Config.Labels "org.opencontainers.image.revision" }}', image,
    )
    if revision != commit:
        raise ReleaseError(f"Candidate image contains Action commit {revision}, expected {commit}.")
    metadata = command(
        "docker", "run", "--rm", "--network", "none", "--entrypoint", "python", image, "-c",
        "from importlib.metadata import distribution, version; "
        "print(version('skillspector-action')); "
        "print(distribution('skillspector').read_text('direct_url.json'))",
    )
    action_version, direct_url = metadata.split("\n", 1)
    if action_version != tag[1:] or json.loads(direct_url)["vcs_info"]["commit_id"] != scanner_commit:
        raise ReleaseError("Candidate package metadata does not match the release and scanner pin.")
    subprocess.run(["bash", "scripts/smoke-test-image.sh", image], check=True)
    print(f"Verified {tag} at {commit} with SkillSpector {version} ({digest}).", flush=True)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"tag={tag}\nskillspector_version={version}\ndigest={digest}", file=output)


def tag_ref(tag: str, *, peel: bool = False) -> str | None:
    ref = f"refs/tags/{tag}"
    output = command("git", "ls-remote", "--tags", "origin", ref, f"{ref}^{{}}")
    refs = {name: sha for sha, name in (line.split() for line in output.splitlines())}
    return refs.get(f"{ref}^{{}}", refs.get(ref)) if peel else refs.get(ref)


def staged_release_digest(registry: Registry, tag: str, commit: str, digest: str) -> str | None:
    controller = os.environ.get("RELEASE_CONTROLLER_COMMIT", commit)
    if commit == controller:
        return None
    version_tuple(tag)
    if not DIGEST.fullmatch(digest):
        raise ReleaseError("Resuming a staged release requires its verified sha256 image digest.")
    try:
        command("git", "merge-base", "--is-ancestor", commit, controller)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
        raise ReleaseError(f"Staged release commit {commit} must be an ancestor of main at {controller}.") from exc
    if tag_ref(tag, peel=True) != commit:
        raise ReleaseError(f"Staged Git tag {tag} must already point to {commit}.")
    for alias in (tag, tag[1:]):
        if registry.digest(alias) != digest:
            raise ReleaseError(f"Staged GHCR tag {alias} must already point to {digest}.")
    return digest


def push_tag(tag: str, commit: str, current: str | None) -> None:
    if current == commit:
        return
    ref = f"refs/tags/{tag}"
    command(
        "git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "push", f"--force-with-lease={ref}:{current or ''}", "origin", f"{commit}:{ref}",
    )
    if tag_ref(tag) != commit:
        raise ReleaseError(f"Git tag {tag} did not resolve to {commit}.")


def verify_public_action(commit: str, version: str, digest: str) -> str:
    actions = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions"
    run = json.loads(command(
        "gh", "api", "--method", "POST", "-H", "X-GitHub-Api-Version: 2026-03-10",
        f"{actions}/workflows/verify-published-v1.yml/dispatches", "--input", "-", timeout=30,
        payload={"ref": "main", "inputs": {
            "release_commit": commit, "skillspector_version": version, "image_digest": digest,
        }},
    ))
    url = run["html_url"]
    run_api = f"{actions}/runs/{int(run['workflow_run_id'])}"
    print(f"Waiting for public Action verification at {url}", flush=True)
    deadline = time.monotonic() + 420
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            status = json.loads(command("gh", "api", run_api, timeout=min(30, remaining)))
            if status["status"] == "completed":
                if status["conclusion"] != "success":
                    raise ReleaseError(f"Public Action verification {status['conclusion']}: {url}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                jobs = json.loads(command("gh", "api", f"{run_api}/jobs", timeout=min(30, remaining)))["jobs"]
                if any(job["conclusion"] == "success" for job in jobs):
                    return url
                if jobs and all(job["conclusion"] is not None for job in jobs):
                    raise ReleaseError(f"Public Action verification completed without a successful job: {url}")
        except subprocess.CalledProcessError as exc:
            # A dispatched run or its jobs can take time to appear in the REST API.
            if not re.search(r"\bHTTP (?:404|5[0-9]{2})\)?\s*$", exc.stderr or "", re.MULTILINE):
                raise
        except subprocess.TimeoutExpired:
            pass
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    raise ReleaseError(f"Timed out waiting for public Action verification: {url}")


def restore_major_tags(registry: Registry, commit: str, digest: str,
                       previous_commit: str, previous_digest: str) -> None:
    try:
        current = tag_ref("v1")
        if current == commit:
            push_tag("v1", previous_commit, commit)
        elif current != previous_commit:
            raise ReleaseError("Git tag v1 moved outside this release.")
    except (ReleaseError, subprocess.SubprocessError) as exc:
        print(f"Could not restore Git tag v1. Leaving GHCR aliases for recovery: {exc}", file=sys.stderr)
        return
    for alias in MAJOR_ALIASES:
        try:
            if registry.digest(alias) == digest:
                registry.point_to(alias, previous_digest, previous=digest)
        except (ReleaseError, subprocess.SubprocessError, URLError) as exc:
            print(f"Could not restore GHCR tag {alias}: {exc}", file=sys.stderr)


def assert_release_refs(registry: Registry, tag: str, commit: str, digest: str) -> None:
    for ref in (tag, "v1"):
        if tag_ref(ref, peel=True) != commit:
            raise ReleaseError(f"Git tag {ref} does not match verified commit {commit}.")
    for ref in (tag, tag[1:], *MAJOR_ALIASES):
        if registry.digest(ref) != digest:
            raise ReleaseError(f"GHCR tag {ref} does not match verified digest {digest}.")


def publish(registry: Registry, tag: str, version: str, digest: str, pr: str | None) -> None:
    if not DIGEST.fullmatch(digest) or (pr is not None and not re.fullmatch(r"[0-9]+", pr)):
        raise ReleaseError("Invalid candidate digest or maintenance PR number.")
    commit = command("git", "rev-parse", "HEAD")
    latest = command("gh", "release", "view", "--json", "tagName", "--jq", ".tagName")
    if version_tuple(latest) > version_tuple(tag):
        print(f"Skipping {tag}. Newer release {latest} is already published.")
        return
    if latest == tag:
        assert_release_refs(registry, tag, commit, digest)
        print(f"Verified the existing release {tag} ({digest}).")
        return
    resuming = staged_release_digest(registry, tag, commit, digest) is not None
    previous_commit = tag_ref(latest, peel=True)
    previous_digest = registry.digest(latest)
    if not previous_commit or not previous_digest:
        raise ReleaseError(f"Could not resolve the Git commit and GHCR digest for {latest}.")

    for alias in MAJOR_ALIASES:
        if registry.digest(alias) not in (previous_digest, digest):
            raise ReleaseError(f"GHCR tag {alias} is outside the previous and candidate releases.")
    major_ref = tag_ref("v1")
    if major_ref not in (previous_commit, commit):
        raise ReleaseError("Git tag v1 is outside the previous and candidate releases.")
    print(f"Previous v1 release {latest}: {previous_commit}, {previous_digest}", flush=True)
    command("git", "fetch", "--no-tags", "--depth=1", "origin", previous_commit)

    if not resuming:
        patch_ref = tag_ref(tag, peel=True)
        if patch_ref not in (None, commit):
            raise ReleaseError(f"Release tag {tag} already points to another commit.")
        patch_aliases = (tag, tag[1:])
        for alias in patch_aliases:
            if registry.digest(alias) not in (None, digest):
                raise ReleaseError(f"GHCR tag {alias} already points to another image.")

        # Keep versioned tags available for resuming a partially completed release.
        for alias in patch_aliases:
            registry.point_to(alias, digest, previous=None)
        if patch_ref is None:
            push_tag(tag, commit, None)

    try:
        for alias in MAJOR_ALIASES:
            registry.point_to(alias, digest, previous=previous_digest)
        push_tag("v1", commit, major_ref)
        verification = verify_public_action(commit, version, digest)
        assert_release_refs(registry, tag, commit, digest)
    except (ReleaseError, subprocess.SubprocessError, URLError, ValueError, KeyError, TypeError):
        # Restore only aliases still owned by this attempt. The fixed patch
        # tags let the same run be retried with the same image.
        print(f"Restoring v1 aliases to {latest} where they still point to {tag}.", flush=True)
        restore_major_tags(registry, commit, digest, previous_commit, previous_digest)
        raise

    summary = (
        f"Updates the bundled NVIDIA SkillSpector to **{version}** via #{pr}."
        if pr else f"Releases SkillSpector Action **{tag}** with NVIDIA SkillSpector **{version}**."
    )
    notes = (
        f"{summary}\n\n"
        f"Action commit `{commit}` and tested runtime `{IMAGE}@{digest}`.\n\n"
        "The published Action was exercised at `@v1` with the default public image. "
        f"[Verification run]({verification})\n\n"
        f"[Changes since {latest}](https://github.com/NPJigaK/skillspector-action/compare/{latest}...{tag})\n\n"
        "Updates may change findings and risk scores."
    )
    try:
        command("gh", "release", "create", tag, "--verify-tag", "--latest", "--title", tag, "--notes", notes, timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        # The request may have succeeded before the connection failed.
        # Confirm the outcome before undoing a verified public promotion.
        published = command("gh", "release", "view", "--json", "tagName", "--jq", ".tagName")
        if published != tag:
            if published == latest:
                restore_major_tags(registry, commit, digest, previous_commit, previous_digest)
            raise
    assert_release_refs(registry, tag, commit, digest)
    print(f"Published {tag} with SkillSpector {version} ({digest}).", flush=True)


def main() -> int:
    try:
        registry = Registry()
        if sys.argv[1:] == ["candidate"]:
            verify_candidate(registry)
        elif sys.argv[1:] == ["publish"]:
            pr = os.environ.get("PR_NUMBER") or None
            if pr is None and os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
                raise ReleaseError("Missing maintenance PR number for automatic publication.")
            publish(registry, os.environ["RELEASE_TAG"], os.environ["SKILLSPECTOR_VERSION"],
                    os.environ["IMAGE_DIGEST"], pr)
        else:
            raise ReleaseError("Expected candidate or publish.")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"{exc}\n{exc.stderr or ''}", file=sys.stderr)
        return 1
    except (ReleaseError, URLError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Release failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
