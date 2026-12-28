import base64
import hashlib
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest

from release_config import load
from release_validation import ReleaseError, ReleaseRepository
from test_prepare_release import GitHub
from test_release_artifact import protected_input, read_only_mount  # noqa: F401 - pytest fixture
from test_release_notifications import WEBHOOK, Response, slack_response


VERSION = "12.1.0"
STAGE_ID = "399865bd-90a8-4c99-b809-866e072655bd"
LOG_URL = "https://example.test/build/123"
BACKFILL_URL = "https://github.com/CMSgov/qpp-measures-data/pull/8"


class PublisherGitHub(GitHub):
    def __init__(self, path):
        super().__init__(path)
        self.public = False
        self.latest = False
        self.wrong_head = False
        self.unknown_version = False
        self.unknown_history = False
        self.unknown_intent = False
        self.unknown_public = False
        self.deployment = None
        self.other_deployments = []
        self.statuses = []
        self.backfills = []
        self.master_moves_during_backfill_lookup = False
        self.on_write = lambda route, body: None
        self.on_label_failure = None
        self.interrupt = None

    def npm(self, selector="latest"):
        if selector == VERSION and not self.public:
            body = b'{"error":"unknown"}' if self.unknown_version else b'"version not found: 12.1.0"'
            raise HTTPError("npm", 404, "Not Found", {}, BytesIO(body))
        if selector == VERSION or self.latest:
            return {"name": "qpp-measures-data", "version": VERSION,
                    "gitHead": self.master if self.wrong_head else self.merge}
        assert selector == "latest"
        return {"name": "qpp-measures-data", "version": "12.0.0", "gitHead": self.master}

    def request(self, path, method, body=None):
        route = urlsplit(path).path
        if method == "GET":
            if route == "pulls/7":
                return self.pr
            if route == "pulls/8":
                return self.backfills[0]
            if route == "deployments":
                return ([self.deployment] if self.deployment else []) + self.other_deployments
            if route == "deployments/19/statuses":
                if self.unknown_history:
                    raise HTTPError(path, 503, "Unavailable", None, None)
                return list(reversed(self.statuses))
            if route == "pulls":
                if self.master_moves_during_backfill_lookup:
                    self.git("update-ref", "refs/heads/master", self.source)
                return self.backfills.copy()
        else:
            self.writes.append((method, route, body))
            if route == "deployments":
                assert body["ref"] == self.merge and body["auto_merge"] is False
                self.deployment = {**body, "id": 19, "creator": {"id": 222}, "sha": body["ref"]}
                return self.deployment
            if route == "deployments/19/statuses":
                result = {**body, "id": len(self.statuses) + 1, "creator": {"id": 222},
                          "deployment_url": "https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/19"}
                self.statuses.append(result)
                self.on_write(route, body)
                if body["description"] == "stage:started" and self.unknown_intent:
                    return {}
                if body["description"] == "public:verified" and self.unknown_public:
                    return {}
                return result
            if route == "git/refs":
                assert body == {"ref": "refs/tags/v12.1.0", "sha": self.merge}
                self.git("update-ref", body["ref"], body["sha"], "0" * 40)
                self.on_write(route, body)
                if self.interrupt == route:
                    raise HTTPError(path, 503, "Unavailable", None, None)
                return {"ref": body["ref"], "object": {"type": "commit", "sha": self.merge}}
            if route == "releases/42":
                assert body == {"draft": False}
                self.draft.update(body)
                result = self.draft.copy()
            elif route == "pulls":
                assert body["head"] == "master" and body["base"] == "develop"
                result = {"number": 8, "html_url": BACKFILL_URL, "state": "open", "labels": [],
                          "head": self.ref_data("master", self.merge), "base": self.ref_data("develop", self.source)}
                self.backfills.append(result)
            elif route == "issues/8/labels":
                assert body == {"labels": ["release-pr"]}
                if self.on_label_failure:
                    self.on_label_failure()
                    raise HTTPError(path, 503, "Unavailable", None, None)
                self.backfills[0]["labels"] = result = [{"name": "release-pr"}]
            else:
                pytest.fail(f"Unexpected write: {method} {route}")
            self.on_write(route, body)
            if self.interrupt == route:
                if route == "issues/8/labels":
                    raise HTTPError(path, 403, "Forbidden", None, None)
                raise HTTPError(path, 503, "Unavailable", None, None)
            return result
        return super().request(path, method, body)

    @staticmethod
    def ref_data(ref, sha):
        return {"ref": ref, "sha": sha, "repo": {"full_name": "CMSgov/qpp-measures-data"}}

    def candidate(self, case="valid"):
        from prepare_release import preparation_pr_payload

        self.git("switch", "-qc", "release/v12.1.0")
        for filename in ("package.json", "package-lock.json"):
            path = self.path / filename
            path.write_text(path.read_text().replace("v12.0.0", VERSION))
        if case == "wrong-candidate":
            (self.path / "measures.json").write_text("[1]")
        head = self.commit("Release version")
        self.git("switch", "-q", "master")
        tree = self.git("rev-parse", f"{head}^{{tree}}")
        parents = {"squash": [self.master], "rebase": [self.source], "reversed": [head, self.master],
                   "wrong-parent": [self.master, self.source]}.get(case, [self.master, head])
        if case == "altered-tree":
            tree = self.git("rev-parse", f"{self.source}^{{tree}}")
        if case == "wrong-first-parent":
            parents[0] = self.source
        self.merge = self.git("commit-tree", tree, *[item for sha in parents for item in ("-p", sha)], "-m", "Merge")
        self.git("update-ref", "refs/heads/master", self.merge)
        self.git("checkout", "-q", "--detach", self.merge)
        self.pr = {**preparation_pr_payload(VERSION, self.source, self.draft["html_url"],
                                            "## Enhancements\n- Add updated measures (#123)", 42),
                   "number": 7, "merged": case != "unmerged", "merge_commit_sha": self.merge,
                   "head": self.ref_data("release/v12.1.0", head), "base": self.ref_data("master", self.master),
                   "labels": [] if case == "unlabeled" else [{"name": "release-pr"}]}
        if case == "wrong-head":
            self.pr["head"]["ref"] = "develop"
        if case == "wrong-base":
            self.pr["base"]["ref"] = "develop"
        if case == "fork":
            self.pr["head"]["repo"] = {"full_name": "fork/qpp-measures-data"}
        if case == "wrong-draft":
            self.pr["body"] = self.pr["body"].replace("draft-id: 42", "draft-id: 99")
        if case == "unowned":
            self.draft["body"] = self.draft["body"].replace("<!-- draft-owner: qpp-measures-data -->\n", "")


@pytest.fixture
def stable(tmp_path, monkeypatch):
    checkout = tmp_path / "source"
    checkout.mkdir()
    api = PublisherGitHub(checkout)
    repo = ReleaseRepository("fake-github-token", load({}))
    monkeypatch.setattr(repo, "request", api.request)
    monkeypatch.setattr(repo, "npm", api.npm)
    monkeypatch.setenv("RELEASE_DEPLOYMENT_ACTOR_ID", "222")
    return api, repo


@pytest.mark.parametrize("case", ["valid", "unmerged", "wrong-head", "wrong-base", "fork", "squash", "rebase",
                                 "reversed", "wrong-parent", "altered-tree", "unlabeled", "wrong-candidate",
                                 "wrong-draft", "unowned"])
def test_verified_merge_only(stable, case):
    from publish_release import verify

    api, repo = stable
    api.candidate(case)
    if case == "valid":
        release = verify(repo, 7)
        assert (release.merge, release.version, release.release_id) == (api.merge, VERSION, 42)
    else:
        with pytest.raises(ReleaseError):
            verify(repo, 7)
    assert api.writes == []


@pytest.fixture
def publisher(stable, monkeypatch, tmp_path, read_only_mount):
    import publish_release as pub
    from release_artifact import protected_tarball

    api, repo = stable
    api.candidate()
    commands = []
    monkeypatch.setenv("NPM_TOKEN", "fake-npm-token")
    monkeypatch.setenv("GH_PAT", "fake-github-token")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK)

    def send_notification(_, request, timeout):
        assert api.draft["draft"] is False
        assert api.backfills[0]["labels"] == [{"name": "release-pr"}]
        if request.full_url == WEBHOOK:
            assert api.statuses[-1]["description"] == "slack:started"
            return slack_response(200, b"ok")
        assert request.full_url == "https://api.github.com/repos/CMSgov/qpp-submissions-api/dispatches"
        assert api.statuses[-1]["description"] == "dispatch:started"
        return Response(204)

    monkeypatch.setattr("urllib.request.OpenerDirector.open", send_notification)
    artifact_root = tmp_path / "protected-input"
    api.artifact_missing = False
    expected = protected_input(artifact_root, api.merge, api.git("rev-parse", f"{api.merge}^{{tree}}"))
    monkeypatch.setattr(pub, "PROTECTED_INPUT", artifact_root)

    def load_artifact(root, *args):
        if api.artifact_missing:
            root = root.parent / "missing"
        return protected_tarball(root, *args, trusted_uid=tmp_path.stat().st_uid)

    monkeypatch.setattr(pub, "protected_tarball", load_artifact)

    def npm(args, *, cwd, env, **kwargs):
        commands.append(tuple(args[1:3]))
        assert not env.get("GH_PAT")
        assert args[:3] == ["npm", "stage", "publish"]
        assert api.statuses[-1]["description"] == "stage:started"
        assert env.get("NPM_TOKEN") == "fake-npm-token"
        assert set(args[3:]) >= {"--tag", "latest", "--access", "public", "--registry=https://registry.npmjs.org",
                                 "--json", "--ignore-scripts", "--fetch-retries=0", "--dry-run=false"}
        artifact = Path(args[3])
        assert cwd == Path(env["HOME"]) == artifact.parent
        assert artifact.name == "package.tgz" and artifact.read_bytes() == expected
        assert not list(cwd.glob(".npmrc"))
        auth = next(arg.removeprefix("--userconfig=") for arg in args if arg.startswith("--userconfig="))
        assert Path(auth).read_text() == "//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n"
        if api.interrupt == "npm":
            raise subprocess.CalledProcessError(1, args)
        stage = {"name": "qpp-measures-data", "version": VERSION, "stageId": STAGE_ID}
        if api.interrupt == "npm-response":
            stage.pop("stageId")
        return json.dumps({"qpp-measures-data": stage})

    monkeypatch.setattr(pub, "run_command", npm)

    def publish():
        return pub.publish(repo, 7, "build:123", LOG_URL)

    yield api, publish, commands
    artifact_root.chmod(0o700)


def test_stage_then_retry(publisher):
    api, publish, commands = publisher
    assert publish() is None
    assert publish() is None
    assert commands == [("stage", "publish")]
    assert [status["description"] for status in api.statuses] == ["stage:started", f"stage:{STAGE_ID}"]
    assert [route for _, route, _ in api.writes] == ["deployments", "deployments/19/statuses", "deployments/19/statuses"]


def test_stage_rechecks_channel_even_for_an_existing_unstaged_release(publisher):
    from test_release_deployment import deployment

    api, publish, commands = publisher
    api.deployment = deployment(id=19, sha=api.merge, ref=api.merge, creator={"id": 222})
    api.deployment["payload"]["pr_number"] = 7
    api.other_deployments = [deployment("12.0.0", creator={"id": 222})]
    api.deployment_statuses[17] = []
    with pytest.raises(ReleaseError, match="12.0.0"):
        publish()
    assert api.writes == commands == []


@pytest.mark.parametrize("corruption", ["wrong-url", "out-of-order", "wrong-channel"])
def test_public_stable_with_inconsistent_journal_does_not_write(publisher, corruption):
    api, publish, commands = publisher
    publish()
    api.public = api.latest = True
    if corruption == "wrong-url":
        api.statuses[-1]["deployment_url"] = "https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/20"
    else:
        checkpoint = "dispatch:started" if corruption == "out-of-order" else "beta:tracked"
        api.statuses.append({**api.statuses[-1], "id": 3, "description": checkpoint})
    api.writes.clear()
    with pytest.raises(ReleaseError):
        publish()
    assert api.writes == []
    assert commands == [("stage", "publish")]


@pytest.mark.parametrize("interrupt", ["npm", "npm-response"])
def test_failed_stage_stops(publisher, interrupt):
    api, publish, commands = publisher
    api.interrupt = interrupt
    with pytest.raises(ReleaseError):
        publish()
    assert [status["description"] for status in api.statuses] == ["stage:started"]
    with pytest.raises(ReleaseError, match="without a confirmed result"):
        publish()
    api.public = api.latest = True
    with pytest.raises(ReleaseError, match="without a confirmed result"):
        publish()
    assert commands.count(("stage", "publish")) == 1
    assert len(api.writes) == 2


def test_stage_requires_acknowledged_intent(publisher):
    api, publish, commands = publisher
    api.unknown_intent = True
    with pytest.raises(ReleaseError, match="uncertain"):
        publish()
    assert ("stage", "publish") not in commands
    assert api.statuses[0]["description"] == "stage:started"


def test_first_stage_requires_baseline_as_actual_master_parent(stable):
    from publish_release import verify, verify_npm_publish

    api, repo = stable
    api.candidate("wrong-first-parent")
    with pytest.raises(ReleaseError, match="published baseline"):
        verify_npm_publish(repo, verify(repo, 7))
    assert api.writes == []


@pytest.mark.parametrize("inputs, expected", [
    ({"PR_NUMBER": "7"}, 7), ({"CODEBUILD_WEBHOOK_TRIGGER": "pr/7"}, 7),
    ({"PR_NUMBER": "7", "CODEBUILD_WEBHOOK_TRIGGER": "pr/7"}, 7),
    ({}, None), ({"PR_NUMBER": "007"}, None), ({"CODEBUILD_WEBHOOK_TRIGGER": "branch/master"}, None),
    ({"PR_NUMBER": "8", "CODEBUILD_WEBHOOK_TRIGGER": "pr/7"}, None),
])
def test_resolve_original_pr(inputs, expected):
    from publish_release import pr_number

    if expected is None:
        with pytest.raises(ReleaseError):
            pr_number(inputs)
    else:
        assert pr_number(inputs) == expected


def test_log_url_belongs_to_the_current_build():
    from publish_release import build_log_url

    inputs = {"CODEBUILD_BUILD_ID": "publisher:uuid", "CODEBUILD_BUILD_ARN":
              "arn:aws:codebuild:us-east-1:123456789012:build/publisher:uuid"}
    assert build_log_url(inputs) == ("https://us-east-1.console.aws.amazon.com/codesuite/codebuild/123456789012"
                                    "/projects/publisher/build/publisher%3Auuid/?region=us-east-1")
    with pytest.raises(ReleaseError):
        build_log_url({**inputs, "CODEBUILD_BUILD_ID": "publisher:wrong"})


@pytest.mark.parametrize("unknown", ["unknown_history", "unknown_version"])
def test_unknown_inputs_stop(publisher, unknown):
    api, publish, commands = publisher
    if unknown == "unknown_history":
        publish()
    setattr(api, unknown, True)
    before = list(api.writes), list(commands)
    with pytest.raises((ReleaseError, HTTPError)):
        publish()
    assert (api.writes, commands) == before


def test_public_wrong_head(publisher):
    api, publish, _ = publisher
    publish()
    api.public = api.latest = api.wrong_head = True
    with pytest.raises(ReleaseError, match="gitHead"):
        publish()
    assert api.ref("refs/tags/v12.1.0") is None


def test_latest_moved(publisher):
    api, publish, _ = publisher
    publish()
    api.public = True
    with pytest.raises(ReleaseError, match="latest"):
        publish()
    assert api.ref("refs/tags/v12.1.0") is None


@pytest.mark.parametrize("conflict", ["missing npm", "wrong tag", "no stage"])
def test_public_state_conflicts_stop(publisher, conflict):
    api, publish, _ = publisher
    if conflict == "missing npm":
        api.draft["draft"] = False
        api.git("tag", "v12.1.0", api.merge)
    else:
        if conflict == "wrong tag":
            publish()
            api.git("tag", "v12.1.0", api.master)
        api.public = api.latest = True
    before = api.writes.copy()
    with pytest.raises(ReleaseError):
        publish()
    assert api.writes == before


@pytest.mark.parametrize("interrupt", ["git/refs", "releases/42", "pulls", "issues/8/labels"])
def test_recover_after_tag_or_backfill(publisher, interrupt):
    api, publish, commands = publisher
    publish()
    api.public = api.latest = True
    api.interrupt = interrupt
    with pytest.raises(HTTPError):
        publish()
    api.interrupt = None
    result = publish()
    assert result.backfill_url == BACKFILL_URL
    assert result.deployment_id == 19
    assert result.release_url == api.draft["html_url"]
    assert api.ref("refs/tags/v12.1.0") == api.merge
    assert api.draft["draft"] is False
    assert api.backfills[0]["labels"] == [{"name": "release-pr"}]
    routes = [body.get("description", route) for _, route, body in api.writes]
    assert routes.index("issues/8/labels") < routes.index("dispatch:started") < routes.index("complete")
    before = api.writes.copy()
    assert publish() == result
    api.git("update-ref", "refs/heads/develop", api.merge)
    assert publish().backfill_url is None
    assert api.writes == before
    assert commands.count(("stage", "publish")) == 1
    assert [item["description"] for item in api.statuses].count("public:verified") == 1


def test_uncertain_public_checkpoint_stops_before_tag(publisher):
    api, publish, _ = publisher
    publish()
    api.public = api.latest = api.unknown_public = True
    with pytest.raises(ReleaseError, match="uncertain"):
        publish()
    assert api.ref("refs/tags/v12.1.0") is None
    assert publish().backfill_url == BACKFILL_URL
    assert [item["description"] for item in api.statuses].count("public:verified") == 1


def test_master_advance_during_lookup_cannot_create_backfill(publisher):
    api, publish, _ = publisher
    publish()
    api.public = api.latest = True
    api.master_moves_during_backfill_lookup = True
    with pytest.raises(ReleaseError):
        publish()
    assert not api.backfills


@pytest.mark.parametrize("drift", ["after-checkpoint", "after-tag-latest", "after-tag-version", "after-tag-mismatch",
                                  "after-patch-tag", "after-patch-draft"])
def test_finalize_command_checks_each_write_boundary(publisher, monkeypatch, capsys, drift):
    import publish_release as pub

    api, publish, _ = publisher
    publish()
    api.public = api.latest = True
    repo = ReleaseRepository("fake-github-token", load({}))
    monkeypatch.setattr(repo, "request", api.request)
    monkeypatch.setattr(repo, "npm", api.npm)
    monkeypatch.setattr(pub, "ReleaseRepository", lambda _: repo)
    monkeypatch.setenv("PR_NUMBER", "7")
    monkeypatch.setenv("CODEBUILD_BUILD_ID", "publisher:uuid")
    monkeypatch.setenv("CODEBUILD_BUILD_ARN", "arn:aws:codebuild:us-east-1:123456789012:build/publisher:uuid")
    monkeypatch.setattr(pub.sys, "argv", ["publish_release.py", "finalize-release"])

    def move_state(route, body):
        if drift == "after-checkpoint" and body.get("description") == "public:verified":
            api.latest = False
        if route == "git/refs":
            if drift == "after-tag-latest":
                api.latest = False
            elif drift == "after-tag-version":
                api.public = False
            elif drift == "after-tag-mismatch":
                api.git("update-ref", "refs/tags/v12.1.0", api.master)
        if route == "releases/42":
            if drift == "after-patch-tag":
                api.git("update-ref", "refs/tags/v12.1.0", api.master)
            elif drift == "after-patch-draft":
                api.draft["body"] = "unexpected replacement"

    api.on_write = move_state
    capsys.readouterr()
    assert pub.main() == 1
    assert not capsys.readouterr().out
    if drift == "after-checkpoint":
        assert api.ref("refs/tags/v12.1.0") is None
    if not drift.startswith("after-patch"):
        assert api.draft["draft"]


@pytest.mark.parametrize("case", ["no-checkpoint", "before-create", "before-label", "before-retry", "label-retry"])
def test_backfill_command_guards_create_and_each_label_write(publisher, monkeypatch, case):
    import publish_release as pub
    import time

    api, publish, _ = publisher
    publish()
    api.public = api.latest = True
    repo = ReleaseRepository("fake-github-token", load({}))
    monkeypatch.setattr(repo, "request", api.request)
    monkeypatch.setattr(repo, "npm", api.npm)
    monkeypatch.setattr(pub, "ReleaseRepository", lambda _: repo)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    monkeypatch.setenv("PR_NUMBER", "7")
    monkeypatch.setattr(pub.sys, "argv", ["publish_release.py", "open-backfill-pr"])

    pub.finalize_release(repo, pub.verify(repo, 7), LOG_URL)
    if case == "no-checkpoint":
        api.statuses.pop()
    if case == "before-create":
        def lookup(path, method, body=None):
            result = api.request(path, method, body)
            if method == "GET" and urlsplit(path).path == "pulls":
                api.public = False  # latest (and GitHub) still claim it exists
            return result

        monkeypatch.setattr(repo, "request", lookup)
    if case == "before-label":
        api.on_write = lambda route, _: setattr(api, "public", False) if route == "pulls" else None
    if case in ("before-retry", "label-retry"):
        def reject_once():
            api.on_label_failure = None
            if case == "before-retry":
                api.public = False

        api.on_label_failure = reject_once

    assert pub.main() == (0 if case == "label-retry" else 1)
    if case in ("no-checkpoint", "before-create"):
        assert not api.backfills
    attempts = [route for _, route, _ in api.writes if route == "issues/8/labels"]
    assert len(attempts) == {"before-retry": 1, "label-retry": 2}.get(case, 0)


def test_publisher_refuses_missing_artifact_before_running_candidate_commands(publisher):
    api, publish, commands = publisher
    api.artifact_missing = True
    with pytest.raises(ReleaseError, match="artifact"):
        publish()
    assert not api.writes
    assert not commands


@pytest.mark.parametrize(("channel", "version", "tag"), [
    ("stable", VERSION, "latest"), ("beta", "12.1.0-beta.0", "beta"),
])
def test_pinned_npm_stage_output_in_isolation(tmp_path, channel, version, tag):
    from build_release_artifact import build_artifact
    from publish_release import parse_stage_id, stage_command
    from test_release_artifact import PACK_PATHS

    if subprocess.check_output(["npm", "--version"], text=True).strip() != "11.17.0":
        pytest.skip("Run with pinned npm 11.17.0 to rehearse its JSON output")
    requests = []
    public_tags = {"latest": "12.0.0"}

    class Registry(BaseHTTPRequestHandler):
        def respond(self, status, data):
            response = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def do_GET(self):
            self.respond(200, {"name": "qpp-measures-data", "versions": {}, "dist-tags": public_tags})

        def do_POST(self):
            size = int(self.headers["Content-Length"])
            requests.append((self.path, json.loads(self.rfile.read(size))))
            self.respond(201, {"stageId": STAGE_ID})

    with ThreadingHTTPServer(("127.0.0.1", 0), Registry) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        address = f"127.0.0.1:{server.server_port}"
        candidate = tmp_path / "candidate"
        candidate.mkdir()
        source_version = "v12.0.0" if channel == "beta" else version
        build = f"node -e 'if (require(\"./package.json\").version !== \"{version}\") process.exit(1)'"
        package = {"name": "qpp-measures-data", "version": source_version, "scripts": {"build": build}}
        (candidate / "package.json").write_text(json.dumps(package))
        (candidate / "package-lock.json").write_text(json.dumps({"name": package["name"], "version": source_version,
                                                                 "lockfileVersion": 3, "packages": {"": package}}))
        for name in PACK_PATHS[1:]:
            file = candidate / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture content\n")
        subprocess.run(["git", "init", "-q", candidate], check=True)
        subprocess.run(["git", "-C", candidate, "add", "."], check=True)
        subprocess.run(["git", "-C", candidate, "-c", "user.name=Test", "-c", "user.email=test@example.net",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"], check=True)
        sha, tree = subprocess.check_output(["git", "-C", candidate, "rev-parse", "HEAD", "HEAD^{tree}"],
                                            text=True).splitlines()
        subprocess.run(["git", "-C", candidate, "checkout", "-q", "--detach", sha], check=True)
        # The staging subprocess must ignore project-level configuration in the candidate.
        (candidate / ".npmrc").write_text("dry-run=true\n")
        auth = tmp_path / "fixture.npmrc"
        auth.write_text(f"//{address}/:_authToken=fake-loopback-token\n")
        try:
            options = {"channel": channel} if channel == "beta" else {}
            artifact = build_artifact(candidate, tmp_path / "output", sha, tree, version, **options)
            assert subprocess.check_output(["git", "-C", candidate, "diff", "HEAD", "--"], text=True) == ""
            result = subprocess.run(stage_command(artifact, auth, f"http://{address}", **options),
                                    cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": os.environ["PATH"],
                                                        "NO_UPDATE_NOTIFIER": "1"},
                                    text=True, capture_output=True, check=True, timeout=20)
        finally:
            server.shutdown()
            server_thread.join()
    assert parse_stage_id(result.stdout, version) == STAGE_ID
    [(path, metadata)] = requests
    assert path == "/-/stage/package/qpp-measures-data"
    assert metadata["dist-tags"] == {tag: version}
    attachment = base64.b64decode(metadata["_attachments"][f"qpp-measures-data-{version}.tgz"]["data"], validate=True)
    assert attachment == artifact.read_bytes()
    assert metadata["versions"][version]["dist"]["integrity"] == (
        "sha512-" + base64.b64encode(hashlib.sha512(attachment).digest()).decode())
    assert metadata["versions"][version]["gitHead"] == sha
    if channel == "beta":
        # Simulate applying the staged tags on approval to the existing package.
        public_tags.update(metadata["dist-tags"])
        assert public_tags == {"latest": "12.0.0", "beta": version}
