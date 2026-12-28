import base64
import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

import prepare_release as prep
from check_release_pr import verify_release_pr
from release_config import load
from release_validation import DRAFT_LOCK_REF, ReleaseError, ReleaseRepository


BRANCH = "release/v12.1.0"
PR_URL = "https://github.com/CMSgov/qpp-measures-data/pull/7"
NOTES = "## Enhancements\n- Add updated measures (#123)"
PACKAGE = {"name": "qpp-measures-data", "version": "v12.0.0", "private": False}
LOCK = {"name": "qpp-measures-data", "version": "v12.0.0", "lockfileVersion": 3,
        "packages": {"": {"name": "qpp-measures-data", "version": "v12.0.0"},
                     "node_modules/example": {"version": "1.2.3"}}}


class GitHub:
    """Serve GitHub REST shapes backed by real objects and refs in a disposable repo."""

    def __init__(self, path):
        self.path = path
        self.git("init", "-q", "-b", "master")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.test")
        self.git("config", "commit.gpgsign", "false")
        (path / "package.json").write_text(json.dumps(PACKAGE))
        (path / "package-lock.json").write_text(json.dumps(LOCK))
        self.master = self.commit("Baseline")
        self.git("tag", "v12.0.0")
        self.npm_head = self.master
        self.git("switch", "-qc", "develop")
        (path / "measures.json").write_text("[]")
        self.source = self.commit("Unpublished changes")
        self.draft = {"id": 42, "draft": True, "prerelease": False, "target_commitish": "develop",
                      "tag_name": "v12.1.0", "html_url": "https://github.com/CMSgov/qpp-measures-data/releases/tag/v12.1.0",
                      "body": f"{NOTES}\n\n<!-- draft-owner: qpp-measures-data -->\n<!-- source-sha: {self.source} -->\n"}
        self.extra_releases = []
        self.deployments = []
        self.deployment_statuses = {}
        self.pulls = []
        self.closed_pulls = []
        self.writes = []
        self.on_write = None
        self.fail_pr = False
        self.fail_label = False
        self.race_pr = False

    def git(self, *args, text=None):
        return subprocess.run(["git", *args], cwd=self.path, input=text, check=True,
                              text=True, capture_output=True).stdout.strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def ref(self, name):
        try:
            return self.git("rev-parse", "--verify", name)
        except subprocess.CalledProcessError:
            return None

    def request(self, path, method, body=None):
        route = urlsplit(path).path
        kind, _, arg = route.removeprefix("git/").partition("/")
        if method == "GET":
            if kind == "deployments":
                if not arg:
                    assert parse_qs(urlsplit(path).query)["environment"] == ["npm-stable"]
                    return self.deployments.copy()
                deployment_id, _, resource = arg.partition("/")
                assert resource == "statuses"
                return self.deployment_statuses[int(deployment_id)].copy()
            if kind == "ref":
                sha = self.ref(f"refs/{arg}")
                if not sha:
                    raise HTTPError(path, 404, "Not Found", None, None)
                return {"object": {"sha": sha, "type": "commit"}}
            if kind == "releases":
                return [{"tag_name": "v12.0.0", "draft": False, "prerelease": False}, self.draft,
                        *self.extra_releases]
            if kind == "compare":
                base, head = arg.split("...")
                result = {"merge_base_commit": {"sha": self.git("merge-base", base, head)}}
                if parse_qs(urlsplit(path).query).get("per_page") == ["100"]:
                    shas = self.git("rev-list", f"{base}..{head}").splitlines()
                    result.update(commits=[{"sha": sha} for sha in shas], total_commits=len(shas))
                return result
            if kind == "commits":
                sha, tree, *parents = self.git("show", "-s", "--format=%H %T %P", arg).split()
                return {"sha": sha, "tree": {"sha": tree}, "parents": [{"sha": parent} for parent in parents]}
            if kind == "trees":
                entries = []
                for line in self.git("ls-tree", arg).splitlines():
                    descriptor, name = line.split("\t")
                    mode, object_type, sha = descriptor.split()
                    entries.append({"path": name, "mode": mode, "type": object_type, "sha": sha})
                return {"sha": arg, "tree": entries, "truncated": False}
            if kind == "blobs":
                blob = subprocess.check_output(["git", "cat-file", "blob", arg], cwd=self.path)
                return {"sha": arg, "encoding": "base64", "content": base64.b64encode(blob).decode()}
            if kind == "pulls":
                query = parse_qs(urlsplit(path).query)
                if query["state"] == ["closed"]:
                    assert query["base"] == ["develop"]
                    return self.closed_pulls.copy()
                assert query["base"] == ["master"]
                return self.pulls.copy()
        else:
            self.writes.append((method, route, body))
            if self.on_write:
                self.on_write(route, body)
            if method == "DELETE" and route == f"git/{DRAFT_LOCK_REF}":
                self.git("update-ref", "-d", DRAFT_LOCK_REF)
                return None
            if method == "POST" and route == "git/refs":
                if body["ref"] != DRAFT_LOCK_REF:
                    assert self.ref(DRAFT_LOCK_REF), "candidate ref created without the shared lock"
                if self.ref(body["ref"]):
                    raise HTTPError(path, 422, "Ref already exists", None, None)
                self.git("update-ref", body["ref"], body["sha"], "0" * 40)
                return {"ref": body["ref"], "object": {"sha": body["sha"], "type": "commit"}}

            assert self.ref(DRAFT_LOCK_REF), f"{route} written without the shared lock"
            if method == "PATCH" and route == "releases/42":
                self.draft.update(body)
                return self.draft.copy()
            if route == "git/blobs":
                assert body["encoding"] == "utf-8"
                return {"sha": self.git("hash-object", "-w", "--stdin", text=body["content"])}
            if route == "git/trees":
                entries = {line.split("\t")[1]: line for line in self.git("ls-tree", body["base_tree"]).splitlines()}
                for item in body["tree"]:
                    entries[item["path"]] = f"{item['mode']} {item['type']} {item['sha']}\t{item['path']}"
                return {"sha": self.git("mktree", text="\n".join(entries.values()) + "\n")}
            if route == "git/commits":
                assert len(body["parents"]) == 1
                return {"sha": self.git("commit-tree", body["tree"], "-p", body["parents"][0], "-m", body["message"])}
            if route == "pulls":
                if self.fail_pr:
                    raise HTTPError(path, 503, "Unavailable", None, None)
                repo = {"full_name": "CMSgov/qpp-measures-data"}
                pull = {**body, "number": 7, "html_url": PR_URL, "labels": [],
                        "head": {"ref": body["head"], "sha": self.ref(f"refs/heads/{body['head']}"), "repo": repo},
                        "base": {"ref": body["base"], "repo": repo}}
                self.pulls.append(pull)
                if self.race_pr:
                    raise HTTPError(path, 422, "Already exists", None, None)
                return pull
            if route == "issues/7/labels":
                if self.fail_label:
                    raise HTTPError(path, 403, "Forbidden", None, None)
                self.pulls[0]["labels"] = [{"name": label} for label in body["labels"]]
                return self.pulls[0]["labels"]
        pytest.fail(f"Unexpected API call: {method} {path}")


@pytest.fixture
def release_job(tmp_path, monkeypatch):
    api = GitHub(tmp_path)
    repo = ReleaseRepository("test-token", load({}))
    monkeypatch.setattr(repo, "request", api.request)
    monkeypatch.setattr(repo, "npm", lambda: {"name": "qpp-measures-data", "version": "12.0.0", "gitHead": api.npm_head})
    monkeypatch.setenv("RELEASE_DEPLOYMENT_ACTOR_ID", "29")
    return api, repo


def test_prepare_v_prefixed_manifests(release_job):
    api, repo = release_job
    result = prep.prepare(repo)
    head = api.ref(f"refs/heads/{BRANCH}")
    assert result == {"REUSE": "0", "PR_URL": PR_URL, "VERSION": "12.1.0", "RELEASE_BRANCH": BRANCH,
                      "DEVELOP_SHA": api.source, "MASTER_SHA": api.master, "EXISTING_HEAD": "",
                      "PREPARED_HEAD": head, "DRAFT_ID": "42", "DRAFT_TAG": "v12.1.0", "DRAFT_URL": api.draft["html_url"]}
    assert api.git("rev-parse", f"{head}^") == api.source
    assert api.git("diff", "--name-only", api.source, head).splitlines() == ["package-lock.json", "package.json"]
    assert json.loads(api.git("show", f"{head}:package.json")) == {**PACKAGE, "version": "12.1.0"}
    assert json.loads(api.git("show", f"{head}:package-lock.json")) == {
        **LOCK, "version": "12.1.0", "packages": {**LOCK["packages"], "": {**LOCK["packages"][""], "version": "12.1.0"}},
    }
    assert json.loads((api.path / "package.json").read_text()) == PACKAGE
    assert json.loads((api.path / "package-lock.json").read_text()) == LOCK
    assert api.ref("refs/heads/develop") == api.source
    assert api.ref("refs/heads/master") == api.master
    assert api.git("tag") == "v12.0.0"
    assert api.ref(DRAFT_LOCK_REF) is None
    (pull,) = api.pulls
    assert pull["title"] == "Prepare release v12.1.0"
    assert pull["base"]["ref"] == "master"
    assert pull["labels"] == [{"name": "release-pr"}]
    assert f"### Included changes\n{NOTES}\n\n<!-- draft-id: 42 -->\n<!-- source-sha: {api.source} -->" in pull["body"]
    assert "draft-owner" not in pull["body"]
    verify_release_pr(repo, pull, "release")


@pytest.mark.parametrize("filename,original", [("package.json", True), ("package-lock.json", True),
                                               ("package.json", False), ("package-lock.json", False)])
def test_preparation_rejects_duplicate_keys_in_snapshot_or_candidate(release_job, filename, original):
    api, repo = release_job
    if not original:
        api.fail_pr = True
        with pytest.raises(HTTPError):
            prep.prepare(repo)
        api.git("switch", "-q", BRANCH)
    path = api.path / filename
    if filename == "package.json":
        path.write_text('{"version":"1.0.0",' + path.read_text()[1:])
    else:
        path.write_text(path.read_text().replace('"": {', '"": {"version":"1.0.0",', 1))
    if original:
        previous_source = api.source
        api.source = api.commit("Ambiguous snapshot")
        api.draft["body"] = api.draft["body"].replace(previous_source, api.source)
    else:
        api.git("add", filename)
        api.git("commit", "--amend", "--no-edit", "-q")
        api.fail_pr = False
    api.writes.clear()
    with pytest.raises(ReleaseError, match="duplicate keys"):
        prep.prepare(repo)
    assert not any(route in ("pulls", "git/blobs") for _, route, _ in api.writes)


def test_prepare_blocks_incomplete_notifications_even_after_finalization_and_backfill(release_job):
    from test_release_deployment import deployment, status

    api, repo = release_job
    # The baseline is already public, tagged, and included in develop.
    api.deployments = [deployment("12.0.0", sha=api.master, ref=api.master)]
    api.deployment_statuses[17] = [status(index, checkpoint) for index, checkpoint in enumerate(
        ["stage:started", "stage:id", "public:verified", "dispatch:started"], 1)]
    with pytest.raises(ReleaseError, match="12.0.0"):
        prep.prepare(repo)
    assert api.ref(f"refs/heads/{BRANCH}") is None
    assert api.pulls == []


def test_branch_created_pr_failed(release_job):
    api, repo = release_job
    api.fail_pr = True
    with pytest.raises(HTTPError, match="503"):
        prep.prepare(repo)
    head = api.ref(f"refs/heads/{BRANCH}")
    assert head and not api.pulls and api.ref(DRAFT_LOCK_REF) is None
    api.fail_pr = False
    api.writes.clear()
    assert prep.prepare(repo)["EXISTING_HEAD"] == head
    assert api.ref(f"refs/heads/{BRANCH}") == head
    assert [route for _, route, _ in api.writes] == ["git/refs", "pulls", "issues/7/labels", f"git/{DRAFT_LOCK_REF}"]


def test_develop_advanced(release_job):
    api, repo = release_job
    first = prep.prepare(repo)
    later = api.commit("Develop advances")
    api.writes.clear()
    second = prep.prepare(repo)
    assert second["REUSE"] == "1" and second["PR_URL"] == first["PR_URL"]
    assert second["DEVELOP_SHA"] == api.source != later
    assert second["PREPARED_HEAD"] == first["PREPARED_HEAD"]
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]


@pytest.mark.parametrize("timing", ["before-lock", "during-lock"])
def test_master_advanced(release_job, timing):
    api, repo = release_job
    later = api.commit("Advance master")
    if timing == "before-lock":
        api.git("update-ref", "refs/heads/master", later)
    else:
        def advance_master(route, body):
            if route == "git/refs" and body["ref"] == DRAFT_LOCK_REF:
                api.git("update-ref", "refs/heads/master", later)
        api.on_write = advance_master
    with pytest.raises(ReleaseError, match="[Mm]aster"):
        prep.prepare(repo)
    assert not api.pulls and api.ref(f"refs/heads/{BRANCH}") is None
    assert [route for _, route, _ in api.writes] == ([] if timing == "before-lock" else ["git/refs", f"git/{DRAFT_LOCK_REF}"])


@pytest.mark.parametrize("tamper", ["extra-file", "extra-field", "mode", "parent"])
def test_candidate_tree_tampered(release_job, tamper):
    api, repo = release_job
    api.git("switch", "-qc", BRANCH)
    if tamper == "parent":
        api.commit("Wrong parent")
    (api.path / "package.json").write_text(json.dumps({**PACKAGE, "version": "12.1.0"}))
    (api.path / "package-lock.json").write_text(json.dumps({**LOCK, "version": "12.1.0", "packages": {
        **LOCK["packages"], "": {**LOCK["packages"][""], "version": "12.1.0"},
    }}))
    if tamper == "extra-file":
        (api.path / "measures.json").write_text("[42]")
    elif tamper == "extra-field":
        (api.path / "package.json").write_text(json.dumps({**PACKAGE, "version": "12.1.0", "private": True}))
    elif tamper == "mode":
        (api.path / "package.json").chmod(0o755)
    head = api.commit("Tampered candidate")
    with pytest.raises(ReleaseError, match="pinned develop|Only package|only its root version|regular-file mode"):
        prep.prepare(repo)
    assert not api.pulls and api.ref(f"refs/heads/{BRANCH}") == head
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]


def test_invalid_baseline_does_not_acquire_lock(release_job):
    api, repo = release_job
    api.npm_head = api.source
    with pytest.raises(ReleaseError, match="does not match the Git tag"):
        prep.prepare(repo)
    assert not api.writes


def test_baseline_changed_while_verifying_branch_prevents_pr_creation(release_job):
    api, repo = release_job
    api.fail_pr = True
    with pytest.raises(HTTPError):
        prep.prepare(repo)
    api.fail_pr = False
    api.writes.clear()
    request = repo.request

    def change_baseline(path, method, body=None):
        result = request(path, method, body)
        if method == "GET" and path.startswith("git/blobs/"):
            api.npm_head = api.source
        return result

    repo.request = change_baseline
    with pytest.raises(ReleaseError, match="does not match the Git tag"):
        prep.prepare(repo)
    assert not api.pulls
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]


@pytest.mark.parametrize("problem", ["unmanaged", "ambiguous", "source"])
def test_rejects_unusable_draft(release_job, problem):
    api, repo = release_job
    if problem == "unmanaged":
        api.draft["body"] = f"{NOTES}\n\n<!-- source-sha: {api.source} -->"
    elif problem == "ambiguous":
        api.extra_releases.append({**api.draft, "id": 43, "tag_name": "v12.2.0"})
    else:
        other = api.git("commit-tree", "HEAD^{tree}", "-p", api.master, "-m", "Not on develop")
        api.draft["body"] = api.draft["body"].replace(api.source, other)
    with pytest.raises(ReleaseError, match="managed|exactly one|develop history"):
        prep.prepare(repo)
    assert not api.pulls and api.ref(f"refs/heads/{BRANCH}") is None


def test_reuses_concurrently_opened_pr(release_job):
    api, repo = release_job
    api.race_pr = True
    assert prep.prepare(repo)["REUSE"] == "1"
    assert len(api.pulls) == 1
    assert api.pulls[0]["labels"] == [{"name": "release-pr"}]


def test_branch_moved_after_validation(release_job):
    api, repo = release_job
    api.fail_pr = True
    with pytest.raises(HTTPError):
        prep.prepare(repo)
    original = repo.request

    def move_after_read(path, method, body=None):
        result = original(path, method, body)
        if method == "GET" and path.startswith("git/blobs/"):
            api.git("update-ref", f"refs/heads/{BRANCH}", api.source)
        return result

    repo.request = move_after_read
    api.fail_pr = False
    with pytest.raises(ReleaseError, match="branch changed"):
        prep.prepare(repo)
    assert not api.pulls


def test_open_pr_rechecks_selection_and_prepared_head(release_job):
    api, repo = release_job
    selected = prep.select(repo)
    assert selected["DEVELOP_SHA"] == api.source and selected["REUSE"] == "0" and not api.writes
    api.fail_pr = True
    with pytest.raises(HTTPError):
        prep.prepare(repo)
    api.fail_pr = False
    head = api.ref(f"refs/heads/{BRANCH}")
    with pytest.raises(ReleaseError, match="branch changed"):
        prep.open_pr(repo, {**selected, "PREPARED_HEAD": api.source})
    assert not api.pulls
    result = prep.open_pr(repo, {**selected, "PREPARED_HEAD": head})
    assert result["PR_URL"] == PR_URL and result["PREPARED_HEAD"] == head


def test_open_pr_must_verify_the_requested_head_before_opening(release_job):
    api, repo = release_job
    api.fail_pr = True
    with pytest.raises(HTTPError):
        prep.prepare(repo)
    api.fail_pr = False
    selected = prep.select(repo)
    bad_head = api.source
    request = repo.request

    def move_after_verification(path, method, body=None):
        result = request(path, method, body)
        if method == "GET" and path.startswith("git/blobs/"):
            api.git("update-ref", f"refs/heads/{BRANCH}", bad_head)
        return result

    repo.request = move_after_verification
    with pytest.raises(ReleaseError):
        prep.open_pr(repo, {**selected, "PREPARED_HEAD": bad_head})
    assert not api.pulls


def test_reuses_open_pr_after_label_failure(release_job):
    api, repo = release_job
    api.fail_label = True
    with pytest.raises(HTTPError, match="403"):
        prep.prepare(repo)
    assert len(api.pulls) == 1 and api.ref(DRAFT_LOCK_REF) is None
    api.fail_label = False
    api.writes.clear()
    assert prep.prepare(repo)["REUSE"] == "1"
    assert [route for _, route, _ in api.writes] == ["git/refs", "issues/7/labels", f"git/{DRAFT_LOCK_REF}"]


def test_prepare_respects_lock_held_by_drafter(release_job):
    api, repo = release_job
    with repo.draft_lock(api.master):
        with pytest.raises(ReleaseError, match="draft lock"):
            prep.prepare(repo)
        assert api.ref(DRAFT_LOCK_REF) == api.master
        assert api.ref(f"refs/heads/{BRANCH}") is None and not api.pulls
    assert api.ref(DRAFT_LOCK_REF) is None


@pytest.fixture
def draft_job(release_job, monkeypatch):
    _, repo = release_job
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "buildspec/draft_release"))
    from draft_release import release_drafter

    monkeypatch.setattr(release_drafter, "ReleaseRepository", lambda *_: repo)
    return release_drafter.ReleaseDrafter("test-token")


def test_drafter_preserves_branch_when_pr_creation_failed(release_job, draft_job):
    api, repo = release_job
    original = api.draft.copy()
    api.fail_pr = True
    with pytest.raises(HTTPError, match="503"):
        prep.prepare(repo)
    head = api.ref(f"refs/heads/{BRANCH}")
    assert head and not api.pulls and api.ref(DRAFT_LOCK_REF) is None

    (api.path / "measures.json").write_text("[42]")
    later = api.commit("Breaking develop change")
    api.closed_pulls.append({
        "number": 124, "title": "Breaking develop change", "user": {"login": "tester"},
        "labels": [{"name": "version:major"}, {"name": "notes:feature"}],
        "merged_at": "2026-12-28T12:00:00Z", "merge_commit_sha": later,
        "head": {"ref": "feature", "repo": {"full_name": repo.config.full_name}},
    })
    api.writes.clear()
    assert draft_job.run() == original["html_url"]
    assert api.draft == original
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]

    api.fail_pr = False
    result = prep.prepare(repo)
    assert result["VERSION"] == "12.1.0" and result["DRAFT_ID"] == "42"
    assert result["PREPARED_HEAD"] == result["EXISTING_HEAD"] == head
    assert result["DEVELOP_SHA"] == api.source != later
    assert api.draft == original and api.pulls[0]["head"]["sha"] == head
    assert api.ref("refs/heads/release/v13.0.0") is None


@pytest.mark.parametrize("problem", ["wrong-parent", "extra-file", "invalid-json", "reserved-tag", "lookup-error"])
def test_drafter_rejects_unusable_partial_release(release_job, draft_job, problem):
    api, repo = release_job
    api.fail_pr = True
    with pytest.raises(HTTPError, match="503"):
        prep.prepare(repo)
    if problem == "wrong-parent":
        api.git("update-ref", f"refs/heads/{BRANCH}", api.source)
    elif problem in ("extra-file", "invalid-json"):
        api.git("switch", "-q", BRANCH)
        filename, content = ("measures.json", "[42]") if problem == "extra-file" else ("package.json", "{")
        (api.path / filename).write_text(content)
        api.git("add", filename)
        api.git("commit", "--amend", "--no-edit", "-q")
    elif problem == "reserved-tag":
        api.git("tag", "v12.1.0")
    else:
        request = repo.request

        def fail_branch_lookup(path, method, body=None):
            if path == f"git/ref/heads/{BRANCH}":
                raise HTTPError(path, 503, "Unavailable", None, None)
            return request(path, method, body)

        repo.request = fail_branch_lookup

    api.writes.clear()
    if problem == "lookup-error":
        with pytest.raises(HTTPError, match="503"):
            draft_job.run()
    else:
        from draft_release.release_drafter import ReleaseDrafterError

        with pytest.raises(ReleaseDrafterError, match="reconcil"):
            draft_job.run()
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]


@pytest.mark.parametrize("field", ["package", "lockfile", "lockfile-root"])
@pytest.mark.parametrize("original", ["missing", "number", "already-target"])
def test_reuse_requires_three_changed_string_fields(release_job, field, original):
    api, repo = release_job
    package, lock = json.loads(json.dumps([PACKAGE, LOCK]))
    field_owner = {"package": package, "lockfile": lock, "lockfile-root": lock["packages"][""]}[field]
    if original == "missing":
        del field_owner["version"]
    else:
        field_owner["version"] = 12 if original == "number" else "12.1.0"
    (api.path / "package.json").write_text(json.dumps(package))
    (api.path / "package-lock.json").write_text(json.dumps(lock))
    source = api.commit("Invalid original version field")
    api.draft["body"] = api.draft["body"].replace(api.source, source)
    with pytest.raises(ReleaseError, match="version"):
        prep.prepare(repo)
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]

    api.writes.clear()
    api.git("switch", "-qc", BRANCH)
    package["version"] = lock["version"] = lock["packages"][""]["version"] = "12.1.0"
    # Both blobs change even when package.json has only a formatting delta.
    (api.path / "package.json").write_text(json.dumps(package, indent=4))
    (api.path / "package-lock.json").write_text(json.dumps(lock, indent=4))
    head = api.commit("Prepare release v12.1.0")
    with pytest.raises(ReleaseError, match="version"):
        prep.prepare(repo)
    assert not api.pulls and api.ref(f"refs/heads/{BRANCH}") == head
    assert [route for _, route, _ in api.writes] == ["git/refs", f"git/{DRAFT_LOCK_REF}"]
