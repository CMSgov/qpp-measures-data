"""Handoff decisions for the owning CodeBuild integration; no platform writes or storage."""

import hmac
import json
import re
from dataclasses import dataclass, replace

from release_artifact import BETA_PRODUCER, PRODUCER
from release_deployment import build_log_url, find_deployment, history_records
from release_notifications import delivery_state
from release_validation import BETA_VERSION, NPM_PACKAGE, SHA, STABLE_VERSION, ReleaseError


REPOSITORY = "CMSgov/qpp-measures-data"
PR_ACTIONS = {"opened", "reopened", "synchronize", "labeled", "unlabeled"}
LABEL_ACTIONS = {"labeled", "unlabeled"}
RELEASE_ACTIONS = {"created", "edited", "deleted", "published", "unpublished", "released", "prereleased"}
DEVELOP_REF = r"^refs/heads/develop$"
MASTER_REF = r"^refs/heads/master$"
RELEASE_REF = r"^refs/heads/release/v[0-9]+[.][0-9]+[.][0-9]+$"


@dataclass(frozen=True)
class Project:
    buildspec: str
    # A single filter group: every pair must match. Empty means no native trigger.
    filters: tuple[tuple[str, str], ...] = ()


PROJECTS = {
    "pr": Project("buildspec/buildspec-type-coverage.yml", (
        ("EVENT", "PULL_REQUEST_CREATED,PULL_REQUEST_UPDATED,PULL_REQUEST_REOPENED"),
    )),
    "draft-release": Project("buildspec/buildspec-draft-release.yml", (("EVENT", "PUSH"), ("HEAD_REF", DEVELOP_REF))),
    "prepare-release": Project("buildspec/buildspec-prepare-release.yml"),
    "publish": Project("buildspec/buildspec-publish.yml", (
        ("EVENT", "PULL_REQUEST_MERGED"), ("BASE_REF", MASTER_REF), ("HEAD_REF", RELEASE_REF),
    )),
    "publish-beta": Project("buildspec/buildspec-publish-beta.yml"),
}


@dataclass(frozen=True)
class Event:
    kind: str
    delivery: str
    payload: dict


@dataclass(frozen=True)
class Pull:
    # Normalized from a fresh GitHub read under the canonical repository.
    number: int
    head: str
    base: str
    branch: str
    head_repo: str
    open: bool = True
    merge: str | None = None


@dataclass(frozen=True)
class Start:
    suffix: str
    source: str
    overrides: dict[str, str]
    pr_number: int | None = None

    @property
    def project(self):
        return f"{NPM_PACKAGE}-{self.suffix}"

    @property
    def context(self):
        return f"{NPM_PACKAGE}/{self.suffix}"


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None and value != "0" * 40


def _positive_id(value):
    return type(value) is int and value > 0


def _object(payload, key):
    value = payload.get(key)
    return value if isinstance(value, dict) else {}


def github_event(kind, delivery, signature, body, secret, seen_deliveries):
    """Authenticate raw bytes; the caller atomically claims and persists the delivery."""
    if not secret or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature or ""):
        return None
    expected = "sha256=" + hmac.digest(secret, body, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        return None
    if not re.fullmatch(r"[A-Za-z0-9-]{1,128}", delivery or "") or delivery in seen_deliveries:
        return None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(payload, dict) or _object(payload, "repository").get("full_name") != REPOSITORY:
        return None
    if kind not in {"pull_request", "push", "deployment_status", "release"}:
        return None
    return Event(kind, delivery, payload)


def _native_match(suffix, event, *, head="", base=""):
    patterns = dict(PROJECTS[suffix].filters)
    return (event in patterns["EVENT"].split(",")
            and re.fullmatch(patterns.get("HEAD_REF", ".*"), head)
            and re.fullmatch(patterns.get("BASE_REF", ".*"), base))


def _trusted_pr_start(pull):
    return Start("pr", pull.head, {"PR_NUMBER": str(pull.number), "EXPECTED_HEAD_SHA": pull.head}, pull.number)


def webhook_start(event, pull=None):
    """Compute the native routing/pin expectation or the supplemental start request."""
    if event is None:
        return None
    data = event.payload
    if event.kind == "push":
        ref = data.get("ref")
        if (data.get("deleted") is False and _sha(data.get("after")) and isinstance(ref, str)
                and _native_match("draft-release", "PUSH", head=ref)):
            return Start("draft-release", data["after"], {})
    if event.kind != "pull_request" or pull is None:
        return None
    if not _positive_id(data.get("number")) or data["number"] != pull.number:
        return None
    action = data.get("action")
    if not isinstance(action, str):
        return None
    if action == "edited" and pull.open and _sha(pull.head):
        changes = _object(_object(data, "changes"), "base")
        previous = _object(changes, "ref").get("from")
        announced = _object(_object(data, "pull_request"), "base")
        if (isinstance(previous, str) and previous.strip() and previous != pull.base
                and announced.get("ref") == pull.base
                and _object(announced, "repo").get("full_name") == REPOSITORY):
            return _trusted_pr_start(pull)
    if action in PR_ACTIONS and pull.open and _sha(pull.head):
        if action in LABEL_ACTIONS:
            return _trusted_pr_start(pull)
        native = {"opened": "PULL_REQUEST_CREATED", "synchronize": "PULL_REQUEST_UPDATED",
                  "reopened": "PULL_REQUEST_REOPENED"}
        if _native_match("pr", native[action]):
            return Start("pr", pull.head, {}, pull.number)
    if (action == "closed" and _object(data, "pull_request").get("merged") is True
            and not pull.open and _sha(pull.merge) and pull.head_repo == REPOSITORY
            and _native_match("publish", "PULL_REQUEST_MERGED", head=f"refs/heads/{pull.branch}",
                              base=f"refs/heads/{pull.base}")):
        return Start("publish", pull.merge, {})
    return None


def manual_start(suffix, overrides, source):
    """The operator supplies only business inputs; the trusted adapter resolves source."""
    if not _sha(source):
        return None
    if suffix in {"draft-release", "prepare-release"} and not overrides:
        return Start(suffix, source, {})
    patterns = {"publish": ("PR_NUMBER", re.compile(r"[1-9][0-9]*")),
                "publish-beta": ("BETA_VERSION", BETA_VERSION)}
    if suffix in patterns:
        key, pattern = patterns[suffix]
        value = overrides.get(key)
        if overrides.keys() == {key} and isinstance(value, str) and pattern.fullmatch(value):
            return Start(suffix, source, {key: value})
    return None


def beta_signal_key(event, repo, actor_id, seen_statuses):
    """Read the canonical beta journal; return an exact key for a durable atomic claim."""
    if event is None or event.kind != "deployment_status" or repo.config.full_name != REPOSITORY:
        return None
    announced_deployment = _object(event.payload, "deployment")
    announced_status = _object(event.payload, "deployment_status")
    deployment_id = announced_deployment.get("id")
    status_id = announced_status.get("id")
    sha = announced_deployment.get("sha")
    creators = [_object(record, "creator").get("id") for record in (announced_deployment, announced_status)]
    if (not _positive_id(deployment_id) or not _positive_id(status_id) or not _sha(sha)
            or not _positive_id(actor_id) or any(type(creator) is not int or creator != actor_id for creator in creators)
            or announced_deployment.get("ref") != sha or announced_deployment.get("environment") != "npm-beta"
            or announced_status.get("state") != "in_progress" or announced_status.get("description") != "beta:tracked"
            or announced_status.get("deployment_url") != f"https://api.github.com/repos/{REPOSITORY}/deployments/{deployment_id}"):
        return None
    key = (deployment_id, status_id)
    if key in seen_statuses:
        return None
    payload = announced_deployment.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (ValueError, RecursionError):
            return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("version")
    if (payload.get("package") != NPM_PACKAGE or payload.get("channel") != "beta"
            or not isinstance(version, str) or not BETA_VERSION.fullmatch(version)):
        return None
    deployment = find_deployment(repo, "beta", version, actor_id=actor_id)
    if deployment is None or deployment["id"] != deployment_id or deployment["sha"] != sha:
        return None
    checkpoints = history_records(repo, deployment_id, actor_id=actor_id)
    if not any(item.id == status_id and item.description == "beta:tracked" for item in checkpoints):
        return None
    delivery_state([item.description for item in checkpoints], "beta", allow_pending=True)
    return key


def is_release_signal(event):
    """A signal permits a current-state read, never a release start or policy verdict."""
    return (event is not None and event.kind == "release" and isinstance(event.payload.get("action"), str)
            and event.payload["action"] in RELEASE_ACTIONS
            and _positive_id(_object(event.payload, "release").get("id")))


def freeze_rechecks(previous, current, pulls):
    """Route a validated freeze transition using fresh open-PR snapshots."""
    if previous == current:
        return []
    return [_trusted_pr_start(pull) for pull in pulls
            if pull.open and pull.base == "develop" and _positive_id(pull.number) and _sha(pull.head)]


@dataclass(frozen=True)
class Evaluation:
    suffix: str
    source: str
    evaluation_id: str
    build_id: str | None
    reported_status: str = "queued"
    arn: str | None = None
    checkout: str | None = None
    tooling_digest: str | None = None
    pr_number: int | None = None


@dataclass(frozen=True)
class BuildProof:
    """Authenticated facts from the platform's protected execution boundary."""
    build_id: str
    checkout: str
    tooling_digest: str
    publication_source: str | None = None
    tested_base: str | None = None
    pr_number: int | None = None


@dataclass(frozen=True)
class BuildResult:
    evaluation_id: str
    build_id: str
    arn: str
    resolved_source: str | None  # CodeBuild source checkout metadata, never the publication pin
    state: str
    proof: BuildProof | None = None


@dataclass(frozen=True)
class CheckUpdate:
    name: str
    head_sha: str
    external_id: str
    status: str
    conclusion: str | None
    details_url: str | None = None


def pending_check(start, evaluation_id):
    """Build the initial check for an accepted and durably pinned request."""
    return CheckUpdate(start.context, start.source, evaluation_id, "queued", None)


def check_update(current, result):
    """Result for a release check. PR checks must go through aggregate_pr_check."""
    if current.suffix == "pr":
        return None
    return _build_update(current, result)


def _build_update(current, result, *, verified_pr_head=None, verified_pr_base=None, policy_passed=None):
    if (result is None or current.reported_status == "completed" or current.suffix not in PROJECTS
            or not _sha(current.source) or not current.evaluation_id
            or not current.build_id or result.evaluation_id != current.evaluation_id
            or result.build_id != current.build_id or not current.arn or result.arn != current.arn
            or not current.build_id.startswith(f"{NPM_PACKAGE}-{current.suffix}:")):
        return None
    if result.resolved_source is not None and result.resolved_source != current.checkout:
        return None
    conclusions = {"SUCCEEDED": "success", "FAILED": "failure", "FAULT": "failure",
                   "SOURCE_DOWNLOAD_FAILED": "failure", "STOPPED": "cancelled",
                   "CANCELLED": "cancelled", "TIMED_OUT": "timed_out"}
    if result.state in conclusions:
        status, conclusion = "completed", conclusions[result.state]
    elif result.state == "IN_PROGRESS":
        status, conclusion = "in_progress", None
    elif result.state == "QUEUED" and current.reported_status == "queued":
        status, conclusion = "queued", None
    else:
        return None
    if conclusion == "success":
        proof = result.proof
        if (proof is None or proof.build_id != current.build_id or not _sha(current.checkout)
                or result.resolved_source != current.checkout or proof.checkout != current.checkout
                or not re.fullmatch(r"[0-9a-f]{64}", current.tooling_digest or "")
                or proof.tooling_digest != current.tooling_digest):
            return None
        if current.suffix in {"publish", "publish-beta"} and proof.publication_source != current.source:
            return None
        if current.suffix == "pr":
            if (verified_pr_head != current.source or proof.checkout != current.source
                    or not _positive_id(current.pr_number) or proof.pr_number != current.pr_number
                    or not verified_pr_base or proof.tested_base != verified_pr_base):
                return None
            if policy_passed is not True:
                conclusion = "failure"
    try:
        details_url = build_log_url({"CODEBUILD_BUILD_ID": result.build_id, "CODEBUILD_BUILD_ARN": result.arn})
    except ReleaseError:
        return None
    return CheckUpdate(f"{NPM_PACKAGE}/{current.suffix}", current.source, current.evaluation_id,
                       status, conclusion, details_url)


@dataclass(frozen=True)
class PrEvaluation:
    current: Evaluation
    result: BuildResult | None
    policy_passed: bool | None


def accept_pr_start(start, head_generation, evaluations):
    """Under the head lock, invalidate this PR before dispatch; preserve other members."""
    if start.suffix != "pr" or not _positive_id(start.pr_number):
        raise ReleaseError("Expected a verified PR start to invalidate the head check.")
    remaining = dict(evaluations)
    remaining.pop(start.pr_number, None)
    return remaining, pending_check(start, head_generation)


def aggregate_pr_check(head, head_generation, pulls, evaluations, *, snapshot_complete):
    """Reduce all canonical open same-head PRs to the one app/context check for a SHA."""
    name = f"{NPM_PACKAGE}/pr"
    pending = CheckUpdate(name, head, head_generation, "queued", None)
    if snapshot_complete is not True or not _sha(head) or not head_generation:
        return pending
    relevant = [pull for pull in pulls if pull.open and pull.head == head]
    if (not relevant or not all(_positive_id(pull.number) for pull in relevant)
            or len({pull.number for pull in relevant}) != len(relevant)):
        return pending
    waiting = False
    last_log = None
    build_ids = set()
    for pull in relevant:
        member = evaluations.get(pull.number)
        if (member is None or member.current.pr_number != pull.number or member.current.source != head
                or member.current.suffix != "pr"):
            waiting = True
            continue
        # Recompute from evidence and fresh policy, even for a build reported in an older head generation.
        current = member.current
        update = _build_update(current, member.result, verified_pr_head=head,
                               verified_pr_base=pull.base, policy_passed=member.policy_passed)
        if update is None or update.conclusion is None:
            waiting = True
            if update is not None and update.status == "in_progress":
                pending = CheckUpdate(name, head, head_generation, "in_progress", None, update.details_url)
        elif update.conclusion != "success":
            return replace(update, external_id=head_generation)
        else:
            if current.build_id in build_ids:
                return pending
            build_ids.add(current.build_id)
            last_log = update.details_url
    return pending if waiting else CheckUpdate(name, head, head_generation, "completed", "success", last_log)


def promotion_receipt(channel, sha, tree, version, run_id, object_version, digest):
    """Serialize trusted controller facts after the worker stops and bytes are promoted."""
    versions = {"stable": STABLE_VERSION, "beta": BETA_VERSION}
    if (channel not in versions or not isinstance(version, str) or not versions[channel].fullmatch(version)
            or not _sha(sha) or not _sha(tree)
            or not all(isinstance(value, str) and re.fullmatch(r"[!-~]{1,256}", value)
                       for value in (run_id, object_version))
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ReleaseError("Expected verified release pins and immutable promotion metadata.")
    receipt = {"schema": 1, "producer": BETA_PRODUCER if channel == "beta" else PRODUCER,
               "repository": REPOSITORY, "source_sha": sha, "source_tree": tree, "version": version,
               "producer_run_id": run_id, "artifact_version_id": object_version, "sha256": digest}
    if channel == "beta":
        receipt["channel"] = "beta"
    return receipt
