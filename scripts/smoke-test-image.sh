#!/usr/bin/env bash
set -euo pipefail

image="${1:-skillspector-action:test}"
workspace="${GITHUB_WORKSPACE:-$PWD}"
smoke_root="$(mktemp -d "${RUNNER_TEMP:-/tmp}/skillspector-action-smoke.XXXXXX")"
fixture_root="${smoke_root}/fixtures"
clean_output="${smoke_root}/clean"
permissive_output="${smoke_root}/permissive"
strict_output="${smoke_root}/strict"
approved_output="${smoke_root}/approved"
mkdir -p "$clean_output" "$permissive_output" "$strict_output" "$approved_output" \
  "$fixture_root/clean" "$fixture_root/with-findings"
cp -R "${workspace}/tests/fixtures/unsafe-skill" "$fixture_root/with-findings/alpha"
cp -R "${workspace}/tests/fixtures/unsafe-skill" "$fixture_root/with-findings/beta skill"
cat > "$fixture_root/clean/SKILL.md" <<'SKILL'
---
name: summary
description: Summarize short text.
---

# Summary

Summarize this text.
SKILL

run_scan() {
  local fail_on="$1"
  local output_dir="$2"
  local fixture="$3"
  local baseline="${4:-}"
  docker run --rm \
    -v "${fixture_root}:/workspace:ro" \
    -v "${output_dir}:/output" \
    -w /workspace \
    -e GITHUB_WORKSPACE=/workspace \
    -e "INPUT_PATH=${fixture}" \
    -e INPUT_OUTPUT_DIR=/output \
    -e INPUT_LLM=false \
    -e "INPUT_BASELINE=${baseline}" \
    -e "INPUT_FAIL_ON=${fail_on}" \
    "$image"
}

run_scan high "$clean_output" clean
run_scan none "$permissive_output" with-findings

strict_status=0
run_scan high "$strict_output" with-findings || strict_status=$?
if [[ "$strict_status" -ne 1 ]]; then
  echo "Expected fail-on=high to exit 1, got ${strict_status}" >&2
  exit 1
fi

python - "$permissive_output/results.json" "$fixture_root/approved.json" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

summary = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
approved = []
for finding in summary["findings"]:
    if finding["path"].startswith("with-findings/alpha/"):
        message = " ".join(finding["message"].split()).encode("utf-8")
        approved.append({
            "rule_id": finding["rule_id"],
            "path": finding["path"],
            "message_hash": hashlib.sha256(message).hexdigest(),
        })
assert approved
Path(sys.argv[2]).write_text(json.dumps({"version": 1, "findings": approved}), encoding="utf-8")
PY

approved_status=0
run_scan high "$approved_output" with-findings approved.json || approved_status=$?
if [[ "$approved_status" -ne 1 ]]; then
  echo "Expected the unapproved skill to make the policy exit 1, got ${approved_status}" >&2
  exit 1
fi

expected_version="$(sed -n 's/^ARG SKILLSPECTOR_VERSION=//p' "${workspace}/Dockerfile")"
python - "$clean_output" "$permissive_output" "$strict_output" "$approved_output" "$expected_version" <<'PY'
import json
import sys
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

clean_dir, permissive_dir, strict_dir, approved_dir, expected_version = sys.argv[1:]
cases = [
    (clean_dir, 1, set()),
    (permissive_dir, 2, {"alpha", "beta skill"}),
    (strict_dir, 2, {"alpha", "beta skill"}),
    (approved_dir, 2, {"beta skill"}),
]
for directory, expected_targets, expected_skills in cases:
    output_dir = Path(directory)
    report = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    sarif = json.loads((output_dir / "results.sarif").read_text(encoding="utf-8"))
    assert report["scanned_count"] == len(report["reports"]) == expected_targets
    assert sum(bool(scan["issues"]) for scan in report["reports"]) == len(expected_skills)
    for scan in report["reports"]:
        assert scan["metadata"]["skillspector_version"] == expected_version

    findings = report["findings"]
    json_locations = [(finding["finding_id"], finding["path"]) for finding in findings]
    sarif_locations = []
    for run in sarif["runs"]:
        for result in run["results"]:
            uri = result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            sarif_locations.append((result["properties"]["findingId"], unquote(uri)))
    assert report["findings_count"] == len(json_locations)
    assert all(finding_id for finding_id, _ in json_locations)
    assert Counter(json_locations) == Counter(sarif_locations), f"JSON and SARIF locations differ in {output_dir.name}"
    assert {PurePosixPath(path).parts[:2] for _, path in json_locations} == {
        ("with-findings", skill) for skill in expected_skills
    }
    markdown = (output_dir / "summary.md").read_text(encoding="utf-8")
    assert all(path in markdown for _, path in json_locations)
    if expected_skills:
        assert report["risk_score"] >= 1
        assert report["risk_severity"] in {"high", "critical"}
    else:
        assert report["risk_score"] == 0
    if directory == approved_dir:
        suppressed = report["suppressed_findings"]
        assert report["suppressed_count"] == len(suppressed)
        assert {PurePosixPath(finding["path"]).parts[:2] for finding in suppressed} == {("with-findings", "alpha")}
PY

for workdir in /workspace /tmp; do
  docker run --rm -i --entrypoint python \
    -v "${workspace}:/workspace:ro" \
    -w "$workdir" \
    -e PYTHONPATH=/workspace \
    "$image" -I - <<'PY'
import sys
import sysconfig
from pathlib import Path

import skillspector_action

package = Path(skillspector_action.__file__).resolve()
site_packages = Path(sysconfig.get_path("purelib")).resolve()
search_path = {Path(entry).resolve() for entry in sys.path}
assert package == site_packages / "skillspector_action" / "__init__.py", package
assert Path.cwd().resolve() not in search_path
assert Path("/workspace").resolve() not in search_path
print(f"Loaded {package} with working directory {Path.cwd()}")
PY
done

file_output="${smoke_root}/manifest"
mkdir -p "$file_output"
docker run --rm \
  -v "${workspace}:/workspace:ro" \
  -v "${file_output}:/output" \
  -w /tmp \
  -e GITHUB_WORKSPACE=/workspace \
  -e INPUT_PATH=tests/fixtures/unsafe-skill/SKILL.md \
  -e INPUT_OUTPUT_DIR=/output \
  -e INPUT_LLM=false \
  -e INPUT_FAIL_ON=none \
  "$image"

python - "$file_output" <<'PY'
import json
import sys
from pathlib import Path

output_dir = Path(sys.argv[1])
report = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
assert report["scanned_count"] == 1
assert report["findings_count"] >= 1
assert (output_dir / "summary.md").stat().st_size > 0
PY
