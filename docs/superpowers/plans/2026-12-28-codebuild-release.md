# QPPA-12447 Measures Data CodeBuild Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace five GitHub Actions workflows with reviewed, recoverable CodeBuild releases of `qpp-measures-data` while preserving PR policy, data packaging and consumer notifications.

**Architecture:** Port [Shared Logger at `fab33ef`](https://github.com/CMSgov/qpp-shared-logger-node/tree/fab33ef) into this repo. Keep its five projects, pinned drafts, reviewed merge commits and operator-approved npm staging. GitHub and npm establish what shipped; GitHub Deployments preserve the beta source and partial delivery progress.

**Tech Stack:** AWS CodeBuild, GitHub REST API and webhooks, Python 3.12, uv, pytest, PyYAML, Node 24, npm 11.17.0, TypeScript, Jest, Bash, Git, jq, Slack.

**Spec:** [Approved design including revised recovery](../specs/2026-12-28-codebuild-release-design.md) · [Ticket](../../ticket.md) · [Logger runbook](https://github.com/CMSgov/qpp-shared-logger-node/blob/fab33ef/docs/RELEASE_PROCESS.md). The ticket supersedes the spike's historical trigger inventory, including beta publication.

## Global Constraints

- Repository `CMSgov/qpp-measures-data`; npm package `qpp-measures-data` on `https://registry.npmjs.org`. Bare SemVer in both manifests and the lockfile root package; `vX.Y.Z` in stable Git tags, drafts and `LATEST_BETA_VERSION`.
- `develop` → `release/vX.Y.Z` → `master`; backfill `master` → `develop`. Maintainers merge reviewed PRs with merge commits. Never force-update shared branches, move existing tags, publish directly or bypass npmjs 2FA.
- Project prefix `qpp-measures-data-`. One concurrent build per release project plus Logger's shared draft/prepare lock. No DynamoDB. No new GitHub Actions dispatcher. Keep existing Sonar, benchmark, stale PR and dispatch-test workflows independent.
- Keep untrusted PR code separate from credentials and privileged automation. Use trusted tooling, validated identifiers and scoped roles. Never print tokens, webhook URLs, complete events or authenticated Git URLs.
- Tasks 1–8 use fixtures, disposable local repositories and mocked external writes. Task 9 requires platform-owner review. Task 10 separates rehearsal from authorized production changes. A passing build that staged a package is **awaiting approval**.

## Review Focus

1. A legacy tag points at a beta while npm and `master` disagree: stop until maintainers verify the exact baseline (Tasks 1, 10).
2. Label removal or a freeze change races an older passing check on the same SHA: the newest evaluation must win (Tasks 3, 9).
3. `develop` advances after staging: beta retries must use the recorded SHA and stable releases the reviewed merge (Tasks 4, 6, 8).
4. npm returns a transient error, missing `gitHead` or a pending stage: never infer permission to stage again (Tasks 5–8).
5. A send succeeds but the status write fails: stop for reconciliation before replaying the external effect (Tasks 5, 7).

---

## File map and working conventions

The Logger checkout is `/Users/nicholas.gates/Code/logger`. Use tracked files from `fab33ef3aa6c28d8654f9b73cfd4268f0e06e0b8`, preserving relative paths. For each port, bring over tests first, adapt fixtures to Measures Data, then port production files. Exclude local caches and virtual environments. Keep changes to the reference small and record upstream revision and deviations in `docs/RELEASE_PROCESS.md`.

| Owner | Files and responsibility |
| --- | --- |
| Shared validation | `scripts/release_config.py`, `scripts/release_validation.py`: identity, GitHub/npm reads, lock, candidate and ancestry checks |
| Draft | `buildspec/draft_release/` and `buildspec/buildspec-draft-release.yml`: notes, version and draft snapshot |
| PR and preparation | `scripts/check_pr_labels.py`, `scripts/check_release_pr.py`, `scripts/prepare_release.py`, `buildspec/buildspec-{type-coverage,prepare-release}.yml` |
| Publication | `scripts/publish_release.py`, new `scripts/publish_beta.py`, `scripts/release_package.py`, `scripts/release_deployment.py`, `scripts/release_notifications.py`, `buildspec/buildspec-publish{,-beta}.yml` |
| Tests | `scripts/tests/` and `buildspec/draft_release/draft_release/tests/`; test names below are acceptance cases to add to the ported suites |
| Operations | `docs/RELEASE_PROCESS.md`, new `docs/CODEBUILD_SETUP.md`; AWS resources belong in the owning infrastructure configuration. This checkout contains no established infrastructure stack. |

Run from the repo root with Python 3.12. For each Python task run its indicated suite before implementation (expect missing module or failed new assertion), then after implementation (expect all cases passing). Use `uv run --no-project --with pytest --with pyyaml python -m pytest scripts/tests/<file>` for each named script suite, or the entire directory once populated. For the draft package run `uv sync --directory buildspec/draft_release --frozen --extra dev` then `uv run --directory buildspec/draft_release --frozen --extra dev pytest`. Keep tests offline after dependency installation; stub GitHub, npm and Slack at their HTTP/CLI boundaries. Before each proposed commit run `git diff --cached --check`, inspect staged paths and commit only the task files.

### Task 1 — Establish release identity and the first-release gate

**Files:** Port both shared validation files, `scripts/tests/{conftest,test_release_config,test_release_validation}.py`. Create the baseline section of `docs/RELEASE_PROCESS.md`.

**Interface:** Keep `release_config.load(environ=None) -> ReleaseConfig`, `ReleaseRepository.published_baseline() -> tuple[str,str,bool]` and `ready(master, develop) -> tuple[str,str,bool]` returning bare version, npm SHA and legacy flag. Preserve `ReleasePending` versus `ReleaseError`.

- [ ] Add `test_identity`, `test_divergent_legacy_refs`, `test_unbackfilled_master` and `test_registry_unknown`. Assert the exact repo/package defaults, mismatch rejection, preparation blocked until ancestry holds, and absence only for a recognized npm version-not-found response. Exercise 403, 429, 5xx, malformed JSON and missing `gitHead`. Run both suites red.
- [ ] Adapt Logger's package constant, owner/repo defaults and URL construction. Remove Logger's legacy constants and repository-specific exception. Require ordinary npm/tag/master equality and baseline ancestry. Preserve pagination and annotated tag dereferencing.
- [ ] Document the read-only preflight: refresh remote refs in a clean checkout, run `npm view qpp-measures-data@latest version gitHead --json`, `git rev-parse 'v12.0.0^{commit}' origin/master origin/develop`, `git log --oneline --graph -15 origin/master origin/develop` and `git merge-base --is-ancestor origin/master origin/develop`. Check the current npm version's tag as well if different. Compare the npm SHA to the tag and master with `git diff --stat` and inspect package contents. Record full SHAs and command exit codes in QPPA-12447.
- [ ] Treat local `91ccff95` (tag), `04164303` (manifest) and `d55664f7` (master) as clues only. If ancestry is missing, use a reviewed reconciliation PR preserving master ancestry. If historical disagreement remains, require explicit approval for a test-pinned exception matching **all** of repository, version, npm SHA, tag SHA and master SHA. Require a full npm-to-candidate comparison in the first PR. Test one changed SHA fails. Remove the exception after first-release recovery testing. Never substitute a guessed npm SHA.
- [ ] If reconciliation is necessary, complete it under the existing reviewed process before making the new backfill validator mandatory. Logger's `verify_backfill` rejects a legacy baseline. Confirm the reviewed master commit is now an ancestor of develop before refreshing the first draft. Keep this one-time procedure separate from normal post-release backfills.
- [ ] Run both suites green; commit `feat: validate Measures Data release identity and baseline`.

### Task 2 — Draft from a pinned develop snapshot

**Files:** Port the tracked `buildspec/draft_release/` package, lockfile and tests, plus `buildspec/buildspec-draft-release.yml`; update `.gitignore` for `.venv/` and `.pytest_cache/`. Keep `.github/release-drafter.yml` as the parity source during migration.

**Interface:** `PYTHONPATH="$CODEBUILD_SRC_DIR/scripts" GITHUB_TOKEN="$GH_PAT" uv run python -m draft_release` from the package directory. `draft_snapshot(draft) -> tuple[str,str]` returns pinned SHA and notes from Logger's `<!-- source-sha: … -->` marker.

- [ ] Add `test_measures_categories_and_escaping`, `test_highest_bump`, `test_snapshot_after_backfill` and `test_preserve_active_candidate` to the package's changelog, resolver and drafter suites. Run red. Assert a PR with both measure and MVP labels appears once in their section; adding benchmark includes it in both sections. Assert title escaping for the configured characters, exact author/number formatting, major over minor over patch, default patch, no empty draft and preservation of unrelated drafts.
- [ ] Copy ordered categories, labels, `change-template`, `change-title-escapes` and resolver from `.github/release-drafter.yml` into `buildspec/draft_release/config.yml`. Wire escaping through `config_loader.py` and `changelog_builder.py` before substitution; test against an existing formatted release example. Update package metadata and refresh `uv.lock` only if the manifest requires it.
- [ ] Adapt `release_drafter.py`, `pr_filter.py` and the buildspec to pin the current remote `develop` once under `automation/stable-release-draft-lock`, then use Task 1's baseline. Include only merged PRs first delivered in that range. Keep a matching draft, refuse ambiguity, preserve active release PRs and wait during publication/backfill. Log the snapshot, version and draft ID. Ensure failed phases cannot report a successful refresh.
- [ ] Exercise competing draft/prepare attempts and release of the lock on normal failures. Run the draft suite green; commit `feat: draft categorized Measures Data releases from develop`.

### Task 3 — Consolidate PR validation and preserve the beta freeze

**Files:** Port the two `check_*.py` files, `scripts/tests/test_check_{pr_labels,release_pr}.py`, relevant assertions from `scripts/tests/test_buildspecs.py` and `buildspec/buildspec-type-coverage.yml`.

**Interface:** Resolve a positive PR number from `CODEBUILD_WEBHOOK_TRIGGER=pr/N` or trusted `PR_NUMBER`; require the expected head SHA. Add `validate_labels(labels: set[str]) -> None` and `beta_frozen(drafts: list[dict], latest_beta: str | None) -> bool` in `check_pr_labels.py`. Report invalid input as a failed check.

- [ ] Run the new cases red: `test_all_eight_notes_labels`, `test_missing_notes_before_version`, `test_multiple_labels_allowed`, `test_label_only_start`, `test_frozen_develop`, `test_forged_release_label`, `test_backfill_during_freeze`. Check no trigger plus no PR number fails. Assert a matching draft and `LATEST_BETA_VERSION=v12.1.0` blocks an ordinary develop PR; absent variable permits it, API failure blocks it.

  ```python
  def test_frozen_develop():
      drafts = [{"draft": True, "tag_name": "v12.1.0"}]
      assert beta_frozen(drafts, "v12.1.0")
      assert not beta_frozen(drafts, "v12.0.0")
      assert not beta_frozen(drafts, None)
      assert not beta_frozen([], "v12.1.0")

  def test_multiple_labels_allowed():
      assert validate_labels({"notes:measure-update", "notes:mvp-update",
                              "version:minor", "version:patch"}) is None
  ```
- [ ] Use the eight notes labels and three version labels in the design. Read current PR metadata and all drafts through trusted automation. Verify repository, branch pair, label, candidate tree or published backfill ancestry using `release_pr_kind` and `verify_backfill`. Reject unrelated `release-pr` use. Preserve Logger's bounded label retry for newly created automation PRs.
- [ ] Run policy on all bases. For `develop` and `master`, run Node 24 `npm ci`, `npm test` (pretest already lints), both Python suites and the release-specific checks. Omit Logger's Sonar upload and coverage threshold. Require trusted policy code and metadata from Task 9; never pass write credentials to PR scripts. Test that validation failures cannot be masked by `post_build`.
- [ ] Run targeted suites green plus `npm ci` and `npm test` on the trusted checkout. Commit `feat: enforce release labels and beta policy in CodeBuild`.

### Task 4 — Prepare and verify a release PR

**Files:** Port `scripts/prepare_release.py`, `scripts/tests/test_prepare_release.py`, `buildspec/buildspec-prepare-release.yml`; extend `test_buildspecs.py` and `test_release_validation.py`.

**Interface:** Preserve Logger's `prepare_release.py select` and `open-pr`, including `DEVELOP_SHA`, `VERSION`, `RELEASE_BRANCH`, `EXISTING_HEAD`, `PREPARED_HEAD`, `REUSE` and `PR_URL`. Derive all release values from the verified draft.

- [ ] Run `test_prepare_v_prefixed_manifests`, `test_branch_created_pr_failed`, `test_develop_advanced`, `test_master_advanced` and `test_candidate_tree_tampered` red in a temporary Git repo. Assert exactly three JSON values change from `v12.0.0` to `12.1.0`; reject extra changes and moved base. An active candidate stays pinned as develop advances.
- [ ] Under the shared lock revalidate one eligible draft, baseline and source before creating or reusing `release/vX.Y.Z`. Update only `package.json` `.version`, lockfile `.version` and `.packages[""].version`. Create the branch only if absent; reuse an identical branch after partial failure. Reject divergent contents. Preserve trusted tooling outside the candidate checkout.
- [ ] Open/reuse one `release-pr` into `master` containing Logger's draft ID and source markers and included changes. Verify the branch head again before opening. Do not create tags, merge, stage or update `develop` here.
- [ ] Run the targeted suites green; commit `feat: prepare reviewed releases from pinned drafts`.

### Task 5 — Record progress and verify the npm package

**Files:** Create `scripts/{release_deployment,release_package}.py`, `scripts/tests/test_release_deployment.py`; adapt Logger's `scripts/tests/test_packaging.py` and `.npmignore`.

**Interfaces:** `find_deployment(repo, channel: str, version: str) -> dict | None`, `begin_deployment(repo, channel: str, version: str, sha: str, build_id: str, pr_number: int | None) -> dict`, `history(repo, deployment_id: int) -> list[str]`, `record(repo, deployment_id: int, description: str, log_url: str) -> None`. `verify_pack(pack: list[dict], version: str) -> None` consumes npm JSON; raise `ReleaseError` on violations.

- [ ] Run `test_paginated_deployment_resume`, `test_duplicate_or_foreign_record`, `test_pending_stage`, `test_unknown_status_write` and `test_pack_runtime_data` red. Include a match on page two, wrong actor, changed SHA, partial response and duplicate records. Prove an ambiguous write cannot trigger another stage.
- [ ] Use `ReleaseRepository` to paginate `deployments` and `deployments/{id}/statuses`. Match `npm-stable` or `npm-beta`, package/channel/version, immutable SHA and trusted actor ID. Create with `ref=sha`, `auto_merge=false`, `production_environment=true` only for stable, and payload `{package, channel, version, build_id, pr_number}`. Retain required checks; confirm their availability on the target SHA before enabling the jobs. Re-read after uncertain creation; stop if ambiguous.
- [ ] Define status descriptions `stage:started`, `stage:<id>` (reserve `started`), `public:verified`, `beta:tracked`, `dispatch:started`, `dispatch:confirmed`, `slack:started`, `slack:confirmed`, `complete`. Write `in_progress` until final `success`, `auto_inactive=false`, and `log_url`. Validate stage ID length against GitHub's description limit in rehearsal; retain full ID in the build log and link it if too long. A lone started marker requires reconciliation. Never use `/tmp` as cross-build storage.
- [ ] Run `npm ci`, `npm run build` and `npm pack --dry-run --json` in a clean trusted checkout. Compare packed paths before/after `.npmignore` changes. Require `dist/index.js`, `dist/index.d.ts`, `util/program-names/program-names.json` and representative shipped measures, benchmarks, MVP and clinical data. Exclude `buildspec/`, release Python files/tests, internal `docs/`, local spike extracts, caches and secrets without dropping runtime `scripts/` content. Install a local tarball in a disposable consumer and call `getProgramNames()` and `getValidPerformanceYears()`; expect nonempty results.
- [ ] Run both suites green; commit `feat: verify package contents and persist release progress in GitHub`.

### Task 6 — Stage and finalize stable releases

**Files:** Port `scripts/publish_release.py`, `scripts/tests/test_publish_release.py`, `buildspec/buildspec-publish.yml`; extend `test_buildspecs.py`.

**Interface:** Keep `verify`, `check-npm-state`, `verify-npm-publish`, `finalize-release` and `open-backfill-pr`. `verify` produces `MERGE_SHA`, `VERSION`, `RELEASE_ALREADY_PUBLISHED` and draft identity. Use Task 5 before any staging call. Leave external delivery disabled until Task 7.

- [ ] Run `test_verified_merge_only`, `test_stage_then_retry`, `test_public_wrong_head`, `test_latest_moved` and `test_recover_after_tag_or_backfill` red. Reject unmerged, wrong head/base, squash, rebase, reversed parents, altered tree and unlabeled PRs. A retry before approval makes zero new staging calls; retries after approval make zero additional GitHub releases or backfill PRs.
- [ ] Resolve the merged PR from the webhook or original `PR_NUMBER`. Verify same repository, branch regex, pinned draft and exact two-parent merge against Task 4. Check out that merge SHA and verify package identity and version. Preserve trusted scripts across checkout. Reject a published GitHub release missing its npm version.
- [ ] For a recognized absent version with no prior stage, run `npm ci`, `npm run build`, Task 5 pack checks and final source/tree verification. Record staging intent, run `npm stage publish --tag latest --access public --registry=https://registry.npmjs.org`, capture stage ID, checkpoint and exit awaiting approval. Test the actual CLI output format in isolation. A failed stage must skip every later effect.
- [ ] On retry require both version-specific and `latest` npm metadata to identify this package, version and merge `gitHead`. Record verification, create or validate the exact tag, finalize the same draft, and open/reuse the labeled `master` → `develop` PR unless ancestry already proves completion. On conflicts stop with recovery guidance. Never retag or overwrite a mismatched release.
- [ ] Run suites green; commit `feat: stage and finalize stable npm releases from verified merges`.

### Task 7 — Preserve consumer dispatch and Slack delivery

**Files:** Create `scripts/release_notifications.py` and `scripts/tests/test_release_notifications.py`; wire into `buildspec/buildspec-publish.yml` after successful backfill handling. Snapshot `.github/workflows/publish.yml:167-192` into test expectations before deletion.

**Interface:** `notify(repo, deployment_id: int, channel: str, version: str, release_url: str | None) -> None`. Require verified publication and beta tracking for beta. Read Task 5 history before each operation.

- [ ] Run `test_stable_payload`, `test_beta_payload`, `test_no_staging_notification`, `test_dispatch_success_slack_fails` and `test_interrupted_confirmation` red. Assert the entire request body and exact message, ordering, no duplicate confirmed send and no automatic replay after an uncertain response.
- [ ] POST `lib-update-event` to `CMSgov/qpp-submissions-api/dispatches` via the GitHub repos API. Use exactly `private_package: @CMSGov/qpp-measures-data`, `public_package: qpp-measures-data`, and the following fields:

  | Channel | `ref` | `tag_name` | `html_url` |
  | --- | --- | --- | --- |
  | stable | `refs/tags/vX.Y.Z` | `vX.Y.Z` | Final GitHub release HTML URL |
  | beta | `refs/heads/develop` | `beta` | `https://www.npmjs.com/package/qpp-measures-data?activeTab=versions` |

- [ ] Require GitHub HTTP 204 before Slack. Use `SLACK_WEBHOOK_URL`, `p-qppsf-api`, `releaseNotify`, title `New qpp-measures-data release`. Preserve these messages with values interpolated:

  ```text
  `qpp-measures-data` has been updated to version <RELEASE_URL|vX.Y.Z>
  `qpp-measures-data` has a new beta version available for testing: X.Y.Z-beta.N
  ```

- [ ] Record intent and confirmation separately. Validate Slack HTTP status and success body. On confirmed rejection record `<effect>:rejected` and allow retry of that effect. For uncertain outcomes require operator evidence and a trusted reconciliation status (`<effect>:confirmed` or `<effect>:rejected`) before continuing. Apply the same rule to uncertain stages after inspecting npmjs. Document the authorized status writer and audit evidence in Task 10. Mark `complete` only after both confirmations.
- [ ] Run notification, deployment and stable suites green; commit `feat: resume Submissions API and Slack notifications safely`.

For recovery, use a restricted operator procedure with the automation identity while both publishers are stopped. Inspect npmjs and the build log for `stage:started` without an ID. Append `stage:<id>` for a matched stage, or `stage:rejected` only after confirming absence from both the staging UI and public registry. Reserve `rejected` as a status keyword. Do not add a general replay override. Test that a later confirmed stage always blocks restaging.

### Task 8 — Stage and finalize beta by version

**Files:** Adapt `buildspec/buildspec-publish-beta.yml`; create `scripts/publish_beta.py`, `scripts/tests/test_publish_beta.py`; extend `test_buildspecs.py`.

**Interface:** `publish_beta.py` reads only `BETA_VERSION` as operator input. `resolve_beta(repo, version: str) -> tuple[str, dict | None]` returns the pinned SHA and existing deployment, if any. Use Tasks 5 and 7.

- [ ] Run `test_strict_beta_input`, `test_retry_after_develop_moves`, `test_public_beta_without_record`, `test_beta_tag_moved` and `test_tracking_before_dispatch` red. Accept `12.1.0-beta.0`; reject a leading `v`, bare stable, leading-zero integers, other prereleases and trailing newline. Assert no Git writes, `latest` changes or notifications at staging.
- [ ] On first start pin `origin/develop`, confirm version absence and create the deployment. Run `npm ci`, `npm version "$BETA_VERSION" --no-git-tag-version`, `npm run build`, pack checks and `npm stage publish --tag beta --access public --registry=https://registry.npmjs.org` with the same intent/ID checkpoints. Record `latest` before and after in rehearsal. Stop for npmjs approval.
- [ ] On rerun use the stored source even if the branch advanced. Require trusted staging evidence, public package/version `gitHead` and `beta` tag all matching. Reject stale retries that would regress tracking. Set or verify `LATEST_BETA_VERSION=vX.Y.Z` through the repository variables API, record `beta:tracked`, trigger Task 9's freeze recheck and call `notify`. No release, backfill, stable tag or manifest push.
- [ ] Run all script and draft tests green. Commit `feat: finalize approved beta releases and refresh beta tracking`.

### Task 9 — Configure the five projects and trusted event reporting

**Files:** Create `docs/CODEBUILD_SETUP.md` and `scripts/tests/test_codebuild_contract.py`. Add project definitions, event receiver and reporter tests in the platform owner's infrastructure stack. Record its actual repository, paths, reviewed change and environment IDs in the setup guide before deployment. Do not create a parallel infrastructure stack without owner agreement.

**Interface:** Trusted PR start: `{PR_NUMBER, EXPECTED_HEAD_SHA}` plus source revision; webhook starts use the PR trigger and verified GitHub head. Report `qpp-measures-data/pr` on the PR head and `qpp-measures-data/<project suffix>` on each release's pinned source. Route beta tracking and draft/publication changes to a trusted open-PR recheck.

- [ ] Write failing fixture tests for opened, reopened, synchronize, labeled, unlabeled, closed-unmerged, merged, push and manual starts. Include wrong repo, bad signature, redelivery, stale completion on the same SHA, timeout, stop, failed source download and freeze changes without new commits. Assert allowed project, source SHA, status context and no unintended starts. Run the contract suite red.
- [ ] Confirm the owning AWS account, region, GitHub connection, available shared receiver/reporter, secret owners, deployment subscribers, branch protections and environment rules with platform owners. Use this exact project matrix, initially with production writers disabled:

  | Suffix | Buildspec under `buildspec/` | Trigger |
  | --- | --- | --- |
  | `pr` | `buildspec-type-coverage.yml` | `PULL_REQUEST_CREATED`, `PULL_REQUEST_UPDATED`, `PULL_REQUEST_REOPENED`, all bases; additional trusted starts below |
  | `draft-release` | `buildspec-draft-release.yml` | `PUSH` head `^refs/heads/develop$` or manual refresh |
  | `prepare-release` | `buildspec-prepare-release.yml` | Manual without overrides |
  | `publish` | `buildspec-publish.yml` | `PULL_REQUEST_MERGED` AND base `^refs/heads/master$` AND head `^refs/heads/release/v[0-9]+[.][0-9]+[.][0-9]+$`; manual `PR_NUMBER` retry |
  | `publish-beta` | `buildspec-publish-beta.yml` | Manual `BETA_VERSION` only |

- [ ] Use nonprivileged Linux x86_64, full Git history, explicit build/queue timeouts, retained CloudWatch logs and one concurrent build per release project. Proposed starting values: 8 GiB memory, 30-minute build and queue limits, 30-day logs subject to platform policy. Confirm image supports both runtimes, `npm stage publish --help`, uv, Git and jq. Restrict source/buildspec overrides and manual starts through the approved operator entry point. Confirm the executing tooling revision even on webhook and retry builds.
- [ ] Use separate roles. Give draft/prepare only required GitHub draft, lock, branch, PR and label operations. Grant stable tag/release/backfill writes; beta alone writes variables. Both publishers need deployment read/write, downstream dispatch, Slack and SSM `/global/npm_token` staging access. Verify Secrets Manager GitHub identity and cross-account KMS grants. Use transient user npm config; exclude it from logs and artifacts. No release secrets in PR builds. Verify GitHub credential scopes separately from AWS secret access.
- [ ] Use a trusted PR buildspec and pinned policy scripts supplied by the platform. Have a trusted integration fetch current labels, private draft metadata and variable values and run policy or provide a read-only validated snapshot before untrusted tests. Never expose its token to PR code. Keep the reporting identity external. Validate the actual head SHA, including forks, before accepting results.
- [ ] Native [GitHub filters](https://docs.aws.amazon.com/codebuild/latest/userguide/github-webhook.html) omit label changes. Reuse a verified AWS receiver or configure API Gateway/Lambda for `pull_request` labeled/unlabeled only. Verify the raw-body GitHub signature, repository, action and delivery ID; deduplicate via the approved event integration. Fetch the current open PR head and start only `qpp-measures-data-pr`. On beta variable, draft or release state changes, compare freeze state and paginate/recheck affected open `develop` PRs. Exercise freeze activation and release without pushes.
- [ ] Use one trusted status writer. Set pending on acceptance; correlate PR number, head, current evaluation ID and CodeBuild ID. Serialize updates per PR using the platform event service and retain the current evaluation ID in the GitHub check's `external_id`. Ignore superseded builds and revalidate current policy before success. Map queued, running, succeeded, failed, fault, stopped/cancelled and timeout via CodeBuild state events to GitHub checks with log links. A missing completion must never turn green. Test out-of-order events including label removal during a passing build.
- [ ] Run contract tests and the owning stack's validation/preview. Compare deployed filters, roles, buildspecs and actual check links in isolation. Attach evidence and commit `docs: specify CodeBuild event and permission contracts` with tests; review infrastructure changes separately.

### Task 10 — Rehearse, cut over and retire old workflows

**Files:** Finish `docs/RELEASE_PROCESS.md` and `docs/CODEBUILD_SETUP.md`. Retire only `.github/workflows/{enforce-pr-labels,pr-feature,pr-release,release-drafter,publish}.yml`. Update `scripts/tests/test_codebuild_contract.py` for the final state.

- [ ] First run the retirement assertion against the old workflows; expect failure while any superseded writer remains enabled. Keep the assertion scoped to cutover until ready. Freeze golden category/payload fixtures so tests no longer depend on removed YAML. Run all other Python tests, `npm ci`, `npm test`, `npm run build` and `npm pack --dry-run --json`. Require green suites and verified contents.
- [ ] Document who starts jobs, who merges PRs and who approves npm stages. Include how to find the deployment, build logs and stage ID, verify package/version/tag before 2FA, resume with the original input, reconcile uncertain sends, and clear a stale lock only after both jobs stop. Explain that the deployment status writer must use the trusted release identity and record operator evidence in the ticket. Never replay blind.
- [ ] Rehearse in an isolated repository with a disposable npm package, test Slack destination and dispatch receiver. Scope identity overrides to that environment. Demonstrate invalid labels → pass after labeling → fail after removal on an unchanged SHA. Verify all five categories, highest bump, manual refresh, pinned preparation, branch reuse and rejected squash merge. Test GitHub Deployment creation against actual required contexts; verify no accidental deployment subscribers run.
- [ ] Rehearse both staging paths through real manual approval. Check the registry exposes `gitHead` for the staged builds. Interrupt after staging, tagging, dispatch acceptance and Slack acceptance. Prove retries skip completed work, pause uncertain sends and do not duplicate backfills. Block production if npm metadata, stage IDs or delivery evidence cannot support the approved checks.
- [ ] In a coordinated window complete Task 1's live baseline review and reconcile outstanding drafts/betas. Install the required PR check on `develop` and `master`, verify release/backfill automation authors can trigger it and allow merge commits without forcing backfill to be current with newer develop work. Pause and drain old draft/publish jobs before enabling any new production writers. Disable legacy `publish.yml` before finalizing any GitHub release to prevent its `release.published` trigger firing.
- [ ] With separate release authorization, run beta twice around 2FA. Verify `npm view qpp-measures-data@beta version gitHead --json`, unchanged `latest`, correct `vX.Y.Z` variable, freeze behavior and both deliveries. For stable run draft → prepare → reviewed merge → stage → 2FA → same `PR_NUMBER`. Verify `npm view qpp-measures-data@latest version gitHead --json` equals the reviewed version and merge SHA, `git rev-parse 'vX.Y.Z^{commit}'` matches after fetching tags, and the GitHub release and both consumer messages link to it. Substitute the actual tag in commands.
- [ ] Merge the single backfill PR by merge commit. Require `git merge-base --is-ancestor origin/master origin/develop` exit 0 on refreshed refs, freeze cleared when the draft is finalized, and the next draft preserving only unshipped work. Record check URLs, SHAs, stage/deployment IDs, receiver acknowledgements and Slack permalinks in QPPA-12447. Remove any temporary baseline exception and rerun the ordinary baseline tests.
- [ ] Remove the five replaced files only after parity evidence, switch off obsolete required check names, run the retirement assertion and complete regression suites green, and inspect `git diff --name-status` for unrelated deletions. Commit `chore: retire superseded Measures Data release Actions and publish runbook`.
- [ ] **Rollback drill:** Disable new starts, drain builds, inspect deployments, npm stages/public versions, Git refs, PRs and delivery receipts. Restore former check requirements and workflows only for operations proven safe to resume. After approval recover forward from the original inputs; never republish a reserved version or move an existing tag. Record the responsible maintainer and recovery result.

## Acceptance evidence

| Ticket criterion | Evidence required before closing |
| --- | --- |
| CodeBuild PR enforcement | Tasks 3, 9–10: unchanged-SHA label and freeze transitions, all three PR kinds |
| Automatic drafts and existing release rules | Tasks 1–2, 10: develop push, five categories, version and snapshot comparison |
| Stable release parity | Tasks 4–6, 10: reviewed PR, stage, approval, verified tag, release and ancestry |
| Manual beta | Tasks 5, 8, 10: same-version rerun, stored SHA, `beta` and tracked base |
| Integrations and end-to-end validation | Tasks 7–10: both receiver acknowledgements, Slack links and interrupted retries |
| Cleanup and operator documentation | Task 10: five retired workflows, remaining checks intact, runbook and rollback drill |
