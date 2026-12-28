import json
from http.client import HTTPSConnection, HTTPResponse
from io import BytesIO
from ssl import CERT_REQUIRED
from traceback import format_exception
from urllib.error import HTTPError, URLError
from urllib.request import OpenerDirector

import pytest

from release_config import load
from release_validation import ReleaseError, ReleaseRepository


RELEASE_URL = "https://github.com/CMSgov/qpp-measures-data/releases/tag/v12.1.0"
WEBHOOK = "https://hooks.slack.com/services/test/test/test"
OPEN = OpenerDirector.open
PUBLIC = ["stage:started", "stage:stage-id", "public:verified"]
DISPATCHED = ["dispatch:started", "dispatch:confirmed"]
SLACKED = ["slack:started", "slack:confirmed"]


class Response(BytesIO):
    def __init__(self, status, body=b""):
        super().__init__(body)
        self.status = status


class Journal:
    def __init__(self):
        self.repo = ReleaseRepository("github-test-token", load({}))
        self.channel, self.version, self.url = "stable", "12.1.0", RELEASE_URL
        self.statuses = [self.status(index, description) for index, description in enumerate(PUBLIC, 1)]
        self.events = []
        self.outcomes = {}
        self.interrupt = None
        self.foreign = False
        self.on_read = lambda: None

    @staticmethod
    def status(index, description):
        return {"id": index, "creator": {"id": 222}, "description": description,
                "state": "success" if description == "complete" else "in_progress",
                "deployment_url": "https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/19",
                "log_url": "https://example.test/build/123"}

    def append(self, *descriptions):
        for description in descriptions:
            self.statuses.append(self.status(len(self.statuses) + 1, description))

    def github(self, request, timeout):
        path = request.selector
        if path.startswith("/repos/CMSgov/qpp-measures-data/deployments?"):
            sha = "a" * 40
            return Response(200, json.dumps([{
                "id": 19, "creator": {"id": 999 if self.foreign else 222}, "sha": sha, "ref": sha,
                "environment": f"npm-{self.channel}", "payload": {"package": "qpp-measures-data",
                    "channel": self.channel, "version": self.version, "build_id": "publisher:uuid",
                    "pr_number": 7 if self.channel == "stable" else None},
            }]).encode())
        assert path.split("?", 1)[0] == "/repos/CMSgov/qpp-measures-data/deployments/19/statuses"
        if request.method == "GET":
            self.on_read()
            return Response(200, json.dumps(list(reversed(self.statuses))).encode())
        body = json.loads(request.data)
        description = body["description"]
        self.events.append(description)
        assert body["auto_inactive"] is False
        assert body["log_url"].endswith("/publisher%3Auuid/?region=us-east-1")
        if self.interrupt == description:
            raise TimeoutError
        result = {**self.status(len(self.statuses) + 1, description), **body}
        self.statuses.append(result)
        return Response(201, json.dumps(result).encode())

    def send(self, request, timeout):
        assert request.method == "POST" and timeout > 0
        assert request.get_header("Content-type") == "application/json"
        effect = "slack" if request.full_url == WEBHOOK else "dispatch"
        self.events.append((request.full_url, request.get_header("Authorization"), json.loads(request.data)))
        result = self.outcomes.pop(effect, None)
        if isinstance(result, Exception):
            raise result
        return result or (slack_response(200, b"ok") if effect == "slack" else Response(204))

    def notify(self, deployment_id=19):
        from release_notifications import notify

        return notify(self.repo, deployment_id, self.channel, self.version, self.url)

    def beta(self):
        self.channel, self.version, self.url = "beta", "12.1.0-beta.2", None


@pytest.fixture
def journal(monkeypatch):
    journal = Journal()
    monkeypatch.setenv("RELEASE_DEPLOYMENT_ACTOR_ID", "222")
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "publisher:uuid")
    monkeypatch.setenv("CODEBUILD_BUILD_ARN", "arn:aws:codebuild:us-east-1:123456789012:build/publisher:uuid")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setattr("release_validation.urlopen", journal.github)
    monkeypatch.setattr("urllib.request.OpenerDirector.open", lambda _, request, timeout: journal.send(request, timeout))
    return journal


def test_stable_payload(journal):
    assert_delivery(journal, "refs/tags/v12.1.0", "v12.1.0", RELEASE_URL,
                    "`qpp-measures-data` has been updated to version "
                    "<https://github.com/CMSgov/qpp-measures-data/releases/tag/v12.1.0|v12.1.0>")


def test_beta_payload(journal):
    journal.beta()
    journal.append("beta:tracked")
    assert_delivery(journal, "refs/heads/develop", "beta",
                    "https://www.npmjs.com/package/qpp-measures-data?activeTab=versions",
                    "`qpp-measures-data` has a new beta version available for testing: 12.1.0-beta.2")


def assert_delivery(journal, ref, tag, url, message):
    journal.notify()
    journal.notify()
    assert journal.events == [
        "dispatch:started",
        ("https://api.github.com/repos/CMSgov/qpp-submissions-api/dispatches", "Bearer github-test-token", {
            "event_type": "lib-update-event", "client_payload": {"ref": ref,
                "private_package": "@CMSGov/qpp-measures-data", "public_package": "qpp-measures-data",
                "tag_name": tag, "html_url": url},
        }),
        "dispatch:confirmed", "slack:started",
        (WEBHOOK, None, {"channel": "p-qppsf-api", "username": "releaseNotify", "attachments": [{
            "title": "New qpp-measures-data release", "text": message, "mrkdwn_in": ["text"],
        }]}),
        "slack:confirmed", "complete",
    ]
    assert journal.statuses[-1]["state"] == "success"


def test_no_staging_notification(journal):
    journal.statuses.pop()
    with pytest.raises(ReleaseError):
        journal.notify()
    assert journal.events == []


@pytest.mark.parametrize("suffix", [
    ["public:verified"], ["beta:tracked"], ["complete"], ["slack:started"], ["dispatch:confirmed"],
    ["dispatch:started", "dispatch:started"], DISPATCHED + ["dispatch:rejected"],
    DISPATCHED + ["complete"], DISPATCHED + SLACKED + ["complete", "complete"],
    DISPATCHED + SLACKED + ["complete", "slack:started"], ["stage:second-id"],
])
def test_malformed_timeline_does_not_send(journal, suffix):
    journal.append(*suffix)
    with pytest.raises(ReleaseError):
        journal.notify()
    assert journal.events == []


@pytest.mark.parametrize("case", ["missing-stage", "pending-stage", "rejected-stage", "beta-not-tracked",
                                  "beta-tracked-too-late", "foreign-actor", "foreign-deployment", "wrong-id",
                                  "wrong-release-url"])
def test_unverified_release_does_not_send(journal, case):
    deployment_id = 19
    if case == "missing-stage":
        journal.statuses = journal.statuses[2:]
    elif case == "pending-stage":
        journal.statuses = journal.statuses[:1]
    elif case == "rejected-stage":
        journal.statuses[1]["description"] = "stage:rejected"
    elif case.startswith("beta-"):
        journal.beta()
        if case == "beta-tracked-too-late":
            journal.append(*DISPATCHED, "beta:tracked")
    elif case == "foreign-actor":
        journal.statuses[1]["creator"] = {"id": 999}
    elif case == "foreign-deployment":
        journal.foreign = True
    elif case == "wrong-id":
        deployment_id = 20
    else:
        journal.url += "?other"
    with pytest.raises(ReleaseError):
        journal.notify(deployment_id)
    assert journal.events == []


def refusal(code, body=b""):
    return slack_response(code, body)


def slack_response(status, body, framing=None):
    if framing is None:
        framing = f"Content-Length: {len(body)}\r\n".encode()
    wire = f"HTTP/1.1 {status} Test\r\n".encode() + framing + b"\r\n" + body

    class Socket:
        def makefile(self, mode):
            return BytesIO(wire)

    response = HTTPResponse(Socket())
    response.begin()
    if status < 400:
        return response
    return HTTPError(WEBHOOK, status, "Test rejection", response.headers, response)


def test_dispatch_success_slack_fails(journal):
    journal.outcomes["slack"] = refusal(400, b"invalid_payload")
    with pytest.raises(ReleaseError, match="rejected"):
        journal.notify()
    assert journal.events[-1] == "slack:rejected"
    assert "complete" not in journal.events
    journal.notify()
    assert [effect for effect in journal.events if isinstance(effect, str)] == [
        *DISPATCHED, "slack:started", "slack:rejected", *SLACKED, "complete",
    ]
    assert [event[0] for event in journal.events if isinstance(event, tuple)] == [
        "https://api.github.com/repos/CMSgov/qpp-submissions-api/dispatches", WEBHOOK, WEBHOOK,
    ]


def test_dispatch_rejection_allows_retry_without_slack_before_204(journal):
    journal.outcomes["dispatch"] = refusal(422)
    with pytest.raises(ReleaseError, match="rejected"):
        journal.notify()
    assert journal.events[-1] == "dispatch:rejected"
    assert "slack:started" not in journal.events
    journal.notify()
    assert journal.events[-1] == "complete"


@pytest.mark.parametrize("effect", ["dispatch", "slack"])
def test_interrupted_confirmation(journal, effect):
    journal.interrupt = f"{effect}:confirmed"
    with pytest.raises(ReleaseError, match="uncertain"):
        journal.notify()
    seen = journal.events.copy()
    journal.interrupt = None
    with pytest.raises(ReleaseError, match="reconcile"):
        journal.notify()
    assert journal.events == seen
    journal.append(f"{effect}:confirmed")  # trusted operator verified delivery
    journal.notify()
    assert journal.events[-1] == "complete"
    assert len([event for event in journal.events if isinstance(event, tuple)]) == 2


@pytest.mark.parametrize("effect, outcome", [
    ("dispatch", TimeoutError()), ("dispatch", URLError("unavailable")), ("dispatch", refusal(408)),
    ("dispatch", refusal(429)), ("dispatch", refusal(503)), ("dispatch", Response(200, b"null")),
    ("slack", TimeoutError()), ("slack", refusal(503)), ("slack", refusal(400, b"unexpected")),
    ("slack", slack_response(200, b"not ok")), ("slack", slack_response(201, b"ok")),
    ("slack", slack_response(200, b"ok" + b" " * 128 + b"error")),
    ("slack", refusal(400, b"invalid_payload" + b" " * 128 + b"error")),
    ("slack", slack_response(200, b"ok", b"Content-Length: 4\r\n")),
])
def test_uncertain_response_blocks_replay(journal, effect, outcome):
    journal.outcomes[effect] = outcome
    with pytest.raises(ReleaseError, match="uncertain"):
        journal.notify()
    seen = journal.events.copy()
    assert f"{effect}:rejected" not in seen and "complete" not in seen
    with pytest.raises(ReleaseError, match="reconcile"):
        journal.notify()
    assert journal.events == seen
    journal.append(f"{effect}:rejected")  # trusted operator verified non-delivery
    journal.notify()
    assert journal.events[-1] == "complete"


@pytest.mark.parametrize("status, token", [(200, b"ok"), (400, b"invalid_payload")], ids=["success", "refusal"])
@pytest.mark.parametrize("case", [
    "absent", "invalid", "duplicate", "conflicting", "combined", "noncanonical", "malformed-header",
    "chunked", "truncated-chunked", "transfer-encoding-with-length", "short-body", "padded-token",
])
def test_slack_requires_unambiguous_http_framing(journal, status, token, case):
    length = f"Content-Length: {len(token)}\r\n".encode()
    longer = f"Content-Length: {len(token) + 1}\r\n".encode()
    chunked = b"Transfer-Encoding: chunked\r\n"
    chunk = f"{len(token):x}\r\n".encode() + token + b"\r\n"
    framing, body = {
        "absent": (b"", token),
        "invalid": (b"Content-Length: invalid\r\n", token),
        "duplicate": (length + length, token),
        "conflicting": (length + longer, token),
        "combined": (length.rstrip() + f", {len(token)}\r\n".encode(), token),
        "noncanonical": (f"Content-Length: 0{len(token)}\r\n".encode(), token),
        "malformed-header": (length + b"Malformed Header\r\n", token),
        "chunked": (chunked, chunk + b"0\r\n\r\n"),
        "truncated-chunked": (chunked, chunk + b"0\r\n"),
        "transfer-encoding-with-length": (length + b"Transfer-Encoding: identity\r\n", token),
        "short-body": (longer, token),
        "padded-token": (longer, token + b" "),
    }[case]
    journal.outcomes["slack"] = slack_response(status, body, framing)
    with pytest.raises(ReleaseError, match="slack delivery is uncertain"):
        journal.notify()
    assert journal.statuses[-1]["description"] == "slack:started"
    seen = journal.events.copy()
    with pytest.raises(ReleaseError, match="reconcile"):
        journal.notify()
    assert journal.events == seen


def test_slack_transport_details_are_not_disclosed(journal):
    journal.outcomes["slack"] = URLError(f"unavailable: {WEBHOOK}")
    with pytest.raises(ReleaseError, match="slack delivery is uncertain") as error:
        journal.notify()
    assert WEBHOOK not in "".join(format_exception(error.value))
    assert journal.statuses[-1]["description"] == "slack:started"


@pytest.fixture
def slack_wire(journal, monkeypatch):
    def configure(wire, *, via_proxy=False):
        writes = []
        proxy = {"https": "http://proxy.example.test:8080"} if via_proxy else {}
        monkeypatch.setattr("urllib.request.getproxies", lambda: proxy)
        monkeypatch.setattr("urllib.request.proxy_bypass", lambda _: False)

        class Socket:
            def sendall(self, data):
                writes.append(data)

            def makefile(self, mode):
                return BytesIO(wire)

            def close(self):
                pass

        def connect(connection):
            assert connection._context.verify_mode == CERT_REQUIRED
            assert connection._context.check_hostname
            if via_proxy:
                assert connection.host == "proxy.example.test"
                assert connection._tunnel_host == "hooks.slack.com"
            else:
                assert connection.host == "hooks.slack.com"
            connection.sock = Socket()

        def open_request(opener, request, timeout):
            if request.full_url.startswith("https://api.github.com/"):
                return journal.send(request, timeout)
            return OPEN(opener, request, timeout=timeout)

        monkeypatch.setattr(HTTPSConnection, "connect", connect)
        monkeypatch.setattr(OpenerDirector, "open", open_request)
        return writes

    return configure


@pytest.mark.parametrize("status, token", [(200, b"ok"), (400, b"invalid_payload")], ids=["success", "refusal"])
@pytest.mark.parametrize("case", [
    "lf-status", "lf-header", "lf-terminator", "embedded-cr", "folded", "control", "malformed-name",
    "unterminated-headers", "interim-response", "bad-status-spacing",
])
def test_slack_rejects_malformed_raw_response(journal, slack_wire, status, token, case):
    status_line = f"HTTP/1.1 {status} Test\r\n".encode()
    length = f"Content-Length: {len(token)}\r\n".encode()
    wire = {
        "lf-status": status_line.rstrip() + b"\n" + length + b"\r\n" + token,
        "lf-header": status_line + length.rstrip() + b"\n\r\n" + token,
        "lf-terminator": status_line + length + b"\n" + token,
        "embedded-cr": status_line + b"X-Test: first\rsecond\r\n" + length + b"\r\n" + token,
        "folded": status_line + b"X-Test: first\r\n second\r\n" + length + b"\r\n" + token,
        "control": status_line + b"X-Test: value\x00\r\n" + length + b"\r\n" + token,
        "malformed-name": status_line + b"X-Test : value\r\n" + length + b"\r\n" + token,
        "unterminated-headers": status_line + length,
        "interim-response": b"HTTP/1.1 100 Continue\r\n\r\n" + status_line + length + b"\r\n" + token,
        "bad-status-spacing": status_line.replace(b"1.1 ", b"1.1  ") + length + b"\r\n" + token,
    }[case]
    writes = slack_wire(wire)
    with pytest.raises(ReleaseError, match="slack delivery is uncertain") as error:
        journal.notify()
    assert WEBHOOK not in "".join(format_exception(error.value))
    assert journal.statuses[-1]["description"] == "slack:started"
    assert sum(write.startswith(b"POST ") for write in writes) == 1
    with pytest.raises(ReleaseError, match="reconcile"):
        journal.notify()
    assert sum(write.startswith(b"POST ") for write in writes) == 1


@pytest.mark.parametrize("status, token", [(200, b"ok"), (400, b"invalid_payload")], ids=["success", "refusal"])
def test_slack_accepts_canonical_raw_response(journal, slack_wire, status, token):
    wire = f"HTTP/1.1 {status} Test\r\nContent-Length: {len(token)}\r\n\r\n".encode() + token
    slack_wire(wire, via_proxy=True)
    if status == 200:
        journal.notify()
        assert journal.statuses[-1]["description"] == "complete"
    else:
        with pytest.raises(ReleaseError, match="slack delivery was rejected"):
            journal.notify()
        assert journal.statuses[-1]["description"] == "slack:rejected"


def test_slack_does_not_follow_redirect(journal, slack_wire):
    writes = slack_wire(b"HTTP/1.1 302 Found\r\nLocation: https://example.test/other\r\nContent-Length: 0\r\n\r\n")
    with pytest.raises(ReleaseError, match="slack delivery is uncertain"):
        journal.notify()
    assert journal.statuses[-1]["description"] == "slack:started"
    assert sum(write.startswith(b"POST ") for write in writes) == 1


def test_missing_intent_acknowledgment_stops_send(journal):
    journal.interrupt = "dispatch:started"
    with pytest.raises(ReleaseError, match="uncertain"):
        journal.notify()
    assert journal.events == ["dispatch:started"]


def test_rereads_history_before_slack(journal):
    def change_history():
        if journal.statuses[-1]["description"] == "dispatch:confirmed":
            journal.append("complete")

    journal.on_read = change_history
    with pytest.raises(ReleaseError):
        journal.notify()
    assert journal.events[-1] == "dispatch:confirmed"
