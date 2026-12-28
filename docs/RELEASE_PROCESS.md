# Measures Data release process

The shared release validators are adapted from [Shared Logger at `fab33ef`](https://github.com/CMSgov/qpp-shared-logger-node/tree/fab33ef). They use `CMSgov/qpp-measures-data` and the public, unscoped npm package `qpp-measures-data`. The published baseline requires a finalized stable GitHub release whose `vX.Y.Z` tag resolves to npm `latest`'s `gitHead`. Preparation also requires `origin/master` to equal that commit and be an ancestor of `origin/develop`. There is no historical baseline exception in the validator.

**Cutover status:** The CodeBuild release process below is staged. The owning stack, connection and live acceptance evidence are unconfirmed; the legacy workflows remain in place. Follow [the rollout gates](#coordinated-cutover) before using CodeBuild for production release operations.

## First-release baseline: read-only preflight

Before enabling the new release jobs, use a fresh disposable clone of `CMSgov/qpp-measures-data` with complete history. Do not reuse a checkout whose local tags can outlive deletions on `origin`. Cloning, querying refs, and npm inspection do not change remote state.

```sh
inspection_dir=$(mktemp -d)
git clone https://github.com/CMSgov/qpp-measures-data.git "$inspection_dir/repo"
cd "$inspection_dir/repo"
npm view qpp-measures-data@latest version gitHead --json
git ls-remote --exit-code origin refs/tags/v12.0.0 'refs/tags/v12.0.0^{}'
git rev-parse refs/tags/v12.0.0
git rev-parse 'v12.0.0^{commit}' origin/master origin/develop
git log --oneline --graph -15 origin/master origin/develop
git merge-base --is-ancestor origin/master origin/develop
```

Record the output and exit code immediately after each command in [QPPA-12447](https://jira.cms.gov/browse/QPPA-12447), including the exact npm version and the full npm, tag, `master`, and `develop` SHAs. An ancestry exit code of `0` means `master` is an ancestor; `1` means it is not. Other nonzero results indicate an error to investigate. The previously observed local `91ccff95` (tag), `04164303` (manifest update), and `d55664f7` (`master`) are clues only. Do not infer the npm SHA from any of them or proceed without a verified `gitHead`.

Set `npm_version` and `npm_sha` to the verified values from `npm view`. If `latest` differs from `12.0.0`, check its tag the same way. The local raw tag SHA must match the exact `refs/tags/v…` line from `origin`. The local tag commit must match the `^{}` line for an annotated tag, or the raw SHA for a lightweight tag. Stop if either required tag is missing on `origin`, cannot be resolved locally, or any SHA differs from the corresponding remote value. Record both the raw and peeled SHAs as applicable. Use the published version's verified tag for the comparison below.

```sh
tag_ref="refs/tags/v${npm_version}"
git ls-remote --exit-code origin "$tag_ref" "${tag_ref}^{}"
git rev-parse "$tag_ref" "${tag_ref}^{commit}"
git diff --stat "$npm_sha" "${tag_ref}^{commit}"
git diff --stat "$npm_sha" origin/master
npm pack "qpp-measures-data@${npm_version}" --ignore-scripts --pack-destination "$inspection_dir"
tar -tzf "$inspection_dir/qpp-measures-data-${npm_version}.tgz"
```

Inspect the tarball manifest, compiled JS and type declarations, and shipped data against the verified npm commit and the ref comparisons. Record the comparison and inspection results in QPPA-12447. Stop on missing metadata, unresolved refs, or unexplained differences.

Verify the GitHub release records with the checked-in validator. Set `validator_scripts` to the absolute `scripts/` path in a reviewed checkout containing `release_validation.py`, and provide a GitHub read-only token as `GH_TOKEN` without printing it. Set `tag_sha` to the published version's verified tag commit from the checks above. Run from the disposable clone with Python 3.12:

```sh
PYTHONPATH="$validator_scripts" python3.12 - "$npm_version" "$npm_sha" "$tag_sha" <<'PY'
import os
import sys

from release_config import load
from release_validation import ReleaseError, ReleaseRepository

expected_version, npm_sha, tag_sha = sys.argv[1:]
repo = ReleaseRepository(os.environ["GH_TOKEN"], load({}))
try:
    version, published_sha, _ = repo.published_baseline()
    if version != expected_version or published_sha != npm_sha or published_sha != tag_sha:
        raise ReleaseError("The current published baseline differs from the verified npm or origin snapshot.")
except ReleaseError as error:
    raise SystemExit(str(error))
print(f"v{version} {published_sha}: finalized and non-prerelease; no newer finalized stable release")
PY
```

The validator reads all GitHub release pages and requires exactly one matching release record that is finalized and non-prerelease, with no newer finalized stable release. Record the command output and exit code in QPPA-12447. Stop on any error, including a draft still awaiting finalization or a snapshot that changed during preflight. The ordinary gate also requires the npm and tag commit to equal `origin/master`, and requires `origin/master` ancestry in `origin/develop`. If those checks do not hold, follow the one-time reconciliation process before proceeding.

## One-time baseline reconciliation

1. If `master` is missing from `develop` history, complete a reconciliation PR under the existing reviewed process **before** making the new backfill validator mandatory. Integrate `master` into `develop` with a merge that preserves the reviewed `master` commit as an ancestor. If conflicts require a temporary integration branch, resolve them there and merge through a reviewed PR that preserves the ancestry. Do not squash, rebase, force-update shared branches, or move existing tags. The new `verify_backfill` rejects a legacy baseline, so this reconciliation is separate from the normal post-release backfill.
2. Refresh remote refs and verify `git merge-base --is-ancestor <reviewed-master-sha> origin/develop` exits `0`. Recheck the current `origin/master` as well. Record both checks and the reviewed PR in QPPA-12447 before refreshing the first draft.
3. If npm, the release tag and `master` still disagree due to a verified historical discrepancy, stop the cutover. A temporary exception requires explicit maintainer approval and a test-pinned match on **all five** values: repository, npm version, full npm `gitHead`, full dereferenced tag SHA and full `master` SHA. Test that changing any one SHA fails. Keep the existing refs intact.
4. Include a full comparison from the verified npm commit to the pinned candidate in the first release PR. Reviewers must inspect that comparison because the PR's diff against `master` can omit changes that are on `master` but never shipped. If an exception was approved, remove it after first-release recovery testing and rerun the ordinary baseline validation.

## Operators and start inputs

- The platform owner provisions the trusted projects, event receiver, policy evaluator and Checks writer. GitHub events drive PR checks, automatic draft refresh, and the first stable publisher start. See the [five project and check names and their source pins](CODEBUILD_SETUP.md#five-operator-projects); `qpp-measures-data/pr` is the required check from the approved app on `develop` and `master`. Ordinary PRs require a supported `notes:*` and `version:*` label. Release and backfill exceptions require verified canonical PRs with `release-pr`; full tests still apply on both protected bases.
- An authorized release operator uses the approved start interface for manual draft refresh (`qpp-measures-data-draft-release`, no inputs), preparation (`qpp-measures-data-prepare-release`, no inputs), stable recovery (`qpp-measures-data-publish`, original `PR_NUMBER` only), or beta (`qpp-measures-data-publish-beta`, original bare `BETA_VERSION=X.Y.Z-beta.N` only). Never supply a source, version override for stable, buildspec, artifact path or credentials. The platform pins trusted tooling separately from the event source. Draft refresh reads current `develop` under the shared lock and preserves an active candidate; prepare uses the validated draft snapshot.
- An authorized repository maintainer merges reviewed release and backfill PRs using **Create a merge commit**. Use the approved merge path and verify current evidence. Squash, rebase, unreviewed branch pushes and bypassing protection are incompatible with release verification. The authorized npm package maintainer separately approves the exact staged upload with their own npmjs account and 2FA after release authorization.

## Stable release

1. Review the managed draft after the `develop` push or manual refresh. Check its stable version, pinned snapshot and release notes against unshipped work. The five categories are Measure & MVP Updates, Benchmark Updates, Features, Bug Fixes and Maintenance. A PR appears once per matching category; the highest labeled bump wins (`major` > `minor` > `patch`; historical default `patch`).
2. Start preparation. It requires the published baseline to be backfilled and independently checks that other stable deployment journals are complete or explicitly reconciled and abandoned. A finalized release and merged backfill do not waive missing notification confirmations. Review the canonical `release/vX.Y.Z` → `master` PR. Verify its pinned `develop` snapshot and that the preparation commit changes only the version strings in `package.json`, `package-lock.json` and `package-lock.json`'s `packages[""].version`. A preparation retry reuses only a verified matching branch and PR. Require review, the trusted check and an ancestry-preserving two-parent merge.
3. Record the PR number and merge SHA. The accepted merge starts the stable project. It independently verifies the merge, draft and npm baseline; the protected build proof and tarball must bind to the merge and its tree even if the native CodeBuild download was the PR head. The job stages the exact archive with `latest` and waits. Use [the approval procedure](#find-and-approve-the-exact-npm-stage); a green build can mean waiting for approval.
4. After approval, start the stable project with the **same `PR_NUMBER`**. It verifies both the exact public version and `latest` (including the merge `gitHead`), creates or verifies `vX.Y.Z` at that merge, finalizes the pinned draft, and creates or reuses one labeled `master` → `develop` backfill PR unless the release is already an ancestor of `develop`. It sends the consumer dispatch and Slack notification only after those steps succeed. Run `npm view qpp-measures-data@latest version gitHead --json`; require the reviewed version and merge `gitHead`. From a disposable full-history checkout with canonical `origin`, set `version` to the actual bare version and `expected_sha` to the full reviewed merge SHA. Require a successful fetch and compare the exact raw and peeled tag from `origin` with the local tag and the reviewed merge:

   ```sh
   (
     set -eu
     tag_ref="refs/tags/v${version:?Set the reviewed bare version}"
     : "${expected_sha:?Set the full reviewed merge SHA}"
     git fetch origin --tags
     remote_tag=$(git ls-remote --exit-code origin "$tag_ref" "${tag_ref}^{}")
     remote_raw=$(printf '%s\n' "$remote_tag" | awk -v ref="$tag_ref" '$2 == ref { print $1 }')
     remote_peeled=$(printf '%s\n' "$remote_tag" | awk -v ref="${tag_ref}^{}" '$2 == ref { print $1 }')
     local_raw=$(git rev-parse --verify "$tag_ref")
     local_commit=$(git rev-parse --verify "${tag_ref}^{commit}")
     printf 'origin raw: %s\norigin peeled: %s\nlocal raw: %s\nlocal commit: %s\nreviewed merge: %s\n' \
       "$remote_raw" "${remote_peeled:-<lightweight tag>}" "$local_raw" "$local_commit" "$expected_sha"
     test -n "$remote_raw"
     test "$remote_raw" = "$local_raw"
     test "${remote_peeled:-$remote_raw}" = "$local_commit"
     test "$local_commit" = "$expected_sha"
   )
   ```

   Stop on any failed command, missing tag or mismatch, even if a local tag resolves. Record the origin raw and peeled SHAs (raw is the commit for a lightweight tag), the reviewed merge and npm results. Confirm the GitHub release and both consumer messages link to that tag's release and the deployment reaches `complete`.
5. Review and merge the single backfill PR by merge commit. On refreshed refs, `git fetch origin && git merge-base --is-ancestor origin/master origin/develop` must exit `0`. Confirm the finalized draft no longer freezes `develop`, including when the draft event is missed, and verify the next draft contains only unshipped work.

## Manual beta release

1. Record current `latest` version and `gitHead`. Start `qpp-measures-data-publish-beta` with the approved bare `BETA_VERSION`. The protected publisher pins the canonical `develop` SHA at actual first-run resolution; a read-only preflight pin is provisional until then. If `develop` moves before that resolution, stale input is rejected before deployment creation or staging. Movement afterwards does not repin that invocation; retries use the authoritative `npm-beta` deployment's stored SHA even if `develop` advances.
2. The job stages the exact pinned archive with `beta`. Verify it as below and approve it with 2FA. Resume with the **same `BETA_VERSION`**. Set `BETA_VERSION` in your inspection shell to that original input. Verify both `npm view qpp-measures-data@beta version gitHead --json` and `npm view "qpp-measures-data@${BETA_VERSION}" version gitHead --json` have that version and stored SHA; verify `npm view qpp-measures-data@latest version gitHead --json` is unchanged. Beta does not write branches, tags, GitHub releases or backfills.
3. Verify the single tracking writer reads back `LATEST_BETA_VERSION=vX.Y.Z` (base without the prerelease suffix), records `beta:tracked`, then sends both deliveries and records `complete`. A matching draft freezes ordinary `develop` PRs without a new commit; verified release/backfill exceptions still follow their normal rules. A finalized or removed matching draft clears that freeze. The platform reconciles confirmed current state even when deployment status or draft/release deliveries are delayed or lost; delivery or a `beta:tracked` status alone is not proof that the PR check has been refreshed. See [freeze reconciliation](CODEBUILD_SETUP.md#freeze-invalidation-without-a-push).

## Find and approve the exact npm stage

1. In CodeBuild, open the accepted project/build ID and its CloudWatch logs. In GitHub, locate the single matching environment deployment in the paginated API (`npm-stable` or `npm-beta`; set `environment` accordingly). Then set `deployment_id` to its numeric ID and list all status pages with read-only Deployments access:

   ```sh
   gh api --method GET --paginate "repos/CMSgov/qpp-measures-data/deployments?environment=${environment}&per_page=100"
   gh api --method GET --paginate "repos/CMSgov/qpp-measures-data/deployments/${deployment_id}/statuses?per_page=100"
   ```

2. Verify the deployment's creator matches the channel's configured numeric `RELEASE_DEPLOYMENT_ACTOR_ID`; its immutable `ref` and `sha` must equal the verified merge/stored beta SHA. Match the payload's package, channel, bare version, original build ID and stable PR number (null for beta). Check the full timeline oldest first (ascending status `id`), with unique IDs, canonical deployment links, trusted creator and HTTPS log links. Checkpoints use `in_progress` except `complete` (`success`) and operator-reconciled `abandoned` (`failure`). Read the stage confirmation after `stage:started`, with no later `stage:` status. For `stage:<id>`, use the literal ID; for `stage:linked`, open that exact status's `log_url` and find the full `npm stage ID:` line. `stage:started` and `stage:rejected` are not confirmations. Ambiguous history, missing build log or unknown stage requires reconciliation.
3. In the npmjs staging UI for `qpp-measures-data`, locate the exact stage ID. Cross-check package, bare version, intended tag (`latest` for stable, `beta` for beta), and staged `gitHead` against trusted journal, build proof and artifact receipt. Compare the staged artifact identity to the captured artifact/digest using the evidence available in the approved rehearsal. Stop if npm cannot expose enough information to make these checks or if anything conflicts. After separate authorization, approve that exact stage with 2FA. Record approver, time and stage ID; verify the public exact version and correct dist-tag with `gitHead` before resuming.

## Reconcile before retrying

For any uncertain release effect, pause automatic, manual and retry starts for **both** `qpp-measures-data-publish` and `qpp-measures-data-publish-beta`. Drain queued, running and retry work in both channels, including already accepted starts that have not produced a build yet; verify neither can still write. Hold npm approvals and dist-tag changes until the outcome is reconciled. This is a shared pause even when only one channel is affected.

Keep one writer per project and one authorized rehearsal at a time. Before creating a deployment and again before staging, the publisher checks the paginated journal for other lifecycles in its own channel. If any is incomplete, recover its original PR number or beta version; do not move the tag to a newer release to unblock it. Stable and beta journals are independent, and the exact public version/`gitHead` and dist-tag checks still apply to the original retry. GitHub, npm and the recipients do not share a transaction; serialize starts and approval/tag changes through the approved operator gate.

Before every repair, read the canonical deployment and every status page, the npm stage and exact version/tag metadata, and Git refs, draft/release, PRs and tracking as applicable. Compare the original input and pinned artifact/build provenance. Record the evidence in QPPA-12447: original input, trusted actor, deployment/status and build IDs, stage ID and identity or evidence of absence, both recipient receipts/permalinks or evidence of non-delivery, the repair decision and approver. If an effect was never attempted or an item is inapplicable, record why. Unknown evidence remains unknown and does not authorize replay.

Only the authorized writer for the affected resource may apply the approved repair. For deployment statuses, use the channel's configured `RELEASE_DEPLOYMENT_ACTOR_ID` through the approved recovery path. After every repair, read the canonical resource back independently (for a status, re-read the full timeline and verify the new status ID, creator, deployment link and ordering). Record the readback and outcome in QPPA-12447 before lifting the hold. If the repair acknowledgement is uncertain, re-read before making another write. Resume only the original input through the approved interface after the maintainer authorizes reopening. Never replay blind.

- **Uncertain deployment creation:** Require one matching authoritative deployment; resolve conflicting records with the platform owner before another start. Do not create a competing deployment or bypass GitHub's required contexts. The deployment POST omits `required_contexts` and uses `auto_merge: false`.
- **Unresolved `stage:started`:** Locate an accepted stage by ID and independently verify its exact identity. The trusted status writer may record its real ID (or `stage:linked` to the approved build log with the full ID). Record `stage:rejected` only if both staged and public npm prove absence. A confirmed stage awaiting approval needs no new artifact. An exact public retry also needs no new artifact, but requires trusted stage confirmation. A missing `gitHead`, unavailable registry lookup, reserved/public version, or a moved tag never authorizes another stage.
- **Terminal abandonment:** Only the maintainer may authorize it after verifying there is no public exact version or tag, no outstanding npm stage or approval, no Git tag/finalized release/backfill or tracking change attributable to this version, and no dispatch or Slack attempt or outstanding delivery effect. Record the authoritative negative evidence and approver before writing. Reconcile every prior `stage:started` to `stage:rejected` based on npm evidence first; the journal must otherwise be empty or contain only paired stage starts/rejections. Once a stage was confirmed or public/delivery progress exists, recover the original release instead. After the hold and evidence review the approved recovery writer may append exactly one terminal `abandoned` (`failure`, `auto_inactive: false`, approved HTTPS build log) as the configured actor, and must read it back through the canonical status history. The publisher also checks exact npm version absence; no job abandons a release automatically and the original abandoned version cannot be restaged. A stable abandonment does not waive the separate stable baseline/ancestry requirements.
- **Interrupted stable finalization or backfill:** Reverify exact npm publication and compare the verified merge with any existing tag and the pinned GitHub release. Resume with the original `PR_NUMBER`; the publisher skips an existing exact tag/release and reuses the one valid backfill PR. Never move an existing tag, create a second backfill, or republish.
- **Interrupted beta tracking:** Reverify exact public `beta` and the stored SHA, then inspect the current variable and trusted `beta:tracked` history. If the variable write may have succeeded without a checkpoint, leave the variable alone and reconcile its current value. Resume with the original `BETA_VERSION` after ruling out a conflict; only the beta publisher may write tracking and confirm `beta:tracked` after readback.
- **Unresolved `dispatch:started` or `slack:started`:** Check the receiver's logs/acknowledgement or the exact Slack message/permalink. With verifiable acceptance, append the corresponding `:confirmed`; with verifiable non-delivery, append `:rejected` and correct the cause before retrying. An inconclusive search is not rejection. Do not use a personal token, change identities or append out of order. Completed effects are skipped; `complete` follows both confirmations.
- **Stale draft lock:** Block new automatic/manual starts of both draft and prepare and verify neither project has queued, running or retrying work. Inspect the exact `refs/heads/automation/stable-release-draft-lock`, build logs, draft, release branches and PRs to establish that the previous owner is gone and determine what it completed. An authorized maintainer may clear only that stale lock ref after recording the old SHA and evidence. Confirm absence before resuming and reconcile partial draft/branch/PR results under the normal guards. Never clear a lock held by a live build.

### Delivery evidence

The dispatch targets `CMSgov/qpp-submissions-api` with event `lib-update-event` and the legacy package fields `@CMSGov/qpp-measures-data` and `qpp-measures-data`. Stable uses `refs/tags/vX.Y.Z`, `vX.Y.Z`, and the exact finalized GitHub release URL. Beta uses `refs/heads/develop`, `beta`, and the npm versions URL. Dispatch HTTP 204 is transport acceptance; capture receiver acknowledgement separately. Slack uses the version-specific message, title `New qpp-measures-data release`, `releaseNotify` and `p-qppsf-api`; capture the actual destination/message permalink. Verify the configured webhook honors that channel and identity.

The Slack caller does not follow redirects. It accepts final HTTP/1.0 or HTTP/1.1 with canonical ASCII status/header lines and CRLF, exactly one canonical decimal `Content-Length` of 1–63 bytes, no `Transfer-Encoding`, no parser defects, and the exact full response token (`200` with `ok`, or a recognized code/token pair for explicit refusal). Interim, malformed, chunked, close-delimited, padded or truncated responses and transport errors require recipient reconciliation; legitimate delivery can still have occurred. Prove the behavior through the actual proxy and TLS route during isolated rehearsal.

## Coordinated cutover

1. **Platform approval:** Confirm the stack, account/region, approved GitHub app/connection and release actor IDs. Review the infrastructure preview, roles/secret grants, trusted artifact and build proof boundaries and status-write recovery path. Keep production CodeBuild writers and success reporting disabled until the [setup acceptance](CODEBUILD_SETUP.md#run-the-contract-and-validate-the-owning-stack) is met.
2. **Isolated rehearsal approval:** Use an approved isolated repository, disposable npm package with real 2FA approver, test dispatch receiver and Slack destination. Scope identity/destination bindings to that environment in reviewed tooling; repository/module defaults or arbitrary `StartBuild` overrides cannot retarget all destinations. Verify all five checks, actual deployment creation under required contexts and no accidental deployment subscribers. With the old same-head check still green and the relevant invalidation suppressed or delayed, attempt actual merges after each of: retarget to a protected base, label removal, freeze activation, and a shared-head membership change introducing a member without passing evidence. Record each denial and bypass restrictions as specified in [setup acceptance](CODEBUILD_SETUP.md#run-the-contract-and-validate-the-owning-stack). If rules alone cannot guarantee current policy, require the owner-approved non-bypassable merge-time guard and repeat the rehearsal on that path before cutover. Prove the five categories/highest bump, manual refresh, pinned preparation, branch reuse and rejected squash. Exercise both channels around actual approval, including exact stage IDs and `gitHead`, then interrupt after staging, tagging, and dispatch/Slack acceptance; confirm safe retries and no duplicate backfill. Stop if the actual environment cannot provide this evidence.
3. **Maintainer cutover and required-check switch:** In the coordinated window, complete the read-only live baseline review above and resolve discrepancies and outstanding legacy drafts/betas/stages. Inventory the actual required check names and their source apps for `develop` and `master` from branch protection and all applicable repository/organization rulesets. Record that inventory, the before/after rule sets and any individually authorized reconciliation. Install and verify the approved app's `qpp-measures-data/pr` on both branches, including that release and backfill automation authors can trigger it. Switch out any superseded legacy requirements that would block these PRs **before opening the first production release or backfill PR**. Establish the proven replacement before removing a legacy requirement; preserve unrelated requirements and enforce equivalent protection throughout. If a protected switch cannot be made, hold merges and production starts. Require reviewed merge commits, verify the non-bypassable merge path, and permit the validated backfill to merge without bringing it up to date with newer `develop` work. Keep the legacy workflow files through parity.
4. **Writer switchover approval:** Pause legacy draft/publish starts, drain queued and running jobs (and their receiver deliveries), and disable legacy `publish.yml` before any CodeBuild GitHub release finalization; its `release.published` trigger would initiate publication. Remove other/manual tracking writers from release operations. Coordinate beta approvals and dist-tag changes with tracking writes; npm and GitHub have no shared transaction and Variables has no compare-and-swap. Enable the approved CodeBuild production starts only once competing writers are off and the platform gates and required check are verified.
5. **Separate production release authorization:** Run beta stage → exact 2FA approval → original version, then stable draft → prepare → review/merge → stage → exact 2FA approval → original PR, with the checks above. Merge backfill, verify ancestry, freeze reconciliation and the next draft. Record check URLs, source/merge SHAs, build IDs, deployment/status and stage IDs, artifact receipt, npm and tag checks, GitHub release and backfill URLs, receiver acknowledgements and Slack permalinks in QPPA-12447. Remove any separately approved temporary baseline exception and rerun the ordinary baseline validation.
6. **Retirement approval:** After parity is signed off, remove only `.github/workflows/{enforce-pr-labels,pr-feature,pr-release,release-drafter,publish}.yml`. Verify the effective required contexts again; remove any remaining obsolete names only under the proven replacement. Keep benchmark notifications, dispatch tests, Sonar, stale PR and other workflows in place. Use the full [retirement regression gate](#retirement-regression-gate) before merging the retirement change or closing the ticket.

### Retirement regression gate

Use Bash at the root of a disposable checkout of the exact reviewed retirement commit. Set `pre_retirement_sha` to the full commit ID of the approved, parity-verified tree immediately before retirement, `retirement_sha` to the full candidate commit ID, and `evidence_dir` to an absolute directory outside the checkout. Use the approved runtime and pre-populated dependency caches for offline runs. Record both SHAs, runtime versions, the exact commands, output and exit status; attach the evidence to QPPA-12447. Stop on any failed, missing or blocked check.

```bash
set -euo pipefail
mkdir -p "$evidence_dir"
test "$(git rev-parse HEAD)" = "$retirement_sha"
git merge-base --is-ancestor "$pre_retirement_sha" "$retirement_sha"
git diff --no-renames --name-status "$pre_retirement_sha" "$retirement_sha" -- \
  > "$evidence_dir/retirement-diff.txt"
deleted=$(git diff --no-renames --name-only --diff-filter=D "$pre_retirement_sha" "$retirement_sha" --)
printf '%s\n' "$deleted" > "$evidence_dir/retirement-deletions.txt"
test "$deleted" = '.github/workflows/enforce-pr-labels.yml
.github/workflows/pr-feature.yml
.github/workflows/pr-release.yml
.github/workflows/publish.yml
.github/workflows/release-drafter.yml'

CODEBUILD_CUTOVER_ACCEPTANCE=1 uv run --offline --no-project --python 3.12 --with pytest --with pyyaml \
  python -m pytest scripts/tests/test_codebuild_contract.py::test_cutover_retires_superseded_workflows \
  > "$evidence_dir/retirement-check.log" 2>&1

export npm_config_offline=true
node --version > "$evidence_dir/node-runtime.txt"
npm --version >> "$evidence_dir/node-runtime.txt"
npm ci > "$evidence_dir/npm-ci.log" 2>&1
CODEBUILD_CUTOVER_ACCEPTANCE=0 uv run --offline --no-project --python 3.12 --with pytest --with pyyaml \
  python -m pytest scripts/tests > "$evidence_dir/shared-python.log" 2>&1
uv run --offline --directory buildspec/draft_release --frozen --extra dev pytest \
  > "$evidence_dir/draft-python.log" 2>&1

claims_fixture=$(mktemp -d "$evidence_dir/claims-fixture.XXXXXX")
git archive "$retirement_sha" claims-related | tar -x -C "$claims_fixture"
(
  cd "$claims_fixture/claims-related"
  UV_OFFLINE=true UV_FROZEN=true UV_PYTHON="${claims_python:-3.13}" make install-dev-dependencies
  .venv/bin/python --version
  .venv/bin/python -m pytest -ra tests/test_parse_single_source
) > "$evidence_dir/claims-python.log" 2>&1

cp lcov.info "$evidence_dir/lcov-before.info"
npm run lint > "$evidence_dir/npm-lint.log" 2>&1
npm_config_ignore_scripts=true npm test > "$evidence_dir/npm-test.log" 2>&1
npm run build > "$evidence_dir/npm-build.log" 2>&1
cmp "$evidence_dir/lcov-before.info" lcov.info
git diff --exit-code HEAD -- lcov.info > "$evidence_dir/lcov-diff.txt"
npm pack --offline --dry-run --json > "$evidence_dir/npm-pack.json"
PYTHONPATH=scripts uv run --offline --no-project --python 3.12 \
  python - "$evidence_dir/npm-pack.json" > "$evidence_dir/npm-inventory.log" 2>&1 <<'PY'
import json
import sys
from pathlib import Path

from release_package import verify_pack

pack = json.loads(Path(sys.argv[1]).read_text())
version = json.loads(Path("package.json").read_text())["version"]
verify_pack(pack, version)
print(f"{pack[0]['filename']}: verified {len(pack[0]['files'])} inventory paths")
PY
```

Review `retirement-diff.txt` for unrelated changes in addition to the exact deletion check. The opt-in assertion checks checkout contents; it is skipped in ordinary runs. The claims project pins Python 3.13 by default and requires Python 3.13+; set `claims_python` to an available compatible interpreter with the locked dependencies cached. The Makefile's Docker test target covers the parser only, so the gate invokes pytest across the full claims test directory. Record the pass/skip counts and reasons for expected skips. Missing dependencies or an unavailable runtime block the full gate. Record package identity and inventory, the unchanged coverage comparison, and the independent owner verification of GitHub workflow state and effective check rules. The dry-run pack inventory does not replace producer artifact and real release evidence.

## Rollback drill

The responsible maintainer and platform owner authorize rollback together. Disable new starts, drain queued/in-flight builds and hold any pending npm approvals until state is known. Capture all trusted deployments/statuses, staged/public npm versions and tags, the tracking variable, Git refs and draft/release, release/backfill PRs, and both delivery receipts. Determine what has already happened for each original input. Restore former required checks and workflows only for operations proven safe to resume, maintaining an effective merge gate and a single writer. Leave legacy `publish.yml` off wherever a staged or public version, existing finalization or uncertain send could be replayed. After npm approval, recover forward with the original `PR_NUMBER` or `BETA_VERSION`; never republish a reserved version, move a tag or replay an uncertain send. Record the responsible maintainer, decision, evidence, restored controls and verified outcome in QPPA-12447 before reopening starts.
