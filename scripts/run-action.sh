#!/usr/bin/env bash
set -euo pipefail

image="${INPUT_IMAGE:-}"
if [[ -z "$image" ]]; then
  if [[ "${ACTION_REF:-}" =~ ^[0-9a-fA-F]{40}$ ]]; then
    image="ghcr.io/npjigak/skillspector-action:sha-${ACTION_REF}"
  else
    image="ghcr.io/npjigak/skillspector-action:${ACTION_REF:-v1}"
  fi
fi

workspace="${GITHUB_WORKSPACE:-$PWD}"
scan_path="${INPUT_PATH:-.}"
if [[ "$scan_path" != /* ]]; then
  scan_path="${workspace}/${scan_path}"
fi
# Validate the scan path before allocating a report directory.
if [[ ! -e "$scan_path" ]]; then
  printf 'Cannot access scan path %q. Check that it exists and is reachable.\n' "$scan_path" >&2
  exit 2
fi
if [[ ! -d "$scan_path" && ( ! -f "$scan_path" || "${scan_path##*/}" != "SKILL.md" ) ]]; then
  printf 'The scan path %q must be a directory or a SKILL.md file.\n' "$scan_path" >&2
  exit 2
fi
if [[ ! -r "$scan_path" || ( -d "$scan_path" && ! -x "$scan_path" ) ]]; then
  printf 'Cannot read scan path %q. Check its permissions.\n' "$scan_path" >&2
  exit 2
fi
output_root="$(cd -- "${RUNNER_TEMP:-${TMPDIR:-/tmp}}" && pwd -P)"
output_dir="$(mktemp -d "${output_root}/skillspector-results.XXXXXX")"

changed_only="${INPUT_CHANGED_ONLY:-false}"
changed_path_args=()
if [[ "${changed_only,,}" =~ ^[[:space:]]*(true|yes|on|1)[[:space:]]*$ ]]; then
  if changed_paths="$(mktemp "${output_root}/skillspector-changed-paths.XXXXXX")"; then
    trap 'rm -f -- "$changed_paths"' EXIT
    if bash "$(dirname -- "${BASH_SOURCE[0]}")/resolve-pr-changes.sh" "$workspace" > "$changed_paths"; then
      changed_path_args=(-v "${changed_paths}:${changed_paths}:ro" -e "SKILLSPECTOR_CHANGED_PATHS_FILE=${changed_paths}")
    else
      changed_only=false
      changed_path_args=(-e SKILLSPECTOR_CHANGED_ONLY_FALLBACK=true)
    fi
  else
    printf '%s\n' 'Changed-only fallback. Could not allocate the changed-path list. Scanning all matching skills.' >&2
    changed_only=false
    changed_path_args=(-e SKILLSPECTOR_CHANGED_ONLY_FALLBACK=true)
  fi
fi

# A workflow can pass generated skills or a baseline from its temporary storage.
runner_input_path() {
  [[ -n "${RUNNER_TEMP:-}" ]] || return 1
  local resolved
  IFS= read -r -d '' resolved < <(realpath -ez -- "$1" 2>/dev/null) || return 1
  [[ "$resolved" == "$output_root" || "$resolved" == "$output_root/"* ]] || return 1
  printf '%s\0' "$resolved"
}

input_path="${INPUT_PATH:-.}"
input_baseline="${INPUT_BASELINE:-}"
input_mounts=()
scan_mount=""
if IFS= read -r -d '' scan_mount < <(runner_input_path "$scan_path"); then
  input_path="$scan_mount"
  input_mounts+=(-v "${scan_mount}:${scan_mount}:ro")
fi
baseline_path="${input_baseline#"${input_baseline%%[![:space:]]*}"}"
baseline_path="${baseline_path%"${baseline_path##*[![:space:]]}"}"
if [[ -n "$baseline_path" ]]; then
  if [[ "$baseline_path" != /* ]]; then
    baseline_path="${workspace}/${baseline_path}"
  fi
  if IFS= read -r -d '' baseline_mount < <(runner_input_path "$baseline_path"); then
    input_baseline="$baseline_mount"
    if [[ "$baseline_mount" != "$scan_mount" ]]; then
      input_mounts+=(-v "${baseline_mount}:${baseline_mount}:ro")
    fi
  fi
fi

docker_args=(
  run
  --rm
  -v "${workspace}:${workspace}:ro"
  -v "${output_dir}:${output_dir}"
  -w "${workspace}"
  -e "GITHUB_WORKSPACE=${workspace}"
  -e "INPUT_PATH=${input_path}"
  -e "INPUT_CHANGED_ONLY=${changed_only}"
  -e INPUT_ON_EMPTY
  -e INPUT_FAIL_ON
  -e INPUT_FAIL_ON_ASSESSMENT
  -e INPUT_MIN_SCORE
  -e INPUT_MAX_FINDINGS
  -e INPUT_COUNT_SEVERITY
  -e INPUT_BADGE
  -e INPUT_BADGE_FORMAT
  -e INPUT_BADGE_LABEL
  -e INPUT_EXCLUDE
  -e "INPUT_BASELINE=${input_baseline}"
  -e INPUT_LLM
  -e "INPUT_OUTPUT_DIR=${output_dir}"
  "${changed_path_args[@]}"
  "${input_mounts[@]}"
)

# Keep the runner's checkout credentials on the host.
for command_file in GITHUB_OUTPUT GITHUB_STEP_SUMMARY; do
  if [[ -n "${!command_file:-}" ]]; then
    path="${!command_file}"
    if [[ ! -e "$path" ]]; then
      touch -- "$path"
    fi
    docker_args+=(-v "${path}:${path}" -e "$command_file")
  fi
done

if [[ "${INPUT_LLM:-false}" == "true" ]]; then
  for secret_name in OPENAI_API_KEY NVIDIA_API_KEY NGC_API_KEY; do
    if [[ -n "${!secret_name:-}" ]]; then
      docker_args+=(-e "$secret_name")
    fi
  done
fi

docker "${docker_args[@]}" "$image"
