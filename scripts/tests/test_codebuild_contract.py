"""Conformance examples for the platform adapter and checked-in consumers."""

import hashlib
import hmac
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from release_artifact import protected_tarball
from release_validation import ReleaseError, ReleaseRepository
from test_release_artifact import make_artifact


REPO = "CMSgov/qpp-measures-data"
HEAD = "a" * 40
OLD = "b" * 40
MERGE = "c" * 40
TREE = "d" * 40
SECRET = b"fixture-only"
SUPERSEDED_WORKFLOWS = (
    "enforce-pr-labels.yml", "pr-feature.yml", "pr-release.yml", "release-drafter.yml", "publish.yml",
)


@pytest.mark.skipif(os.environ.get("CODEBUILD_CUTOVER_ACCEPTANCE") != "1",
                    reason="Enable only for the coordinated CodeBuild retirement check")
def test_cutover_retires_superseded_workflows():
    workflows = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    remaining = [name for name in SUPERSEDED_WORKFLOWS
                 if (workflows / name).exists() or (workflows / name).is_symlink()]
    assert not remaining, f"Superseded workflow files still present: {', '.join(remaining)}"


@pytest.fixture
def contract():
    import codebuild_contract

    return codebuild_contract


def intake(contract, kind, payload, *, delivery="delivery-1", seen=(), mutate=False):
    body = json.dumps({"repository": {"full_name": REPO}, **payload}).encode()
    signature = "sha256=" + hmac.digest(SECRET, body, "sha256").hex()
    return contract.github_event(kind, delivery, signature, body + (b" " if mutate else b""), SECRET, seen)


def pr(contract, **changes):
    return replace(contract.Pull(42, HEAD, "develop", "feature", "fork/qpp-measures-data"), **changes)


@pytest.mark.parametrize("action", ["opened", "reopened", "synchronize", "labeled", "unlabeled"])
@pytest.mark.parametrize("base", ["develop", "master", "another-base"])
def test_pr_events_use_current_head_on_all_bases(contract, action, base):
    event = intake(contract, "pull_request", {"action": action, "number": 42, "pull_request": {"head": {"sha": OLD}}})
    start = contract.webhook_start(event, pr(contract, base=base))
    assert (start.project, start.source, start.context) == ("qpp-measures-data-pr", HEAD, "qpp-measures-data/pr")
    if action in {"labeled", "unlabeled"}:
        assert start.overrides == {"PR_NUMBER": "42", "EXPECTED_HEAD_SHA": HEAD}
    else:
        assert start.overrides == {}


@pytest.mark.parametrize("payload,options", [
    ({"repository": {"full_name": "Other/qpp-measures-data"}}, {}),
    ({}, {"mutate": True}), ({}, {"delivery": ""}), ({}, {"seen": {"delivery-1"}}),
])
def test_intake_rejects_untrusted_or_replayed_deliveries(contract, payload, options):
    event = intake(contract, "pull_request", {"action": "labeled", "number": 42, **payload}, **options)
    assert contract.webhook_start(event, pr(contract)) is None


def test_release_event_header_cannot_reinterpret_a_pr_action_as_a_freeze_signal(contract):
    event = intake(contract, "release", {"action": "edited", "number": 42, "pull_request": {"number": 42}})
    assert contract.is_release_signal(event) is False


def test_closed_unmerged_and_stale_pr_snapshot_cannot_start(contract):
    closed = intake(contract, "pull_request", {"action": "closed", "number": 42, "pull_request": {"merged": False}})
    assert contract.webhook_start(closed, pr(contract, open=False)) is None
    label = intake(contract, "pull_request", {"action": "unlabeled", "number": 42})
    assert contract.webhook_start(label, pr(contract, open=False)) is None
    assert contract.webhook_start(label, pr(contract, number=43)) is None
    assert contract.webhook_start(label, pr(contract, head="pr/42")) is None
    edited = intake(contract, "pull_request", {"action": "edited", "number": 42})
    assert contract.webhook_start(edited, pr(contract)) is None


@pytest.mark.parametrize("prior,target,current,expected", [
    ("feature-base", "develop", "develop", True),
    ("develop", "develop", "develop", False),
    ("feature-base", "master", "develop", False),
    (None, "develop", "develop", False),
    ("", "develop", "develop", False),
])
def test_only_verified_base_retarget_routes_a_supplemental_start(contract, prior, target, current, expected):
    event = retarget(contract, prior, target)
    start = contract.webhook_start(event, pr(contract, base=current))
    if expected:
        assert (start.project, start.source, start.overrides) == (
            "qpp-measures-data-pr", HEAD, {"PR_NUMBER": "42", "EXPECTED_HEAD_SHA": HEAD},
        )
    else:
        assert start is None


def retarget(contract, prior, target):
    return intake(contract, "pull_request", {"action": "edited", "number": 42,
        "changes": {"base": {"ref": {"from": prior}}},
        "pull_request": {"base": {"ref": target, "repo": {"full_name": REPO}}}})


@pytest.mark.parametrize("base,branch,repo,expected", [
    ("master", "release/v12.1.0", REPO, True), ("main", "release/v12.1.0", REPO, False),
    ("master", "release/v12.1.0-beta.1", REPO, False), ("master", "feature", REPO, False),
    ("master", "release/v12.1.0", "fork/qpp-measures-data", False),
])
def test_merged_release_is_the_only_publish_webhook(contract, base, branch, repo, expected):
    event = intake(contract, "pull_request", {"action": "closed", "number": 42, "pull_request": {"merged": True}})
    start = contract.webhook_start(event, pr(contract, base=base, branch=branch, head_repo=repo, open=False, merge=MERGE))
    if expected:
        assert (start.project, start.source, start.context, start.overrides) == (
            "qpp-measures-data-publish", MERGE, "qpp-measures-data/publish", {},
        )
    else:
        assert start is None


@pytest.mark.parametrize("ref,deleted,expected", [
    ("refs/heads/develop", False, True), ("refs/heads/develop", True, False),
    ("refs/heads/development", False, False), ("refs/heads/master", False, False), ("refs/tags/develop", False, False),
])
def test_only_develop_push_refreshes_draft(contract, ref, deleted, expected):
    event = intake(contract, "push", {"ref": ref, "after": HEAD, "deleted": deleted})
    start = contract.webhook_start(event)
    if expected:
        assert (start.project, start.source, start.context) == (
            "qpp-measures-data-draft-release", HEAD, "qpp-measures-data/draft-release",
        )
    else:
        assert start is None


@pytest.mark.parametrize("suffix,overrides", [
    ("draft-release", {}), ("prepare-release", {}), ("publish", {"PR_NUMBER": "42"}),
    ("publish-beta", {"BETA_VERSION": "12.1.0-beta.0"}),
])
def test_operator_start_uses_trusted_pin(contract, suffix, overrides):
    start = contract.manual_start(suffix, overrides, HEAD)
    assert (start.project, start.source, start.context, start.overrides) == (
        f"qpp-measures-data-{suffix}", HEAD, f"qpp-measures-data/{suffix}", overrides,
    )


@pytest.mark.parametrize("suffix,overrides,source", [
    ("pr", {"PR_NUMBER": "42", "EXPECTED_HEAD_SHA": HEAD}, HEAD),
    ("prepare-release", {"sourceVersion": HEAD}, HEAD), ("draft-release", {"buildspecOverride": "file"}, HEAD),
    ("publish", {}, HEAD), ("publish", {"PR_NUMBER": "0"}, HEAD),
    ("publish-beta", {"BETA_VERSION": "v12.1.0-beta.1"}, HEAD),
    ("publish-beta", {"BETA_VERSION": "12.1.0-beta.01"}, HEAD),
    ("publish-beta", {"BETA_VERSION": "12.1.0-beta.1", "NPM_TOKEN": "fake"}, HEAD),
    ("publish-beta", {"BETA_VERSION": "12.1.0-beta.1"}, "develop"),
])
def test_operator_start_rejects_overrides_and_unpinned_source(contract, suffix, overrides, source):
    assert contract.manual_start(suffix, overrides, source) is None


def test_project_matrix_resolves_to_real_buildspecs_with_credential_boundary(contract):
    assert set(contract.PROJECTS) == {"pr", "draft-release", "prepare-release", "publish", "publish-beta"}
    root = Path(__file__).resolve().parents[2]
    for suffix, project in contract.PROJECTS.items():
        spec = yaml.safe_load((root / project.buildspec).read_text())
        assert "build" in spec["phases"]
        if suffix == "pr":
            assert "env" not in spec
            assert project.buildspec == "buildspec/buildspec-type-coverage.yml"
        else:
            assert project.buildspec == f"buildspec/buildspec-{suffix}.yml"
            assert "GH_PAT" not in spec.get("env", {}).get("secrets-manager", {})
            parameters = spec.get("env", {}).get("parameter-store", {})
            assert parameters == ({"NPM_TOKEN": "/global/npm_token"} if suffix.startswith("publish") else {})


def beta_record():
    return {"id": 11, "environment": "npm-beta", "sha": HEAD, "ref": HEAD, "creator": {"id": 7},
            "payload": {"package": "qpp-measures-data", "channel": "beta", "version": "12.1.0-beta.1",
                        "build_id": "fixture", "pr_number": None}}


def beta_status(status_id, description, **changes):
    return {"id": status_id, "description": description, "state": "in_progress", "creator": {"id": 7},
            "deployment_url": f"https://api.github.com/repos/{REPO}/deployments/11",
            "log_url": "https://example.test/build", **changes}


@pytest.mark.parametrize("change,expected", [
    (None, (11, 125)), ("pending-downstream", (11, 125)), ("actor", None), ("deployment", None),
    ("event-deployment-url", None), ("event-actor", None), ("status-deployment-url", None), ("status", None), ("sha", None),
    ("channel", None), ("duplicate-delivery", None), ("missing", None), ("out-of-order", None),
    ("duplicate-id", None), ("incomplete-prefix", None), ("failed-page", None),
])
def test_beta_signal_is_bound_to_exact_status_in_complete_deployment_history(contract, change, expected, monkeypatch):
    deployment = beta_record()
    tracked = beta_status(15, "beta:tracked")
    announced = ({**tracked, "deployment_url": tracked["deployment_url"].replace("/11", "/12")}
                 if change == "event-deployment-url" else tracked)
    if change == "event-actor":
        announced = {**tracked, "creator": {"id": 8}}
    event = intake(contract, "deployment_status", {"deployment": deployment, "deployment_status": announced})
    # 50 failed stage attempts force a second page. GitHub returns newest first.
    if change in {None, "pending-downstream", "failed-page"}:
        statuses = [beta_status(1 + 2 * n + i, description) for n in range(50) for i, description in
                    enumerate(("stage:started", "stage:rejected"))]
        tracked = beta_status(125, "beta:tracked")
        event = intake(contract, "deployment_status", {"deployment": deployment, "deployment_status": tracked})
        statuses += [beta_status(122, "stage:started"), beta_status(123, "stage:linked"),
                     beta_status(124, "public:verified"), tracked]
    else:
        statuses = [beta_status(12, "stage:started"), beta_status(13, "stage:linked"),
                    beta_status(14, "public:verified"), dict(tracked)]
    deployment = dict(deployment)
    if change == "pending-downstream":
        statuses.append(beta_status(126, "dispatch:started"))
    elif change == "actor":
        statuses[-1]["creator"] = {"id": 8}
    elif change == "deployment":
        deployment["id"] = 12
    elif change == "status-deployment-url":
        statuses[-1]["deployment_url"] = tracked["deployment_url"].replace("/11", "/12")
    elif change == "status":
        statuses[-1]["id"] = 16
    elif change == "sha":
        deployment.update(sha=OLD, ref=OLD)
    elif change == "channel":
        deployment["payload"] = {**deployment["payload"], "channel": "stable"}
    elif change == "missing":
        statuses.pop()
    elif change == "out-of-order":
        statuses[2]["id"] = 16
    elif change == "duplicate-id":
        statuses.append(statuses[-1])
    elif change == "incomplete-prefix":
        statuses = statuses[2:]

    repo = ReleaseRepository("fake-token")
    paths = []

    def read(path):
        paths.append(path)
        if path.startswith("deployments?"):
            return [deployment]
        if path == "deployments/11/statuses?per_page=100&page=1":
            return statuses[::-1][:100]
        assert path == "deployments/11/statuses?per_page=100&page=2"
        if change == "failed-page":
            raise OSError("fixture unavailable page")
        return statuses[::-1][100:]

    monkeypatch.setattr(repo, "get", read)
    if change in {"actor", "channel", "duplicate-id", "failed-page", "out-of-order", "incomplete-prefix", "status-deployment-url"}:
        with pytest.raises(ReleaseError):
            contract.beta_signal_key(event, repo, 7, ())
    else:
        seen = {(11, 15)} if change == "duplicate-delivery" else ()
        assert contract.beta_signal_key(event, repo, 7, seen) == expected
    if expected:
        assert paths[-1] == "deployments/11/statuses?per_page=100&page=2"
    assert contract.webhook_start(event) is None


@pytest.mark.parametrize("old,new,expected", [(False, True, True), (True, False, True), (True, True, False)])
def test_freeze_activation_and_release_recheck_open_develop_prs_without_commits(contract, old, new, expected):
    pulls = [pr(contract), pr(contract, number=43, base="master"), pr(contract, number=44, open=False)]
    starts = contract.freeze_rechecks(old, new, pulls)
    assert [(start.project, start.source, start.context, start.overrides) for start in starts] == ([
        ("qpp-measures-data-pr", HEAD, "qpp-measures-data/pr", {"PR_NUMBER": "42", "EXPECTED_HEAD_SHA": HEAD}),
    ] if expected else [])


@pytest.mark.parametrize("action,expected", [("edited", True), ("published", True), ("deleted", True), ("unknown", False)])
def test_release_event_only_requests_freeze_reconciliation(contract, action, expected):
    event = intake(contract, "release", {"action": action, "release": {"id": 19}})
    assert contract.is_release_signal(event) is expected
    assert contract.webhook_start(event) is None


def build_result(contract, state, *, suffix="pr", **changes):
    build_id = f"qpp-measures-data-{suffix}:job-1"
    arn = f"arn:aws:codebuild:us-east-1:123456789012:build/{build_id}"
    current = contract.Evaluation(suffix, HEAD, "eval-2", build_id, arn=arn, pr_number=42 if suffix == "pr" else None,
                                  checkout=HEAD, tooling_digest="e" * 64)
    proof = contract.BuildProof(build_id, HEAD, "e" * 64, tested_base="develop", pr_number=42 if suffix == "pr" else None)
    result = contract.BuildResult("eval-2", build_id, arn, HEAD, state, proof=proof)
    return current, replace(result, **changes)


@pytest.mark.parametrize("state,status,conclusion", [
    ("QUEUED", "queued", None), ("IN_PROGRESS", "in_progress", None), ("SUCCEEDED", "completed", "success"),
    ("FAILED", "completed", "failure"), ("FAULT", "completed", "failure"), ("STOPPED", "completed", "cancelled"),
    ("CANCELLED", "completed", "cancelled"), ("TIMED_OUT", "completed", "timed_out"),
    ("SOURCE_DOWNLOAD_FAILED", "completed", "failure"),
])
def test_authoritative_build_states_target_the_pinned_check(contract, state, status, conclusion):
    current, result = build_result(contract, state)
    update = contract._build_update(current, result, verified_pr_head=HEAD, verified_pr_base="develop", policy_passed=True)
    assert (update.name, update.head_sha, update.external_id, update.status, update.conclusion) == (
        "qpp-measures-data/pr", HEAD, "eval-2", status, conclusion,
    )
    assert update.details_url == ("https://us-east-1.console.aws.amazon.com/codesuite/codebuild/123456789012/"
                                  "projects/qpp-measures-data-pr/build/qpp-measures-data-pr%3Ajob-1/?region=us-east-1")


@pytest.mark.parametrize("changes", [
    {"evaluation_id": "eval-1"}, {"build_id": "qpp-measures-data-pr:old-job"},
    {"resolved_source": OLD}, {"arn": "arn:aws:codebuild:us-east-1:123456789012:build/another-project:job-1"},
    {"state": "UNKNOWN"},
])
def test_uncorrelated_same_head_or_unknown_result_cannot_update_check(contract, changes):
    state = changes.get("state", "SUCCEEDED")
    current, result = build_result(contract, state, **{k: v for k, v in changes.items() if k != "state"})
    assert contract._build_update(current, result, verified_pr_head=HEAD, verified_pr_base="develop", policy_passed=True) is None


def test_label_removal_at_same_head_and_missing_policy_cannot_report_success(contract):
    current, result = build_result(contract, "SUCCEEDED")
    assert contract._build_update(current, result, verified_pr_head=HEAD, verified_pr_base="develop", policy_passed=False).conclusion == "failure"
    assert contract._build_update(current, result, verified_pr_head=HEAD, verified_pr_base="develop", policy_passed=None).conclusion == "failure"
    assert contract._build_update(current, result, verified_pr_head=OLD, verified_pr_base="develop", policy_passed=True) is None
    assert contract._build_update(current, result, verified_pr_head=None, verified_pr_base="develop", policy_passed=True) is None


def test_missing_completion_and_late_progress_cannot_turn_check_green(contract):
    current, result = build_result(contract, "IN_PROGRESS")
    assert contract._build_update(current, result, verified_pr_head=HEAD).conclusion is None
    assert contract._build_update(replace(current, reported_status="in_progress"), replace(result, state="QUEUED")) is None
    assert contract._build_update(replace(current, reported_status="completed"), result) is None
    assert contract._build_update(current, None) is None


def test_single_pr_completion_is_not_a_publishable_check_update(contract):
    current, result = build_result(contract, "FAILED")
    assert contract.check_update(current, result) is None


def test_acceptance_sets_queued_check_before_codebuild_assigns_a_build_id(contract):
    start = contract.manual_start("prepare-release", {}, HEAD)
    pending = contract.pending_check(start, "eval-2")
    assert (pending.name, pending.head_sha, pending.external_id, pending.status, pending.conclusion, pending.details_url) == (
        "qpp-measures-data/prepare-release", HEAD, "eval-2", "queued", None, None,
    )


def test_source_download_failure_reports_on_original_release_pin_without_resolved_source(contract):
    current, result = build_result(contract, "FAILED", suffix="publish", resolved_source=None, proof=None)
    update = contract.check_update(current, result)
    assert (update.name, update.head_sha, update.status, update.conclusion) == (
        "qpp-measures-data/publish", HEAD, "completed", "failure",
    )
    assert contract.check_update(current, replace(result, state="SUCCEEDED")) is None


@pytest.mark.parametrize("defect", [None, "no-proof", "another-build", "checkout", "tooling", "missing-source", "wrong-source", "aws-account"])
def test_native_stable_uses_independently_proven_publication_source(contract, defect):
    event = intake(contract, "pull_request", {"action": "closed", "number": 42, "pull_request": {"merged": True}})
    start = contract.webhook_start(event, pr(contract, base="master", branch="release/v12.1.0",
                                             head_repo=REPO, open=False, merge=MERGE))
    current, result = build_result(contract, "SUCCEEDED", suffix="publish")
    current = replace(current, source=start.source, checkout=OLD)
    proof = replace(result.proof, checkout=OLD, publication_source=MERGE)
    result = replace(result, resolved_source=OLD, proof=proof)
    changes = {"another-build": {"build_id": "qpp-measures-data-publish:another-job"},
               "checkout": {"checkout": HEAD}, "tooling": {"tooling_digest": "f" * 64},
               "missing-source": {"publication_source": None}, "wrong-source": {"publication_source": OLD}}
    if defect in changes:
        result = replace(result, proof=replace(proof, **changes[defect]))
    elif defect == "no-proof":
        result = replace(result, proof=None)
    elif defect == "aws-account":
        result = replace(result, arn=result.arn.replace("123456789012", "999999999999"))
    update = contract.check_update(current, result)
    if defect is None:
        assert (update.name, update.head_sha, update.conclusion) == ("qpp-measures-data/publish", MERGE, "success")
    else:
        assert update is None


def member(contract, *, policy=True, state="SUCCEEDED", number=42, base="develop"):
    current, result = build_result(contract, state)
    if number != 42:
        build_id = f"qpp-measures-data-pr:job-{number}"
        arn = f"arn:aws:codebuild:us-east-1:123456789012:build/{build_id}"
        current = replace(current, evaluation_id=f"eval-{number}", build_id=build_id, arn=arn, pr_number=number)
        result = replace(result, evaluation_id=f"eval-{number}", build_id=build_id, arn=arn)
    result = replace(result, proof=replace(result.proof, build_id=result.build_id, tested_base=base, pr_number=number))
    return contract.PrEvaluation(current, result, policy)


def test_same_head_label_rehearsal_runs_real_policy_and_replaces_the_check(contract, monkeypatch):
    import check_pr_labels

    pull = pr(contract)
    snapshot = {
        "number": 42, "state": "open",
        "head": {"sha": HEAD, "ref": pull.branch, "repo": {"full_name": pull.head_repo}},
        "base": {"ref": pull.base, "repo": {"full_name": REPO}},
    }
    reads = {"pulls/42": snapshot, "releases?per_page=100&page=1": []}
    monkeypatch.setattr(ReleaseRepository, "get", lambda self, path: reads[path])
    monkeypatch.setattr(check_pr_labels.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("GITHUB_READ_TOKEN", "fixture-token")
    monkeypatch.delenv("LATEST_BETA_VERSION", raising=False)
    monkeypatch.setenv("EXPECTED_HEAD_SHA", HEAD)
    evaluations = {}
    sequence = (
        ("opened", (), "failure"),
        ("labeled", ("notes:chore", "version:patch"), "success"),
        ("unlabeled", ("version:patch",), "failure"),
    )

    for generation, (action, labels, conclusion) in enumerate(sequence, 1):
        snapshot["labels"] = [{"name": label} for label in labels]
        event = intake(contract, "pull_request", {"action": action, "number": 42}, delivery=f"labels-{generation}")
        start = contract.webhook_start(event, pull)
        evaluations, pending = contract.accept_pr_start(start, f"head-{generation}", evaluations)
        assert evaluations == {}
        assert (pending.head_sha, pending.status, pending.conclusion) == (HEAD, "queued", None)

        monkeypatch.delenv("PR_NUMBER", raising=False)
        monkeypatch.delenv("CODEBUILD_WEBHOOK_TRIGGER", raising=False)
        if action == "opened":
            monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/42")
        else:
            for name, value in start.overrides.items():
                monkeypatch.setenv(name, value)
        passed = check_pr_labels.main([]) == 0
        current, result = build_result(contract, "SUCCEEDED" if passed else "FAILED")
        build_id = f"qpp-measures-data-pr:job-{generation}"
        arn = current.arn.rsplit("/", 1)[0] + f"/{build_id}"
        current = replace(current, build_id=build_id, arn=arn, evaluation_id=f"eval-{generation}")
        result = replace(result, build_id=build_id, arn=arn, evaluation_id=current.evaluation_id,
                         proof=replace(result.proof, build_id=build_id))
        evaluations[42] = contract.PrEvaluation(current, result, passed)
        update = contract.aggregate_pr_check(HEAD, pending.external_id, [pull], evaluations, snapshot_complete=True)
        assert (update.head_sha, update.external_id, update.conclusion) == (HEAD, f"head-{generation}", conclusion)


@pytest.mark.parametrize("other,complete,expected", [
    ("passing", True, "success"), ("pending", True, None), ("failed", True, "failure"),
    ("unbound", True, None), ("passing", False, None), ("stale-base", True, None),
    ("stale-result", True, None), ("same-build", True, None), ("wrong-proof-pr", True, None),
])
def test_shared_head_requires_every_current_bound_open_pr_to_pass(contract, other, complete, expected):
    pulls = [pr(contract), pr(contract, number=43, base="master"), pr(contract, number=44, open=False),
             pr(contract, number=45, head=OLD)]
    evaluations = {42: member(contract)}
    second = member(contract, number=43, base="develop" if other == "stale-base" else "master",
                    state="IN_PROGRESS" if other == "pending" else "SUCCEEDED", policy=other != "failed")
    if other == "stale-result":
        second = replace(second, current=replace(second.current, evaluation_id="newer-member"))
    if other == "same-build":
        reused = member(contract, base="master")
        second = replace(reused, current=replace(reused.current, pr_number=43),
                         result=replace(reused.result, proof=replace(reused.result.proof, pr_number=43)))
    if other == "wrong-proof-pr":
        second = replace(second, result=replace(second.result, proof=replace(second.result.proof, pr_number=42)))
    if other != "unbound":
        evaluations[43] = second
    update = contract.aggregate_pr_check(HEAD, "head-gen-2", pulls, evaluations, snapshot_complete=complete)
    assert (update.name, update.head_sha, update.external_id, update.conclusion) == (
        "qpp-measures-data/pr", HEAD, "head-gen-2", expected,
    )
    if other == "pending":
        assert update.status == "in_progress"


def test_retarget_after_green_requeues_same_head_and_old_evaluation_cannot_reopen_green(contract):
    previous = pr(contract, base="another-base")
    first = member(contract, base="another-base")
    assert contract.aggregate_pr_check(HEAD, "h1", [previous], {42: first}, snapshot_complete=True).conclusion == "success"
    current = pr(contract)
    start = contract.webhook_start(retarget(contract, previous.base, current.base), current)
    assert start.source == HEAD
    remaining, pending = contract.accept_pr_start(start, "h2", {42: first, 43: member(contract, number=43)})
    assert set(remaining) == {43}
    assert (pending.external_id, pending.status, pending.conclusion) == ("h2", "queued", None)
    old_result = replace(first, current=replace(first.current, evaluation_id="eval-new"))
    assert contract.aggregate_pr_check(HEAD, "h2", [current], {42: old_result}, snapshot_complete=True).conclusion is None
    assert contract.aggregate_pr_check(HEAD, "h2", [current], {42: first}, snapshot_complete=True).conclusion is None
    waiting = member(contract, state="IN_PROGRESS")
    assert contract.aggregate_pr_check(HEAD, "h2", [current], {42: waiting}, snapshot_complete=True).conclusion is None
    assert contract.aggregate_pr_check(HEAD, "h2", [current], {42: member(contract)}, snapshot_complete=True).conclusion == "success"


def test_native_pr_acceptance_invalidates_its_member_without_manual_overrides(contract):
    pull = pr(contract)
    event = intake(contract, "pull_request", {"action": "synchronize", "number": 42})
    start = contract.webhook_start(event, pull)
    assert start.overrides == {}
    remaining, pending = contract.accept_pr_start(start, "current-head-generation", {42: member(contract)})
    assert not remaining and pending.conclusion is None


@pytest.mark.parametrize("channel,version", [("stable", "12.1.0"), ("beta", "12.1.0-beta.1")])
def test_promotion_receipt_is_consumed_by_real_publisher_guard(contract, tmp_path, monkeypatch, channel, version):
    root = tmp_path / "mount"
    root.mkdir()
    archive = root / "package.tgz"
    make_artifact(archive, edits={"version": version})
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    receipt = contract.promotion_receipt(channel, HEAD, TREE, version, "verified-job", "object-version", digest)
    (root / "receipt.json").write_text(json.dumps(receipt))
    for path in root.iterdir():
        path.chmod(0o444)
    root.chmod(0o555)
    # Substitute only the filesystem flag; owner, modes and actual bytes are checked.
    monkeypatch.setattr(os, "fstatvfs", lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    try:
        snapshot = tmp_path / "snapshot.tgz"
        protected_tarball(root, snapshot, REPO, HEAD, TREE, version, channel=channel, trusted_uid=os.getuid())
        assert snapshot.read_bytes() == archive.read_bytes()
        with pytest.raises(ReleaseError, match="verified producer, source"):
            protected_tarball(root, tmp_path / "wrong.tgz", REPO, OLD, TREE, version, channel=channel, trusted_uid=os.getuid())
        archive.chmod(0o644)
        archive.write_bytes(archive.read_bytes() + b"changed")
        archive.chmod(0o444)
        with pytest.raises(ReleaseError, match="SHA-256 differs"):
            protected_tarball(root, tmp_path / "changed.tgz", REPO, HEAD, TREE, version, channel=channel, trusted_uid=os.getuid())
    finally:
        root.chmod(0o755)


@pytest.mark.parametrize("arguments", [
    ("beta", HEAD, TREE, "12.1.0", "job", "version", "e" * 64),
    ("stable", "develop", TREE, "12.1.0", "job", "version", "e" * 64),
    ("stable", HEAD, TREE, "12.1.0", "job", "", "e" * 64),
    ("stable", HEAD, TREE, "12.1.0", "job", "version", "invalid-hash"),
    ("stable", HEAD, TREE, None, "job", "version", "e" * 64),
    ("stable", HEAD, TREE, "12.1.0", "job", None, "e" * 64),
])
def test_promotion_refuses_unpinned_or_inconsistent_inputs(contract, arguments):
    with pytest.raises(ReleaseError):
        contract.promotion_receipt(*arguments)
