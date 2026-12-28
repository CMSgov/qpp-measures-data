#!/usr/bin/env python3
"""Stage a pinned beta artifact and resume by version after npm approval."""

import argparse
import os
import sys
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

import release_config
from publish_release import stage_package
from release_artifact import PROTECTED_INPUT, protected_tarball
from release_deployment import begin_deployment, build_log_url, find_deployment, history, journal_state, record
from release_notifications import notify
from release_validation import BETA_VERSION, NPM_PACKAGE, SHA, ReleaseError, ReleaseRepository, version_key


TRACKING_NAME = "LATEST_BETA_VERSION"
TRACKING_PATH = f"actions/variables/{TRACKING_NAME}"


def beta_version(environ):
    version = environ.get("BETA_VERSION", "")
    if not BETA_VERSION.fullmatch(version):
        raise ReleaseError("Supply BETA_VERSION as a bare X.Y.Z-beta.N version.")
    return version


def resolve_beta(repo, version: str) -> tuple[str, dict | None]:
    deployment = find_deployment(repo, "beta", version)
    if deployment is not None:
        return deployment["sha"], deployment
    sha = repo.branch(repo.config.base_branch)
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ReleaseError("Develop does not identify an immutable source SHA.")
    return sha, None


def source_tree(repo, sha):
    commit = repo.commit(sha)
    tree = commit["tree"]["sha"]
    if commit.get("sha") != sha or not isinstance(tree, str) or not SHA.fullmatch(tree):
        raise ReleaseError("GitHub did not return the verified beta source and tree.")
    return tree


def verify_public(repo, version, sha, metadata):
    expected = {"name": NPM_PACKAGE, "version": version, "gitHead": sha}
    if not isinstance(metadata, dict) or any(metadata.get(key) != value for key, value in expected.items()):
        raise ReleaseError("Public npm version does not identify the exact beta package and pinned gitHead.")
    # Read the mutable tag last, after validating the exact version.
    tag = repo.npm("beta")
    if not isinstance(tag, dict) or any(tag.get(key) != value for key, value in expected.items()):
        raise ReleaseError("The npm beta dist-tag does not identify the exact approved beta and pinned gitHead.")


def read_tracking(repo):
    try:
        variable = repo.get(TRACKING_PATH)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    if (not isinstance(variable, dict) or variable.get("name") != TRACKING_NAME
            or not isinstance(value := variable.get("value"), str) or not value.startswith("v")):
        raise ReleaseError(f"GitHub returned invalid {TRACKING_NAME} metadata.")
    version_key(value[1:])
    return value


def track_and_notify(repo, version, sha, deployment_id, checkpoints, log_url):
    progress = [item for item in checkpoints if not item.startswith("stage:")]
    tracked = progress not in ([], ["public:verified"])

    def require_unchanged():
        if history(repo, deployment_id) != checkpoints:
            raise ReleaseError("Beta deployment timeline changed; reconcile before continuing.")

    def append(description):
        require_unchanged()
        record(repo, deployment_id, description, log_url)
        checkpoints.append(description)

    target = "v" + version.split("-", 1)[0]
    current = read_tracking(repo)
    if current is not None and version_key(current[1:]) > version_key(target[1:]):
        raise ReleaseError(f"A stale beta retry would regress {TRACKING_NAME}; reconcile before continuing.")
    if tracked and current != target:
        raise ReleaseError(f"Tracked beta no longer matches {TRACKING_NAME}; reconcile before continuing.")
    if not progress:
        append("public:verified")
    if not tracked and current != target:
        require_unchanged()
        if read_tracking(repo) != current:
            raise ReleaseError(f"{TRACKING_NAME} changed before the tracking write; retry with fresh state.")
        path, method = ("actions/variables", "POST") if current is None else (TRACKING_PATH, "PATCH")
        verify_public(repo, version, sha, repo.npm_version(version))
        repo.request(path, method, {"name": TRACKING_NAME, "value": target})

    verify_public(repo, version, sha, repo.npm_version(version))
    if read_tracking(repo) != target:
        raise ReleaseError(f"Could not confirm {TRACKING_NAME} at the approved beta base.")
    if not tracked:
        # Task 9 consumes this trusted deployment_status as the freeze recheck signal.
        append("beta:tracked")
    require_unchanged()
    notify(repo, deployment_id, "beta", version, None, log_url=log_url)


def publish(repo, version, build_id, log_url):
    sha, deployment = resolve_beta(repo, version)
    checkpoints = history(repo, deployment["id"]) if deployment else []
    state = journal_state(checkpoints, "beta")
    if state == "abandoned":
        raise ReleaseError("This beta was abandoned and cannot be restaged.")
    can_stage = state == "unstaged"
    metadata = repo.npm_version(version)
    if metadata is not None:
        if can_stage:
            raise ReleaseError("The public beta has no trusted confirmed stage; reconcile the deployment history.")
        verify_public(repo, version, sha, metadata)
        track_and_notify(repo, version, sha, deployment["id"], checkpoints, log_url)
        return

    if any(not item.startswith("stage:") for item in checkpoints):
        raise ReleaseError("The beta was previously verified but npm no longer has it; reconcile before retrying.")
    if can_stage:
        token = os.environ.get("NPM_TOKEN")
        if not token:
            raise ReleaseError("NPM_TOKEN is required to stage the verified beta.")
        tree = source_tree(repo, sha)
        with tempfile.TemporaryDirectory(prefix="beta-release-") as work:
            artifact = Path(work) / "package.tgz"
            protected_tarball(PROTECTED_INPUT, artifact, repo.config.full_name, sha, tree, version, channel="beta")
            if repo.npm_version(version) is not None:
                raise ReleaseError("The beta became public while validating the artifact; reconcile before staging.")
            deployment = begin_deployment(repo, "beta", version, sha, build_id, None)
            stage_package(repo, deployment["id"], version, sha, log_url, artifact, token, channel="beta")
    print(f"Awaiting npm approval for {NPM_PACKAGE}@{version}. Retry with BETA_VERSION={version} after approval.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "resolve"))
    command = parser.parse_args().command
    try:
        version = beta_version(os.environ)
        repo = ReleaseRepository(os.environ["GH_PAT"], release_config.load({}))
        if command == "resolve":
            sha, _ = resolve_beta(repo, version)
            print(f"SOURCE_SHA={sha}\nSOURCE_TREE={source_tree(repo, sha)}\nVERSION={version}")
        else:
            publish(repo, version, os.environ.get("CODEBUILD_BUILD_ID"), build_log_url(os.environ))
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        status = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
        print(f"ERROR: Beta release stopped ({status}); check npm, tracking and deployment state before retrying.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
