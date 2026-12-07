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
patch** tests the published commit image by digest and publishes the patch Git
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

1. Make sure `main` is green.
2. Create and push a semantic version tag, for example:

```bash
git tag v1.0.0
git push origin v1.0.0
```

3. Move or create the matching major action tag:

```bash
git tag -f v1 v1.0.0
git push -f origin v1
```

4. Confirm `.github/workflows/publish-image.yml` succeeds.

## Published image tags

The publish workflow emits:

- branch tags such as `main`;
- semantic version tags such as `1.0.0` and `v1.0.0`;
- major tags such as `1` and `v1`;
- commit tags such as `sha-<commit>`.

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
