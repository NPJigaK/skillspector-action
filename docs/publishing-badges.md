# Publish full-scan badges on GitHub Pages

For a workflow status badge without hosting any files, use the [standard GitHub badge](../README.md#status-badge). To show findings for two different scan targets, use the [Pages workflow](../examples/publish-badges/skillspector-badges.yml).

## Set up the workflow

1. Use a repository with a dedicated Pages site. Each deployment replaces the whole site. If you already publish a website, add the two SVGs to that site's build and keep a single deployment workflow.
2. In **Settings → Pages**, select **GitHub Actions** as the source. Protect `main` and restrict the `github-pages` environment to that branch. Review workflow and build changes before merging.
3. Copy the example to `.github/workflows/skillspector-badges.yml`. Keep the filename for the freshness check. For another branch, update the trigger, both job guards, both API queries and the environment rule.
4. The example scans the checkout (`.`) and a release tree at `dist/skills`. Set the second path to the directory you actually package. If you generate it, build it **after** the repository scan and before the archive scan. Require the build step to succeed before scanning the archive. To verify a ZIP or tarball, extract the trusted archive into a fresh directory and scan that directory.
5. Push to the protected branch. Check the workflow's **publish** job for the Pages URL. Use a release of the Action that supports `badge: true` and the [badge outputs](../README.md#outputs).

The two scans run independently, even when the first fails policy. Both use `on-empty: auto` and `fail-on: high`. The checkout has read-only access and discards its Git credentials. Only the deployment job can write to Pages or request an OIDC token. It never checks out the source tree or executes a build script.

## Add the badges to your README

Replace `OWNER` and `REPO` with your account and repository. For a custom domain or a user site, use the base URL from the deployment. Each badge links to the workflow runs for `main`. Open a run to see the two scan summaries and download their separate report artifacts.

```markdown
[![Repository scan](https://OWNER.github.io/REPO/repository.svg)](https://github.com/OWNER/REPO/actions/workflows/skillspector-badges.yml?query=branch%3Amain)
[![Release archive scan](https://OWNER.github.io/REPO/release-archive.svg)](https://github.com/OWNER/REPO/actions/workflows/skillspector-badges.yml?query=branch%3Amain)
```

The Pages artifact contains only `repository.svg` and `release-archive.svg`. The workflow reads the JSON locally to check the scan state and match each SVG to its badge endpoint. Review the visibility of the separate Actions report artifacts before enabling scans on a public repository.

## Interpret the published result

| Scan result | Public badge | Workflow check |
| --- | --- | --- |
| Full scan with no active or accepted findings | Green, `0 findings` | Pass |
| Findings below the threshold | Amber, with severity or count | Pass |
| Policy violation with complete results | Red, prefixed with `fail` | Fail |
| Empty or skipped scan | Gray, `not scanned` | Fail |
| Scanner reports incomplete analysis | Gray, `incomplete` | Fail |
| Execution error, missing output or unreadable badge | Gray, `scan error` | Fail |

The repository uses the summary format and the archive uses the count format. A missing coverage percentage alone means the scanner did not supply that metric. The workflow treats an explicit incomplete result as a failed check. The scan job still uploads the two badges when a policy or execution error fails a check.

Only pushes to `main` can publish. Keep PR and changed-only checks in a separate workflow. If either scan explicitly reports a partial scope, the workflow refuses the whole deployment. A missing scope after an execution error produces a gray badge for that target.

## Verify the latest deployment

The publish jobs [queue in one concurrency group](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency). Inside the queue, the workflow checks the current branch tip and the latest push run and attempt. A superseded run skips deployment, including an older run that finishes last. The check assumes the Actions API returns recent runs and the repository keeps its workflow history. Run **Re-run all jobs** to rebuild both badges for the latest push.

If the workflow is canceled, the upload fails or Pages cannot deploy, readers may still see the last successful publication. GitHub's image cache can also delay a refresh. In the repository's **Deployments** view, open the latest successful `github-pages` deployment and follow its run link. Compare the commit and attempt with the latest push and check whether **Deploy both badges** succeeded. A scan can fail while its deployment succeeds.
