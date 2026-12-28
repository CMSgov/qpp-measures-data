"""Persist release identity and progress in GitHub Deployments."""

import json
import os
import re
import sys
from dataclasses import dataclass
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

from release_validation import BETA_VERSION, NPM_PACKAGE, SHA, STABLE_VERSION, ReleaseError, ReleaseRepository


_ENVIRONMENTS = {"stable": "npm-stable", "beta": "npm-beta"}
_DESCRIPTIONS = {
    "stage:started", "stage:rejected", "stage:linked", "public:verified", "beta:tracked",
    "dispatch:started", "dispatch:confirmed", "dispatch:rejected", "slack:started",
    "slack:confirmed", "slack:rejected", "complete", "abandoned",
}
_DELIVERY_TRANSITIONS = {
    "dispatch:started": {"dispatch:rejected", "dispatch:confirmed"},
    "dispatch:rejected": {"dispatch:started"},
    "dispatch:confirmed": {"slack:started"},
    "slack:started": {"slack:rejected", "slack:confirmed"},
    "slack:rejected": {"slack:started"},
    "slack:confirmed": {"complete"},
    "complete": set(),
}
_STAGE_PREFIX = "stage:"
_RESERVED_STAGE_IDS = {"started", "rejected", "linked"}
_STAGE_ID = re.compile(r"[A-Za-z0-9_-]+")
_MAX_DESCRIPTION = 140
_REQUEST_ERRORS = (OSError, HTTPException, ValueError)


def build_log_url(environ):
    arn = environ.get("CODEBUILD_BUILD_ARN", "")
    build_id = environ.get("CODEBUILD_BUILD_ID", "")
    match = re.fullmatch(r"arn:aws:codebuild:([a-z0-9-]+):([0-9]{12}):build/([A-Za-z0-9_-]+):([A-Za-z0-9-]+)", arn)
    if not match or build_id != f"{match[3]}:{match[4]}":
        raise ReleaseError("Expected matching CodeBuild build ID and ARN for the deployment log link.")
    region, account, project, _ = match.groups()
    return (f"https://{region}.console.aws.amazon.com/codesuite/codebuild/{account}/projects/{project}"
            f"/build/{quote(build_id, safe='')}/?region={region}")


def _positive_id(value: object) -> bool:
    return type(value) is int and value > 0


def _actor_id() -> int:
    value = os.environ.get("RELEASE_DEPLOYMENT_ACTOR_ID", "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ReleaseError("RELEASE_DEPLOYMENT_ACTOR_ID must be the numeric GitHub ID of the release writer.")
    return int(value)


def _validate_version(channel: str, version: str) -> None:
    pattern = {"stable": STABLE_VERSION, "beta": BETA_VERSION}.get(channel)
    if pattern is None or not isinstance(version, str) or not pattern.fullmatch(version):
        raise ReleaseError("Expected a stable or beta channel with a matching bare version.")


def _trusted(record: dict, actor_id: int) -> bool:
    creator = record.get("creator")
    return isinstance(creator, dict) and _positive_id(creator.get("id")) and creator["id"] == actor_id


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _valid_pr_number(channel: str, number: object) -> bool:
    return _positive_id(number) if channel == "stable" else number is None


def _payload(deployment: dict) -> dict:
    payload = deployment.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError as error:
            raise ReleaseError("GitHub deployment payload is invalid JSON.") from error
    if not isinstance(payload, dict) or not _nonempty(payload.get("version")):
        raise ReleaseError("GitHub deployment has no usable version payload.")
    return payload


def _validate_deployment(deployment: dict, payload: dict, channel: str, actor_id: int) -> dict:
    if not _trusted(deployment, actor_id):
        raise ReleaseError("GitHub deployment was not created by the trusted release actor.")
    sha = deployment.get("sha")
    if (payload.get("package") != NPM_PACKAGE or payload.get("channel") != channel
            or not _nonempty(payload.get("build_id")) or "pr_number" not in payload
            or not _valid_pr_number(channel, payload["pr_number"])
            or not _valid_sha(sha) or deployment.get("ref") != sha):
        raise ReleaseError("GitHub deployment has invalid package, channel, build, PR or immutable SHA metadata.")
    return {**deployment, "payload": payload}


def _records(repo: ReleaseRepository, path: str, **filters):
    seen = set()
    try:
        for item in repo.paginate(path, **filters):
            item_id = item.get("id")
            if not _positive_id(item_id) or item_id in seen:
                raise ReleaseError(f"GitHub returned a missing, invalid or duplicate ID for {path}.")
            seen.add(item_id)
            yield item
    except ReleaseError:
        raise
    except _REQUEST_ERRORS as error:
        raise ReleaseError(f"Unable to read the full GitHub history for {path}.") from error


def _channel_records(repo, channel, version, actor_id):
    _validate_version(channel, version)
    if not _positive_id(actor_id):
        raise ReleaseError("Expected the configured numeric release actor ID.")
    environment = _ENVIRONMENTS[channel]
    records = []
    for deployment in _records(repo, "deployments", environment=environment):
        if deployment.get("environment") != environment:
            raise ReleaseError("GitHub returned a deployment outside the requested environment.")
        records.append((deployment, _payload(deployment)))
    return records


def _matching_deployment(records, channel, version, actor_id):
    matches = [(deployment, payload) for deployment, payload in records if payload["version"] == version]
    if len(matches) > 1:
        raise ReleaseError(f"Multiple GitHub deployments match {channel} version {version}.")
    return _validate_deployment(*matches[0], channel, actor_id) if matches else None


def find_deployment(repo: ReleaseRepository, channel: str, version: str, *, actor_id=None) -> dict | None:
    """Return the one trusted deployment; the beta SHA is the original snapshot."""
    actor_id = _actor_id() if actor_id is None else actor_id
    return _matching_deployment(_channel_records(repo, channel, version, actor_id), channel, version, actor_id)


def _require_terminal_releases(repo, records, channel, version, actor_id):
    seen = set()
    for deployment, payload in records:
        other = payload["version"]
        _validate_version(channel, other)
        _validate_deployment(deployment, payload, channel, actor_id)
        if other in seen:
            raise ReleaseError(f"Multiple GitHub deployments match {channel} version {other}.")
        seen.add(other)
        if other == version:
            continue
        try:
            state = journal_state(history(repo, deployment["id"]), channel)
        except ReleaseError as error:
            raise ReleaseError(f"Cannot continue {channel} {version} until {other} is reconciled: {error}") from error
        if state == "complete" or (state == "abandoned" and repo.npm_version(other) is None):
            continue
        raise ReleaseError(f"Cannot continue {channel} {version}: {other} is incomplete; retry or reconcile it first.")


def require_channel_available(repo: ReleaseRepository, channel: str, version: str) -> None:
    """Read the same channel before preparation or staging; no cross-service lock is implied."""
    actor_id = _actor_id()
    _require_terminal_releases(repo, _channel_records(repo, channel, version, actor_id), channel, version, actor_id)


def begin_deployment(repo: ReleaseRepository, channel: str, version: str, sha: str,
                     build_id: str, pr_number: int | None) -> dict:
    """Reuse or create a deployment in a serialized publisher. Never retry a POST here."""
    if not _valid_sha(sha) or not _nonempty(build_id) or not _valid_pr_number(channel, pr_number):
        raise ReleaseError("Expected an immutable deployment SHA, build ID and channel-appropriate PR number.")
    actor_id = _actor_id()
    records = _channel_records(repo, channel, version, actor_id)
    existing = _matching_deployment(records, channel, version, actor_id)
    if existing is not None:
        if existing["sha"] != sha or existing["payload"]["pr_number"] != pr_number:
            raise ReleaseError("Existing GitHub deployment has a different SHA or PR number.")
        return existing
    _require_terminal_releases(repo, records, channel, version, actor_id)

    payload = {"package": NPM_PACKAGE, "channel": channel, "version": version,
               "build_id": build_id, "pr_number": pr_number}
    environment = _ENVIRONMENTS[channel]
    result = None
    try:
        result = repo.request("deployments", "POST", {
            "ref": sha, "environment": environment, "auto_merge": False,
            "production_environment": channel == "stable", "payload": payload,
        })
        if not isinstance(result, dict) or not _positive_id(result.get("id")):
            raise ReleaseError("GitHub did not return a deployment ID.")
        if result.get("environment") != environment:
            raise ReleaseError("GitHub did not return the expected deployment environment.")
        created = _validate_deployment(result, _payload(result), channel, _actor_id())
        if created["sha"] != sha or created["payload"] != payload:
            raise ReleaseError("GitHub did not return the expected deployment SHA and payload.")
        return created
    except HTTPError as error:
        if 400 <= error.code < 500 and error.code not in (408, 429):
            raise ReleaseError(f"GitHub refused the deployment (HTTP {error.code}); check required contexts and access.") from error
        uncertain = error
    except _REQUEST_ERRORS as error:
        uncertain = error

    recovered = find_deployment(repo, channel, version)
    if recovered is None or recovered["sha"] != sha or recovered["payload"] != payload:
        raise ReleaseError("GitHub deployment creation is uncertain; reconcile before retrying.") from uncertain
    # A partial response may still identify a different record; do not adopt it.
    if isinstance(result, dict):
        for field in ("id", "environment", "sha", "ref"):
            if field in result and result[field] != recovered[field]:
                raise ReleaseError(f"GitHub deployment creation returned a conflicting {field}; reconcile before retrying.") from uncertain
        if "creator" in result and not _trusted(result, _actor_id()):
            raise ReleaseError("GitHub deployment creation returned a conflicting creator; reconcile before retrying.") from uncertain
        if "payload" in result and _payload(result) != payload:
            raise ReleaseError("GitHub deployment creation returned a conflicting payload; reconcile before retrying.") from uncertain
    return recovered


def _status_path(deployment_id: int) -> str:
    if not _positive_id(deployment_id):
        raise ReleaseError("Expected a positive GitHub deployment ID.")
    return f"deployments/{deployment_id}/statuses"


def _valid_description(description: object) -> bool:
    return isinstance(description, str) and len(description) <= _MAX_DESCRIPTION and (
        description in _DESCRIPTIONS or (
            description.startswith(_STAGE_PREFIX) and _STAGE_ID.fullmatch(description.removeprefix(_STAGE_PREFIX))
        )
    )


def _valid_log_url(value: object) -> bool:
    if not isinstance(value, str) or any(character.isspace() for character in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def _state(description: str) -> str:
    return {"complete": "success", "abandoned": "failure"}.get(description, "in_progress")


def _deployment_url(repo, deployment_id):
    return f"https://api.github.com/repos/{repo.config.full_name}/deployments/{deployment_id}"


def _validate_status(status: dict, actor_id: int, deployment_url: str) -> str:
    if status.get("deployment_url") != deployment_url:
        raise ReleaseError("GitHub deployment status belongs to a different or unknown deployment.")
    description = status.get("description")
    if (not _trusted(status, actor_id) or not _valid_description(description)
            or status.get("state") != _state(description) or not _valid_log_url(status.get("log_url"))):
        raise ReleaseError("GitHub deployment status has invalid progress metadata or an untrusted actor.")
    return description


@dataclass(frozen=True)
class Checkpoint:
    id: int
    description: str


def history_records(repo: ReleaseRepository, deployment_id: int, *, actor_id=None) -> list[Checkpoint]:
    """Read the entire authoritative history, validate it and retain checkpoint IDs."""
    actor_id = _actor_id() if actor_id is None else actor_id
    if not _positive_id(actor_id):
        raise ReleaseError("Expected the configured numeric release actor ID.")
    statuses = sorted(_records(repo, _status_path(deployment_id)), key=lambda item: item["id"])
    url = _deployment_url(repo, deployment_id)
    return [Checkpoint(status["id"], _validate_status(status, actor_id, url)) for status in statuses]


def history(repo: ReleaseRepository, deployment_id: int) -> list[str]:
    """Return every trusted checkpoint description in chronological order (oldest first)."""
    return [checkpoint.description for checkpoint in history_records(repo, deployment_id)]


def staging_allowed(checkpoints: list[str]) -> bool:
    """Validate the full timeline and allow staging only with no unresolved or confirmed attempt."""
    pending = False
    confirmed = False
    for description in checkpoints:
        if not _valid_description(description):
            raise ReleaseError("Invalid staging checkpoint; reconcile before staging.")
        if confirmed:
            if description.startswith(_STAGE_PREFIX):
                raise ReleaseError("Staging checkpoint after confirmation; reconcile before continuing.")
        elif description == "stage:started" and not pending:
            pending = True
        elif pending and description.startswith(_STAGE_PREFIX) and description != "stage:started":
            pending = False
            confirmed = description != "stage:rejected"
        else:
            raise ReleaseError("Inconsistent staging history; reconcile before staging.")
    if pending:
        raise ReleaseError("Staging was started without a confirmed result; reconcile before staging again.")
    return not confirmed


def journal_state(checkpoints: list[str], channel: str) -> str:
    """Validate the full ordered channel journal, including unreconciled delivery intents."""
    stage_end = next((index for index, item in enumerate(checkpoints) if not item.startswith(_STAGE_PREFIX)),
                     len(checkpoints))
    can_stage = staging_allowed(checkpoints[:stage_end])
    progress = checkpoints[stage_end:]
    if not progress:
        return "unstaged" if can_stage else "staged"
    if can_stage and progress == ["abandoned"]:
        return "abandoned"
    state = "unstaged" if can_stage else "staged"
    transitions = {
        **_DELIVERY_TRANSITIONS,
        "unstaged": set(),
        "staged": {"public:verified"},
        "public:verified": {"beta:tracked"} if channel == "beta" else {"dispatch:started"},
        "beta:tracked": {"dispatch:started"},
    }
    for checkpoint in progress:
        if checkpoint not in transitions[state]:
            raise ReleaseError("Invalid ordered release journal; reconcile before continuing.")
        state = checkpoint
    return state


def record(repo: ReleaseRepository, deployment_id: int, description: str, log_url: str) -> None:
    """Append a checkpoint. An uncertain acknowledgment always stops the caller."""
    path = _status_path(deployment_id)
    actor_id = _actor_id()
    if not _valid_description(description) or not _valid_log_url(log_url):
        raise ReleaseError("Expected a valid release checkpoint and HTTPS build log URL.")
    try:
        result = repo.request(path, "POST", {
            "state": _state(description), "description": description,
            "auto_inactive": False, "log_url": log_url,
        })
        if (not isinstance(result, dict) or not _positive_id(result.get("id"))
                or _validate_status(result, actor_id, _deployment_url(repo, deployment_id)) != description
                or result["log_url"] != log_url):
            raise ReleaseError("GitHub did not acknowledge the exact deployment status.")
    except _REQUEST_ERRORS as error:
        raise ReleaseError(f"GitHub deployment status write for {description} is uncertain; reconcile before continuing.") from error


def record_stage_id(repo: ReleaseRepository, deployment_id: int, stage_id: str, log_url: str) -> None:
    """Record a stage ID; link to the full value in the build log if it will not fit."""
    if not isinstance(stage_id, str) or not _STAGE_ID.fullmatch(stage_id) or stage_id in _RESERVED_STAGE_IDS:
        raise ReleaseError("Invalid or reserved npm stage ID; reconcile before continuing.")
    description = f"{_STAGE_PREFIX}{stage_id}"
    if len(description) > _MAX_DESCRIPTION:
        print(f"npm stage ID: {stage_id}", file=sys.stderr, flush=True)
        description = "stage:linked"
    record(repo, deployment_id, description, log_url)
