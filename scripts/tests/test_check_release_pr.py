import base64
import hashlib
import json

import pytest

import check_pr_labels as check
from release_validation import ReleaseRepository
from test_check_pr_labels import HEAD, ORDINARY_LABELS, REPOSITORY, github, pull


SOURCE = "c" * 40
MASTER = "d" * 40
DEVELOP = "e" * 40
RELEASE_LABEL = "release-pr"
SOURCE_TREE = "1" * 40
HEAD_TREE = "2" * 40


def snapshot(version, dependency="1.0.0"):
    return {
        "package.json": {"name": "qpp-measures-data", "version": version},
        "package-lock.json": {"version": version, "packages": {
            "": {"version": version}, "node_modules/dep": {"version": dependency},
        }},
    }


def set_manifest(responses, tree, filename, manifest):
    content = json.dumps(manifest).encode()
    blob = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
    responses[f"git/blobs/{blob}"] = {
        "sha": blob, "encoding": "base64", "content": base64.b64encode(content).decode(),
    }
    next(entry for entry in tree["tree"] if entry["path"] == filename)["sha"] = blob


@pytest.fixture
def published(github, monkeypatch):
    releases = [{"draft": False, "prerelease": False, "tag_name": "v12.0.0"}]
    github.update({
        "releases?per_page=100&page=1": releases,
        "git/ref/tags/v12.0.0": {"object": {"type": "commit", "sha": MASTER}},
        "git/ref/heads/master": {"object": {"sha": MASTER}},
    })
    monkeypatch.setattr(ReleaseRepository, "npm", lambda self: {
        "name": "qpp-measures-data", "version": "12.0.0", "gitHead": MASTER,
    })
    return github


@pytest.fixture
def candidate(published):
    pr = pull(head="release/v12.0.1", base="master", head_repo=REPOSITORY, labels=(RELEASE_LABEL,))
    pr["body"] = f"### Included changes\nNotes\n\n<!-- draft-id: 7 -->\n<!-- source-sha: {SOURCE} -->\n"
    published["pulls/123"] = pr
    published["releases?per_page=100&page=1"].append({
        "id": 7, "draft": True, "prerelease": False, "tag_name": "v12.0.1", "target_commitish": "develop",
        "body": f"Notes\n\n<!-- draft-owner: qpp-measures-data -->\n<!-- source-sha: {SOURCE} -->\n",
    })
    published.update({
        "git/ref/heads/develop": {"object": {"sha": DEVELOP}},
        f"compare/{MASTER}...{DEVELOP}?per_page=1": {"merge_base_commit": {"sha": MASTER}},
        f"compare/{SOURCE}...{DEVELOP}?per_page=1": {"merge_base_commit": {"sha": SOURCE}},
        f"compare/{MASTER}...{SOURCE}?per_page=1": {"merge_base_commit": {"sha": MASTER}},
        "pulls?state=open&base=master&per_page=100&page=1": [pr],
        f"git/commits/{HEAD}": {"sha": HEAD, "tree": {"sha": HEAD_TREE}, "parents": [{"sha": SOURCE}]},
        f"git/commits/{SOURCE}": {"sha": SOURCE, "tree": {"sha": SOURCE_TREE}},
    })
    for tree_sha, version in [(SOURCE_TREE, "v12.0.0"), (HEAD_TREE, "12.0.1")]:
        manifests = snapshot(version)
        tree = {"sha": tree_sha, "truncated": False, "tree": [
            {"path": filename, "mode": "100644", "type": "blob"} for filename in manifests
        ] + [{"path": "scripts", "mode": "040000", "type": "tree", "sha": "3" * 40}]}
        published[f"git/trees/{tree_sha}"] = tree
        for filename, manifest in manifests.items():
            set_manifest(published, tree, filename, manifest)
    return published


@pytest.mark.parametrize("head, base, head_repo", [
    ("feature", "develop", REPOSITORY), ("release/v12.0.1", "develop", REPOSITORY),
    ("release/v12.0.1", "master", "contributor/fork"), ("master", "develop", "contributor/fork"),
])
def test_forged_release_label(github, head, base, head_repo):
    github["pulls/123"] = pull(head, base, head_repo, (*ORDINARY_LABELS, RELEASE_LABEL))
    assert check.main([]) == 1


def test_backfill_during_freeze(published, monkeypatch):
    monkeypatch.setenv("LATEST_BETA_VERSION", "v12.1.0")
    monkeypatch.setenv("EXPECTED_HEAD_SHA", MASTER)
    published["releases?per_page=100&page=1"].append({"draft": True, "prerelease": False, "tag_name": "v12.1.0"})
    pr = pull(head="master", head_repo=REPOSITORY, labels=(RELEASE_LABEL,))
    pr["head"]["sha"] = MASTER
    published["pulls/123"] = pr
    assert check.main([]) == 0

    published["git/ref/heads/master"]["object"]["sha"] = DEVELOP
    assert check.main([]) == 1


def test_release_check_accepts_pinned_candidate_after_develop_advances(candidate):
    assert check.main([]) == 0


def test_label_can_arrive_after_pr_creation(candidate, monkeypatch):
    pr = candidate["pulls/123"]
    labels, pr["labels"] = pr["labels"], []
    monkeypatch.setattr(check.time, "sleep", lambda seconds: pr.update(labels=labels))
    assert check.main([]) == 0


def test_automation_requires_release_label_even_with_ordinary_labels(candidate, monkeypatch):
    candidate["pulls/123"]["labels"] = [{"name": label} for label in ORDINARY_LABELS]
    delays = []
    monkeypatch.setattr(check.time, "sleep", delays.append)
    assert check.main([]) == 1
    assert delays == [5, 5]


@pytest.mark.parametrize("manifest", ["package.json", "package-lock.json"])
def test_version_edit_cannot_change_executable_bit(candidate, manifest):
    tree = candidate[f"git/trees/{HEAD_TREE}"]["tree"]
    next(entry for entry in tree if entry["path"] == manifest)["mode"] = "100755"
    assert check.main([]) == 1


@pytest.mark.parametrize(("mode", "kind"), [
    ("120000", "blob"), ("040000", "tree"), ("160000", "commit"), ("100644", "tree"),
])
def test_manifests_must_be_regular_files(candidate, mode, kind):
    for tree_sha in (SOURCE_TREE, HEAD_TREE):
        tree = candidate[f"git/trees/{tree_sha}"]["tree"]
        manifest = next(entry for entry in tree if entry["path"] == "package.json")
        manifest.update(mode=mode, type=kind)
    assert check.main([]) == 1


def test_unchanged_executable_mode_is_allowed(candidate):
    for tree_sha in (SOURCE_TREE, HEAD_TREE):
        tree = candidate[f"git/trees/{tree_sha}"]["tree"]
        next(entry for entry in tree if entry["path"] == "package.json")["mode"] = "100755"
    assert check.main([]) == 0


@pytest.mark.parametrize("problem", ["truncated", "missing-flag", "wrong-sha", "duplicate", "invalid-entry", "nested-path"])
def test_malformed_root_tree_fails_closed(candidate, problem):
    root = candidate[f"git/trees/{HEAD_TREE}"]
    if problem == "truncated":
        root["truncated"] = True
    elif problem == "missing-flag":
        del root["truncated"]
    elif problem == "wrong-sha":
        root["sha"] = SOURCE_TREE
    elif problem == "duplicate":
        root["tree"].append(root["tree"][0])
    elif problem == "invalid-entry":
        root["tree"][-1]["sha"] = "not-an-object-id"
    else:
        root["tree"][-1]["path"] = "scripts/child"
    assert check.main([]) == 1


def test_version_edit_cannot_change_a_subtree(candidate):
    tree = candidate[f"git/trees/{HEAD_TREE}"]["tree"]
    next(entry for entry in tree if entry["path"] == "scripts")["sha"] = "4" * 40
    assert check.main([]) == 1


@pytest.mark.parametrize("problem", ["wrong-sha", "wrong-content"])
def test_manifest_response_must_match_its_tree_blob(candidate, problem):
    tree = candidate[f"git/trees/{HEAD_TREE}"]["tree"]
    entry = next(entry for entry in tree if entry["path"] == "package.json")
    blob = candidate[f"git/blobs/{entry['sha']}"]
    if problem == "wrong-sha":
        blob["sha"] = "5" * 40
    else:
        blob["content"] = base64.b64encode(base64.b64decode(blob["content"]) + b" ").decode()
    assert check.main([]) == 1


@pytest.mark.parametrize("change", ["dependency", "extra-file", "parent", "notes", "unowned", "lock-root"])
def test_rejects_unverified_release_candidate(candidate, change):
    if change in ("dependency", "lock-root"):
        manifest = snapshot("12.0.1", dependency="2.0.0" if change == "dependency" else "1.0.0")["package-lock.json"]
        if change == "lock-root":
            manifest["packages"][""]["version"] = "12.0.0"
        set_manifest(candidate, candidate[f"git/trees/{HEAD_TREE}"], "package-lock.json", manifest)
    elif change == "extra-file":
        candidate[f"git/trees/{HEAD_TREE}"]["tree"].append({
            "path": "index.ts", "mode": "100644", "type": "blob", "sha": "6" * 40,
        })
    elif change == "parent":
        candidate[f"git/commits/{HEAD}"]["parents"] = [{"sha": DEVELOP}]
    elif change == "notes":
        candidate["pulls/123"]["body"] = candidate["pulls/123"]["body"].replace("Notes", "Tampered")
    else:
        draft = candidate["releases?per_page=100&page=1"][1]
        draft["body"] = draft["body"].replace("<!-- draft-owner: qpp-measures-data -->\n", "")
    assert check.main([]) == 1
