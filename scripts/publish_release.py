#!/usr/bin/env python3
"""Stage one verified stable merge and recover after manual npm approval."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

from check_release_pr import check_only_version_files_changed
from prepare_release import apply_label_with_retry
from release_artifact import PROTECTED_INPUT, REGISTRY, artifact_tag, protected_tarball
from release_deployment import (
    begin_deployment, build_log_url, find_deployment, history, journal_state, record, record_stage_id,
    require_channel_available,
)
from release_notifications import notify
from release_validation import (
    NPM_PACKAGE, SHA, SOURCE_MARKER, STABLE_BRANCH, ReleaseError, ReleaseRepository,
    merge_errors, verify_backfill, verify_candidate, version_key,
)


@dataclass(frozen=True)
class VerifiedRelease:
    pr_number: int
    version: str
    merge: str
    base: str
    tree: str
    release_id: int
    published: bool

    @property
    def tag(self):
        return f"v{self.version}"

    def outputs(self):
        return {"PR_NUMBER": self.pr_number, "VERSION": self.version, "MERGE_SHA": self.merge,
                "BASE_SHA": self.base, "SOURCE_TREE": self.tree, "RELEASE_ID": self.release_id, "RELEASE_TAG": self.tag,
                "RELEASE_ALREADY_PUBLISHED": int(self.published)}


@dataclass(frozen=True)
class PublishedRelease:
    deployment_id: int
    release_url: str
    backfill_url: str | None


def pr_number(environ):
    manual = environ.get("PR_NUMBER", "")
    trigger = environ.get("CODEBUILD_WEBHOOK_TRIGGER", "")
    webhook = re.fullmatch(r"pr/([1-9][0-9]*)", trigger)
    if trigger and (not webhook or (manual and manual != webhook[1])):
        raise ReleaseError("Expected a PR webhook that agrees with any supplied PR_NUMBER.")
    number = manual or (webhook[1] if webhook else "")
    if not re.fullmatch(r"[1-9][0-9]*", number):
        raise ReleaseError("Supply the original positive PR_NUMBER or a pr/N webhook trigger.")
    return int(number)


def tag_target(repo, release):
    # A missing object behind an existing annotated ref is an error, not absence.
    try:
        repo.get(f"git/ref/tags/{release.tag}")
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    target = repo.tag(release.version)
    if not SHA.fullmatch(target) or target != release.merge:
        raise ReleaseError(f"Git tag {release.tag} conflicts with the verified merge; reconcile without retagging.")
    return target


def verify(repo, number):
    """Resolve the owned release and verify its exact, ancestry-preserving merge."""
    pr = repo.get(f"pulls/{number}")
    config = repo.config
    branch = STABLE_BRANCH.fullmatch(pr["head"]["ref"])
    head = pr["head"]["sha"]
    merge = pr.get("merge_commit_sha") or ""
    if (type(pr.get("number")) is not int or pr["number"] != number or pr.get("merged") is not True
            or not repo.same_repo(pr) or pr["base"]["ref"] != config.main_branch or not branch
            or not SHA.fullmatch(head) or not SHA.fullmatch(merge)
            or config.release_pr_label not in {label["name"] for label in pr["labels"]}):
        raise ReleaseError(f"PR #{number} is not a merged, same-repository, labeled stable release PR into master.")
    version = branch[1]
    draft = repo.release(version)
    marker = SOURCE_MARKER.search(draft.get("body") or "")
    if marker is None or marker["owner"] is None or type(draft.get("id")) is not int or draft["id"] <= 0:
        raise ReleaseError("Expected the pinned, owned GitHub release; reconcile its draft identity.")

    if not repo.contains(merge, repo.branch(config.main_branch)):
        raise ReleaseError("The PR's merge is not in master history.")
    commit = repo.commit(merge)
    parents = [parent["sha"] for parent in commit["parents"]]
    tree = commit["tree"]["sha"]
    if (commit.get("sha") != merge or not SHA.fullmatch(tree) or len(parents) != 2
            or not SHA.fullmatch(parents[0]) or parents[0] == head or parents[1] != head):
        raise ReleaseError("Expected a two-parent merge with master first and the verified release candidate second.")
    # GitHub's PR base SHA can predate the actual first parent of the merge.
    base = parents[0]
    candidate = verify_candidate(repo, pr, draft, version, base,
                                 lambda source, head, version: check_only_version_files_changed(repo, source, head, version))
    if errors := merge_errors(base, head, candidate, commit):
        raise ReleaseError(" ".join(errors))
    release = VerifiedRelease(number, version, merge, base, tree, draft["id"], not draft["draft"])
    if release.published and tag_target(repo, release) is None:
        raise ReleaseError(f"Published GitHub release {release.tag} has no tag at the verified merge.")
    return release


def staging_progress(repo, release):
    deployment = find_deployment(repo, "stable", release.version)
    if deployment is None:
        return None, [], True
    if deployment["sha"] != release.merge or deployment["payload"]["pr_number"] != release.pr_number:
        raise ReleaseError("Deployment belongs to a different merge or PR; reconcile before proceeding.")
    checkpoints = history(repo, deployment["id"])
    state = journal_state(checkpoints, "stable")
    if state == "abandoned":
        raise ReleaseError("This stable release was abandoned and cannot be restaged.")
    return deployment["id"], checkpoints, state == "unstaged"


def check_npm_state(repo, release):
    """Return the independent registry state, constrained by trusted staging evidence."""
    metadata = repo.npm_version(release.version)
    latest = repo.npm()
    tag = tag_target(repo, release)
    _, checkpoints, can_stage = staging_progress(repo, release)
    if metadata is None:
        if release.published or tag is not None:
            raise ReleaseError(f"GitHub already has {release.tag}, but npm lacks that version; reconcile before retrying.")
        if "public:verified" in checkpoints:
            raise ReleaseError(f"Previously verified npm {release.tag} is no longer visible; reconcile before retrying.")
        if (not isinstance(latest, dict) or latest.get("name") != NPM_PACKAGE
                or not isinstance(latest.get("gitHead"), str) or not SHA.fullmatch(latest["gitHead"])
                or not isinstance(latest.get("version"), str)
                or version_key(latest["version"]) >= version_key(release.version)):
            raise ReleaseError("npm latest is invalid or no longer precedes the absent candidate; reconcile the registry.")
        return "publish" if can_stage else "awaiting-approval"
    check_public_metadata(release, metadata, latest)
    if can_stage:
        raise ReleaseError(f"Public npm {release.tag} has no confirmed stage; reconcile the deployment history.")
    return "resume"


def verify_npm_publish(repo, release):
    """Revalidate the draft, npm absence and preceding published baseline before staging."""
    if verify(repo, release.pr_number) != release or release.published:
        raise ReleaseError("The release or draft changed since verification; rerun with the original PR_NUMBER.")
    if check_npm_state(repo, release) != "publish":
        raise ReleaseError("Release is already staged or public; rerun with the original PR_NUMBER to resume.")
    config = repo.config
    previous, _, _ = repo.ready(release.base, repo.branch(config.base_branch))
    if version_key(release.version) <= version_key(previous):
        raise ReleaseError("The candidate must advance the strict npm stable baseline.")
    if repo.branch(config.main_branch) != release.merge:
        raise ReleaseError("Master advanced beyond the verified merge; reconcile before staging.")


def run_command(args, *, cwd, env, capture=False):
    return subprocess.run(args, cwd=cwd, env=env, text=True, check=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def parse_stage_id(output, version):
    try:
        result = json.loads(output)
    except ValueError as error:
        raise ReleaseError("npm stage response was not JSON; reconcile the pending stage.") from error
    manifest = result[NPM_PACKAGE] if isinstance(result, dict) and result.keys() == {NPM_PACKAGE} else None
    if (not isinstance(manifest, dict) or manifest.get("name") != NPM_PACKAGE or manifest.get("version") != version
            or not isinstance(manifest.get("stageId"), str) or not re.fullmatch(r"[A-Za-z0-9_-]+", manifest["stageId"])
            or manifest["stageId"] in {"started", "rejected", "linked"}):
        raise ReleaseError("npm stage did not acknowledge the exact package and a stage ID; reconcile the pending stage.")
    return manifest["stageId"]


def stage_command(artifact, auth, registry, *, channel="stable"):
    return ["npm", "stage", "publish", str(artifact), "--tag", artifact_tag(channel), "--access", "public", f"--registry={registry}",
            "--json", "--ignore-scripts", "--fetch-retries=0", "--dry-run=false", "--workspaces=false",
            f"--globalconfig={os.devnull}", f"--userconfig={auth}"]


def stage_release(repo, release, build_id, log_url, stage_home):
    token = os.environ.get("NPM_TOKEN")
    if not token:
        raise ReleaseError("NPM_TOKEN is required to stage the verified release.")
    artifact = stage_home / "package.tgz"
    protected_tarball(PROTECTED_INPUT, artifact, repo.config.full_name, release.merge, release.tree, release.version)
    verify_npm_publish(repo, release)
    deployment = begin_deployment(repo, "stable", release.version, release.merge, build_id, release.pr_number)
    stage_package(repo, deployment["id"], release.version, release.merge, log_url, artifact, token)


def stage_package(repo, deployment_id, version, sha, log_url, artifact, token, *, channel="stable"):
    """Stage an already validated private snapshot and journal the npm acknowledgment."""
    require_channel_available(repo, channel, version)
    if journal_state(history(repo, deployment_id), channel) != "unstaged":
        raise ReleaseError("The original deployment is no longer eligible to stage; reconcile before retrying.")
    stage_home = artifact.parent
    auth = stage_home / "publisher.npmrc"
    auth.write_text("//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n")
    env = {"HOME": str(stage_home), "PATH": os.environ["PATH"], "NPM_TOKEN": token, "NO_UPDATE_NOTIFIER": "1"}
    record(repo, deployment_id, "stage:started", log_url)
    try:
        output = run_command(stage_command(artifact, auth, REGISTRY, channel=channel), cwd=stage_home, env=env, capture=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise ReleaseError("npm stage did not return success; reconcile the pending stage before retrying.") from error
    stage_id = parse_stage_id(output, version)
    print(f"npm stage ID: {stage_id} ({NPM_PACKAGE}@{version}, {channel}, {sha})", file=sys.stderr, flush=True)
    record_stage_id(repo, deployment_id, stage_id, log_url)


def check_public_metadata(release, metadata, latest):
    if metadata is None:
        raise ReleaseError("npm lacks the exact version; reconcile or wait for approval before retrying.")
    if metadata["gitHead"] != release.merge:
        raise ReleaseError(f"Public npm {release.tag} has a conflicting gitHead; reconcile before proceeding.")
    if (not isinstance(latest, dict) or latest.get("name") != NPM_PACKAGE or latest.get("version") != release.version
            or latest.get("gitHead") != release.merge):
        raise ReleaseError(f"npm latest does not identify {NPM_PACKAGE}@{release.version} at the verified merge.")


def refresh_public_npm(repo, release):
    check_public_metadata(release, repo.npm_version(release.version), repo.npm())


def require_release(repo, release):
    if verify(repo, release.pr_number) != release:
        raise ReleaseError("The verified PR or owned draft changed; reconcile before continuing.")


def require_exact_tag(repo, release):
    if tag_target(repo, release) is None:
        raise ReleaseError("GitHub did not confirm the exact release tag; reconcile before retrying.")


def finalized_url(repo, release, data):
    expected = f"https://github.com/{repo.config.full_name}/releases/tag/{release.tag}"
    if (not isinstance(data, dict) or data.get("id") != release.release_id or data.get("tag_name") != release.tag
            or data.get("draft") is not False or data.get("prerelease") is not False
            or data.get("html_url") != expected):
        raise ReleaseError("GitHub did not confirm the same finalized draft; reconcile before continuing.")
    return expected


def finalize_release(repo, release, log_url):
    require_release(repo, release)
    tag_target(repo, release)
    deployment_id, checkpoints, can_stage = staging_progress(repo, release)
    if can_stage:
        raise ReleaseError("Public registry state requires a confirmed stage.")
    refresh_public_npm(repo, release)
    if "public:verified" not in checkpoints:
        record(repo, deployment_id, "public:verified", log_url)
        checkpoints.append("public:verified")

    def require_unchanged_journal():
        if staging_progress(repo, release) != (deployment_id, checkpoints, False):
            raise ReleaseError("Stable deployment timeline changed; reconcile before continuing.")

    if tag_target(repo, release) is None:
        require_release(repo, release)
        require_unchanged_journal()
        refresh_public_npm(repo, release)
        try:
            repo.request("git/refs", "POST", {"ref": f"refs/tags/{release.tag}", "sha": release.merge})
        except HTTPError as error:
            if error.code != 422:
                raise
    require_release(repo, release)
    require_exact_tag(repo, release)
    require_unchanged_journal()
    refresh_public_npm(repo, release)
    if not release.published:
        response = repo.request(f"releases/{release.release_id}", "PATCH", {"draft": False})
        finalized_url(repo, release, response)
        require_release(repo, replace(release, published=True))

    url = finalized_url(repo, release, repo.release(release.version))
    require_exact_tag(repo, release)
    refresh_public_npm(repo, release)
    return deployment_id, url


def open_backfill_pr(repo, release):
    if not release.published:
        raise ReleaseError("Backfill requires the same finalized GitHub release.")
    config = repo.config

    def ready_for_backfill():
        require_release(repo, release)
        finalized_url(repo, release, repo.release(release.version))
        _, checkpoints, can_stage = staging_progress(repo, release)
        if can_stage or checkpoints.count("public:verified") != 1:
            raise ReleaseError("Backfill requires one acknowledged public:verified deployment checkpoint.")
        # Once develop contains the exact publication, no write is required even if master advanced.
        complete = repo.contains(release.merge, repo.branch(config.base_branch))
        if not complete and verify_backfill(repo, release.merge) != release.version:
            raise ReleaseError("Backfill does not match the verified stable version.")
        require_exact_tag(repo, release)
        refresh_public_npm(repo, release)
        return not complete

    if not ready_for_backfill():
        return None

    def find_backfill():
        matches = list(repo.paginate("pulls", state="open", base=config.base_branch,
                                     head=f"{config.owner}:{config.main_branch}"))
        if len(matches) > 1:
            raise ReleaseError("Multiple open backfill PRs; reconcile before continuing.")
        return matches[0] if matches else None

    pr = find_backfill()
    if pr is None:
        if not ready_for_backfill():
            return None
        try:
            pr = repo.request("pulls", "POST", {
                "title": f"Backfill release {release.tag} into {config.base_branch}",
                "head": config.main_branch, "base": config.base_branch,
                "body": (f"Sync the published {release.tag} commit `{release.merge}` into {config.base_branch}.\n\n"
                         f"Release PR: https://github.com/{config.full_name}/pull/{release.pr_number}\n\n"
                         "Use a merge commit to preserve ancestry."),
            })
        except HTTPError as error:
            if error.code != 422:
                raise
            if not ready_for_backfill():
                return None
            pr = find_backfill()

    def verify_pr(pr, number):
        if (not pr or not repo.same_repo(pr) or pr["state"] != "open" or pr["head"]["ref"] != config.main_branch
                or pr["base"]["ref"] != config.base_branch or pr["head"]["sha"] != release.merge
                or type(pr.get("number")) is not int or pr["number"] != number or number <= 0
                or pr.get("html_url") != f"https://github.com/{config.full_name}/pull/{number}"):
            raise ReleaseError("Backfill PR does not match the verified master-to-develop merge; reconcile before continuing.")

    number = pr.get("number") if pr else None
    verify_pr(pr, number)

    def refresh_pr():
        current = repo.get(f"pulls/{number}")
        if not ready_for_backfill():
            return None
        verify_pr(current, number)
        return current

    return pr["html_url"] if apply_label_with_retry(repo, pr, refresh_pr=refresh_pr) else None


def publish(repo, number, build_id, log_url):
    release = verify(repo, number)
    state = check_npm_state(repo, release)
    if state == "resume":
        deployment_id, release_url = finalize_release(repo, release, log_url)
        backfill_url = open_backfill_pr(repo, replace(release, published=True))
        notify(repo, deployment_id, "stable", release.version, release_url, log_url=log_url)
        return PublishedRelease(deployment_id, release_url, backfill_url)
    if state == "publish":
        with tempfile.TemporaryDirectory(prefix="stable-release-") as work:
            stage_release(repo, release, build_id, log_url, Path(work))
    print(f"Awaiting npm approval for {NPM_PACKAGE}@{release.version}. Retry with PR_NUMBER={number} after approval.")
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "verify", "check-npm-state", "verify-npm-publish",
                                           "finalize-release", "open-backfill-pr"))
    command = parser.parse_args().command
    try:
        number = pr_number(os.environ)
        repo = ReleaseRepository(os.environ["GH_PAT"])
        if command == "run":
            result = publish(repo, number, os.environ.get("CODEBUILD_BUILD_ID"), build_log_url(os.environ))
            if result:
                print(f"Finalized release: {result.release_url}")
                print(f"Backfill: {result.backfill_url or 'already complete'}")
            return 0

        release = verify(repo, number)
        if command == "verify":
            for name, value in release.outputs().items():
                print(f"{name}={value}")
            return 0
        for name in ("VERSION", "MERGE_SHA", "RELEASE_ID"):
            if name in os.environ and os.environ[name] != str(release.outputs()[name]):
                raise ReleaseError(f"{name} conflicts with the verified PR; rerun verification.")
        if command == "check-npm-state":
            print(check_npm_state(repo, release))
        elif command == "verify-npm-publish":
            verify_npm_publish(repo, release)
        elif command == "finalize-release":
            _, url = finalize_release(repo, release, build_log_url(os.environ))
            print(url)
        else:
            print(open_backfill_pr(repo, release) or "already complete")
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        status = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
        print(f"ERROR: Stable release stopped ({status}); check the exact PR, npm, and deployment state before retrying.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
