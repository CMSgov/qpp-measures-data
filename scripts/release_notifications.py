"""Deliver release notifications using the trusted deployment journal."""

import json
import os
import re
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from release_deployment import build_log_url, find_deployment, history, journal_state, record
from release_validation import NPM_PACKAGE, ReleaseError, ReleaseRepository


_DISPATCH_URL = "https://api.github.com/repos/CMSgov/qpp-submissions-api/dispatches"
_BETA_URL = "https://www.npmjs.com/package/qpp-measures-data?activeTab=versions"
_WEBHOOK = re.compile(r"https://hooks\.slack(?:-gov)?\.com/services/[\w-]+/[\w-]+/[\w-]+", re.ASCII)
_DISPATCH_REJECTIONS = {400, 401, 403, 404, 422}
_SLACK_REJECTIONS = {
    400: {b"invalid_payload", b"user_not_found"},
    403: {b"action_prohibited"},
    404: {b"channel_not_found", b"no_service", b"no_team"},
    410: {b"channel_is_archived"},
}
_SLACK_STATUS_LINE = re.compile(rb"HTTP/1\.[01] [2-5][0-9]{2} [ -~]*\r\n")
_SLACK_HEADER_LINE = re.compile(rb"(?:[!#$%&'*+.^_`|~0-9A-Za-z-]+:[ -~]*)?\r\n")


def delivery_state(checkpoints, channel, *, allow_pending=False):
    """Validate the full timeline once the channel's prerequisite checkpoints exist."""
    state = journal_state(checkpoints, channel)
    if state in ("unstaged", "staged", "abandoned") or (channel == "beta" and state == "public:verified"):
        raise ReleaseError("Notifications require ordered public and channel-specific deployment checkpoints.")
    if not allow_pending and state.endswith(":started"):
        raise ReleaseError(f"{state} has no confirmed outcome; reconcile before continuing.")
    return state


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _SlackHeaderReader:
    """Check each wire line before stdlib status and header parsing can normalize it."""

    def __init__(self, stream):
        self.stream = stream
        self.pattern = _SLACK_STATUS_LINE

    def readline(self, limit):
        line = self.stream.readline(limit)
        if not self.pattern.fullmatch(line):
            raise HTTPException("Unsupported Slack response framing.")
        self.pattern = _SLACK_HEADER_LINE
        return line


class _SlackResponse(HTTPResponse):
    def begin(self):
        # The status pattern accepts only final responses, so the stdlib never
        # skips an interim response. Body reads still use the original stream.
        stream = self.fp
        self.fp = _SlackHeaderReader(stream)
        try:
            super().begin()
        finally:
            self.fp = stream


class _SlackHTTPSConnection(HTTPSConnection):
    response_class = _SlackResponse


class _SlackHTTPSHandler(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_SlackHTTPSConnection, req, context=self._context)


def _response_token(response):
    if response is None:
        return None
    # Inspect the original headers: HTTPResponse.length can hide duplicates or
    # conflate missing/invalid lengths with transfer-encoded bodies.
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    if (headers.defects or "Transfer-Encoding" in headers or len(lengths) != 1
            or not re.fullmatch(r"[1-9][0-9]?", lengths[0])):
        return None
    length = int(lengths[0])
    if length >= 64:
        return None
    body = response.read(length)
    if len(body) == length:
        return body
    return None


def _accepted(effect, request):
    """Return False only for an explicit refusal; an unexpected response is uncertain."""
    try:
        try:
            handlers = [_NoRedirect()]
            if effect == "slack":
                handlers.append(_SlackHTTPSHandler())
            with build_opener(*handlers).open(request, timeout=30) as response:
                if effect == "dispatch" and response.status == 204:
                    return True
                if effect == "slack" and response.status == 200 and _response_token(response) == b"ok":
                    return True
        except HTTPError as error:
            with error:
                if effect == "dispatch" and error.code in _DISPATCH_REJECTIONS:
                    return False
                if effect == "slack" and error.code in _SLACK_REJECTIONS:
                    if _response_token(error.fp) in _SLACK_REJECTIONS[error.code]:
                        return False
    except (OSError, HTTPException, ValueError):
        # The URL on a transport error can contain the Slack credential.
        pass
    raise ReleaseError(f"{effect} delivery is uncertain; reconcile with the recipient before retrying.") from None


def _post(url, body, headers=None):
    return Request(url, method="POST", data=json.dumps(body).encode(),
                   headers={"Content-Type": "application/json", **(headers or {})})


def notify(repo: ReleaseRepository, deployment_id: int, channel: str, version: str,
           release_url: str | None, *, log_url: str | None = None) -> None:
    """Resume downstream delivery after the caller verifies publication and any backfill/tracking."""
    deployment = find_deployment(repo, channel, version)
    if deployment is None or type(deployment_id) is not int or deployment["id"] != deployment_id:
        raise ReleaseError("Notifications require the trusted deployment for this channel and version.")
    if channel == "stable":
        tag = f"v{version}"
        ref = f"refs/tags/{tag}"
        if release_url != f"https://github.com/{repo.config.full_name}/releases/tag/{tag}":
            raise ReleaseError("Notifications require the exact finalized GitHub release URL.")
        message = f"`{NPM_PACKAGE}` has been updated to version <{release_url}|{tag}>"
    else:
        ref, tag, release_url = "refs/heads/develop", "beta", _BETA_URL
        message = f"`{NPM_PACKAGE}` has a new beta version available for testing: {version}"

    checkpoints = history(repo, deployment_id)
    state = delivery_state(checkpoints, channel)
    if state == "complete":
        return
    if log_url is None:
        log_url = build_log_url(os.environ)

    def require_unchanged():
        if history(repo, deployment_id) != checkpoints:
            raise ReleaseError("Notification history changed; reconcile before continuing.")

    def append(description):
        require_unchanged()
        record(repo, deployment_id, description, log_url)
        checkpoints.append(description)

    def deliver(effect, request):
        append(f"{effect}:started")
        require_unchanged()
        if _accepted(effect, request):
            append(f"{effect}:confirmed")
        else:
            append(f"{effect}:rejected")
            raise ReleaseError(f"{effect} delivery was rejected; correct the recipient configuration and retry.")

    if state != "slack:confirmed":
        webhook = os.environ.get("SLACK_WEBHOOK_URL", "")
        if not _WEBHOOK.fullmatch(webhook):
            raise ReleaseError("SLACK_WEBHOOK_URL must be a Slack incoming webhook URL.")
        if state in ("public:verified", "beta:tracked", "dispatch:rejected"):
            deliver("dispatch", _post(_DISPATCH_URL, {
                "event_type": "lib-update-event",
                "client_payload": {"ref": ref, "private_package": f"@CMSGov/{NPM_PACKAGE}",
                                   "public_package": NPM_PACKAGE, "tag_name": tag, "html_url": release_url},
            }, {"Authorization": f"Bearer {repo.token}", "Accept": "application/vnd.github+json"}))
        deliver("slack", _post(webhook, {
            "channel": "p-qppsf-api", "username": "releaseNotify",
            "attachments": [{"title": f"New {NPM_PACKAGE} release", "text": message, "mrkdwn_in": ["text"]}],
        }))
    append("complete")
