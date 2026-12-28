import os
from functools import partial
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

import release_config
from release_validation import ReleaseError
from test_release_artifact import SHA, TREE, artifact_root, protected_input, read_only_mount
from test_release_notifications import WEBHOOK, Response, slack_response


VERSION = "12.1.0-beta.0"
BASE = "v12.1.0"
PACKAGE = "qpp-measures-data"
LOG = "https://example.test/codebuild"
VARIABLE = "actions/variables/LATEST_BETA_VERSION"


class Repository:
    config = SimpleNamespace(full_name="CMSgov/qpp-measures-data", base_branch="develop")
    token = "fake-github-token"

    def __init__(self):
        self.develop = SHA
        self.deployments = []
        self.statuses = []
        self.writes = []
        self.public = None
        self.beta = {"name": PACKAGE, "version": VERSION, "gitHead": SHA}
        self.variable = None
        self.persist_variable = True
        self.timeline = []

    def branch(self, name):
        assert name == "develop"
        return self.develop

    def commit(self, sha):
        return {"sha": sha, "tree": {"sha": TREE}}

    def npm_version(self, version):
        assert version == VERSION
        return self.public

    def npm(self, tag):
        assert tag == "beta"
        return self.beta

    def paginate(self, path, **filters):
        if path == "deployments":
            assert filters == {"environment": "npm-beta"}
            return iter(self.deployments)
        assert path == "deployments/42/statuses"
        return iter(reversed(self.statuses))

    def get(self, path):
        assert path == VARIABLE
        if self.variable is None:
            raise HTTPError(path, 404, "Not Found", {}, None)
        return {"name": "LATEST_BETA_VERSION", "value": self.variable}

    def request(self, path, method, body):
        self.writes.append((path, method, body))
        if (path, method) == ("deployments", "POST"):
            deployment = {**body, "id": 42, "creator": {"id": 7}, "sha": body["ref"]}
            self.deployments.append(deployment)
            return deployment
        if (path, method) == ("deployments/42/statuses", "POST"):
            status = {**body, "id": len(self.statuses) + 1, "creator": {"id": 7},
                      "deployment_url": "https://api.github.com/repos/CMSgov/qpp-measures-data/deployments/42"}
            self.statuses.append(status)
            self.timeline.append(body["description"])
            return status
        assert (path, method) in {(VARIABLE, "PATCH"), ("actions/variables", "POST")}
        assert body == {"name": "LATEST_BETA_VERSION", "value": BASE}
        if self.persist_variable:
            self.variable = body["value"]
            self.timeline.append("variable-written")

    def approved(self):
        self.request("deployments", "POST", {"ref": SHA, "environment": "npm-beta", "payload": {
            "package": PACKAGE, "channel": "beta", "version": VERSION, "build_id": "first:build", "pr_number": None,
        }})
        for description in ("stage:started", "stage:fixture-123"):
            self.request("deployments/42/statuses", "POST", {"state": "in_progress", "log_url": LOG,
                                                            "description": description})
        self.public = self.beta.copy()
        self.writes.clear()
        self.timeline.clear()


@pytest.fixture
def workflow(monkeypatch):
    monkeypatch.setenv("RELEASE_DEPLOYMENT_ACTOR_ID", "7")
    monkeypatch.setenv("NPM_TOKEN", "fake-npm-token")
    repo = Repository()

    def run():
        from publish_beta import publish

        return publish(repo, VERSION, "beta:fixture", LOG)

    return repo, run


def test_strict_beta_input():
    from publish_beta import beta_version

    assert beta_version({"BETA_VERSION": VERSION, "VERSION": "ignored"}) == VERSION
    for value in ("", "v12.1.0-beta.0", "12.1.0", "012.1.0-beta.0", "12.01.0-beta.0", "12.1.00-beta.0",
                  "12.1.0-beta.00", "12.1.0-rc.0", "12.1.0-beta.0+build", VERSION + "\n"):
        with pytest.raises(ReleaseError, match="BETA_VERSION"):
            beta_version({"BETA_VERSION": value})


def test_resolve_cli_ignores_environment_repository_and_source_overrides(workflow, monkeypatch, capsys):
    import publish_beta

    repo, _ = workflow

    def connect(token, config=None):
        assert token == repo.token
        config = config or release_config.load()
        assert config.full_name == "CMSgov/qpp-measures-data"
        assert config.base_branch == "develop"
        return repo

    monkeypatch.setattr(publish_beta, "ReleaseRepository", connect)
    monkeypatch.setattr("sys.argv", ["publish_beta.py", "resolve"])
    for name, value in {"BETA_VERSION": VERSION, "GH_PAT": repo.token, "GITHUB_REPO": "another-repo",
                        "RELEASE_BASE_BRANCH": "different-branch", "SOURCE_SHA": "b" * 40}.items():
        monkeypatch.setenv(name, value)
    assert publish_beta.main() == 0
    assert capsys.readouterr().out == f"SOURCE_SHA={SHA}\nSOURCE_TREE={TREE}\nVERSION={VERSION}\n"
    assert repo.writes == []


def test_retry_after_develop_moves(workflow, monkeypatch):
    from publish_beta import resolve_beta

    repo, run = workflow
    assert resolve_beta(repo, VERSION) == (SHA, None)
    repo.approved()
    repo.develop = "c" * 40
    assert resolve_beta(repo, VERSION)[0] == SHA
    import publish_beta

    monkeypatch.setattr(publish_beta, "notify", lambda *args, **kwargs: repo.timeline.append("notify"))
    run()
    assert repo.timeline == ["public:verified", "variable-written", "beta:tracked", "notify"]


def test_first_stage_rejects_old_receipt_if_develop_moves_between_resolve_and_run(workflow, artifact_root, read_only_mount, monkeypatch):
    import publish_beta

    repo, run = workflow
    sha, deployment = publish_beta.resolve_beta(repo, VERSION)
    assert (sha, deployment) == (SHA, None)
    protected_input(artifact_root, edits={"version": VERSION}, receipt={
        "producer": "beta-package-builder-v1", "channel": "beta", "version": VERSION,
    })
    monkeypatch.setattr(publish_beta, "PROTECTED_INPUT", artifact_root)
    monkeypatch.setattr(publish_beta, "protected_tarball", partial(publish_beta.protected_tarball, trusted_uid=os.getuid()))
    repo.develop = "c" * 40
    with pytest.raises(ReleaseError, match="verified producer, source"):
        run()
    assert repo.writes == []


def test_public_beta_without_record(workflow):
    repo, run = workflow
    repo.public = repo.beta.copy()
    with pytest.raises(ReleaseError, match="confirmed stage"):
        run()
    assert repo.writes == []


@pytest.mark.parametrize("changed", ["version", "gitHead", "name"])
def test_beta_tag_moved(workflow, changed):
    repo, run = workflow
    repo.approved()
    repo.beta[changed] = "different"
    with pytest.raises(ReleaseError, match="npm beta"):
        run()
    assert repo.writes == []


def test_tracking_before_dispatch(workflow, monkeypatch):
    repo, run = workflow
    repo.approved()
    repo.persist_variable = False

    def deliver(_, request, timeout):
        assert request.method == "POST" and timeout > 0
        assert repo.variable == BASE
        if request.full_url == WEBHOOK:
            repo.timeline.append("slack-send")
            return slack_response(200, b"ok")
        assert request.full_url == "https://api.github.com/repos/CMSgov/qpp-submissions-api/dispatches"
        repo.timeline.append("dispatch-send")
        return Response(204)

    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setattr("urllib.request.OpenerDirector.open", deliver)
    with pytest.raises(ReleaseError, match="confirm.*LATEST_BETA_VERSION"):
        run()
    assert repo.timeline == ["public:verified"]
    repo.persist_variable = True
    repo.variable = "v12.0.0"
    run()
    assert repo.timeline == ["public:verified", "variable-written", "beta:tracked", "dispatch:started",
                             "dispatch-send", "dispatch:confirmed", "slack:started", "slack-send",
                             "slack:confirmed", "complete"]
    assert [write[:2] for write in repo.writes if write[0].startswith("actions/")] == [
        ("actions/variables", "POST"), (VARIABLE, "PATCH"),
    ]
    repo.writes.clear()
    run()
    assert repo.writes == []


def test_stale_retry_does_not_regress_tracking(workflow):
    repo, run = workflow
    repo.approved()
    repo.variable = "v12.10.0"
    with pytest.raises(ReleaseError, match="regress"):
        run()
    assert repo.variable == "v12.10.0"
    assert all(not path.startswith("actions/") for path, _, _ in repo.writes)
    assert "beta:tracked" not in repo.timeline


@pytest.mark.parametrize("current", [None, "v12.0.0"])
def test_beta_tag_move_during_final_variable_read_blocks_tracking(workflow, monkeypatch, current):
    repo, run = workflow
    repo.approved()
    repo.variable = current
    get_variable = repo.get
    reads = 0
    sends = []

    def read_variable(path):
        nonlocal reads
        reads += 1
        if reads == 2:
            repo.beta = {"name": PACKAGE, "version": "12.2.0-beta.0", "gitHead": "c" * 40}
        return get_variable(path)

    def send(_, request, timeout):
        sends.append(request.full_url)
        return Response(204)

    monkeypatch.setattr(repo, "get", read_variable)
    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK)
    monkeypatch.setattr("urllib.request.OpenerDirector.open", send)

    with pytest.raises(ReleaseError, match="npm beta dist-tag"):
        run()

    assert reads == 2
    assert [write[:2] for write in repo.writes if write[0].startswith("actions/")] == []
    assert repo.variable == current
    assert repo.timeline == ["public:verified"]
    assert sends == []


@pytest.mark.parametrize("progress", [["beta:tracked"], ["public:verified", "public:verified"],
                                     ["public:verified", "dispatch:started"],
                                     ["public:verified", "beta:tracked", "complete"]])
def test_invalid_progress_cannot_write_or_notify(workflow, progress):
    repo, run = workflow
    repo.approved()
    for item in progress:
        repo.request("deployments/42/statuses", "POST", {"state": "success" if item == "complete" else "in_progress",
                                                        "log_url": LOG, "description": item})
    repo.writes.clear()
    with pytest.raises(ReleaseError, match="timeline|ordered"):
        run()
    assert repo.writes == []


def test_beta_stages_only_protected_bytes(workflow, monkeypatch, artifact_root, read_only_mount):
    import publish_beta
    import publish_release

    repo, run = workflow
    monkeypatch.setattr(publish_beta, "PROTECTED_INPUT", artifact_root)
    with pytest.raises(ReleaseError, match="artifact"):
        run()
    assert repo.writes == []
    expected = protected_input(artifact_root, edits={"version": VERSION}, receipt={
        "producer": "beta-package-builder-v1", "channel": "beta", "version": VERSION,
    })
    validator = publish_beta.protected_tarball

    def validate(*args, **kwargs):
        return validator(*args, **kwargs, trusted_uid=os.getuid())

    def npm(command, *, cwd, env, capture):
        assert repo.timeline == ["stage:started"]
        assert command[:6] == ["npm", "stage", "publish", str(cwd / "package.tgz"), "--tag", "beta"]
        assert "--ignore-scripts" in command
        assert (cwd / "package.tgz").read_bytes() == expected
        assert env["NPM_TOKEN"] == "fake-npm-token"
        return '{"qpp-measures-data":{"name":"qpp-measures-data","version":"12.1.0-beta.0","stageId":"fixture-id"}}'

    monkeypatch.setattr(publish_beta, "protected_tarball", validate)
    monkeypatch.setattr(publish_release, "run_command", npm)
    run()
    assert [(path, method) for path, method, _ in repo.writes] == [
        ("deployments", "POST"), ("deployments/42/statuses", "POST"), ("deployments/42/statuses", "POST"),
    ]
    assert repo.writes[0][2]["ref"] == SHA
    assert repo.timeline == ["stage:started", "stage:fixture-id"]
    repo.writes.clear()
    run()
    assert repo.writes == []
