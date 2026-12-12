# skillspector-action

[![CI](https://img.shields.io/github/actions/workflow/status/NPJigaK/skillspector-action/ci.yml?branch=main&label=CI)](https://github.com/NPJigaK/skillspector-action/actions/workflows/ci.yml?query=branch%3Amain)
[![Action release](https://img.shields.io/github/v/release/NPJigaK/skillspector-action?display_name=tag&sort=semver&label=action)](https://github.com/NPJigaK/skillspector-action/releases/latest)
[![Bundled SkillSpector](https://img.shields.io/badge/bundled%20SkillSpector-v2.13.9-76B900?logo=nvidia&logoColor=white)](https://github.com/NVIDIA/SkillSpector/releases/tag/v2.13.9)
[![Upstream latest](https://img.shields.io/github/v/release/NVIDIA/SkillSpector?display_name=tag&sort=date&label=upstream%20latest)](https://github.com/NVIDIA/SkillSpector/releases/latest)
[![License](https://img.shields.io/github/license/NPJigaK/skillspector-action)](LICENSE)

Scan AI agent skills with [NVIDIA SkillSpector](https://github.com/NVIDIA/SkillSpector) from GitHub Actions.

This action is for skill authors and skill registry maintainers who want a simple CI check for `SKILL.md` repositories. It runs static analysis by default and uploads reports. You can configure a threshold to fail CI on findings.

The runtime image currently bundles SkillSpector **v2.13.9**, pinned to its full upstream commit [`9af01233e8f77a83c230829787e243e56d5c24e7`](https://github.com/NVIDIA/SkillSpector/commit/9af01233e8f77a83c230829787e243e56d5c24e7) for reproducible builds. Compare the bundled and upstream-latest badges to see whether an update is available. Updates are tested before the pinned version is moved.

## Quick start

```yaml
name: SkillSpector

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  security-events: write # only needed when upload-sarif is true

jobs:
  scan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: NPJigaK/skillspector-action@v1
        with:
          path: .
          changed-only: true
          upload-sarif: true
```

By default the action reports findings without failing CI:

```yaml
fail-on: none
```

Scan execution errors and invalid scanner reports fail the scan under any finding policy.

Fail CI only for the severities you care about:

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    path: .
    changed-only: true
    fail-on: critical
    upload-sarif: true
```

## Version and update policy

The recommended `@v1` reference is a moving major tag. After a compatible v1 release is reviewed, tested, and published, `@v1` moves to that release. Existing workflows using `NPJigaK/skillspector-action@v1` then automatically receive its SkillSpector engine updates and compatibility fixes without changing their workflow YAML.

That convenience also has an operational impact: a newer scanner can add detections or change finding severities and risk scores, so workflows with `fail-on` or `min-score` thresholds may produce different results after a v1 release. Review the [release notes](https://github.com/NPJigaK/skillspector-action/releases) when the Action release badge changes.

The upstream-latest badge updates when NVIDIA publishes a new GitHub Latest release. The maintenance workflow checks weekly and can also run on demand. It validates the scanner image and opens or refreshes an update pull request for maintainer review. After the maintenance PR is merged and CI passes on `main`, the release workflow publishes an Action patch, updates `@v1`, and verifies the published scanner version.

Choose the reference that matches your update policy:

- `NPJigaK/skillspector-action@v1` follows reviewed, compatible v1 releases automatically.
- `NPJigaK/skillspector-action@v1.1.0` stays on that exact Action release until you edit the workflow.
- `NPJigaK/skillspector-action@<full-commit-sha>` provides the strongest immutable pin for high-security or reproducible workflows.

## Status badge

After adding the workflow, you can show the latest SkillSpector scan status in your README:

```md
[![SkillSpector scan](https://github.com/OWNER/REPO/actions/workflows/skillspector.yml/badge.svg?branch=main)](https://github.com/OWNER/REPO/actions/workflows/skillspector.yml?query=branch%3Amain)
```

Replace `OWNER`, `REPO`, and `main` for your repository. If you save the workflow with a different filename, replace `skillspector.yml` too.

This badge shows the workflow status for the configured scan. It is not a security certification.

## What you get

- Automatic `SKILL.md` discovery under `path`.
- Static SkillSpector scanning by default, without LLM API keys.
- Pull request mode with `changed-only: true`.
- JSON, SARIF, Markdown summary, and artifact reports.
- Optional GitHub Code Scanning upload.
- Opt-in CI failure with `fail-on` or `min-score`.

## Examples

These pull requests show the released `@v1` action wired into real skill repositories:

- [jq-cli-skill #7](https://github.com/NPJigaK/jq-cli-skill/pull/7)
- [unified-adversarial-review-skill #10](https://github.com/NPJigaK/unified-adversarial-review-skill/pull/10)

Use the Quick start workflow above for your own repository.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `path` | `.` | Directory or `SKILL.md` file to scan. Relative paths are resolved from the checkout. |
| `changed-only` | `false` | On pull requests, scan only changed skill directories. |
| `fail-on` | `none` | One of `none`, `high`, or `critical`. |
| `min-score` | empty | Optional numeric risk score threshold that fails the action. |
| `upload-sarif` | `false` | Upload the SARIF report to GitHub Code Scanning. |
| `exclude` | empty | Newline or comma separated glob patterns to exclude. |
| `baseline` | empty | Optional baseline file for suppressing accepted findings. |
| `llm` | `false` | Enable SkillSpector LLM analysis. Static mode is used by default. |
| `artifact-name` | `skillspector-results` | Artifact name for generated reports. |

Specify an existing, readable directory or `SKILL.md` file. An invalid path
fails the action with a configuration error. A valid directory with no matching
skills or a PR with no matching skill changes succeeds under the default policy
and reports zero scans. The run log explains the empty selection.

## Outputs

| Output | Description |
| --- | --- |
| `sarif` | Path to the generated SARIF report. |
| `json` | Path to the generated JSON report. |
| `markdown` | Path to the Markdown summary. |
| `risk-score` | Highest risk score across scanned skills. |
| `risk-severity` | Highest risk severity across scanned skills. |
| `findings-count` | Finding count after suppressions. |
| `scanned-count` | Number of skill targets scanned. |

Each Action invocation writes its reports to a fresh directory in the runner's
temporary storage. Use the absolute `json`, `sarif`, and `markdown` output paths
in later steps of the same job. The named artifact contains that invocation's
`results.json`, `results.sarif`, and `summary.md`. Completed scans that fail
the finding policy also upload their reports.

## Permissions

For artifact and summary reports only:

```yaml
permissions:
  contents: read
```

For Code Scanning upload:

```yaml
permissions:
  contents: read
  security-events: write
```

## Security notes

Use `pull_request`, not `pull_request_target`, when scanning untrusted pull request code.

`llm` defaults to `false`. Do not pass LLM API keys to workflows that run on untrusted fork pull requests.

For high-security environments, pin third-party actions to full commit SHAs.

## License

Apache License 2.0.

## More documentation

- [Advanced usage](docs/advanced-usage.md): baseline, exclude patterns, LLM scans, and pinning.
- [Maintainer guide](docs/maintainer.md): releases, runtime image publishing, and implementation notes.
