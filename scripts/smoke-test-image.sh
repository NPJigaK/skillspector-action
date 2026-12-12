#!/usr/bin/env bash
set -euo pipefail

image="${1:-skillspector-action:test}"
workspace="${GITHUB_WORKSPACE:-$PWD}"
smoke_root="$(mktemp -d "${RUNNER_TEMP:-/tmp}/skillspector-action-smoke.XXXXXX")"
fixture_root="${smoke_root}/fixtures"
clean_output="${smoke_root}/clean"
permissive_output="${smoke_root}/permissive"
strict_output="${smoke_root}/strict"
mkdir -p "$clean_output" "$permissive_output" "$strict_output" "$fixture_root/clean" "$fixture_root/with-findings"
cp -R "${workspace}/tests/fixtures/unsafe-skill" "$fixture_root/with-findings/alpha"
cp -R "${workspace}/tests/fixtures/unsafe-skill" "$fixture_root/with-findings/beta"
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
  docker run --rm \
    -v "${fixture_root}:/workspace:ro" \
    -v "${output_dir}:/output" \
    -w /workspace \
    -e GITHUB_WORKSPACE=/workspace \
    -e "INPUT_PATH=${fixture}" \
    -e INPUT_OUTPUT_DIR=/output \
    -e INPUT_LLM=false \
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

expected_version="$(sed -n 's/^ARG SKILLSPECTOR_VERSION=//p' "${workspace}/Dockerfile")"
python - "$clean_output" "$permissive_output" "$strict_output" "$expected_version" <<'PY'
import json
import sys
from collections import Counter
from pathlib import Path

clean_dir, permissive_dir, strict_dir, expected_version = sys.argv[1:]
for directory, expected_targets in ((clean_dir, 1), (permissive_dir, 2), (strict_dir, 2)):
    output_dir = Path(directory)
    report = json.loads((output_dir / "results.json").read_text(encoding="utf-8"))
    sarif = json.loads((output_dir / "results.sarif").read_text(encoding="utf-8"))
    assert report["scanned_count"] == len(report["reports"]) == expected_targets
    for scan in report["reports"]:
        assert scan["metadata"]["skillspector_version"] == expected_version
        assert bool(scan["issues"]) == (expected_targets == 2)

    json_ids = [finding["finding_id"] for finding in report["findings"]]
    sarif_ids = [result["properties"]["findingId"] for run in sarif["runs"] for result in run["results"]]
    assert report["findings_count"] == len(json_ids)
    assert all(json_ids) and all(sarif_ids)
    assert Counter(json_ids) == Counter(sarif_ids), f"JSON and SARIF finding IDs differ in {output_dir.name}"
    if expected_targets == 2:
        assert json_ids
        assert report["risk_score"] >= 1
        assert report["risk_severity"] in {"high", "critical"}
    else:
        assert not json_ids
        assert report["risk_score"] == 0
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
