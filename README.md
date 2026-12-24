# SkillSpector Action

[![CI](https://img.shields.io/github/actions/workflow/status/NPJigaK/skillspector-action/ci.yml?branch=main&label=CI)](https://github.com/NPJigaK/skillspector-action/actions/workflows/ci.yml?query=branch%3Amain)
[![Action release](https://img.shields.io/github/v/release/NPJigaK/skillspector-action?display_name=tag&sort=semver&label=action)](https://github.com/NPJigaK/skillspector-action/releases/latest)
[![Bundled SkillSpector](https://img.shields.io/badge/bundled%20SkillSpector-v2.14.0-76B900?logo=nvidia&logoColor=white)](https://github.com/NVIDIA/SkillSpector/releases/tag/v2.14.0)
[![Upstream latest](https://img.shields.io/github/v/release/NVIDIA/SkillSpector?display_name=tag&sort=date&label=upstream%20latest)](https://github.com/NVIDIA/SkillSpector/releases/latest)
[![License](https://img.shields.io/github/license/NPJigaK/skillspector-action)](LICENSE)

Scan AI agent skills for security risks in GitHub Actions with [NVIDIA SkillSpector](https://github.com/NVIDIA/SkillSpector).

The action finds directories containing `SKILL.md` and lists findings in the job summary. The default static scan needs no LLM API key. You can [fail CI based on severity, risk score or finding count](#configure-the-scan).

[Quick start](#quick-start) · [Examples](#examples) · [Inputs](#inputs) · [Outputs](#outputs) · [Advanced usage](docs/advanced-usage.md)

## Quick start

Save this workflow as `.github/workflows/skillspector.yml`. It scans all skills on every pull request and on pushes to `main`. A critical finding fails the job.

```yaml
name: SkillSpector

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read

jobs:
  scan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: NPJigaK/skillspector-action@v1
        with:
          fail-on: critical
```

This example sets `fail-on: critical` explicitly. A skill with only high findings can still pass even if SkillSpector [rates the skill critical overall](#how-thresholds-work). Use `fail-on: high` to fail on both high and critical findings.

For report-only scans, keep the v1 defaults of `fail-on: none` and `fail-on-assessment: none` and leave the other thresholds unset. Scan errors and invalid reports still fail the job.

Open the workflow run in **Actions** to review the job summary. Download the `skillspector-results` artifact for `results.json`, `results.sarif`, and `summary.md`.

## Examples

| Repository | What to look for |
| --- | --- |
| [deadlock-uradori](https://github.com/NPJigaK/deadlock-uradori) | The [scan workflow](https://github.com/NPJigaK/deadlock-uradori/blob/main/.github/workflows/skillspector.yml) uses `path` to scan a single skill and fails the job if `scanned-count` is missing or zero. |
| [jq-cli-skill](https://github.com/NPJigaK/jq-cli-skill) | The [scan workflow](https://github.com/NPJigaK/jq-cli-skill/blob/main/.github/workflows/skillspector.yml) enables `changed-only` on pull requests, schedules weekly full scans, and uploads SARIF to GitHub Code Scanning. |
| [minecraft-modeling-skill](https://github.com/NPJigaK/minecraft-modeling-skill) | The [installation job](https://github.com/NPJigaK/minecraft-modeling-skill/blob/main/.github/workflows/skillspector.yml) builds and extracts the ZIP, then scans the files users install. A [Python script](https://github.com/NPJigaK/minecraft-modeling-skill/blob/main/scripts/check_scan.py) checks the JSON report against the project's installation criteria. |

## Configure the scan

### How thresholds work

SkillSpector gives each skill an **overall assessment**. Each finding also has its own **severity**. Use `fail-on-assessment` for the original assessment and `fail-on` for the effective finding severity. You can also check the risk score with `min-score` and the number of matching findings with `max-findings`. The step fails if any enabled check fails.

For example, SkillSpector rates a skill **CRITICAL** overall. Its highest active finding is **HIGH**. The action outputs `risk-severity: high` and `risk-score: 90`.

| Settings | Result for this skill |
| --- | --- |
| `fail-on: critical` | Passes. No finding is critical. |
| `fail-on-assessment: critical` | Fails. The original assessment is critical. |
| `fail-on: high` | Fails. A high finding meets the threshold. |
| `fail-on: critical` and `min-score: 90` | Fails. The score reaches the threshold. |

Completed scans still upload reports when a check fails. The [job summary](docs/advanced-usage.md#reading-the-scan-summary) shows the active counts and the actual value and limit for each check. Approvals can remove active findings while the [original assessment](docs/advanced-usage.md#checking-the-original-assessment) stays critical.

### Limit the number of findings

To allow up to two high findings across all scanned skills and fail on any critical finding, use this step in the quick start.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    fail-on: critical
    count-severity: high
    max-findings: 2
```

Two high findings pass. A third high finding exceeds the limit. A single critical finding fails `fail-on` even below the count limit. Medium and lower findings stay in the reports.

To require zero active findings of any severity, set only `max-findings: 0`. The count excludes [baseline approvals](docs/advanced-usage.md#baseline). With `changed-only: true` it includes existing findings in every selected skill.

### Scan changed skills on pull requests

To scan only affected skills on pull requests and all skills on pushes, replace the SkillSpector step in the quick start.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    changed-only: ${{ github.event_name == 'pull_request' }}
    fail-on: critical
```

If Git cannot resolve the [pull request diff](docs/advanced-usage.md#changed-only-scanning), the action scans all matching skills. If the diff contains no relevant changes, it scans zero skills.

### Handle scans with no matching skills

Use `on-empty: auto` to catch an empty release directory while allowing a pull request that only changes unrelated files.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    changed-only: ${{ github.event_name == 'pull_request' }}
    on-empty: auto
    fail-on: critical
```

| `on-empty` | Full scan with zero skills | Resolved PR diff with zero matching skills |
| --- | --- | --- |
| Unset (v1 default) | Apply existing thresholds | Apply existing thresholds |
| `auto` | Fail | Skip |
| `fail` | Fail | Fail |
| `skip` | Skip | Skip |

A failed diff falls back to a **full scan**. A skip returns success and reports `scan-status: skipped` in the Action outputs. GitHub shows the step as successful because it ran. A valid scan of one or more skills with zero findings always uses the normal thresholds.

An explicit empty policy takes precedence over `min-score: 0` when no skills match. Leaving `on-empty` unset preserves the v1 behavior, including failure at `min-score: 0`. See [empty scan reports](docs/advanced-usage.md#empty-scan-reports) for examples.

### Publish to GitHub Code Scanning

The artifact already includes SARIF. To show alerts in [GitHub Code Scanning](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file), set `upload-sarif: true` under the action's `with` block and update the workflow permissions.

```yaml
permissions:
  contents: read
  security-events: write
  # actions: read  # Uncomment for private repositories
```

For untrusted pull requests, use `pull_request` and avoid `pull_request_target`. Keep LLM API keys out of jobs that run untrusted code.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `path` | `.` | Directory or `SKILL.md` file to scan. Relative paths are resolved from the checkout. |
| `changed-only` | `false` | On pull requests, scan only changed skill directories. |
| `on-empty` | empty | Choose [how to handle zero matching skills](#handle-scans-with-no-matching-skills) with `auto`, `fail` or `skip`. |
| `fail-on` | `none` | Fail at or above `low`, `medium`, `high` or `critical`. Use `none` to disable only the [severity check](#how-thresholds-work). |
| `fail-on-assessment` | `none` | Check the original overall assessment against `low`, `medium`, `high` or `critical`. Enabling this check also fails on missing assessments or incomplete scans. |
| `min-score` | empty | Fail when the highest risk score reaches or exceeds this integer. |
| `max-findings` | empty | Fail when the [matching count](#limit-the-number-of-findings) exceeds this nonnegative integer. Leave empty for no limit. |
| `count-severity` | `all` | Count all active findings or those at or above `info`, `low`, `medium`, `high` or `critical`. Only affects `max-findings`. |
| `badge` | `false` | Generate [SVG and JSON result badges](#result-badges) locally. |
| `badge-format` | `summary` | Choose `summary`, `count`, `status`, `severity`, `score`, `policy` or `coverage`. |
| `badge-label` | `SkillSpector` | Public label for the badge. Use distinct labels for different scan targets. |
| `upload-sarif` | `false` | Upload the SARIF report to GitHub Code Scanning. |
| `exclude` | empty | [Glob patterns](docs/advanced-usage.md#exclude-patterns) to skip, separated by commas or newlines. |
| `baseline` | empty | Path to a [JSON baseline](docs/advanced-usage.md#baseline) of reviewed findings to suppress. |
| `llm` | `false` | Enable [LLM analysis](docs/advanced-usage.md#llm-scans) with provider credentials. |
| `artifact-name` | `skillspector-results` | Name of the report artifact. Set to `''` to skip artifact upload. |

An invalid or unreadable `path` fails the action even with `on-empty: skip`. A valid directory with no matching skills succeeds under the default policy.

## Outputs

Add `id: scan` to the SkillSpector step to use its outputs in later steps of the same job. For example, `${{ steps.scan.outputs.json }}` gives the absolute path to that scan's JSON report.

| Output | Description |
| --- | --- |
| `sarif` | Path to the generated SARIF report. |
| `json` | Path to the generated JSON report. |
| `markdown` | Path to the Markdown summary. |
| `risk-score` | Highest risk score across scanned skills. |
| `risk-severity` | Severity used by `fail-on`, normally the [highest active finding severity](docs/advanced-usage.md#reading-the-scan-summary). |
| `assessment-severity` | Highest overall assessment the scanner reported before approvals. Empty when no assessment was reported. |
| `findings-count` | All active findings after suppressions, regardless of `count-severity`. |
| `critical-count` | Active critical findings. |
| `high-count` | Active high findings. |
| `medium-count` | Active medium findings, including `error`. |
| `low-count` | Active low findings, including `warning`. |
| `info-count` | Active informational findings, including `note`. |
| `scanned-count` | Number of skill targets scanned. |
| `scan-scope` | Effective scope, either `full` (including fallbacks) or `changed-only`. |
| `scan-status` | `completed` for one or more scanned skills, `skipped` for an explicit skip, or `empty` for other zero-target runs. |
| `scan-reason` | [Reason for the selection](docs/advanced-usage.md#empty-scan-reports), including a fallback to a full scan. |
| `policy-failed` | `true` if any policy check failed, otherwise `false`. A completed scan can fail policy. |
| `badge-svg` | Path to the static SVG when badge generation is enabled. |
| `badge-json` | Path to the Shields endpoint JSON when badge generation is enabled. |
| `feedback-json` | Compact JSON string with counts, coverage and policy results for [optional PR comments](docs/pr-comments.md). |

Each scan writes reports to a separate temporary directory. If you run multiple scans in one workflow, give each a distinct `artifact-name`.

To read a count even when policy fails, add this step after the scan. The value `0` is a real count. A missing output can mean the scan failed to produce reports.

```yaml
- name: Report high findings
  if: always()
  env:
    HIGH: ${{ steps.scan.outputs.high-count }}
    STATUS: ${{ steps.scan.outputs.scan-status }}
  run: |
    if [[ "$STATUS" == completed && -n "$HIGH" ]]; then
      echo "Active high findings: $HIGH"
    else
      echo "No completed scan result"
    fi
```

## Status badge

Add this badge to your README and replace `OWNER`, `REPO`, `main`, and `skillspector.yml` to match your workflow.

```md
[![SkillSpector scan](https://github.com/OWNER/REPO/actions/workflows/skillspector.yml/badge.svg?branch=main)](https://github.com/OWNER/REPO/actions/workflows/skillspector.yml?query=branch%3Amain)
```

The badge shows the status of the whole workflow. With the quick start, a critical finding or a scan error fails the job. A `passing` badge can still mean there were lower-severity findings or zero skills scanned. It is not a security certification.

If a full scan must cover at least one skill, [set `on-empty: auto`](#handle-scans-with-no-matching-skills). Use `on-empty: fail` to require a match on changed-only pull request scans too.

## Result badges

To show what a scan found, enable badge generation. These examples use sample data.

![No findings](docs/badges/clean.svg) ![Three high findings out of thirty](docs/badges/findings.svg) ![Policy failure](docs/badges/failure.svg) ![Incomplete scan](docs/badges/incomplete.svg)

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    path: dist/skills
    fail-on: critical
    on-empty: auto
    badge: true
    badge-format: summary
    badge-label: SkillSpector ZIP
```

The action generates `badge.svg` and `badge.json` locally and uploads a separate `skillspector-results-badge` artifact. No publishing credentials are needed. See [badge formats and states](docs/advanced-usage.md#badge-formats-and-states).

- [Publish repository and release archive badges](docs/publishing-badges.md) from trusted full scans on GitHub Pages.
- [Post one updatable PR comment per scope](docs/pr-comments.md) with counts, coverage, policy reasons and a link to the run.

Both publishing workflows are optional. The default scan needs only read access.

## Version and update policy

The `@v1` reference is a moving major tag. Scanner updates can change findings, severities, and risk scores. Review the [release notes](https://github.com/NPJigaK/skillspector-action/releases) if you enforce thresholds.

- `NPJigaK/skillspector-action@v1` follows compatible v1 releases automatically.
- `NPJigaK/skillspector-action@v1.2.2` selects a specific release.
- `NPJigaK/skillspector-action@<full-commit-sha>` pins the action to a specific commit. Use the full SHA of a published Action release so the [matching scanner image](docs/advanced-usage.md#pinning) is available.

The runtime image currently bundles SkillSpector **v2.14.0**, pinned to its full upstream commit [`507556b02a3025923859f9e6bc3b539d46ef8c4e`](https://github.com/NVIDIA/SkillSpector/commit/507556b02a3025923859f9e6bc3b539d46ef8c4e).

The [maintenance workflow](.github/workflows/update-skillspector.yml) checks for upstream releases weekly and opens an update PR for review. After the maintenance PR is merged and CI passes on `main`, the release workflow publishes a patch, updates `@v1`, and verifies the published scanner version.

See the [maintainer guide](docs/maintainer.md) for release and runtime details.

## License

[Apache License 2.0](LICENSE)
