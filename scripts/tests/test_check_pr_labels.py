import json
from urllib.error import URLError

import pytest

import check_pr_labels as check
from release_validation import ReleaseError, ReleaseRepository


HEAD = "a" * 40
REPOSITORY = "CMSgov/qpp-measures-data"
ORDINARY_LABELS = ("notes:chore", "version:patch")


def pull(head="feature", base="develop", head_repo="contributor/fork", labels=ORDINARY_LABELS):
    return {
        "number": 123,
        "state": "open",
        "head": {"ref": head, "sha": HEAD, "repo": {"full_name": head_repo}},
        "base": {"ref": base, "sha": "b" * 40, "repo": {"full_name": REPOSITORY}},
        "labels": [{"name": label} for label in labels],
    }


@pytest.fixture
def github(monkeypatch):
    responses = {"pulls/123": pull(), "releases?per_page=100&page=1": []}

    def get(self, path):
        response = responses[path]
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(ReleaseRepository, "get", get)
    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/123")
    monkeypatch.setenv("EXPECTED_HEAD_SHA", HEAD)
    monkeypatch.setenv("GITHUB_READ_TOKEN", "fixture-token")
    monkeypatch.delenv("PR_NUMBER", raising=False)
    monkeypatch.delenv("LATEST_BETA_VERSION", raising=False)
    return responses


@pytest.mark.parametrize("label", [
    "notes:measure-update", "notes:mvp-update", "notes:benchmark-update", "notes:feature",
    "notes:enhancement", "notes:bug-fix", "notes:chore", "notes:dependencies",
])
def test_all_eight_notes_labels(label):
    assert check.validate_labels({label, "version:patch"}) is None


def test_missing_notes_before_version():
    with pytest.raises(ReleaseError, match="release notes"):
        check.validate_labels({"notes:invalid", "version:invalid"})
    with pytest.raises(ReleaseError, match="version bump"):
        check.validate_labels({"notes:feature"})


def test_multiple_labels_allowed():
    assert check.validate_labels({"notes:measure-update", "notes:mvp-update",
                                  "version:minor", "version:patch"}) is None
    assert check.validate_labels({"notes:mvp-update", "version:major"}) is None


def test_label_only_start(github, monkeypatch, capsys):
    monkeypatch.delenv("CODEBUILD_WEBHOOK_TRIGGER")
    monkeypatch.setenv("PR_NUMBER", "123")
    assert check.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "policy": "passed", "repository": REPOSITORY, "pr_number": 123,
        "head_sha": HEAD, "base_ref": "develop",
    }


@pytest.mark.parametrize(("trigger", "number", "sha"), [
    (None, None, HEAD), ("pr/0", None, HEAD), ("pr/1/2", None, HEAD),
    (None, "-1", HEAD), ("pr/123", "124", HEAD), ("pr/123", None, None),
    ("pr/123", None, "invalid"), ("pr/123", None, "b" * 40),
])
def test_invalid_identity_fails(github, monkeypatch, capsys, trigger, number, sha):
    for key, value in {"CODEBUILD_WEBHOOK_TRIGGER": trigger, "PR_NUMBER": number,
                       "EXPECTED_HEAD_SHA": sha}.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    assert check.main([]) == 1
    output = capsys.readouterr()
    assert not output.out and "ERROR:" in output.err


@pytest.mark.parametrize("field, value", [("state", "closed"), ("number", 124), ("labels", {})])
def test_invalid_current_pr_fails(github, field, value):
    github["pulls/123"][field] = value
    assert check.main([]) == 1


def test_wrong_base_repository_fails(github):
    github["pulls/123"]["base"]["repo"]["full_name"] = "wrong/repo"
    assert check.main([]) == 1


def test_frozen_develop(github, monkeypatch, capsys):
    drafts = [{"draft": True, "tag_name": "v12.1.0"}]
    assert check.beta_frozen(drafts, "v12.1.0")
    assert not check.beta_frozen(drafts, "v12.0.0")
    assert not check.beta_frozen(drafts, None)
    assert not check.beta_frozen([], "v12.1.0")
    assert not check.beta_frozen([{"draft": False, "tag_name": "v12.1.0"}], "v12.1.0")

    github["releases?per_page=100&page=1"] = [{"draft": False, "tag_name": "v12.1.0"}] * 100
    github["releases?per_page=100&page=2"] = drafts
    monkeypatch.setenv("LATEST_BETA_VERSION", "v12.1.0")
    assert check.main([]) == 1
    assert "Release Candidate in progress" in capsys.readouterr().err
    monkeypatch.delenv("LATEST_BETA_VERSION")
    assert check.main([]) == 0


@pytest.mark.parametrize("value", ["", "12.1.0", "v12.01.0", "v12.1.0-beta.0", "v12.1.0\n", " "])
def test_malformed_beta_variable_fails_policy(github, monkeypatch, capsys, value):
    with pytest.raises(ReleaseError, match="LATEST_BETA_VERSION"):
        check.beta_frozen([], value)

    monkeypatch.setenv("LATEST_BETA_VERSION", value)
    assert check.main([]) == 1
    assert "LATEST_BETA_VERSION" in capsys.readouterr().err


def test_valid_beta_version_without_matching_draft_permits_develop(github, monkeypatch):
    monkeypatch.setenv("LATEST_BETA_VERSION", "v12.1.0")
    github["releases?per_page=100&page=1"] = [{"draft": True, "tag_name": "v12.2.0"}]
    assert check.main([]) == 0


@pytest.mark.parametrize("response", [URLError("unavailable"), {}, [{"draft": "true", "tag_name": "v12.1.0"}]])
def test_release_read_failure_blocks_develop(github, response):
    github["releases?per_page=100&page=1"] = response
    assert check.main([]) == 1


def test_labels_required_on_other_bases(github, monkeypatch):
    monkeypatch.setenv("LATEST_BETA_VERSION", "v12.1.0")
    github["releases?per_page=100&page=1"] = URLError("unavailable")
    github["pulls/123"] = pull(base="feature")
    assert check.main([]) == 0
    github["pulls/123"] = pull(base="feature", labels=())
    assert check.main([]) == 1
