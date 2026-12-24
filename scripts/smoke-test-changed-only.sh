#!/usr/bin/env bash
set -euo pipefail

image="${1:-skillspector-action:test}"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
smoke_root="$(mktemp -d "${RUNNER_TEMP:-/tmp}/skillspector-changed-only.XXXXXX")"
smoke_root="$(cd -- "$smoke_root" && pwd -P)"
trap 'rm -rf -- "$smoke_root"' EXIT

source_repo="$smoke_root/source"
remote_url="file://$smoke_root/remote.git"
missing_url="file://$smoke_root/missing.git"
git init --quiet --bare --initial-branch=base "$smoke_root/remote.git"
git init --quiet --initial-branch=base "$source_repo"
git -C "$source_repo" config user.name "SkillSpector smoke test"
git -C "$source_repo" config user.email "skillspector-smoke@example.invalid"
git -C "$source_repo" config commit.gpgSign false

for skill in alpha beta gamma; do
  mkdir -p "$source_repo/$skill"
  cat > "$source_repo/$skill/SKILL.md" <<SKILL
---
name: $skill
description: Summarize short text.
---

# Summary

Write a short summary of the given text.
SKILL
done
git -C "$source_repo" add alpha beta gamma
git -C "$source_repo" commit --quiet -m "Add three skills"
fork_sha="$(git -C "$source_repo" rev-parse HEAD)"
git -C "$source_repo" branch pr-head
printf '\nUse one sentence.\n' >> "$source_repo/beta/SKILL.md"
git -C "$source_repo" commit --quiet -am "Edit beta on the base branch"
base_sha="$(git -C "$source_repo" rev-parse HEAD)"
git -C "$source_repo" switch --quiet pr-head
printf '\nPreserve the main point.\n' >> "$source_repo/alpha/SKILL.md"
git -C "$source_repo" commit --quiet -am "Edit alpha on the PR branch"
head_sha="$(git -C "$source_repo" rev-parse HEAD)"
git -C "$source_repo" switch --quiet -c pr-merge base
git -C "$source_repo" merge --quiet --no-ff --no-edit pr-head
merge_sha="$(git -C "$source_repo" rev-parse HEAD)"
git -C "$source_repo" switch --quiet -c pr-empty base
git -C "$source_repo" commit --quiet --allow-empty -m "Keep the same skill contents"
empty_sha="$(git -C "$source_repo" rev-parse HEAD)"

[[ "$(git -C "$source_repo" rev-list --parents -1 "$merge_sha")" == "$merge_sha $base_sha $head_sha" ]]
[[ "$(git -C "$source_repo" merge-base "$base_sha" "$head_sha")" == "$fork_sha" ]]
[[ "$(git -C "$source_repo" diff --name-only "$fork_sha" "$base_sha")" == beta/SKILL.md ]]
[[ "$(git -C "$source_repo" diff --name-only "$base_sha...$head_sha")" == alpha/SKILL.md ]]
[[ "$(git -C "$source_repo" diff --name-only "$base_sha...$merge_sha")" == alpha/SKILL.md ]]
git -C "$source_repo" diff --quiet "$base_sha" "$empty_sha"
git -C "$source_repo" push --quiet "$remote_url" base pr-head pr-merge pr-empty

run_case() {
  local name="$1" ref="$2" depth="$3" pr_head="$4"
  shift 4
  local checkout="$smoke_root/$name"
  local runner_temp="$smoke_root/$name-temp"
  local checkout_sha shallow=false
  local exclude="" status=0
  if [[ "$name" == unresolved-head-excluded ]]; then
    exclude="*"
  fi
  local clone_args=(--quiet --branch "$ref")
  if [[ "$depth" == 1 ]]; then
    clone_args+=(--depth 1)
    shallow=true
  fi

  echo "Testing changed-only scan for $name"
  git clone "${clone_args[@]}" "$remote_url" "$checkout"
  checkout_sha="$(git -C "$source_repo" rev-parse "$ref")"
  git -C "$checkout" checkout --quiet --detach "$checkout_sha"
  [[ "$(git -C "$checkout" rev-parse --is-shallow-repository)" == "$shallow" ]]
  if [[ "$shallow" == true ]] && git -C "$checkout" cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
    echo "The depth-1 checkout for $name already contains the base commit." >&2
    return 1
  fi
  # A full checkout must work without a fetch, even if origin is unavailable.
  if [[ "$shallow" == false || "$name" == unresolved-head* ]]; then
    git -C "$checkout" remote set-url origin "$missing_url"
  fi

  mkdir -p "$runner_temp"
  touch "$runner_temp/outputs" "$runner_temp/summary"
  GITHUB_EVENT_NAME=pull_request \
    GITHUB_EVENT_PATH= \
    SKILLSPECTOR_PR_BASE_SHA="$base_sha" \
    SKILLSPECTOR_PR_HEAD_SHA="$pr_head" \
    GITHUB_WORKSPACE="$checkout" \
    GITHUB_OUTPUT="$runner_temp/outputs" \
    GITHUB_STEP_SUMMARY="$runner_temp/summary" \
    RUNNER_TEMP="$runner_temp" \
    INPUT_IMAGE="$image" \
    INPUT_PATH=. \
    INPUT_CHANGED_ONLY=true \
    INPUT_ON_EMPTY=auto \
    INPUT_FAIL_ON=none \
    INPUT_MIN_SCORE= \
    INPUT_EXCLUDE="$exclude" \
    INPUT_BASELINE= \
    INPUT_LLM=false \
    GIT_TRACE2_EVENT="$runner_temp/git-trace.jsonl" \
    bash "$script_dir/run-action.sh" 2>&1 | tee "$runner_temp/scan.log" || status=$?

  python - "$name" "$runner_temp" "$shallow" "$status" "$@" <<'PY'
import json
import sys
from pathlib import Path

name, temp, shallow, exit_code, *expected_skills = sys.argv[1:]
root = Path(temp)
outputs = dict(line.split("=", 1) for line in (root / "outputs").read_text(encoding="utf-8").splitlines())
report_path = Path(outputs["json"])
assert report_path.is_absolute() and report_path.resolve().is_relative_to(root), (name, report_path)
report = json.loads(report_path.read_text(encoding="utf-8"))
actual_skills = sorted(scan["skill"]["name"] for scan in report["reports"])
assert actual_skills == expected_skills, (name, actual_skills, expected_skills)
assert report["scanned_count"] == int(outputs["scanned-count"]) == len(expected_skills), (name, outputs)

if name == "unresolved-head-excluded":
    scope, status, reason = "full", "empty", "no-matching-skills-after-fallback"
elif name == "unresolved-head":
    scope, status, reason = "full", "completed", "full-scan-fallback"
elif name == "empty-diff":
    scope, status, reason = "changed-only", "skipped", "no-changed-skills"
else:
    scope, status, reason = "changed-only", "completed", "skills-scanned"

assert report["scan_scope"] == outputs["scan-scope"] == scope, (name, outputs)
assert report["scan_status"] == outputs["scan-status"] == status, (name, outputs)
assert report["scan_reason"] == outputs["scan-reason"] == reason, (name, outputs)
failed = name == "unresolved-head-excluded"
assert int(exit_code) == int(failed), (name, exit_code)
assert report["policy"]["passed"] is (not failed), (name, report["policy"])
assert outputs["policy-failed"] == str(failed).lower(), (name, outputs)

log = (root / "scan.log").read_text(encoding="utf-8")
if name.startswith("unresolved-head"):
    assert "Changed-only fallback." in log, (name, log)
    assert "Git could not fetch the PR history from origin." in log, (name, log)
    assert "Scanning all matching skills." in log, (name, log)
else:
    assert "Changed-only fallback." not in log, (name, log)

if shallow == "false":
    trace = [json.loads(line) for line in (root / "git-trace.jsonl").read_text(encoding="utf-8").splitlines()]
    commands = [event["name"] for event in trace if event["event"] == "cmd_name"]
    assert commands and "fetch" not in commands, (name, commands)
PY
}

run_case shallow-merge pr-merge 1 "$head_sha" alpha
run_case shallow-head pr-head 1 "$head_sha" alpha
run_case full-merge pr-merge full "$head_sha" alpha
run_case full-head pr-head full "$head_sha" alpha
run_case empty-diff pr-empty full "$empty_sha"
run_case unresolved-head pr-head 1 "$head_sha" alpha beta gamma
run_case unresolved-head-excluded pr-head 1 "$head_sha"
