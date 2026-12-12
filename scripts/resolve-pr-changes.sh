#!/usr/bin/env bash
set -euo pipefail

workspace="$1"
base_sha="${SKILLSPECTOR_PR_BASE_SHA:-}"
head_sha="${SKILLSPECTOR_PR_HEAD_SHA:-}"
commit_pattern='^[0-9a-f]{40}$'

fallback() {
  printf 'Changed-only fallback. %s Scanning all matching skills.\n' "$1" >&2
  exit 1
}

repo_git() {
  git --no-replace-objects -C "$workspace" "$@"
}

fetch_history() {
  GIT_TERMINAL_PROMPT=0 repo_git fetch --no-tags --no-recurse-submodules "$@" >/dev/null 2>&1
}

complete_merge_base() {
  local shallow="$1" candidate shallow_file incomplete
  candidate="$(repo_git merge-base --all "$base_sha" "$head_sha" 2>/dev/null)" || return 1
  [[ "$candidate" =~ $commit_pattern ]] || return 1
  if [[ "$shallow" == true && "$candidate" != "$base_sha" && "$candidate" != "$head_sha" ]]; then
    # A boundary on either side above this base may hide another common ancestor.
    shallow_file="$(repo_git rev-parse --git-path shallow)" || return 1
    if [[ "$shallow_file" != /* ]]; then
      shallow_file="${workspace}/${shallow_file}"
    fi
    [[ -s "$shallow_file" ]] || return 1
    incomplete="$(repo_git rev-list "$base_sha" "$head_sha" --not "$candidate" |
      awk 'NR == FNR { boundary[$1] = 1; next } $1 in boundary { print $1 }' "$shallow_file" -)" || return 1
    [[ -z "$incomplete" ]] || return 1
  fi
  printf '%s\n' "$candidate"
}

case "${GITHUB_EVENT_NAME:-}" in
  pull_request|pull_request_target) ;;
  *) fallback 'A pull request event is unavailable.' ;;
esac
if [[ ! "$base_sha" =~ $commit_pattern || ! "$head_sha" =~ $commit_pattern ]]; then
  fallback 'The pull request base or head commit is missing or invalid.'
fi

workspace="$(cd -- "$workspace" && pwd -P)" || fallback 'The checkout directory is unavailable.'
checkout_root="$(repo_git rev-parse --show-toplevel 2>/dev/null)" || fallback 'The workspace is not a Git checkout.'
[[ "$checkout_root" == "$workspace" ]] || fallback 'Changed-only scanning requires the checkout root as the workspace.'
checkout_sha="$(repo_git rev-parse --verify HEAD^{commit} 2>/dev/null)" || fallback 'The checkout has no Git commit.'
shallow="$(repo_git rev-parse --is-shallow-repository 2>/dev/null)" || fallback 'Git history is unavailable.'

if [[ "$checkout_sha" == "$head_sha" ]]; then
  if ! diff_base="$(complete_merge_base "$shallow")"; then
    if [[ "$shallow" == true ]]; then
      fetch_history --unshallow origin "$base_sha" "$head_sha" ||
        fallback 'Git could not fetch the PR history from origin.'
    elif ! repo_git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
      fetch_history origin "$base_sha" || fallback 'Git could not fetch the PR base commit from origin.'
    fi
    shallow="$(repo_git rev-parse --is-shallow-repository)" || fallback 'Git history is unavailable.'
    diff_base="$(complete_merge_base "$shallow")" || fallback 'Git could not establish a unique, complete PR merge base.'
  fi
else
  # The raw commit records both parents even in a depth-one checkout.
  parents="$(repo_git cat-file commit "$checkout_sha" 2>/dev/null | sed -n '1,/^$/s/^parent //p')" ||
    fallback 'Git could not read the checkout commit.'
  [[ "$parents" == "$base_sha"$'\n'"$head_sha" ]] ||
    fallback 'The checkout does not match the pull request head or merge commit.'
  if ! repo_git cat-file -e "${base_sha}^{commit}" 2>/dev/null; then
    if [[ "$shallow" == true ]]; then
      fetch_history --depth=1 origin "$base_sha" || fallback 'Git could not fetch the PR base commit from origin.'
    else
      fetch_history origin "$base_sha" || fallback 'Git could not fetch the PR base commit from origin.'
    fi
  fi
  diff_base="$base_sha"
fi

repo_git diff --name-only -z --no-renames --no-ext-diff --no-textconv "$diff_base" "$checkout_sha" -- 2>/dev/null ||
  fallback 'Git could not compare the selected commits.'
