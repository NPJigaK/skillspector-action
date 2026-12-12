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
output_root="$(cd -- "${RUNNER_TEMP:-${TMPDIR:-/tmp}}" && pwd -P)"
output_dir="$(mktemp -d "${output_root}/skillspector-results.XXXXXX")"

docker_args=(
  run
  --rm
  -v "${workspace}:${workspace}:ro"
  -v "${output_dir}:${output_dir}"
  -w "${workspace}"
  -e "GITHUB_WORKSPACE=${workspace}"
  -e GITHUB_EVENT_NAME
  -e GITHUB_EVENT_PATH
  -e INPUT_PATH
  -e INPUT_CHANGED_ONLY
  -e INPUT_FAIL_ON
  -e INPUT_MIN_SCORE
  -e INPUT_EXCLUDE
  -e INPUT_BASELINE
  -e INPUT_LLM
  -e "INPUT_OUTPUT_DIR=${output_dir}"
)

if [[ -n "${RUNNER_TEMP:-}" ]]; then
  docker_args+=(-v "${RUNNER_TEMP}:${RUNNER_TEMP}" -e RUNNER_TEMP)
fi

if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
  docker_args+=(-e GITHUB_OUTPUT)
fi

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  docker_args+=(-e GITHUB_STEP_SUMMARY)
fi

if [[ "${INPUT_LLM:-false}" == "true" ]]; then
  for secret_name in OPENAI_API_KEY NVIDIA_API_KEY NGC_API_KEY; do
    if [[ -n "${!secret_name:-}" ]]; then
      docker_args+=(-e "$secret_name")
    fi
  done
fi

docker "${docker_args[@]}" "$image"
