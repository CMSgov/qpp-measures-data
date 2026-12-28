import json
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

import release_validation
from release_validation import ReleaseError, ReleaseRepository, draft_snapshot

from ..release_drafter import ReleaseDrafter, ReleaseDrafterError


SOURCE = "a" * 40
MASTER = "b" * 40
FUTURE = "c" * 40
BACKFILL = "d" * 40
UNSHIPPED = "e" * 40
REPO = "CMSgov/qpp-measures-data"
LOCK = "refs/heads/automation/stable-release-draft-lock"
NOTES = "## 📏 Measure & MVP Updates\n\n- Update measure @ann (#2)"
OWNER_MARKER = "<!-- draft-owner: qpp-measures-data -->"


def managed_body(source=SOURCE, notes=NOTES):
    return f"{notes}\n\n{OWNER_MARKER}\n<!-- source-sha: {source} -->\n"


def active_pull():
    pr = pull(10, None, "release/v12.0.1", base="master")
    pr["body"] = f"### Included changes\n{NOTES}\n\n<!-- draft-id: 20 -->\n<!-- source-sha: {SOURCE} -->"
    return pr


def pull(number, commit, ref="feature", *, base="develop", repo=REPO):
    return {
        "number": number, "title": "Update measure", "user": {"login": "ann"},
        "labels": [{"name": "notes:measure-update"}], "merged_at": "2026-12-01T00:00:00Z",
        "merge_commit_sha": commit, "head": {"ref": ref, "repo": {"full_name": repo}},
        "base": {"ref": base, "repo": {"full_name": REPO}},
    }


def release(release_id, tag="v12.0.1", target="develop", prerelease=False, *, draft=True, body=""):
    return {"id": release_id, "tag_name": tag, "target_commitish": target, "draft": draft,
            "prerelease": prerelease, "body": body, "html_url": f"https://example.test/releases/{release_id}"}


class Response(BytesIO):
    def __init__(self, body, status=200):
        super().__init__(json.dumps(body).encode())
        self.status = status


class ReleaseAPI:
    """Local transport simulation; requests run through the real shared repository."""

    def __init__(self):
        self.locked = False
        self.develop_reads = []
        self.advance_develop_after_pin = False
        self.develop = SOURCE
        self.master = MASTER
        self.tag = MASTER
        self.candidate_tag = None
        self.candidate_tag_error = 404
        self.candidate_tag_reads = []
        self.has_backfill = True
        self.releases = [release(1, "v12.0.0", "master", draft=False)]
        self.open_prs = []
        self.closed_prs = [pull(2, UNSHIPPED), pull(3, MASTER), pull(4, FUTURE), pull(5, BACKFILL, "master")]
        self.range = [UNSHIPPED, BACKFILL]
        self.release_writes = []
        self.fail_write = False
        self.incomplete_write = False
        self.write_response_changes = {}
        self.fail_unlock = False
        self.while_comparing = None

    def urlopen(self, request, *, timeout=None):
        if isinstance(request, str):
            assert request == "https://registry.npmjs.org/qpp-measures-data/latest"
            return Response({"name": "qpp-measures-data", "version": "12.0.0", "gitHead": MASTER})

        url = urlsplit(request.full_url)
        prefix = f"/repos/{REPO}/"
        assert url.netloc == "api.github.com" and url.path.startswith(prefix), request.full_url
        path = url.path.removeprefix(prefix)
        method = request.method
        data = json.loads(request.data) if request.data else None
        if method == "POST" and path == "git/refs":
            assert data["ref"] == LOCK
            if self.locked:
                raise HTTPError(request.full_url, 422, "Reference already exists", {}, None)
            self.locked = True
            return Response({"ref": LOCK}, 201)
        if method == "DELETE" and path == f"git/{LOCK}":
            assert self.locked
            if self.fail_unlock:
                raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
            self.locked = False
            return Response(None, 204)
        if path == "git/ref/heads/develop":
            self.develop_reads.append(self.locked)
            sha = self.develop
            if self.advance_develop_after_pin:
                self.develop = FUTURE
            return Response({"object": {"sha": sha}})
        if path == "git/ref/heads/master":
            return Response({"object": {"sha": self.master}})
        if path.startswith("git/ref/heads/release/"):
            assert self.locked
            raise HTTPError(request.full_url, 404, "No prepared branch", {}, None)
        if path == "git/ref/tags/v12.0.0":
            return Response({"object": {"type": "commit", "sha": self.tag}})
        if path == "git/ref/tags/v12.0.1" and method == "GET":
            assert self.locked
            self.candidate_tag_reads.append(path)
            if self.candidate_tag:
                return Response({"ref": "refs/tags/v12.0.1", "object": self.candidate_tag})
            raise HTTPError(request.full_url, self.candidate_tag_error, "Reference lookup failed", {}, None)
        if path == f"git/tags/{FUTURE}":
            raise HTTPError(request.full_url, 404, "Annotation lookup failed", {}, None)
        if path == f"compare/{MASTER}...{SOURCE}":
            if self.while_comparing:
                self.while_comparing()
            return Response({"merge_base_commit": {"sha": MASTER if self.has_backfill else BACKFILL},
                             "commits": [{"sha": sha} for sha in self.range], "total_commits": len(self.range)})
        if method == "GET" and path == "pulls":
            query = parse_qs(url.query)
            if query["state"] == ["open"] and query["base"] == ["master"]:
                return Response(self.open_prs)
            if query["state"] == ["closed"] and query["base"] == ["develop"]:
                return Response(self.closed_prs)
        if path == "releases" and method == "GET":
            return Response(self.releases)
        if (path == "releases" and method == "POST") or (path.startswith("releases/") and method == "PATCH"):
            assert self.locked
            self.release_writes.append((method, path))
            if self.fail_write:
                raise HTTPError(request.full_url, 503, "Unavailable", {}, None)
            if method == "PATCH":
                updated = next(item for item in self.releases if item["id"] == int(path.split("/")[1]))
                updated.update(data)
                return Response({**updated, **self.write_response_changes})
            created = release(99)
            created.update(data)
            self.releases.append(created)
            if self.incomplete_write:
                return Response({"id": created["id"], "tag_name": created["tag_name"]}, 201)
            return Response({**created, **self.write_response_changes}, 201)
        pytest.fail(f"Unexpected API request: {method} {request.full_url}")


@pytest.fixture
def api(monkeypatch):
    api = ReleaseAPI()
    monkeypatch.setattr(release_validation, "urlopen", api.urlopen)
    monkeypatch.setattr("urllib.request.urlopen", api.urlopen)
    return api


def test_api_token_is_required():
    with pytest.raises(ReleaseDrafterError, match="GitHub token is required"):
        ReleaseDrafter(token="")


def test_snapshot_after_backfill(api, capsys):
    api.has_backfill = False
    drafter = ReleaseDrafter(token="test", repo="qpp-measures-data")
    assert drafter.run() is None
    assert "merge the backfill" in capsys.readouterr().out
    assert api.release_writes == []

    api.has_backfill = True
    api.advance_develop_after_pin = True
    assert drafter.run() == "https://example.test/releases/99"
    assert api.develop_reads == [True, True]
    (draft,) = [item for item in api.releases if item["draft"]]
    assert draft["body"] == managed_body()
    assert draft_snapshot(draft) == (SOURCE, NOTES)
    log = capsys.readouterr().out
    assert SOURCE in log and "v12.0.1" in log and "99" in log


def test_preserve_active_candidate(api, capsys):
    api.open_prs = [active_pull()]
    api.open_prs[0]["labels"] = []
    api.master = FUTURE  # Preservation takes precedence over baseline reconciliation.
    api.releases.extend([release(20, body=managed_body()),
                         release(21, "v99.0.0", "feature"), release(22, "v12.0.1-beta.1", prerelease=True)])
    assert ReleaseDrafter(token="test", repo="qpp-measures-data").run() == "https://example.test/releases/20"
    assert api.release_writes == []
    log = capsys.readouterr().out
    assert SOURCE in log and "v12.0.1" in log and "20" in log


@pytest.mark.parametrize("changed", [
    {"id": 21}, {"body": managed_body(source=FUTURE)}, {"body": managed_body(notes="Edited notes")},
])
def test_rejects_replaced_or_tampered_active_candidate(api, capsys, changed):
    api.open_prs = [active_pull()]
    api.releases.append({**release(20, body=managed_body()), **changed})
    with pytest.raises(ReleaseError, match="do not match"):
        ReleaseDrafter(token="test").run()
    assert not api.release_writes
    assert "Preserved active" not in capsys.readouterr().out


def test_rejects_unmanaged_active_candidate_even_if_pr_metadata_matches(api):
    api.open_prs = [active_pull()]
    api.releases.append(release(20, body=f"{NOTES}\n\n<!-- source-sha: {SOURCE} -->"))
    with pytest.raises(ReleaseDrafterError, match="managed draft"):
        ReleaseDrafter(token="test").run()
    assert not api.release_writes


@pytest.mark.parametrize("state", ["master advanced", "npm public before draft finalized"])
def test_waits_for_publication(api, state):
    if state == "master advanced":
        api.master = FUTURE
    else:
        api.releases[0]["draft"] = True
    assert ReleaseDrafter(token="test", repo="qpp-measures-data").run() is None
    assert api.release_writes == []
    assert not api.locked


def test_refuses_npm_and_tag_mismatch(api):
    api.tag = FUTURE
    with pytest.raises(ReleaseError, match="npm gitHead does not match"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert api.release_writes == []
    assert not api.locked


def test_backfill_alone_creates_no_draft(api):
    api.range = [BACKFILL]
    assert ReleaseDrafter(token="test", repo="qpp-measures-data").run() is None
    assert api.release_writes == []


def test_refreshes_one_managed_draft_and_preserves_unrelated_drafts(api):
    unrelated = [release(21, "v98.0.0", "feature"), release(22, "v12.0.1-beta.1", prerelease=True),
                 release(23, "preview"), release(24, "v012.0.1")]
    api.releases.extend([release(20, "v12.1.0", body=managed_body(FUTURE)), *[dict(item) for item in unrelated]])
    drafter = ReleaseDrafter(token="test", repo="qpp-measures-data")
    assert drafter.run() == "https://example.test/releases/20"
    assert api.releases[-4:] == unrelated
    assert api.release_writes == [("PATCH", "releases/20")]
    assert api.releases[1]["tag_name"] == "v12.0.1"
    assert draft_snapshot(api.releases[1]) == (SOURCE, NOTES)
    assert drafter.run() == "https://example.test/releases/20"
    assert api.release_writes == [("PATCH", "releases/20")]
    assert api.candidate_tag_reads == ["git/ref/tags/v12.0.1"] * 2


def test_refuses_ambiguous_drafts(api):
    api.releases.extend([release(20, body=managed_body()), release(21, "v12.1.0", body="Human draft")])
    with pytest.raises(ReleaseDrafterError, match="Multiple eligible drafts"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert api.release_writes == []
    assert not api.locked


@pytest.mark.parametrize("tag", ["v12.0.1", "v12.1.0"])
def test_refuses_to_adopt_unmanaged_stable_develop_draft(api, tag):
    human = release(20, tag, body=f"{NOTES}\n\n<!-- source-sha: {SOURCE} -->\n\n{OWNER_MARKER}\n")
    api.releases.append(dict(human))
    with pytest.raises(ReleaseDrafterError, match="unmanaged"):
        ReleaseDrafter(token="test").run()
    assert not api.release_writes
    assert api.releases[-1] == human


def test_refuses_unrelated_release_with_same_tag(api):
    api.releases.append(release(20, target="feature"))
    with pytest.raises(ReleaseDrafterError, match="already uses v12.0.1"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert api.release_writes == []


def test_prepare_lock_prevents_draft_and_next_run_preserves_prepared_candidate(api):
    prepare = ReleaseRepository("test")
    drafter = ReleaseDrafter(token="test", repo="qpp-measures-data")
    with prepare.draft_lock(SOURCE):
        with pytest.raises(ReleaseError, match="Cannot acquire"):
            drafter.run()
        assert api.locked and api.develop_reads == []
        api.open_prs.append(active_pull())
        api.releases.append(release(20, body=managed_body()))
    assert drafter.run() == "https://example.test/releases/20"
    assert api.release_writes == []


def test_draft_lock_prevents_prepare_and_is_released_after_failure(api, capsys):
    prepare = ReleaseRepository("test")

    def try_prepare():
        with pytest.raises(ReleaseError, match="Cannot acquire"):
            with prepare.draft_lock(SOURCE):
                pytest.fail("Prepare entered its critical section during drafting")

    api.while_comparing = try_prepare
    api.fail_write = True
    with pytest.raises(HTTPError, match="503"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert not api.locked
    assert "draft 99" not in capsys.readouterr().out.lower()
    with prepare.draft_lock(SOURCE):
        assert api.locked


def test_does_not_report_refresh_success_when_unlock_fails(api, capsys):
    api.fail_unlock = True
    with pytest.raises(HTTPError, match="503"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert api.release_writes == [("POST", "releases")]
    assert "draft 99" not in capsys.readouterr().out.lower()


def test_does_not_report_refresh_success_when_response_is_incomplete(api, capsys):
    api.incomplete_write = True
    with pytest.raises(ReleaseDrafterError, match="missing its draft ID, tag, or URL"):
        ReleaseDrafter(token="test", repo="qpp-measures-data").run()
    assert not api.locked
    assert "draft 99" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize("changes", [
    {"draft": False}, {"prerelease": True}, {"tag_name": "v12.0.2"}, {"target_commitish": "master"},
    {"body": f"{NOTES}\n\n<!-- source-sha: {SOURCE} -->"}, {"body": managed_body(source=FUTURE)},
    {"body": managed_body(notes="Other notes")}, {"id": "99"}, {"html_url": "   "},
])
def test_does_not_report_success_for_complete_mismatched_create_response(api, capsys, changes):
    api.write_response_changes = changes
    with pytest.raises(ReleaseDrafterError, match="GitHub release response"):
        ReleaseDrafter(token="test").run()
    assert api.release_writes == [("POST", "releases")]
    assert not api.locked
    assert "Created draft" not in capsys.readouterr().out


def test_does_not_report_success_for_patch_response_with_different_id(api, capsys):
    api.releases.append(release(20, body=managed_body(FUTURE)))
    api.write_response_changes = {"id": 21}
    with pytest.raises(ReleaseDrafterError, match="draft ID"):
        ReleaseDrafter(token="test").run()
    assert api.release_writes == [("PATCH", "releases/20")]
    assert "Updated draft" not in capsys.readouterr().out


@pytest.mark.parametrize(("mode", "object_type"), [
    ("create", "commit"), ("create", "tag"), ("update", "commit"),
    ("matching", "commit"), ("active", "commit"),
])
def test_refuses_existing_exact_candidate_tag_ref(api, mode, object_type):
    api.candidate_tag = {"type": object_type, "sha": FUTURE}
    if mode != "create":
        api.releases.append(release(20, body=managed_body(FUTURE if mode == "update" else SOURCE)))
    if mode == "active":
        api.open_prs = [active_pull()]
    with pytest.raises(ReleaseDrafterError, match="Git tag v12.0.1 already exists"):
        ReleaseDrafter(token="test").run()
    assert api.candidate_tag_reads == ["git/ref/tags/v12.0.1"]
    assert not api.release_writes


@pytest.mark.parametrize("status", [403, 429, 503])
def test_propagates_other_candidate_ref_lookup_errors(api, status):
    api.candidate_tag_error = status
    with pytest.raises(HTTPError) as error:
        ReleaseDrafter(token="test").run()
    assert error.value.code == status
    assert not api.release_writes
