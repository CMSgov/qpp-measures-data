import io
import json
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

import pytest

import release_validation
from release_validation import ReleaseError, ReleaseRepository


SHA = "a" * 40
LOG = "https://example.com/build/log"


def deployment(version="12.1.0", **changes):
    return {
        "id": 17, "environment": "npm-stable", "sha": SHA, "ref": SHA,
        "creator": {"id": 29, "login": "release-bot"},
        "payload": {"package": "qpp-measures-data", "channel": "stable", "version": version,
                    "build_id": "first-build", "pr_number": 42},
        **changes,
    }


def status(status_id, description, **changes):
    return {
        "id": status_id, "description": description,
        "creator": {"id": 29, "login": "release-bot"}, "log_url": LOG,
        "state": {"complete": "success", "abandoned": "failure"}.get(description, "in_progress"),
        "deployment_url": "https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/17",
        **changes,
    }


@pytest.fixture
def github(monkeypatch):
    monkeypatch.setenv("RELEASE_DEPLOYMENT_ACTOR_ID", "29")
    responses = []
    calls = []

    def urlopen(request, timeout):
        target = urlsplit(request.full_url)
        assert target.netloc == "api.github.com"
        assert target.path.startswith("/repos/CMSgov/qpp-measures-data/")
        calls.append((request.method, target.path.split("/", 4)[4], parse_qs(target.query),
                      json.loads(request.data) if request.data else None))
        assert responses, f"Unexpected request: {calls[-1]}"
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        stream = io.BytesIO(json.dumps(response).encode())
        stream.status = 200
        return stream

    monkeypatch.setattr(release_validation, "urlopen", urlopen)
    yield ReleaseRepository("fake-token"), responses, calls
    assert not responses


def test_paginated_deployment_resume(github):
    from release_deployment import find_deployment, history

    repo, responses, calls = github
    matching = deployment(payload=json.dumps(deployment()["payload"]))
    responses.extend([[deployment(f"12.0.{n}", id=n + 100) for n in range(100)], [matching]])
    assert find_deployment(repo, "stable", "12.1.0") == deployment()
    assert [call[2] for call in calls] == [
        {"environment": ["npm-stable"], "per_page": ["100"], "page": [str(page)]}
        for page in (1, 2)
    ]
    responses.extend([
        [status(n, "stage:started" if n % 2 else "stage:rejected") for n in range(101, 1, -1)],
        [status(1, "stage:started")],
    ])
    assert history(repo, 17) == ["stage:started", "stage:rejected"] * 50 + ["stage:started"]
    assert [call[1:3] for call in calls[2:]] == [
        ("deployments/17/statuses", {"per_page": ["100"], "page": [str(page)]})
        for page in (1, 2)
    ]


@pytest.mark.parametrize("records", [
    [deployment(), deployment(id=18)],
    [deployment(), deployment()],
    [deployment(creator={"id": 91, "login": "release-bot"})],
    [deployment(payload={"package": "qpp-measures-data", "version": "12.1.0"})],
    [deployment(payload="truncated")],
    {"message": "invalid page"},
])
def test_duplicate_or_foreign_record(github, records):
    from release_deployment import find_deployment

    repo, responses, _ = github
    responses.append(records)
    with pytest.raises(ReleaseError):
        find_deployment(repo, "stable", "12.1.0")


def test_changed_sha_cannot_create_another_deployment(github):
    from release_deployment import begin_deployment

    repo, responses, calls = github
    responses.append([deployment()])
    with pytest.raises(ReleaseError, match="SHA or PR"):
        begin_deployment(repo, "stable", "12.1.0", "b" * 40, "retry", 42)
    assert [call[0] for call in calls] == ["GET"]


@pytest.mark.parametrize("prior", [[], ["stage:started"], ["stage:started", "stage:id"],
                                   ["stage:started", "stage:id", "public:verified", "dispatch:started"]])
def test_new_release_is_blocked_by_incomplete_same_channel_history(github, monkeypatch, prior):
    from release_deployment import begin_deployment

    repo, responses, calls = github
    responses.append([deployment()])
    request = repo.request
    writes = []

    def respond(path, method, body=None):
        if path.startswith("deployments/17/statuses?"):
            return [status(n, checkpoint) for n, checkpoint in enumerate(prior, 1)]
        if method == "POST":
            writes.append(body)
            return deployment("12.2.0", id=18, payload=body["payload"])
        return request(path, method, body)

    monkeypatch.setattr(repo, "request", respond)
    with pytest.raises(ReleaseError, match="12.1.0"):
        begin_deployment(repo, "stable", "12.2.0", SHA, "new-build", 43)
    assert not writes
    assert all(method == "GET" for method, *_ in calls)


@pytest.mark.parametrize("prior", [
    ["stage:started", "stage:id", "public:verified", "dispatch:started", "dispatch:confirmed",
     "slack:started", "slack:confirmed", "complete"],
    ["stage:started", "stage:rejected", "abandoned"],
])
def test_new_release_after_terminal_history(github, monkeypatch, prior):
    from release_deployment import begin_deployment

    repo, responses, _ = github
    monkeypatch.setattr(repo, "npm_version", lambda version: None)
    candidate = deployment("12.2.0", id=18)
    candidate["payload"].update(build_id="new-build", pr_number=43)
    responses.extend([[deployment()], [status(n, checkpoint) for n, checkpoint in enumerate(prior, 1)], candidate])
    assert begin_deployment(repo, "stable", "12.2.0", SHA, "new-build", 43) == candidate


@pytest.mark.parametrize("prior,public", [
    (["stage:started", "abandoned"], False),
    (["stage:started", "stage:id", "abandoned"], False),
    (["stage:started", "stage:id", "public:verified", "dispatch:started", "abandoned"], False),
    (["abandoned"], True),
])
def test_abandonment_does_not_override_outstanding_or_public_effects(github, monkeypatch, prior, public):
    from release_deployment import require_channel_available

    repo, responses, _ = github
    monkeypatch.setattr(repo, "npm_version", lambda version: {"version": version} if public else None)
    responses.extend([[deployment()], [status(n, checkpoint) for n, checkpoint in enumerate(prior, 1)]])
    with pytest.raises(ReleaseError, match="12.1.0"):
        require_channel_available(repo, "stable", "12.2.0")


def test_new_release_checks_older_deployments_and_all_status_pages(github, monkeypatch):
    from release_deployment import require_channel_available

    repo, responses, calls = github
    first_page = [deployment(f"12.0.{n}", id=n + 100) for n in range(100)]
    responses.extend([first_page, [deployment()]])
    # Put the blocking history on page two and keep every earlier deployment terminal.
    for previous in first_page:
        url = f"https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/{previous['id']}"
        responses.append([status(1, "abandoned", deployment_url=url)])
    responses.extend([
        [status(n, "stage:started" if n % 2 else "stage:rejected") for n in range(101, 1, -1)],
        [status(1, "stage:started")],
    ])
    monkeypatch.setattr(repo, "npm_version", lambda version: None)
    with pytest.raises(ReleaseError, match="12.1.0"):
        require_channel_available(repo, "stable", "12.2.0")
    assert calls[-1][2]["page"] == ["2"]


@pytest.mark.parametrize("reply", [URLError("lost response"), {"id": 17}, "Auto-merged"])
def test_uncertain_create_recovers_only_one_matching_record(github, reply):
    from release_deployment import begin_deployment

    repo, responses, calls = github
    responses.extend([[], reply, [deployment()]])
    assert begin_deployment(repo, "stable", "12.1.0", SHA, "first-build", 42) == deployment()
    assert [call[0] for call in calls] == ["GET", "POST", "GET"]
    assert calls[1][3] == {
        "environment": "npm-stable", "ref": SHA, "auto_merge": False,
        "production_environment": True, "payload": deployment()["payload"],
    }


def test_uncertain_create_without_visible_record_fails_closed(github):
    from release_deployment import begin_deployment

    repo, responses, calls = github
    responses.extend([[], {"id": 17}, []])
    with pytest.raises(ReleaseError, match="uncertain"):
        begin_deployment(repo, "stable", "12.1.0", SHA, "first-build", 42)
    assert [call[0] for call in calls] == ["GET", "POST", "GET"]


def test_conflicting_create_response_cannot_be_reconciled(github):
    from release_deployment import begin_deployment

    repo, responses, _ = github
    responses.extend([[], deployment(sha="b" * 40, ref="b" * 40), [deployment()]])
    with pytest.raises(ReleaseError, match="conflicting"):
        begin_deployment(repo, "stable", "12.1.0", SHA, "first-build", 42)


def test_beta_uses_original_sha_and_is_not_a_production_environment(github):
    from release_deployment import begin_deployment, find_deployment

    repo, responses, calls = github
    payload = {"package": "qpp-measures-data", "channel": "beta", "version": "12.1.0-beta.0",
               "build_id": "first-build", "pr_number": None}
    beta = deployment(environment="npm-beta", payload=payload)
    responses.extend([[], beta, [beta]])
    assert begin_deployment(repo, "beta", "12.1.0-beta.0", SHA, "first-build", None) == beta
    assert find_deployment(repo, "beta", "12.1.0-beta.0")["sha"] == SHA
    assert calls[1][3] == {"environment": "npm-beta", "ref": SHA, "auto_merge": False,
                           "production_environment": False, "payload": payload}


def test_pending_stage(github):
    from release_deployment import history, staging_allowed

    repo, responses, _ = github
    responses.append([status(1, "stage:started")])
    with pytest.raises(ReleaseError, match="reconcile"):
        staging_allowed(history(repo, 17))


@pytest.mark.parametrize(("checkpoints", "allowed"), [
    ([], True),
    (["stage:started", "stage:rejected"], True),
    (["stage:started", "stage:rejected"] * 2, True),
    (["stage:started", "stage:a2"], False),
    (["stage:started", "stage:rejected", "stage:started", "stage:a2"], False),
    (["stage:started", "stage:linked"], False),
    (["stage:started", "stage:linked", "public:verified", "beta:tracked", "dispatch:started",
      "dispatch:rejected", "dispatch:started", "dispatch:confirmed", "slack:started",
      "slack:confirmed", "complete"], False),
])
def test_stage_rejection_and_confirmed_id_are_distinct(checkpoints, allowed):
    from release_deployment import staging_allowed

    assert staging_allowed(checkpoints) is allowed


def test_malformed_reconciliation_cannot_authorize_another_stage():
    from release_deployment import staging_allowed

    with pytest.raises(ReleaseError, match="reconcile"):
        staging_allowed(["stage:started", "stage:started", "stage:rejected"])


@pytest.mark.parametrize("checkpoints", [
    pytest.param(["stage:a2"], id="orphan-id"),
    pytest.param(["stage:linked"], id="orphan-linked"),
    pytest.param(["stage:started", "stage:rejected", "stage:a2"], id="confirmation-after-rejection-without-new-intent"),
    pytest.param(["stage:started", "stage:a2", "stage:b3"], id="conflicting-ids"),
    pytest.param(["stage:started", "stage:a2", "stage:a2"], id="duplicate-id"),
    pytest.param(["stage:started", "stage:linked", "stage:linked"], id="duplicate-linked"),
    pytest.param(["stage:started", "stage:a2", "stage:linked"], id="conflicting-id-and-linked"),
    pytest.param(["stage:started", "stage:a2", "public:verified", "stage:started"], id="restart-after-confirmation"),
    pytest.param(["stage:started", "stage:a2", "stage:rejected"], id="rejection-after-confirmation"),
    pytest.param(["public:verified", "stage:started", "stage:a2"], id="progress-before-intent"),
    pytest.param(["stage:started", "public:verified", "stage:a2"], id="progress-before-confirmation"),
    pytest.param(["stage:started", "stage:a2", "unknown"], id="invalid-downstream-description"),
])
def test_inconsistent_stage_timeline_requires_reconciliation(checkpoints):
    from release_deployment import staging_allowed

    with pytest.raises(ReleaseError, match="reconcile"):
        staging_allowed(checkpoints)


@pytest.mark.parametrize("bad", [
    {"creator": {"login": "release-bot"}}, {"creator": {"id": 90}},
    {"description": "stage:"}, {"state": "success"}, {"log_url": ""}, {"id": True},
])
def test_invalid_history_cannot_authorize_staging(github, bad):
    from release_deployment import history

    repo, responses, _ = github
    responses.append([status(1, "stage:started", **bad)] if "description" not in bad else
                     [status(1, bad["description"])])
    with pytest.raises(ReleaseError):
        history(repo, 17)


@pytest.mark.parametrize("reply", [URLError("lost response"), {"id": 1}, status(1, "stage:rejected"),
                                   status(1, "stage:started", deployment_url="https://api.github.com/elsewhere")])
def test_unknown_status_write(github, reply):
    from release_deployment import history, record, staging_allowed

    repo, responses, calls = github
    staged = []
    responses.extend([reply, [status(1, "stage:started")]])
    with pytest.raises(ReleaseError, match="uncertain"):
        record(repo, 17, "stage:started", LOG)
        staged.append("npm stage publish")
    with pytest.raises(ReleaseError, match="reconcile"):
        if staging_allowed(history(repo, 17)):
            staged.append("npm stage publish")
    assert not staged
    assert [call[0] for call in calls] == ["POST", "GET"]


def test_record_progress_payloads(github):
    from release_deployment import record

    repo, responses, calls = github
    descriptions = ["public:verified", "beta:tracked", "dispatch:started", "dispatch:confirmed",
                    "dispatch:rejected", "slack:started", "slack:confirmed", "slack:rejected", "complete"]
    responses.extend(status(n, description) for n, description in enumerate(descriptions, 1))
    for description in descriptions:
        record(repo, 17, description, LOG)
    assert [call[1] for call in calls] == ["deployments/17/statuses"] * len(descriptions)
    assert [call[3] for call in calls] == [
        {"state": "in_progress", "description": description, "auto_inactive": False, "log_url": LOG}
        for description in descriptions[:-1]
    ] + [{"state": "success", "description": "complete", "auto_inactive": False, "log_url": LOG}]


def test_long_stage_id_is_logged_and_linked(github, capsys):
    from release_deployment import record_stage_id

    repo, responses, calls = github
    responses.extend([status(2, "stage:" + "a" * 134), status(3, "stage:linked")])
    record_stage_id(repo, 17, "a" * 134, LOG)
    record_stage_id(repo, 17, "b" * 135, LOG)
    assert "b" * 135 in capsys.readouterr().err
    assert calls[-1][3]["log_url"] == LOG
    assert [call[3]["description"] for call in calls] == ["stage:" + "a" * 134, "stage:linked"]


@pytest.mark.parametrize("stage_id", ["started", "rejected", "linked", "", "multiple ids"])
def test_reserved_or_invalid_stage_ids_cannot_be_recorded(github, stage_id):
    from release_deployment import record_stage_id

    repo, _, calls = github
    with pytest.raises(ReleaseError):
        record_stage_id(repo, 17, stage_id, LOG)
    assert not calls


def test_missing_actor_fails_before_api_access(github, monkeypatch):
    from release_deployment import find_deployment

    repo, _, calls = github
    monkeypatch.delenv("RELEASE_DEPLOYMENT_ACTOR_ID")
    with pytest.raises(ReleaseError, match="ACTOR_ID"):
        find_deployment(repo, "stable", "12.1.0")
    assert not calls
