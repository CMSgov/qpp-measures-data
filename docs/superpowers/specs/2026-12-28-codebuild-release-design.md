# QPPA-12447: Measures Data releases in CodeBuild

## Scope and reference

[QPPA-12447](../../ticket.md) defines the target. The [QPPA-11854 spike](../../QPPA-11854%20-%20SPIKE%20-%20Moving%20from%20GitHub%20Actions%20to%20AWS%20CodeBuild-v10-20261228_145024.pdf) describes the earlier workflows (pp. 3, 16–19, 21–24). Although the standalone beta workflow was inactive, `publish.yml` now handles both channels. Migrate both. Replace manual stable version overrides, direct pushes and publication triggered by a published GitHub release with Logger's reviewed release PR process.

Port [Logger's release framework](https://github.com/CMSgov/qpp-shared-logger-node/blob/fab33ef/docs/RELEASE_PROCESS.md) at `fab33ef` into this repo. Keep its `buildspec/` layout, `buildspec/draft_release/` Python package, `scripts/{release_config,release_validation,check_pr_labels,check_release_pr,prepare_release,publish_release}.py` and tests. Local copies keep the same review and deployment model; record the upstream revision for future comparisons. Do not introduce a separate shared library or copy Logger's historical baseline or Sonar policy.

## Five projects

Prefix projects with `qpp-measures-data-`; buildspec paths are `buildspec/buildspec-<suffix>.yml`.

| Project | Suffix | Trigger and responsibility |
| --- | --- | --- |
| `pr` | `type-coverage` | Created, updated and reopened PRs on all bases, plus label changes via AWS. Validate policy and run applicable tests. |
| `draft-release` | `draft-release` | `PUSH` to `^refs/heads/develop$` or manual refresh. Maintain the pinned draft. |
| `prepare-release` | `prepare-release` | Manual, no overrides. Open or reuse a reviewed release PR. |
| `publish` | `publish` | `PULL_REQUEST_MERGED` with base `^refs/heads/master$` and head `^refs/heads/release/v[0-9]+[.][0-9]+[.][0-9]+$`; manual retry with original `PR_NUMBER`. |
| `publish-beta` | `publish-beta` | Manual `BETA_VERSION=X.Y.Z-beta.N`; rerun with the same value after approval. |

Use Node 24, npm 11.17.0 (verify staging support in the selected image), Python 3.12, uv, Git and jq. For both channels run `npm ci`, explicitly run `npm run build` after version selection, and inspect `npm pack --dry-run --json`. Require `dist/index.js`, `dist/index.d.ts` and the shipped data; exclude automation, test fixtures, credentials and internal docs via `.npmignore`. Use bare SemVer in all three manifest fields and `v` for stable Git tags, drafts and beta base tracking. Confirm normalization of the legacy `v12.0.0` fields.

## PR policy and notes

[Native CodeBuild events](https://docs.aws.amazon.com/codebuild/latest/userguide/github-webhook.html) map `PULL_REQUEST_UPDATED` to `synchronize`. Route `labeled` and `unlabeled` through an existing verified AWS receiver or API Gateway and Lambda. Verify GitHub signature, delivery ID, repository and action. Deduplicate deliveries and start only the PR project with validated PR number and head SHA. Read current labels from GitHub on every run, including starts without `CODEBUILD_WEBHOOK_TRIGGER`. Mark the check pending immediately; prevent stale completions from superseding newer results on the same SHA.

Ordinary PRs require at least one recognized notes label, then at least one of `version:major`, `version:minor`, `version:patch`. Preserve `.github/release-drafter.yml` order, titles, title escaping and `- $TITLE @$AUTHOR (#$NUMBER)` format:

1. 📏 Measure & MVP Updates: `notes:measure-update`, `notes:mvp-update`
2. 📍 Benchmark Updates: `notes:benchmark-update`
3. 🚀 Features: `notes:feature`, `notes:enhancement`
4. 🐛 Bug Fixes: `notes:bug-fix`
5. 🧰 Maintenance: `notes:chore`, `notes:dependencies`

Include a PR once per matching category. Highest bump wins across merged PRs; default patch for historical changes without a version label. Run `npm ci` and `npm test` (includes lint) for `develop` and `master` PRs, plus the ported Python suites. Block ordinary `develop` PRs when a draft tag equals `LATEST_BETA_VERSION`. Re-evaluate open PRs when this condition changes. Only verified same-repo release and backfill PRs carrying `release-pr` bypass ordinary labels; validate refs, ancestry and contents and retain tests. A verified backfill must be able to merge during a freeze.

## Stable publication

1. Resolve the last stable npm `gitHead`. Pin a `develop` SHA and collect merged PRs since that baseline. Exclude release machinery and empty backfills. Serialize draft and prepare using Logger's `automation/stable-release-draft-lock`. Preserve an active candidate through publication and backfill. Stop on ambiguous drafts; never delete unrelated drafts.
2. Prepare `release/vX.Y.Z` from the pinned snapshot. Change only `package.json.version`, `package-lock.json.version` and `package-lock.json`'s `packages[""].version`. Reuse only an identical branch/PR into `master`. Require review and a two-parent merge commit.
3. Verify merged PR, label, parents, tree, version and expected base. Stage the exact merge SHA using `npm stage publish --tag latest --access public`. Record stage ID, PR, version and SHA. A package writer checks the ID, package, version and tag on npmjs and approves with 2FA.
4. On rerun verify the public version and `latest` point to the expected version and merge `gitHead`. Create or verify `vX.Y.Z`, finalize the existing GitHub draft, then open or reuse one labeled `master` → `develop` backfill PR and notify consumers. Require a reviewed merge commit. Block the next preparation until the published SHA is an ancestor of `develop`.

## Beta and downstream effects

Pin `develop` on the first start, apply `npm version "$BETA_VERSION" --no-git-tag-version` locally and stage with `--tag beta --access public`. No branch, commit, tag or GitHub release changes. After the same npmjs approval procedure, rerun with the identical version. Verify public `beta`, version and `gitHead` against the recorded snapshot even if `develop` advanced. Only then set `LATEST_BETA_VERSION=vX.Y.Z` and notify consumers. Never change `latest` for a beta.

Both channels send `lib-update-event` to `CMSgov/qpp-submissions-api` with `private_package: @CMSGov/qpp-measures-data`, `public_package: qpp-measures-data` and:

| Channel | `ref` | `tag_name` | `html_url` |
| --- | --- | --- | --- |
| Stable | `refs/tags/vX.Y.Z` | `vX.Y.Z` | Final GitHub release URL |
| Beta | `refs/heads/develop` | `beta` | `https://www.npmjs.com/package/qpp-measures-data?activeTab=versions` |

Then send the existing `publish.yml` version-specific Slack message as `releaseNotify` to `p-qppsf-api`, title `New qpp-measures-data release`. Staging alone never announces availability.

### Recovery across builds

Follow Logger's `scripts/publish_release.py` and `buildspec/buildspec-publish.yml`: reconstruct stable progress from the verified merged PR, public npm metadata, Git tag, GitHub release and backfill ancestry. Temporary files last one build. Logger's beta path ends at staging and its stable Slack step has no delivery checkpoint. Measures Data needs the original beta SHA after approval and independent evidence for downstream dispatch and Slack. Use GitHub Deployments for these additions; no database is required.

Before staging, find or create one deployment for the exact SHA in `npm-beta` or `npm-stable`, with `auto_merge: false`, explicit `production_environment` (stable only), and a payload containing package, channel, version, initial build ID and stable PR number where applicable. Do not use a mutable branch as the deployment ref. Paginate records by environment and match package/channel/version; on beta retry use the stored SHA even if `develop` moved. Only trust records and statuses from the release automation identity. Fail closed on duplicates, mismatched identity or missing staging evidence for an already public beta. Serialize each publish project because GitHub does not enforce uniqueness. Check deployment event subscribers, required contexts and environment policies before cutover; grant deployments read/write only to the publish jobs.

Append deployment statuses with `auto_inactive: false`, a build log link and consistent descriptions for staging started, stage ID, public verification, beta tracking, dispatch and Slack. Mark each external send started before calling and confirmed after acceptance. Read the full status history on retries, skip confirmed effects and mark success only when all required effects finish. Recheck npm and GitHub independently. A pending stage, missing `gitHead`, mismatched tag or uncertain registry response blocks automatic restaging. If a send or status write has an uncertain result, reconcile with the recipient before recording confirmation or authorizing replay. Test interruption between each send and its confirmation; no storage choice makes those writes atomic.

## Infrastructure, validation and cutover

Use trusted buildspecs, isolated project roles, full history where needed, nonprivileged Linux builds, explicit timeouts, retained CloudWatch logs and one concurrent build per release project. Restrict manual starts and overrides. Confirm Secrets Manager GitHub automation access, SSM `/global/npm_token` staging rights for the unscoped package, Slack destination and KMS grants. Restrict variable writes to beta and downstream dispatch to publish jobs. Keep credentials out of untrusted PR code and logs. Use a trusted reporter for `qpp-measures-data/pr` and release results, mapping queued/running and actual completion including stopped and timed-out builds to the correct SHA with log links.

Local history shows `v12.0.0` at `91ccff95` (beta), the stable manifest update at `04164303` and `origin/master` at `d55664f7`. Refresh refs, inspect public npm `latest` and `gitHead`, compare trees and confirm the baseline with maintainers. Stop on unexplained differences. Preserve existing tags; document any approved first-release exception and remove it after recovery testing.

Test fixtures for all events, missing and conflicting labels, freeze transitions, draft concurrency, stale candidates, wrong merge methods, registry failures and partial retries. Run controlled beta and stable rehearsals with isolated destinations. Verify the actual required check on ordinary, release and backfill PRs, including label removal without a commit. Confirm branch rules allow ancestry-preserving backfills. Pause and drain old writers before enabling any new production writer. Verify both approved channels end to end, including downstream receipt, package contents, backfill and next draft. Record evidence in the rollout ticket.

Retire only `.github/workflows/{enforce-pr-labels,pr-feature,pr-release,release-drafter,publish}.yml` after replacement checks pass. Keep benchmark notifications, stale PR, Sonar and dispatch test workflows out of scope. Update `docs/RELEASE_PROCESS.md` with triggers, approvals, lock cleanup, retries and rollback. To roll back, disable new triggers, drain jobs and reconcile registry, tags, open PRs and deliveries before restoring any old writer. Never republish a reserved or public version.
