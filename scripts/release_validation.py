"""Read and validate the immutable inputs shared by the stable release jobs."""

import json
import re
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import release_config


_SEMVER_COMPONENT = r"(?:0|[1-9][0-9]*)"
_STABLE_VERSION_PATTERN = r"\.".join([_SEMVER_COMPONENT] * 3)
STABLE_VERSION = re.compile(_STABLE_VERSION_PATTERN)
BETA_VERSION = re.compile(rf"{_STABLE_VERSION_PATTERN}-beta\.{_SEMVER_COMPONENT}")
STABLE_BRANCH = re.compile(rf"release/v({_STABLE_VERSION_PATTERN})")
SHA = re.compile(r"[0-9a-f]{40}")
DRAFT_OWNER_MARKER = "<!-- draft-owner: qpp-measures-data -->"
SOURCE_MARKER = re.compile(
    rf"\n\n(?:(?P<owner>{re.escape(DRAFT_OWNER_MARKER)})\n)?<!-- source-sha: (?P<sha>[0-9a-f]{{40}}) -->\s*\Z"
)
PR_NOTES = re.compile(r"^### Included changes\n(.*?)\n\n<!-- draft-id: (\d+) -->\n<!-- source-sha: ([0-9a-f]{40}) -->\s*\Z", re.M | re.S)
DRAFT_LOCK_REF = "refs/heads/automation/stable-release-draft-lock"
NPM_PACKAGE = "qpp-measures-data"


class ReleaseError(ValueError):
    """The release cannot safely proceed with the observed state."""


class ReleasePending(ReleaseError):
    """A release is waiting for publication or a backfill."""


def draft_snapshot(draft: dict) -> tuple[str, str]:
    body = draft.get("body") or ""
    marker = SOURCE_MARKER.search(body)
    if not marker:
        raise ReleaseError("Draft has no pinned develop snapshot; regenerate the draft.")
    return marker["sha"], body[: marker.start()].strip()


def checked_draft_source(pr: dict, draft: dict, develop: str) -> str:
    if draft.get("prerelease") or draft.get("target_commitish") != develop:
        raise ReleaseError(f"Expected a stable GitHub draft sourced from {develop}.")
    source, notes = draft_snapshot(draft)
    match = PR_NOTES.search(pr.get("body") or "")
    if not match or (match[1].strip(), match[2], match[3]) != (notes, str(draft["id"]), source):
        raise ReleaseError("PR draft ID, source SHA, or included changes do not match the GitHub release.")
    return source


def verify_candidate(repo, pr, draft, version, base, version_changes):
    source = checked_draft_source(pr, draft, repo.config.base_branch)
    if not repo.contains(source, repo.branch(repo.config.base_branch)):
        raise ReleaseError("The pinned snapshot is not in develop history.")
    if not repo.contains(base, source):
        raise ReleaseError("The pinned snapshot does not contain master; recut and review the release.")
    head = pr["head"]["sha"]
    commit = repo.commit(head)
    errors = candidate_errors(source, head, version, commit, version_changes)
    if errors:
        raise ReleaseError(" ".join(errors))
    return commit


def release_pr_kind(repo, pr):
    head = pr.get("head", {}).get("ref", "")
    base = pr.get("base", {}).get("ref", "")
    if STABLE_BRANCH.fullmatch(head):
        if not repo.same_repo(pr) or base != repo.config.main_branch:
            raise ReleaseError("A stable release branch must be a same-repo PR into master.")
        return "release"
    if head == repo.config.main_branch and base == repo.config.base_branch and repo.same_repo(pr):
        return "backfill"
    return None


def verify_backfill(repo, sha):
    version, published, legacy = repo.published_baseline()
    if legacy or published != sha or repo.branch(repo.config.main_branch) != sha:
        raise ReleaseError("Backfill must use master at the exact finalized npm release commit.")
    return version


def candidate_errors(source, head, version, commit, version_changes):
    if [parent["sha"] for parent in commit["parents"]] != [source]:
        return ["Release head must be exactly one commit on the pinned develop snapshot."]
    return version_changes(source, head, version)


def merge_errors(base, head, candidate, merge):
    errors = []
    if [parent["sha"] for parent in merge["parents"]] != [base, head]:
        errors.append("Release must be merged with a GitHub merge commit (master and PR head parents).")
    if merge["tree"]["sha"] != candidate["tree"]["sha"]:
        errors.append("The merge tree differs from the verified release candidate.")
    return errors


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def baseline_sha(version: str, npm_sha: str, tag_sha: str) -> str:
    if not _valid_sha(npm_sha) or not _valid_sha(tag_sha):
        raise ReleaseError("Cannot determine a valid npm gitHead and Git tag commit.")
    if npm_sha != tag_sha:
        raise ReleaseError(f"npm gitHead does not match the Git tag for v{version}.")
    return npm_sha


def version_key(version: str) -> tuple[int, ...]:
    if not STABLE_VERSION.fullmatch(version):
        raise ReleaseError(f"Expected a stable version, got {version!r}.")
    return tuple(map(int, version.split(".")))


def _release_flags(release: dict) -> tuple[bool, bool]:
    draft = release.get("draft")
    prerelease = release.get("prerelease")
    if not isinstance(draft, bool) or not isinstance(prerelease, bool):
        raise ReleaseError(f"GitHub release {release['tag_name']} must have boolean draft and prerelease fields.")
    return draft, prerelease


def matching_release(releases: list[dict], version: str) -> dict:
    matches = [release for release in releases if release.get("tag_name") == f"v{version}"]
    if len(matches) != 1:
        raise ReleaseError(f"Expected exactly one stable GitHub release for v{version}.")
    (release,) = matches
    _, prerelease = _release_flags(release)
    if prerelease:
        raise ReleaseError(f"Expected exactly one stable GitHub release for v{version}.")
    return release


def _valid_npm_metadata(data: object) -> bool:
    return (
        isinstance(data, dict)
        and data.get("name") == NPM_PACKAGE
        and isinstance(data.get("version"), str)
        and _valid_sha(data.get("gitHead"))
    )


class ReleaseRepository:
    def __init__(self, token: str, config: release_config.ReleaseConfig | None = None):
        self.token = token
        self.config = config or release_config.load()

    def get(self, path: str):
        return self.request(path, "GET")

    def request(self, path: str, method: str, body: dict | None = None):
        request = Request(
            f"https://api.github.com/repos/{self.config.full_name}/{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json"},
            method=method,
        )
        with urlopen(request, timeout=30) as response:
            return None if response.status == 204 else json.load(response)

    @contextmanager
    def draft_lock(self, sha: str):
        """GitHub's create-if-absent ref serializes draft replacement and PR creation."""
        try:
            self.request("git/refs", "POST", {"ref": DRAFT_LOCK_REF, "sha": sha})
        except HTTPError as error:
            if error.code not in (409, 422):
                raise
            raise ReleaseError("Cannot acquire the stable release draft lock; wait for draft/prepare jobs before retrying.") from error
        try:
            yield
        finally:
            self.request(f"git/{DRAFT_LOCK_REF}", "DELETE")

    def paginate(self, path: str, **filters):
        for page in range(1, 10001):
            query = urlencode({**filters, "per_page": 100, "page": page})
            items = self.get(f"{path}?{query}")
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ReleaseError(f"GitHub returned an invalid page for {path}.")
            yield from items
            if len(items) < 100:
                return
        raise ReleaseError(f"Unable to finish paginating {path}.")

    def branch(self, name: str) -> str:
        return self.get(f"git/ref/heads/{quote(name)}")["object"]["sha"]

    def commit(self, sha: str) -> dict:
        return self.get(f"git/commits/{sha}")

    def contains(self, ancestor: str, head: str) -> bool:
        if ancestor == head:
            return True
        comparison = self.get(f"compare/{ancestor}...{head}?per_page=1")
        return comparison["merge_base_commit"]["sha"] == ancestor

    def unshipped_commits(self, baseline: str, source: str) -> set[str]:
        if baseline == source:
            return set()
        commits = set()
        for page in range(1, 10001):
            comparison = self.get(f"compare/{baseline}...{source}?per_page=100&page={page}")
            if comparison["merge_base_commit"]["sha"] != baseline:
                raise ReleaseError("Published baseline is not in the draft snapshot's history.")
            commits.update(commit["sha"] for commit in comparison["commits"])
            if len(commits) == comparison["total_commits"]:
                return commits
            if len(comparison["commits"]) < 100:
                break
        raise ReleaseError("Cannot enumerate the complete unpublished commit range.")

    def tag(self, version: str) -> str:
        target = self.get(f"git/ref/tags/v{version}")["object"]
        for _ in range(10):
            if target["type"] == "commit":
                return target["sha"]
            if target["type"] != "tag":
                break
            target = self.get(f"git/tags/{target['sha']}")["object"]
        raise ReleaseError(f"Tag v{version} does not resolve to a commit.")

    def same_repo(self, pr: dict) -> bool:
        return all((pr.get(side, {}).get("repo") or {}).get("full_name") == self.config.full_name for side in ("head", "base"))

    def releases(self) -> list[dict]:
        return list(self.paginate("releases"))

    def release(self, version: str) -> dict:
        return matching_release(self.releases(), version)

    def open_releases(self):
        for pr in self.paginate("pulls", state="open", base=self.config.main_branch):
            if self.same_repo(pr) and STABLE_BRANCH.fullmatch(pr["head"]["ref"]):
                yield pr

    def npm(self, version: str = "latest") -> dict:
        package = quote(NPM_PACKAGE, safe="")
        with urlopen(f"https://registry.npmjs.org/{package}/{quote(version, safe='')}", timeout=30) as response:
            try:
                return json.load(response)
            except ValueError as error:
                raise ReleaseError(f"npm returned invalid JSON for {version}.") from error

    def npm_version(self, version: str) -> dict | None:
        try:
            data = self.npm(version)
        except HTTPError as error:
            if error.code == 404:
                try:
                    result = json.load(error)
                except ValueError:
                    raise ReleaseError("npm returned an unrecognized version-not-found response.") from error
                if result == f"version not found: {version}":
                    return None
            raise
        if not _valid_npm_metadata(data) or data["version"] != version:
            raise ReleaseError(f"npm returned invalid metadata for v{version}; expected package, version and gitHead.")
        return data

    def published_baseline(self) -> tuple[str, str, bool]:
        npm = self.npm()
        if not _valid_npm_metadata(npm):
            raise ReleaseError("npm latest returned invalid metadata; expected package, version and gitHead.")
        version = npm["version"]
        npm_version_key = version_key(version)
        releases = self.releases()
        release = matching_release(releases, version)
        if release["draft"]:
            raise ReleasePending(f"npm v{version} is awaiting GitHub release finalization.")
        for item in releases:
            tag = item.get("tag_name") or ""
            if tag.startswith("v") and STABLE_VERSION.fullmatch(tag[1:]) and version_key(tag[1:]) > npm_version_key:
                draft, prerelease = _release_flags(item)
                if not draft and not prerelease:
                    raise ReleaseError(f"GitHub has a newer published stable release ({tag}) than npm latest (v{version}).")
        sha = baseline_sha(version, npm["gitHead"], self.tag(version))
        return version, sha, False

    def ready(self, master: str, develop: str) -> tuple[str, str, bool]:
        version, baseline, legacy = self.published_baseline()
        if master != baseline:
            raise ReleasePending("Master differs from the published baseline; finish or recover the prior publication.")
        if not self.contains(master, develop):
            raise ReleasePending("Develop does not contain the published master commit; merge the backfill first.")
        return version, baseline, legacy
