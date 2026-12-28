"""Release settings for CMSgov/qpp-measures-data."""

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ReleaseConfig:
    owner: str
    repo: str
    base_branch: str
    main_branch: str
    release_pr_label: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


def load(environ: Mapping[str, str] | None = None) -> ReleaseConfig:
    env = os.environ if environ is None else environ
    return ReleaseConfig(
        owner=env.get("GITHUB_OWNER") or "CMSgov",
        repo=env.get("GITHUB_REPO") or "qpp-measures-data",
        base_branch=env.get("RELEASE_BASE_BRANCH") or "develop",
        main_branch=env.get("RELEASE_MAIN_BRANCH") or "master",
        release_pr_label=env.get("RELEASE_PR_LABEL") or "release-pr",
    )
