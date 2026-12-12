# Maintainer Guide

This document is for maintainers of `NPJigaK/skillspector-action`.

## Runtime image

The action is a composite action that runs a containerized scanner wrapper. The default runtime image is published to GHCR:

```text
ghcr.io/npjigak/skillspector-action
```

Normal users do not need to know or configure this image. The `image` input exists for development and debugging only.

## Release process

### SkillSpector maintenance releases

The weekly or manually triggered **Update SkillSpector** workflow opens or updates
the `automation/update-skillspector` PR. A change to the scanner pin also increments
the Action's patch version in `pyproject.toml` and `src/skillspector_action/__init__.py`.
Review the upstream release and merge the PR after its checks pass.

After **CI** passes for that PR's merge commit on `main`, **Release SkillSpector
Action** tests the published commit image by digest and publishes the patch Git
and GHCR tags. It then moves the Git and GHCR `v1` tags and starts **Verify
published v1** on a fresh runner. That workflow calls
`NPJigaK/skillspector-action@v1` with its default image and checks the SkillSpector
version in the scan report. The GitHub Release links to the successful verification.

If promotion or public verification fails, the release workflow attempts to
restore the previously published major tags. The run log records the previous
Git commit and image digest. Re-run the failed release workflow to resume the
same patch. It reuses any matching patch tags and skips patches superseded by a
newer release. If the commit image is missing, re-run **Publish Image** for the
merge commit before retrying the release. If tag restoration failed, use the
recorded commit and digest to restore the major tags before retrying.

### Manual releases

1. Update the Action version in `pyproject.toml` and
   `src/skillspector_action/__init__.py`, then merge the release changes. Record
   the full commit SHA on `main` and confirm **CI** and **Publish Image** passed
   for that commit.
2. Run **Release SkillSpector Action** on `main` with that `release_commit`
   and the matching `release_tag`. The default run verifies the image's
   digest, Action commit, package version, scanner pin, and scan reports.
   Copy the verified digest from the run log.
3. Dispatch the workflow with the same commit and tag, the verified
   `image_digest`, and `publish` enabled. The workflow checks those inputs,
   tests the same digest, and uses the serialized promotion job shared with
   automatic updates.
4. Confirm the GitHub Release lists the commit, digest, and successful
   **Verify published v1** run. The workflow checks the versioned and major
   Git and GHCR tags against the verified candidate.

### Recovering an incomplete release

Retry the original **Release SkillSpector Action** run if promotion failed.
The retry reuses matching versioned tags, compares the moving tags with the
previous release and candidate, and skips a release superseded by a newer one.
The promotion log records the previous verified commit and digest.

If the release workflow has been updated since a candidate was staged, dispatch
the current workflow on **main** with the original release commit, tag, and
verified image digest. The original commit must be in main's history, have
passing **CI** on main, and still match the staged Git tag and both versioned
GHCR tags. Run with publication disabled to recheck the candidate, then enable
publication with the same inputs to promote the existing tags and verify `@v1`.

For an older manual release left without a GitHub Release, resolve the
candidate version tag and the latest published release first. Confirm that
the version in both package files matches the candidate Git tag and that both
versioned GHCR tags resolve to the same digest. Check that the image's OCI
revision matches the candidate commit, smoke-test that digest, and run
**Verify published v1** with the commit, scanner version, and digest.
When the candidate is newer and Git `v1` plus GHCR `v1`, `1`, and
`latest` all match it, create the matching GitHub Release from its existing
version tag and mark it as the latest release. Record the commit, digest, and
verification run in the release notes. Confirm GitHub reports it as the latest
release before retrying the next automatic patch.

If a tag points outside the previous release and verified candidate, pause
promotion and establish which release owns that tag. Restore only moving
tags that still point to the failed candidate, using the recorded previous
commit and digest. Verify the restored release before retrying.

## Published image tags

**Publish Image** builds `main` and `sha-<commit>` images on pushes to
`main`. **Release SkillSpector Action** promotes a tested digest to the
versioned image tags (such as `1.1.2` and `v1.1.2`) and the current aliases
`v1`, `1`, and `latest`.

The `v*` image tags matter because users normally call the action as:

```yaml
uses: NPJigaK/skillspector-action@v1
```

That action ref resolves to the matching `v1` runtime image tag.

## SkillSpector pin

The Dockerfile records the bundled release with `SKILLSPECTOR_VERSION` and pins upstream SkillSpector to the release's full commit with `SKILLSPECTOR_REF`. The image build verifies that the installed package version matches the declared version.

Use the upstream GitHub "Latest" release as the update source, then read its release notes and validate the action's JSON/SARIF adapter before moving the pin.

When updating the pin:

1. Update `SKILLSPECTOR_VERSION` and `SKILLSPECTOR_REF` in `Dockerfile`.
2. Update the bundled-version badge and text in `README.md`.
3. Update the expected version and ref in `tests/test_workflows.py` and `tests/test_readme.py`.
4. Run `python -m pytest -q`.
5. Smoke-test JSON and SARIF scans through the action wrapper.
6. Confirm the PR CI builds the Docker image.

The `Update SkillSpector` workflow follows the release selected by GitHub as
upstream `latest`, resolves its tag to a full commit SHA, and runs these checks
before updating the maintenance PR.

The repository's **Allow GitHub Actions to create and approve pull requests** setting must remain enabled for the workflow's scoped `GITHUB_TOKEN` to open the maintenance PR. The workflow does not approve or merge its PR.

## Development image override

The hidden `image` input can be used to test an unpublished runtime image:

```yaml
- uses: NPJigaK/skillspector-action@v1
  with:
    image: ghcr.io/npjigak/skillspector-action:main
```

Do not recommend this input in user-facing setup docs.
