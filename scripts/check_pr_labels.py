#!/usr/bin/env python3
"""Read current PR policy in a trusted worker or verify its result in CodeBuild.

The worker receives GITHUB_READ_TOKEN and the current LATEST_BETA_VERSION
(unset when the repository variable is absent) from trusted automation.
The PR CodeBuild job only consumes a credential-free result from that worker.
"""

import argparse
import json
import os
import re
import sys
import time

import release_config
from check_release_pr import verify_release_pr
from release_validation import SHA, STABLE_VERSION, ReleaseError, ReleaseRepository, release_pr_kind


CONFIG = release_config.load({})
LABEL_CHECK_ATTEMPTS = 3
LABEL_CHECK_RETRY_DELAY_SECONDS = 5
NOTES_LABELS = {
    "notes:measure-update", "notes:mvp-update", "notes:benchmark-update", "notes:feature",
    "notes:enhancement", "notes:bug-fix", "notes:chore", "notes:dependencies",
}
VERSION_LABELS = {"version:major", "version:minor", "version:patch"}


def validate_labels(labels: set[str]) -> None:
    if not labels & NOTES_LABELS:
        raise ReleaseError("PR must have at least one label for release notes: " + ", ".join(sorted(NOTES_LABELS)))
    if not labels & VERSION_LABELS:
        raise ReleaseError("PR must have at least one label for version bumping: " + ", ".join(sorted(VERSION_LABELS)))


def beta_frozen(drafts: list[dict], latest_beta: str | None) -> bool:
    if latest_beta is not None and not (latest_beta.startswith("v") and STABLE_VERSION.fullmatch(latest_beta[1:])):
        raise ReleaseError("LATEST_BETA_VERSION must be a stable version in vX.Y.Z format.")
    for release in drafts:
        if (type(release["draft"]) is not bool or not isinstance(release["tag_name"], str)
                or not release["tag_name"]):
            raise ReleaseError("GitHub returned invalid release metadata for the beta freeze check.")
    return latest_beta is not None and any(item["draft"] and item["tag_name"] == latest_beta for item in drafts)


def pr_number() -> int:
    trigger = os.environ.get("CODEBUILD_WEBHOOK_TRIGGER")
    override = os.environ.get("PR_NUMBER")
    if trigger:
        match = re.fullmatch(r"pr/([1-9][0-9]*)", trigger)
        if not match or (override is not None and override != match[1]):
            raise ReleaseError("Invalid or conflicting PR webhook and PR_NUMBER inputs.")
        return int(match[1])
    if not override or not re.fullmatch(r"[1-9][0-9]*", override):
        raise ReleaseError("A positive PR_NUMBER or pr/N webhook trigger is required.")
    return int(override)


def valid_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def read_pr(repo: ReleaseRepository, number: int, expected_head: str) -> tuple[dict, set[str]]:
    pr = repo.get(f"pulls/{number}")
    if type(pr["number"]) is not int or pr["number"] != number or pr["state"] != "open":
        raise ReleaseError("GitHub did not return the requested open PR.")
    if pr["base"]["repo"]["full_name"] != CONFIG.full_name:
        raise ReleaseError("PR base is not the Measures Data repository.")
    if pr["head"]["sha"] != expected_head:
        raise ReleaseError("Expected SHA does not match the current PR head.")
    if not all(valid_string(pr[side]["ref"]) for side in ("head", "base")):
        raise ReleaseError("GitHub did not return valid PR refs.")
    if not valid_string(pr["head"]["repo"]["full_name"]):
        raise ReleaseError("GitHub did not return the PR head repository.")
    if not isinstance(pr["labels"], list) or not all(valid_string(label["name"]) for label in pr["labels"]):
        raise ReleaseError("GitHub did not return valid PR labels.")
    return pr, {label["name"] for label in pr["labels"]}


def evaluate_pr(repo: ReleaseRepository, number: int, expected_head: str, latest_beta: str | None) -> dict:
    # A new automation PR can appear before its label. Recheck current identity on every read.
    for attempt in range(LABEL_CHECK_ATTEMPTS):
        pr, labels = read_pr(repo, number, expected_head)
        kind = release_pr_kind(repo, pr)
        if CONFIG.release_pr_label in labels and not kind:
            raise ReleaseError(f"The '{CONFIG.release_pr_label}' label is reserved for verified release and backfill PRs.")
        try:
            if kind:
                if CONFIG.release_pr_label not in labels:
                    raise ReleaseError(f"PR #{number} is missing the '{CONFIG.release_pr_label}' label.")
            else:
                validate_labels(labels)
        except ReleaseError:
            if attempt == LABEL_CHECK_ATTEMPTS - 1:
                raise
            time.sleep(LABEL_CHECK_RETRY_DELAY_SECONDS)
        else:
            break

    base = pr["base"]["ref"]
    if kind:
        verify_release_pr(repo, pr, kind)
    elif base == CONFIG.base_branch and beta_frozen(repo.releases(), latest_beta):
        raise ReleaseError("Release Candidate in progress. Wait for the candidate to be released before merging.")

    return {"policy": "passed", "repository": CONFIG.full_name, "pr_number": number,
            "head_sha": expected_head, "base_ref": base}


def checked_result_base(result: dict, number: int, checkout_sha: str) -> str:
    expected = os.environ.get("EXPECTED_HEAD_SHA")
    if expected is None and os.environ.get("CODEBUILD_WEBHOOK_TRIGGER"):
        expected = checkout_sha
    if not SHA.fullmatch(checkout_sha) or checkout_sha != expected:
        raise ReleaseError("Checkout must match the expected PR head SHA.")
    if (result["policy"] != "passed" or result["repository"] != CONFIG.full_name
            or type(result["pr_number"]) is not int or result["pr_number"] != number
            or result["head_sha"] != checkout_sha or not valid_string(result["base_ref"])):
        raise ReleaseError("Trusted PR policy result is missing or does not match this checkout.")
    return result["base_ref"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-result", metavar="CHECKOUT_SHA", help="read the trusted result from stdin")
    args = parser.parse_args(argv)
    try:
        number = pr_number()
        if args.check_result is not None:
            print(checked_result_base(json.load(sys.stdin), number, args.check_result))
        else:
            head = os.environ.get("EXPECTED_HEAD_SHA", "")
            if not SHA.fullmatch(head):
                raise ReleaseError("A valid EXPECTED_HEAD_SHA is required.")
            token = os.environ.get("GITHUB_READ_TOKEN", "").strip()
            if not token:
                raise ReleaseError("Trusted PR evaluation requires read-only GitHub access.")
            repo = ReleaseRepository(token, CONFIG)
            print(json.dumps(evaluate_pr(repo, number, head, os.environ.get("LATEST_BETA_VERSION"))))
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        print("ERROR: Unable to read valid trusted PR policy inputs.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
