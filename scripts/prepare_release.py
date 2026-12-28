#!/usr/bin/env python3
"""Prepare a stable release PR from the currently managed, pinned draft."""

import json
import os
import sys
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.error import HTTPError, URLError

from check_release_pr import (
    REGULAR_FILE_MODES, VERSION_FILES, check_only_version_files_changed, get_manifest, read_root_tree,
    update_manifest_version,
)
from release_deployment import require_channel_available
from release_validation import (
    SHA, SOURCE_MARKER, STABLE_VERSION, ReleaseError, ReleaseRepository, draft_snapshot,
    matching_release, verify_candidate, version_key,
)


def preparation_pr_payload(version, develop_sha, draft_url, included_changes, draft_id, base="master"):
    body = (
        f"Automated version-update PR prepared from draft release [v{version}]({draft_url}).\n\n"
        f"**Version:** {version}\n"
        f"**Source commit:** `{develop_sha}`\n\n"
        f"### Included changes\n{included_changes}\n\n"
        f"<!-- draft-id: {draft_id} -->\n"
        f"<!-- source-sha: {develop_sha} -->\n"
    )
    return {"title": f"Prepare release v{version}", "head": f"release/v{version}", "base": base, "body": body}


@dataclass(frozen=True)
class Selection:
    version: str
    master: str
    source: str
    draft: dict
    payload: dict
    existing_head: str
    active: dict | None

    @property
    def branch(self):
        return self.payload["head"]

    def output(self, head="", pr=None, *, reused=False):
        return {
            "REUSE": "1" if reused else "0",
            "PR_URL": pr["html_url"] if pr is not None else "",
            "VERSION": self.version,
            "RELEASE_BRANCH": self.branch,
            "DEVELOP_SHA": self.source,
            "MASTER_SHA": self.master,
            "EXISTING_HEAD": self.existing_head,
            "PREPARED_HEAD": head,
            "DRAFT_ID": str(self.draft["id"]),
            "DRAFT_TAG": self.draft["tag_name"],
            "DRAFT_URL": self.draft["html_url"],
        }


def select_eligible_draft(releases: list[dict], develop: str) -> dict:
    eligible = []
    for release in releases:
        tag = release.get("tag_name") or ""
        if (release.get("draft") is True and release.get("prerelease") is False
                and release.get("target_commitish") == develop
                and tag.startswith("v") and STABLE_VERSION.fullmatch(tag[1:])):
            eligible.append(release)
    if len(eligible) != 1:
        raise ReleaseError(f"Expected exactly one eligible stable draft targeting {develop}; found {len(eligible)}.")
    draft = matching_release(releases, eligible[0]["tag_name"][1:])
    body = draft.get("body")
    marker = SOURCE_MARKER.search(body) if isinstance(body, str) else None
    if marker is None or marker["owner"] is None:
        raise ReleaseError("Preparation requires a managed release draft; regenerate or reconcile the draft.")
    if type(draft.get("id")) is not int or draft["id"] <= 0 or not (draft.get("html_url") or "").strip():
        raise ReleaseError("The managed draft is missing a valid release ID or URL.")
    return draft


def _require_master(repo, master):
    if repo.branch(repo.config.main_branch) != master:
        raise ReleaseError("Master changed during preparation; rerun with a current baseline and draft.")


def _require_current_baseline(repo, selection):
    require_channel_available(repo, "stable", selection.version)
    develop = repo.branch(repo.config.base_branch)
    previous, _, _ = repo.ready(selection.master, develop)
    if version_key(selection.version) <= version_key(previous):
        raise ReleaseError("The draft version is no longer newer than the published baseline.")
    if not repo.contains(selection.source, develop):
        raise ReleaseError("The pinned snapshot is not in develop history.")
    _require_master(repo, selection.master)


@contextmanager
def _locked_preparation(repo, expected_master=None):
    master = repo.branch(repo.config.main_branch)
    if expected_master is not None and master != expected_master:
        raise ReleaseError("Master changed after selection; rerun preparation.")
    # A bad baseline must fail even before the lock ref is created.
    repo.ready(master, repo.branch(repo.config.base_branch))
    _require_master(repo, master)
    with repo.draft_lock(master):
        _require_master(repo, master)
        yield master


def _active_pr(repo, branch):
    active = list(repo.open_releases())
    if len(active) > 1 or (active and active[0]["head"]["ref"] != branch):
        raise ReleaseError("Another release PR is active; resolve it before preparing this draft.")
    return active[0] if active else None


def _verify_candidate(repo, pr, draft, version, master):
    verify_candidate(repo, pr, draft, version, master,
                     lambda source, head, candidate: check_only_version_files_changed(repo, source, head, candidate))


def _verify_pr(repo, pr, selection, head):
    if (not repo.same_repo(pr) or pr["base"]["ref"] != repo.config.main_branch
            or pr["head"]["ref"] != selection.branch or pr["head"]["sha"] != head
            or not pr.get("html_url") or type(pr.get("number")) is not int):
        raise ReleaseError("The preparation PR does not match the verified release branch and target.")
    _verify_candidate(repo, pr, selection.draft, selection.version, selection.master)


def _existing_branch(repo, branch):
    try:
        head = repo.branch(branch)
    except HTTPError as error:
        if error.code != 404:
            raise
        return ""
    if not SHA.fullmatch(head):
        raise ReleaseError("GitHub did not return a valid release branch head.")
    return head


def _select(repo, master):
    develop = repo.branch(repo.config.base_branch)
    previous, _, _ = repo.ready(master, develop)
    draft = select_eligible_draft(repo.releases(), repo.config.base_branch)
    tag = draft["tag_name"]
    version = tag[1:]
    if version_key(version) <= version_key(previous):
        raise ReleaseError(f"Draft {tag} must be newer than published v{previous}.")
    require_channel_available(repo, "stable", version)
    try:
        repo.get(f"git/ref/tags/{tag}")
    except HTTPError as error:
        if error.code != 404:
            raise
    else:
        raise ReleaseError(f"Git tag {tag} already exists; reconcile the tag before preparation.")

    source, notes = draft_snapshot(draft)
    if not repo.contains(source, develop):
        raise ReleaseError("The pinned snapshot is not in develop history.")
    if not repo.contains(master, source):
        raise ReleaseError("The pinned snapshot does not contain master; regenerate the draft.")

    payload = preparation_pr_payload(version, source, draft["html_url"], notes, draft["id"], repo.config.main_branch)
    branch = payload["head"]
    active = _active_pr(repo, branch)
    head = _existing_branch(repo, branch)
    selection = Selection(version, master, source, draft, payload, head, active)
    if active is not None:
        _verify_pr(repo, active, selection, head)
    elif head:
        _verify_candidate(repo, {"head": {"sha": head}, "body": payload["body"]}, draft, version, master)
    _require_master(repo, master)
    return selection


def select(repo):
    """Report the verified inputs. The write commands reselect under the shared lock."""
    selected = _select(repo, repo.branch(repo.config.main_branch))
    return selected.output(selected.existing_head, selected.active, reused=selected.active is not None)


def _create_branch(repo, selection):
    source = selection.source
    root = read_root_tree(repo, source)
    manifests = []
    for filename in VERSION_FILES:
        mode, sha = root.get(filename, (None, None))
        if mode not in REGULAR_FILE_MODES:
            raise ReleaseError(f"'{filename}' must be a regular file in the pinned snapshot.")
        manifest = update_manifest_version(filename, get_manifest(repo, filename, sha), selection.version)
        manifests.append((filename, mode, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"))

    # Build the immutable commit without checking out or running candidate code.
    # GitHub's create-ref endpoint cannot replace a ref created by another writer.
    _require_current_baseline(repo, selection)
    tree = []
    for filename, mode, content in manifests:
        blob = repo.request("git/blobs", "POST", {"content": content, "encoding": "utf-8"})
        tree.append({"path": filename, "mode": mode, "type": "blob", "sha": blob["sha"]})
    base_tree = repo.commit(source)["tree"]["sha"]
    root = repo.request("git/trees", "POST", {"base_tree": base_tree, "tree": tree})
    commit = repo.request("git/commits", "POST", {"message": selection.payload["title"],
                                                  "tree": root["sha"], "parents": [source]})
    head = commit["sha"]
    _verify_candidate(repo, {"head": {"sha": head}, "body": selection.payload["body"]},
                      selection.draft, selection.version, selection.master)
    _require_current_baseline(repo, selection)
    repo.request("git/refs", "POST", {"ref": f"refs/heads/{selection.branch}", "sha": head})
    return head


def apply_label_with_retry(repo, pr, retries=5, delay_seconds=5, *, refresh_pr=None):
    label = repo.config.release_pr_label
    for attempt in range(1, retries + 1):
        if refresh_pr is not None:
            pr = refresh_pr()
            if pr is None:
                return False  # The backfill completed without this write.
        if label in {item["name"] for item in pr.get("labels", [])}:
            return True
        try:
            labels = repo.request(f"issues/{pr['number']}/labels", "POST", {"labels": [label]})
            if label in {item["name"] for item in labels}:
                return True
        except HTTPError as error:
            if error.code < 500 and error.code != 429:
                raise
        if attempt < retries:
            time.sleep(delay_seconds)
    raise ReleaseError(f"Failed to apply '{label}' to PR #{pr['number']}; reconcile the PR before retrying.")


def _require_branch_head(repo, branch, head):
    if not head or _existing_branch(repo, branch) != head:
        raise ReleaseError("The remote release branch changed after preparation.")


def _open_or_reuse(repo, selection, head):
    pr = _active_pr(repo, selection.branch)
    reused = pr is not None
    if pr is None:
        _require_current_baseline(repo, selection)
        _require_branch_head(repo, selection.branch, head)
        try:
            pr = repo.request("pulls", "POST", selection.payload)
        except HTTPError as error:
            if error.code != 422:
                raise
            pr = _active_pr(repo, selection.branch)
            if pr is None:
                raise
            reused = True
    _verify_pr(repo, pr, selection, head)
    _require_current_baseline(repo, selection)
    _require_branch_head(repo, selection.branch, head)
    apply_label_with_retry(repo, pr)
    return selection.output(head, pr, reused=reused)


def prepare(repo):
    """Run the whole preparation transaction under the same draft lock."""
    with _locked_preparation(repo) as master:
        selected = _select(repo, master)
        head = selected.existing_head or _create_branch(repo, selected)
        return _open_or_reuse(repo, selected, head)


def open_pr(repo, environ: Mapping[str, str]):
    selection_keys = ("VERSION", "RELEASE_BRANCH", "DEVELOP_SHA", "MASTER_SHA", "DRAFT_ID")
    if any(not environ.get(key) for key in (*selection_keys, "PREPARED_HEAD")):
        raise ReleaseError("Open-pr requires the select outputs and PREPARED_HEAD.")
    with _locked_preparation(repo, environ["MASTER_SHA"]) as master:
        selected = _select(repo, master)
        current = selected.output()
        if any(environ[key] != current[key] for key in selection_keys):
            raise ReleaseError("The managed draft changed after selection; rerun preparation.")
        head = environ["PREPARED_HEAD"]
        if head != selected.existing_head:
            raise ReleaseError("The remote release branch changed after preparation.")
        return _open_or_reuse(repo, selected, head)


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("select", "open-pr", "prepare"):
        print("Usage: prepare_release.py {select|open-pr|prepare}", file=sys.stderr)
        return 2
    try:
        token = os.environ.get("GH_PAT")
        if not token:
            raise ReleaseError("GH_PAT is required for release preparation.")
        repo = ReleaseRepository(token)
        command = sys.argv[1]
        if command == "select":
            result = select(repo)
        elif command == "open-pr":
            result = open_pr(repo, os.environ)
        else:
            result = prepare(repo)
        for key, value in result.items():
            print(f"{key}={value}")
        return 0
    except (ReleaseError, URLError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
