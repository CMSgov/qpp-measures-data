#!/usr/bin/env python3
"""Verify the automation exceptions to ordinary PR policy."""

import base64
import hashlib
import json

from release_json import decode_json
from release_validation import (
    SHA, SOURCE_MARKER, STABLE_BRANCH, ReleaseError, verify_backfill, verify_candidate, version_key,
)


VERSION_FILES = ("package.json", "package-lock.json")
REGULAR_FILE_MODES = {"100644", "100755"}
TREE_ENTRY_TYPES = {
    "100644": "blob", "100755": "blob", "120000": "blob", "040000": "tree", "160000": "commit",
}


def read_root_tree(repo, commit_sha: str) -> dict[str, tuple[str, str]]:
    commit = repo.commit(commit_sha)
    tree_sha = commit["tree"]["sha"]
    if commit.get("sha") != commit_sha or not isinstance(tree_sha, str) or not SHA.fullmatch(tree_sha):
        raise ReleaseError("GitHub did not return the requested commit and its root tree ID.")

    root = repo.get(f"git/trees/{tree_sha}")
    if root.get("sha") != tree_sha or root.get("truncated") is not False or not isinstance(root.get("tree"), list):
        raise ReleaseError("GitHub did not return the complete requested root tree.")

    entries = {}
    for entry in root["tree"]:
        path, mode, kind, oid = entry["path"], entry["mode"], entry["type"], entry["sha"]
        if (not isinstance(path, str) or path in ("", ".", "..") or "/" in path or "\0" in path
                or path in entries or not isinstance(oid, str) or not SHA.fullmatch(oid)
                or mode not in TREE_ENTRY_TYPES or TREE_ENTRY_TYPES[mode] != kind):
            raise ReleaseError("GitHub returned invalid root tree entries.")
        entries[path] = mode, oid
    return entries


def get_manifest(repo, filename: str, blob_sha: str) -> dict:
    data = repo.get(f"git/blobs/{blob_sha}")
    if data.get("sha") != blob_sha or data.get("encoding") != "base64":
        raise ReleaseError(f"GitHub did not return the requested base64 blob for {filename}.")

    content = base64.b64decode(data["content"].replace("\n", ""), validate=True)
    # Git object IDs cover the blob header as well as its content.
    digest = hashlib.sha1(f"blob {len(content)}\0".encode(), usedforsecurity=False)
    digest.update(content)
    if digest.hexdigest() != blob_sha:
        raise ReleaseError(f"Git blob content does not match the tree entry for {filename}.")
    try:
        return decode_json(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ReleaseError(f"'{filename}' does not contain valid JSON.") from error


def update_manifest_version(filename: str, manifest: dict, version: str) -> dict:
    """Set only the root version fields, each of which must actually change."""
    fields = [(manifest, "version")]
    if filename == "package-lock.json":
        try:
            fields.append((manifest["packages"][""], 'packages[""].version'))
        except (KeyError, TypeError) as error:
            raise ReleaseError(f"'{filename}' must have an original string at packages[\"\"].version.") from error
    for owner, path in fields:
        if not isinstance(owner, dict) or not isinstance(owner.get("version"), str):
            raise ReleaseError(f"'{filename}' must have an original string at {path}.")
        if owner["version"] == version:
            raise ReleaseError(f"'{filename}' {path} already equals the target version {version}.")
    for owner, _ in fields:
        owner["version"] = version
    return manifest


def check_only_version_files_changed(repo, source: str, head: str, version: str) -> list[str]:
    """Compare immutable snapshots, allowing only the three root version fields."""
    before = read_root_tree(repo, source)
    after = read_root_tree(repo, head)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    if changed != set(VERSION_FILES):
        return ["Only package.json and package-lock.json may be modified."]

    errors = []
    for filename in VERSION_FILES:
        if filename not in before or filename not in after:
            return [f"'{filename}' must exist in both trees."]
        old_mode, old_blob = before[filename]
        new_mode, new_blob = after[filename]
        if old_mode not in REGULAR_FILE_MODES or new_mode != old_mode:
            return [f"'{filename}' must retain its regular-file mode."]

        expected = update_manifest_version(filename, get_manifest(repo, filename, old_blob), version)
        actual = get_manifest(repo, filename, new_blob)
        if json.dumps(expected, sort_keys=True) != json.dumps(actual, sort_keys=True):
            errors.append(f"'{filename}' does not match the snapshot with only its root version fields set to {version}.")
    return errors


def verify_release_pr(repo, pr: dict, kind: str) -> None:
    if kind == "backfill":
        verify_backfill(repo, pr["head"]["sha"])
        return

    version = STABLE_BRANCH.fullmatch(pr["head"]["ref"])[1]
    master = repo.branch(repo.config.main_branch)
    previous, _, _ = repo.ready(master, repo.branch(repo.config.base_branch))
    if version_key(version) <= version_key(previous):
        raise ReleaseError("Release version must be newer than the last stable npm version.")
    if any(active["number"] != pr["number"] for active in repo.open_releases()):
        raise ReleaseError("Another release PR into master is already active.")

    draft = repo.release(version)
    if draft["draft"] is not True:
        raise ReleaseError("This candidate's GitHub release is already published.")
    marker = SOURCE_MARKER.search(draft.get("body") or "")
    if marker is None or marker["owner"] is None:
        raise ReleaseError("This candidate must refer to a managed release draft.")

    verify_candidate(repo, pr, draft, version, master,
                     lambda source, head, candidate: check_only_version_files_changed(repo, source, head, candidate))
