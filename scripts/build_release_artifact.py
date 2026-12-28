#!/usr/bin/env python3
"""Build a release package in a disposable, credential-free worker checkout."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from release_artifact import check_manifest, validate_tarball
from release_json import decode_json
from release_package import verify_pack
from release_validation import BETA_VERSION, NPM_PACKAGE, SHA, STABLE_VERSION, ReleaseError


def build_artifact(checkout, output, sha, tree, version, *, channel="stable"):
    # The platform must isolate the worker itself. Refuse common accidental
    # credential injection as well as restricting child environment variables.
    credentials = ("GH_PAT", "GH_TOKEN", "GITHUB_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN",
                   "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
                   "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI")
    if any(os.environ.get(key) for key in credentials):
        raise ReleaseError("The release builder must run in a separate credential-free worker.")
    pattern = {"stable": STABLE_VERSION, "beta": BETA_VERSION}.get(channel)
    if not SHA.fullmatch(sha) or not SHA.fullmatch(tree) or pattern is None or not pattern.fullmatch(version):
        raise ReleaseError("Builder requires the verified source SHA, tree and a bare version matching its channel.")

    checkout = checkout.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(checkout):
        raise ReleaseError("Builder output must be outside the disposable Git checkout.")
    output.mkdir(mode=0o700)
    manifest_path = checkout / "package.json"
    lock_path = checkout / "package-lock.json"

    with tempfile.TemporaryDirectory(prefix="release-builder-") as home:
        env = {"HOME": home, "PATH": os.environ["PATH"], "NO_UPDATE_NOTIFIER": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_NO_REPLACE_OBJECTS": "1",
               "NPM_CONFIG_GLOBALCONFIG": os.devnull,
               "NPM_CONFIG_USERCONFIG": str(Path(home) / "user.npmrc")}

        def run(*args, capture=False):
            return subprocess.run(args, cwd=checkout, env=env, text=True, check=True,
                                  stdout=subprocess.PIPE if capture else None).stdout

        def clean_source(*exclusions):
            if (run("git", "rev-parse", "HEAD", "HEAD^{tree}", capture=True).splitlines() != [sha, tree]
                    or run("git", "diff", "--name-only", "HEAD", "--", *exclusions, capture=True)):
                raise ReleaseError("Builder checkout is not the exact clean source tree.")

        def versioned_package(package, lock):
            if "gitHead" in package and package["gitHead"] != sha:
                raise ReleaseError("Source manifest supplies a conflicting gitHead.")
            package["gitHead"] = sha
            check_manifest(package, sha, version, channel=channel)
            for entry in (lock, lock["packages"][""]):
                if entry.get("name") != NPM_PACKAGE or entry.get("version") != version:
                    raise ReleaseError("Lockfile does not match the verified package and version.")
            return package

        clean_source()
        original = manifest_path.read_bytes()
        original_lock = lock_path.read_bytes()
        package = decode_json(original)
        lock = decode_json(original_lock)
        if channel == "stable":
            package = versioned_package(package, lock)
        try:
            run("npm", "ci", "--no-audit", "--no-fund")
            exclusions = ()
            if channel == "beta":
                clean_source()
                run("npm", "version", version, "--no-git-tag-version", "--ignore-scripts")
                exclusions = (":(top,exclude)package.json", ":(top,exclude)package-lock.json")
                versioned_manifest = manifest_path.read_bytes()
                versioned_lock = lock_path.read_bytes()
                package = versioned_package(decode_json(versioned_manifest), decode_json(versioned_lock))
            run("npm", "run", "build")
            clean_source(*exclusions)
            if channel == "beta" and (manifest_path.read_bytes() != versioned_manifest
                                      or lock_path.read_bytes() != versioned_lock):
                raise ReleaseError("Build changed the selected beta manifests.")

            # npm stages existing tarballs without synthesizing gitHead.
            manifest_path.write_text(json.dumps(package) + "\n")
            pack = ("npm", "pack", "--ignore-scripts", "--workspaces=false", "--pack-destination", str(output))
            preview = decode_json(run(*pack, "--dry-run", "--json", capture=True))
            verify_pack(preview, version)
            print(f"Verified npm pack dry run for {NPM_PACKAGE}@{version}: {len(preview[0]['files'])} paths.")
            run(*pack, "--dry-run=false")
        finally:
            manifest_path.write_bytes(original)
            if channel == "beta":
                lock_path.write_bytes(original_lock)
        clean_source()

    artifact = output / f"{NPM_PACKAGE}-{version}.tgz"
    validate_tarball(artifact, sha, version, channel=channel)
    destination = output / "package.tgz"
    artifact.rename(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--channel", choices=("stable", "beta"), default="stable")
    args = parser.parse_args()
    try:
        print(build_artifact(args.checkout, args.output, args.source_sha, args.source_tree, args.version,
                             channel=args.channel))
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        print(f"ERROR: Unable to build the release artifact: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
