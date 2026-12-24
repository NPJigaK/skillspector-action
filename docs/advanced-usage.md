# Advanced Usage

This page covers options most users do not need on their first setup.

## Changed-only scanning

Use `changed-only: true` on pull requests to scan only skill directories touched by the PR.

```yaml
- uses: actions/checkout@v7
  with:
    fetch-depth: 1
- uses: NPJigaK/skillspector-action@v1
  with:
    path: .
    changed-only: true
```

The default checkout scans the PR's merge result against its base commit.
To scan the PR head directly, set the checkout's `ref` to
`${{ github.event.pull_request.head.sha }}`. The action then compares the head
with its merge base.

Git compares commits on the runner and fetches missing history from `origin`
when needed. Keep the checkout credentials available for Git to use. Use
`fetch-depth: 0` if later steps lack remote access. The container
receives the resulting path list and scans the checkout read-only.

A successfully resolved empty diff selects zero skills. If Git cannot
resolve the PR diff, the run log gives the reason and the action scans all
skills that match the configured path and exclusions.

## Empty scan reports

The [empty scan policy](../README.md#handle-scans-with-no-matching-skills) applies after path validation, skill discovery and exclusions. The action trims whitespace and ignores case in `on-empty`. Omitted or blank values retain v1 behavior.

| `scan-reason` | What happened | `on-empty: auto` |
| --- | --- | --- |
| `no-matching-skills` | A full scan found no matching skills, including when all were excluded. | Fail |
| `no-changed-skills` | Git resolved the PR diff and it selected no skills. | Skip |
| `no-matching-skills-after-fallback` | The PR diff was unavailable and full discovery found no matching skills. | Fail |
| `full-scan-fallback` | Full discovery after a changed-only fallback selected one or more skills. | Check thresholds |
| `skills-scanned` | The requested scope selected one or more skills. | Check thresholds |

For example, an unrelated README change can produce `scan-scope: changed-only`, `scan-status: skipped`, `scanned-count: 0` and `policy-failed: false`. An empty full scan with the same setting reports `scan-status: empty` and `policy-failed: true`. With `on-empty` unset, the empty status remains `empty` and the ordinary thresholds determine success or failure.

The action writes all three reports even if the empty policy fails. In `results.json`, see `scan_scope`, `scan_status`, `scan_reason`, `scanned_count` and `policy`. The summary explains why no skills were scanned. The existing numeric outputs stay at zero for compatibility. Check `scanned-count` before interpreting a zero risk score or finding count.

An invalid path or scanner error can leave outputs unavailable. In a later step that runs with `if: always()`, check for missing outputs before treating a count as zero.

## Reading the scan summary

The job summary and `summary.md` show two different measures of severity.

- **Overall scanner assessment** is the highest `risk_assessment.severity` that SkillSpector reported before the action applied the [baseline](#baseline). If no report provides an assessment, the summary shows `not reported`.
- **Highest active finding severity** is the highest severity among findings left after baseline suppression. It is `none` when no findings remain.

The [quick start](../README.md#quick-start) checks the `risk-severity` output with `fail-on: critical`. For skills with active findings, the action uses their highest finding severity. If a scan originally returned an empty findings list, v1 can fall back to a report-level severity for that skill. When the resulting `risk-severity` differs from the highest active finding severity, the summary shows the value used by `fail-on` separately.

The `risk-score` output is the highest score used for `min-score`. With multiple skills, the highest score, overall assessment and highest finding severity can come from different skills. The per-skill reports in `results.json` reflect baseline processing, which can change assessment fields.

### Checking the original assessment

Use this configuration to fail if any skill has a critical overall assessment, even when all its individual findings are below critical.

```yaml
with:
  fail-on: none
  fail-on-assessment: critical
```

The threshold uses each original `risk_assessment.severity` before the action applies baseline approvals. An approved finding may still contribute to this value. The action uses the scanner's reported level directly, independent of the risk score, finding severity and recommendation text. Set both severity thresholds to enforce both conditions.

The `assessments` array in `results.json` records each target, original severity, incomplete flag and reported coverage. The highest available severity appears in `assessment_severity` and the `assessment-severity` output. The summary indicates how many skills reported a value when some are missing. Each failing assessment check identifies the target and threshold in `policy.failures`. See `policy.checks` for passing and failing comparisons.

When enabled, the assessment check fails if a scanned skill lacks a usable assessment or the scanner reports incomplete analysis, even if the available rating is low. A missing severity or `none` is unavailable. With the default `fail-on-assessment: none`, these conditions alone do not change the exit code. A scan with no targets follows the [empty scan policy](#empty-scan-reports).

The action flags explicit partial or incomplete analysis, a false completion flag, or coverage below 100%. The summary shows the lowest coverage across skills when every skill reports a percentage. Missing coverage stays unknown. An execution failure or invalid report stops the scan before the action publishes counts.

### Counting active findings

[`max-findings`](../README.md#limit-the-number-of-findings) applies once across the selected skills. Each entry in the top-level `findings` array in `results.json` counts once, even if it has multiple occurrences. Baseline approvals and report-level severities from empty lists contribute zero. In [changed-only scans](#changed-only-scanning), a change to a supporting file selects the whole skill, including findings in unchanged files.

Use decimal digits (`0`–`9`) for the limit. A matching count equal to the limit passes. Empty or omitted limits disable the count check. The action still validates `count-severity` if you supply it without a limit.

The action trims surrounding whitespace and ignores case for severity names. Use the names in the [inputs table](../README.md#inputs) for thresholds. For both severity checks and counting, scanner labels `note`, `warning` and `error` rank alongside `info`, `low` and `medium`, respectively. With `count-severity: medium`, both `error` and `medium` count, along with `high` and `critical`.

The five `severity_counts` values in `results.json` sum to `findings_count`. The summary, Action outputs, count check and badges all use these active counts. Accepted entries appear separately in `suppressed_count`. Missing count outputs after a scan error are unavailable. A reported zero on an empty selection means no skills were scanned.

The `policy.passed` field in `results.json` is true when no enabled check failed. Each entry in `policy.failures` includes `check`, `actual` and `limit`. A `max-findings` failure also includes `count_severity`. The log and job summary show all violations, even if the same finding triggered more than one check.

## Badge formats and states

Set `badge: true` to generate a static SVG and a Shields endpoint JSON file from the same result. Both are saved in the scan's temporary directory. They are uploaded as `<artifact-name>-badge` alongside the separate report artifact. Setting `artifact-name: ''` disables both uploads and keeps local paths. Use a public label without secrets. The action normalizes whitespace and shortens the label to at most 32 characters and 36 display columns.

| `badge-format` | Meaning | Example |
| --- | --- | --- |
| `summary` | Count at the highest active severity and total when different | `3 high · 30 total` |
| `count` | Total active findings | `30 findings` |
| `status` | Findings, accepted findings only, no findings or failure | `findings` |
| `severity` | Highest active finding severity | `high` |
| `score` | Highest effective risk score | `score 76` |
| `policy` | Result of enabled checks or report-only mode | `report only` |
| `coverage` | Lowest reported percentage, or unknown | `coverage 100%` |

The summary uses green for no findings, blue for accepted findings only, amber for active findings and red for policy failure. A changed-only scan carries a `changed only` suffix. All formats prioritize neutral `not scanned`, `incomplete` and `scan error` states when a reliable result is unavailable. The policy output still reports a violation on an incomplete or empty run. Scanner failures can produce an error badge without reports. A failure before the scanner starts, such as an invalid input path, can leave both badge paths unavailable.

Badge files contain only the public label and aggregate result. To publish them, follow the [GitHub Pages guide](publishing-badges.md). For private review, [PR comments](pr-comments.md) consume a separate aggregate without the original finding text or paths.

## Report paths

For local scans, the JSON finding list and Markdown summary show paths relative
to the repository root. SARIF encodes those paths as URIs. For example, two
skills in `skills/alpha` and `skills/beta` report distinct `SKILL.md` locations.
The individual scanner reports under `reports` in JSON retain their original
file locations and evidence.

Both modes scan the same target. A `path` that names a `SKILL.md` selects that file, as a full scan always did, and
changed-only scans it when the pull request touches the manifest or a file in the directory beside it. Before this,
changed-only passed the directory instead, so the same skill scored two different ways.

## Exclude patterns

Use `exclude` to skip generated or vendored skill directories.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    exclude: |
      vendor/**
      archived/**
```

Patterns are matched against repository-relative paths using shell-style globs.

## Baseline

Use `baseline` when a finding has already been reviewed and accepted.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    baseline: .skillspector-baseline.json
```

Baseline file format:

```json
{
  "version": 1,
  "findings": [
    {
      "rule_id": "SS001",
      "path": "skills/example/SKILL.md",
      "message_hash": "0123456789abcdef"
    }
  ]
}
```

`path` is the plain repository-relative path from the top-level JSON
`findings` list. Use forward slashes as directory separators and keep spaces
and other characters as shown in JSON. SARIF displays the same locations as
URIs. `message_hash` is a SHA-256 prefix of the normalized finding message.

An entry for `skills/example/SKILL.md` applies to findings in that file.
`SKILL.md` refers to a file at the repository root. A legacy entry that used
`SKILL.md` for a nested skill leaves those findings active. The action
prints a migration warning when the legacy path, rule, and message match
the scanner's original finding. This also applies when changed-only
scanning selects just one skill.

To migrate, inspect the top-level JSON findings or the paths in the warning.
Replace the old path with the repository-relative path of each finding you
reviewed and approved. Keep the rule ID and message hash when the finding
still matches. The baseline file format remains version 1.

Suppressed findings are counted separately in the JSON and Markdown summary.
A SARIF result is suppressed when its reported locations all match approvals.

## LLM scans

Static mode is the default. Enable LLM analysis only when the workflow can safely access the required provider credentials.

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    llm: true
```

Do not enable LLM scans for untrusted fork pull requests if the job has access to API keys.

## Pinning

For high-security workflows, pin actions to full commit SHAs:

```yaml
- uses: NPJigaK/skillspector-action@<full-commit-sha>
```

When called by a full commit SHA, the action resolves the matching runtime image tag for that commit.

## Scanner reports and exit status

The JSON report needs a findings array and a risk score. The action checks `filtered_findings`, `findings`, and `issues` in that order and requires an array at the first non-null field. Each finding needs a nonempty rule ID (`rule_id`, `ruleId`, `rule`, or `id`) and a recognized severity. The score comes from `risk_score`, `score`, or `risk_assessment.score`. Scores are integers from 0 to 100, with decimal strings accepted for compatibility. The action validates finding scores and report-level severities when present.

SARIF needs version 2.1.0 and at least one run. Every run needs a tool driver name and a results array. Every result needs a rule ID and message text. Empty findings and results arrays are valid. An execution flag in either report must be a boolean and indicate success when supplied.

The scan exits with code 0 when it succeeds and the finding policy permits the result. A result that crosses a configured policy threshold exits with code 1. If the scanner fails or produces an invalid report, the scan prints the target and error, then exits with code 2 before writing a scan summary. Report errors include the failing field when the report can be parsed.
