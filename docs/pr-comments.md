# Opt-in pull request comments

SkillSpector writes the job summary in the scan run. To also show a short comment on
same-repository pull requests, copy these three files from the same release of the
[example](../examples/pr-comment/) into your repository and merge them into the
default branch.

| Example file | Destination |
| --- | --- |
| `skillspector-scan.yml` | `.github/workflows/skillspector-scan.yml` |
| `skillspector-comment.yml` | `.github/workflows/skillspector-comment.yml` |
| `skillspector-comment.py` | `.github/scripts/skillspector-comment.py` |

Use an Action version that provides `feedback-json`. The example scans changed skills
and fails on high severity. Adjust the scan inputs to match your policy. If you already
run SkillSpector on pull requests, you can adapt that workflow instead of running it twice.
Keep the scan workflow name, file path and artifact name consistent with the publisher.

The scan runs on `pull_request` with read-only repository access. It uploads an aggregate
for each attempt, including after a policy failure. The scan's exit status still determines
the check result. The separately triggered `workflow_run` publisher checks out the default
branch commit and uses its own token to read the scan run and update a PR comment.
Keep the publisher and its script on the trusted default branch. Avoid executing PR code
or restoring caches from the scan in the publisher. Review GitHub's
[`workflow_run` security guidance](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_run)
before adapting the publisher.

The publisher accepts a single, unambiguous same-repository PR association from GitHub.
It checks the current PR head and selects the latest completed scan for that head.
Publishing jobs for one PR and scope run serially. A hidden marker identifies the bot's
comment, and a run number and attempt prevent an older result from overwriting a newer one.
The configured scope `skills` identifies the scan across runs, including a fallback to
full discovery. For another scan, use a distinct workflow name and path, publisher
script, static `SCOPE` and matching concurrency group suffix.

The comment links to the scan attempt and shows the effective scope, active severity
counts, coverage and policy reasons. An incomplete analysis is marked **Partial scan**.
Coverage is the lowest reported percentage across skills and is unknown when any scanned skill lacks one. A changed-only
scan selects targets by diff. New and resolved counts require a compatible reference.

Treat the aggregate as untrusted data. The publisher reads a single bounded JSON member
in memory and builds Markdown from fixed labels, validated numbers and a GitHub run link.
The scan workflow can influence the reported values. Use the scan check for enforcement.
A missing or invalid aggregate produces **Scan error**. Forks and ambiguous associations
skip publishing. If the repository blocks comments or the API is unavailable, use the
original scan run and its job summary. The example targets GitHub.com.
