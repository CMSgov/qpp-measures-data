import json
from io import BytesIO
from urllib.error import HTTPError
from urllib.request import Request

import pytest

import release_config
import release_validation as release


VERSION = "12.0.0"
PUBLISHED = "a" * 40
DEVELOP = "b" * 40
REGISTRY = "https://registry.npmjs.org/qpp-measures-data"
GITHUB = "https://api.github.com/repos/CMSgov/qpp-measures-data"


@pytest.fixture
def repo():
    return release.ReleaseRepository("test-token", release_config.load({}))


@pytest.fixture
def responses(monkeypatch):
    routes = {}

    def urlopen(request, *, timeout):
        url = request.full_url if isinstance(request, Request) else request
        response = routes[url]
        if isinstance(response, HTTPError):
            raise response
        body = response if isinstance(response, bytes) else json.dumps(response).encode()
        stream = BytesIO(body)
        stream.status = 200
        return stream

    monkeypatch.setattr(release, "urlopen", urlopen)
    return routes


@pytest.fixture
def baseline(responses):
    responses[f"{REGISTRY}/latest"] = {
        "name": "qpp-measures-data", "version": VERSION, "gitHead": PUBLISHED,
    }
    responses[f"{GITHUB}/releases?per_page=100&page=1"] = [
        {"tag_name": "v12.0.0", "draft": False, "prerelease": False},
        {"tag_name": "v13.0.0-beta.0", "draft": False, "prerelease": True},
    ]
    responses[f"{GITHUB}/git/ref/tags/v12.0.0"] = {"object": {"type": "commit", "sha": PUBLISHED}}
    return responses


def test_identity(repo, baseline):
    assert release.NPM_PACKAGE == "qpp-measures-data"
    assert repo.published_baseline() == ("12.0.0", PUBLISHED, False)


@pytest.mark.parametrize("version", ["01.2.3", "1.02.3", "1.2.03", "1.٢.3"])
def test_version_key_rejects_noncanonical_components(version):
    with pytest.raises(release.ReleaseError, match="Expected a stable version"):
        release.version_key(version)


@pytest.mark.parametrize("version", ["01.2.3", "1.02.3", "1.2.03", "1.٢.3"])
def test_release_pr_kind_rejects_noncanonical_branch_versions(repo, version):
    pr = {
        "head": {"ref": f"release/v{version}", "repo": {"full_name": "CMSgov/qpp-measures-data"}},
        "base": {"ref": "master", "repo": {"full_name": "CMSgov/qpp-measures-data"}},
    }
    assert release.release_pr_kind(repo, pr) is None

    pr["head"]["ref"] = "release/v0.10.0"
    assert release.release_pr_kind(repo, pr) == "release"
    assert release.STABLE_BRANCH.fullmatch("release/v0.10.0")[1] == "0.10.0"
    assert release.version_key("0.10.0") == (0, 10, 0)


def test_divergent_legacy_refs(repo, baseline):
    baseline[f"{GITHUB}/git/ref/tags/v12.0.0"]["object"]["sha"] = "c" * 40
    with pytest.raises(release.ReleaseError, match="does not match the Git tag") as error:
        repo.ready("d" * 40, DEVELOP)
    assert not isinstance(error.value, release.ReleasePending)


def test_unpublished_master(repo, baseline):
    with pytest.raises(release.ReleasePending, match="prior publication"):
        repo.ready("d" * 40, DEVELOP)


def test_unbackfilled_master(repo, baseline):
    comparison = f"{GITHUB}/compare/{PUBLISHED}...{DEVELOP}?per_page=1"
    baseline[comparison] = {"merge_base_commit": {"sha": "c" * 40}}
    with pytest.raises(release.ReleasePending, match="backfill"):
        repo.ready(PUBLISHED, DEVELOP)

    baseline[comparison] = {"merge_base_commit": {"sha": PUBLISHED}}
    assert repo.ready(PUBLISHED, DEVELOP) == ("12.0.0", PUBLISHED, False)


def test_baseline_resolves_annotated_tags_and_checks_later_release_pages(repo, baseline):
    annotated = "c" * 40
    baseline[f"{GITHUB}/git/ref/tags/v12.0.0"]["object"] = {"type": "tag", "sha": annotated}
    baseline[f"{GITHUB}/git/tags/{annotated}"] = {"object": {"type": "commit", "sha": PUBLISHED}}
    baseline[f"{GITHUB}/releases?per_page=100&page=1"] += [
        {"tag_name": f"v11.0.{patch}", "draft": False, "prerelease": False}
        for patch in range(98)
    ]
    second_page = f"{GITHUB}/releases?per_page=100&page=2"
    baseline[second_page] = []
    assert repo.published_baseline() == ("12.0.0", PUBLISHED, False)

    baseline[second_page] = [{"tag_name": "v12.0.1", "draft": False, "prerelease": False}]
    with pytest.raises(release.ReleaseError, match="GitHub has a newer published stable release"):
        repo.published_baseline()


def test_draft_baseline_is_pending_finalization(repo, baseline):
    baseline[f"{GITHUB}/releases?per_page=100&page=1"][0]["draft"] = True
    with pytest.raises(release.ReleasePending, match="awaiting GitHub release finalization"):
        repo.published_baseline()


@pytest.mark.parametrize("flags", [
    {"prerelease": False},
    {"draft": False},
    {"draft": None, "prerelease": False},
    {"draft": 1, "prerelease": False},
    {"draft": "false", "prerelease": False},
    {"draft": True, "prerelease": None},
    {"draft": False, "prerelease": 0},
    {"draft": False, "prerelease": "false"},
])
def test_malformed_matching_release_is_an_error(repo, baseline, flags):
    baseline[f"{GITHUB}/releases?per_page=100&page=1"][0] = {"tag_name": "v12.0.0", **flags}
    with pytest.raises(release.ReleaseError) as error:
        repo.published_baseline()
    assert type(error.value) is release.ReleaseError


def test_matching_prerelease_is_an_error_even_when_draft(repo, baseline):
    baseline[f"{GITHUB}/releases?per_page=100&page=1"][0].update(draft=True, prerelease=True)
    with pytest.raises(release.ReleaseError) as error:
        repo.published_baseline()
    assert type(error.value) is release.ReleaseError


def test_newer_release_with_malformed_flags_cannot_be_ignored(repo, baseline):
    baseline[f"{GITHUB}/releases?per_page=100&page=1"].append(
        {"tag_name": "v12.0.1", "draft": "false", "prerelease": False}
    )
    with pytest.raises(release.ReleaseError) as error:
        repo.published_baseline()
    assert type(error.value) is release.ReleaseError


def test_registry_version_not_found_is_absent(repo, responses):
    url = f"{REGISTRY}/12.0.0"
    responses[url] = HTTPError(url, 404, "Not Found", None, BytesIO(b'"version not found: 12.0.0"'))
    assert repo.npm_version(VERSION) is None


@pytest.mark.parametrize("status,body,error_type", [
    (403, b'"version not found: 12.0.0"', HTTPError),
    (429, b'"version not found: 12.0.0"', HTTPError),
    (503, b'"version not found: 12.0.0"', HTTPError),
    (404, b'{"error":"Not found"}', HTTPError),
    (404, b'"version not found: 12.0.1"', HTTPError),
    (404, b'invalid JSON', release.ReleaseError),
])
def test_registry_unknown(repo, responses, status, body, error_type):
    url = f"{REGISTRY}/12.0.0"
    responses[url] = HTTPError(url, status, "request failed", None, BytesIO(body))
    with pytest.raises(error_type) as error:
        repo.npm_version(VERSION)
    if isinstance(error.value, HTTPError):
        assert error.value.code == status


@pytest.mark.parametrize("metadata", [
    b'invalid JSON',
    [],
    {},
    {"name": "qpp-measures-data", "version": VERSION},
    {"name": "qpp-measures-data", "version": VERSION, "gitHead": 123},
    {"name": "wrong-package", "version": VERSION, "gitHead": PUBLISHED},
    {"name": "qpp-measures-data", "version": "12.0.1", "gitHead": PUBLISHED},
])
def test_registry_invalid_version_metadata_is_not_absence(repo, responses, metadata):
    responses[f"{REGISTRY}/12.0.0"] = metadata
    with pytest.raises(release.ReleaseError):
        repo.npm_version(VERSION)


def test_registry_valid_version_metadata(repo, responses):
    metadata = {"name": "qpp-measures-data", "version": VERSION, "gitHead": PUBLISHED}
    responses[f"{REGISTRY}/12.0.0"] = metadata
    assert repo.npm_version(VERSION) == metadata


@pytest.mark.parametrize("metadata", [
    b'invalid JSON',
    {"name": "qpp-measures-data", "version": VERSION},
    {"name": "wrong-package", "version": VERSION, "gitHead": PUBLISHED},
    {"name": "qpp-measures-data", "version": "v12.0.0", "gitHead": PUBLISHED},
])
def test_registry_invalid_latest_cannot_establish_a_baseline(repo, responses, metadata):
    responses[f"{REGISTRY}/latest"] = metadata
    with pytest.raises(release.ReleaseError):
        repo.published_baseline()


def test_candidate_has_exactly_one_version_commit():
    def version_changes(base, tip, version):
        assert (base, tip, version) == (PUBLISHED, DEVELOP, VERSION)
        return []

    assert release.candidate_errors(PUBLISHED, DEVELOP, VERSION, {"parents": [{"sha": PUBLISHED}]}, version_changes) == []
    assert release.candidate_errors(PUBLISHED, DEVELOP, VERSION, {"parents": [{"sha": "c" * 40}]}, version_changes)


def test_merge_contains_exact_candidate_tree_and_keeps_history():
    candidate = {"tree": {"sha": "candidate-tree"}}
    merge = {"parents": [{"sha": "base"}, {"sha": "head"}], "tree": {"sha": "candidate-tree"}}
    assert release.merge_errors("base", "head", candidate, merge) == []
    assert release.merge_errors("base", "head", candidate, {**merge, "parents": merge["parents"][:1]})
    assert release.merge_errors("base", "head", candidate, {**merge, "tree": {"sha": "different"}})


def test_draft_metadata_round_trip_keeps_notes_separate():
    assert release.draft_snapshot({"body": f"Notes\n\n<!-- source-sha: {PUBLISHED} -->\n"}) == (PUBLISHED, "Notes")
    with pytest.raises(release.ReleaseError, match="snapshot"):
        release.draft_snapshot({"body": "Notes"})


def test_managed_draft_metadata_keeps_ownership_out_of_pr_notes():
    notes = "Notes\n\n<!-- draft-owner: qpp-measures-data -->\n\nMore notes"
    draft = {"id": 9, "target_commitish": "develop", "body": (
        f"{notes}\n\n<!-- draft-owner: qpp-measures-data -->\n<!-- source-sha: {PUBLISHED} -->\n"
    )}
    pr = {"body": f"### Included changes\n{notes}\n\n<!-- draft-id: 9 -->\n<!-- source-sha: {PUBLISHED} -->"}
    assert release.draft_snapshot(draft) == (PUBLISHED, notes)
    assert release.checked_draft_source(pr, draft, "develop") == PUBLISHED


def test_preparation_payload_round_trips_owned_draft_notes():
    from prepare_release import preparation_pr_payload

    notes = "## Measures\n\n- Include data (#42)\n\n### Included changes\nA quoted heading"
    draft = {"id": 9, "target_commitish": "develop", "body": (
        f"{notes}\n\n<!-- draft-owner: qpp-measures-data -->\n<!-- source-sha: {PUBLISHED} -->\n"
    )}
    pr = preparation_pr_payload("12.1.0", PUBLISHED, "https://example.test/draft", notes, 9)
    assert release.checked_draft_source(pr, draft, "develop") == PUBLISHED
    assert "draft-owner" not in pr["body"]


def test_forged_pr_source_or_draft_id_is_rejected():
    draft = {"id": 9, "target_commitish": "develop", "body": f"Notes\n\n<!-- source-sha: {PUBLISHED} -->"}
    body = f"### Included changes\nNotes\n\n<!-- draft-id: 9 -->\n<!-- source-sha: {PUBLISHED} -->"
    assert release.checked_draft_source({"body": body}, draft, "develop") == PUBLISHED
    for edited in (body.replace(PUBLISHED, DEVELOP), body.replace("draft-id: 9", "draft-id: 8")):
        with pytest.raises(release.ReleaseError, match="do not match"):
            release.checked_draft_source({"body": edited}, draft, "develop")


def test_draft_lock_excludes_another_job_and_cleans_up_on_error(repo, monkeypatch):
    refs = {}

    def request(path, method, body=None):
        if method == "POST":
            if body["ref"] in refs:
                raise HTTPError(path, 422, "already exists", None, None)
            refs[body["ref"]] = body["sha"]
        elif method == "DELETE":
            del refs[path.removeprefix("git/")]

    monkeypatch.setattr(repo, "request", request)
    with pytest.raises(RuntimeError, match="test job failed"):
        with repo.draft_lock(PUBLISHED):
            with pytest.raises(release.ReleaseError, match="lock"):
                with repo.draft_lock(DEVELOP):
                    pytest.fail("overlapping release job acquired the draft lock")
            raise RuntimeError("test job failed")
    assert not refs
