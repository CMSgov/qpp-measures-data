"""Draft releases for changes present in develop but absent from npm."""

from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError

import release_config
from check_release_pr import check_only_version_files_changed
from release_validation import (
    DRAFT_OWNER_MARKER, SHA, SOURCE_MARKER, STABLE_BRANCH, STABLE_VERSION,
    ReleaseError, ReleasePending, ReleaseRepository, candidate_errors, checked_draft_source,
    draft_snapshot, version_key,
)

from .changelog_builder import ChangelogBuilder
from .config_loader import ConfigLoader
from .pr_filter import PRFilter
from .semver_utils import semver_format, semver_inc
from .version_resolver import VersionResolver


def _is_managed(draft):
    body = draft.get("body")
    marker = SOURCE_MARKER.search(body) if isinstance(body, str) else None
    return marker is not None and marker["owner"] is not None


def _require_unreserved_tag(repo, tag):
    try:
        # An annotated ref is already occupied; there is no reason to dereference it.
        repo.get(f"git/ref/tags/{tag}")
    except HTTPError as error:
        if error.code == 404:
            return
        raise
    raise ReleaseDrafterError(f"Git tag {tag} already exists; reconcile the tag before drafting.")


class ReleaseDrafterError(Exception):
    """The drafter cannot reconcile the current release state."""


class ReleaseDrafter:
    def __init__(self, token, config_path=None, branch=None, owner=None, repo=None):
        if not token:
            raise ReleaseDrafterError("GitHub token is required")
        self.token = token
        self.config_path = Path(config_path) if config_path is not None else Path(__file__).parent.parent / "config.yml"
        config = release_config.load()
        self.branch = branch or config.base_branch
        self.owner = owner or config.owner
        self.repo = repo or config.repo
        self.repo_config = replace(config, owner=self.owner, repo=self.repo, base_branch=self.branch)

    def _eligible_draft(self, release):
        tag = release.get("tag_name") or ""
        return (release.get("draft") is True and release.get("prerelease") is False
                and release.get("target_commitish") == self.branch
                and tag.startswith("v") and STABLE_VERSION.fullmatch(tag[1:]) is not None)

    def _validate_draft_identity(self, draft):
        if (not isinstance(draft, dict) or type(draft.get("id")) is not int or draft["id"] <= 0
                or not isinstance(draft.get("tag_name"), str) or not draft["tag_name"]
                or not isinstance(draft.get("html_url"), str) or not draft["html_url"].strip()):
            raise ReleaseDrafterError("GitHub release response is missing its draft ID, tag, or URL.")

    def run(self, debug=False):
        config = ConfigLoader(self.config_path).load()
        repo = ReleaseRepository(self.token, self.repo_config)
        # Ref creation needs an existing commit. Use master as the lock anchor so
        # develop is read exactly once, after we hold the lock.
        anchor = repo.branch(repo.config.main_branch)
        with repo.draft_lock(anchor):
            result = self._refresh(repo, config, debug)
        if result:
            action, draft, source = result
            print(f"{action} draft {draft['id']} for {draft['tag_name']} at snapshot {source}.")
            return draft["html_url"]
        return None

    def _refresh(self, repo, config, debug):
        active = list(repo.open_releases())
        if active:
            if len(active) != 1:
                raise ReleaseDrafterError("Multiple release PRs are active; resolve them before drafting again.")
            version = STABLE_BRANCH.fullmatch(active[0]["head"]["ref"])[1]
            draft = repo.release(version)
            self._validate_draft_identity(draft)
            if not self._eligible_draft(draft) or not _is_managed(draft):
                raise ReleaseDrafterError("The active release PR has no eligible managed draft.")
            source = checked_draft_source(active[0], draft, self.branch)
            _require_unreserved_tag(repo, draft["tag_name"])
            return "Preserved active", draft, source

        source = repo.branch(self.branch)
        if debug:
            print(f"Pinned {self.branch} at {source}.")
        master_sha = repo.branch(repo.config.main_branch)
        releases = repo.releases()
        eligible = [release for release in releases if self._eligible_draft(release)]
        if len(eligible) > 1:
            raise ReleaseDrafterError("Multiple eligible drafts; resolve the ambiguity before drafting again.")
        draft = eligible[0] if eligible else None
        if draft and not _is_managed(draft):
            raise ReleaseDrafterError(f"Found unmanaged stable develop draft {draft['tag_name']}; maintainer reconciliation is required.")
        if draft:
            self._validate_draft_identity(draft)
            pinned = self._prepared_snapshot(repo, draft, master_sha, source)
            if pinned is not None:
                return "Preserved prepared", draft, pinned

        try:
            previous, baseline, _ = repo.ready(master_sha, source)
        except ReleasePending as error:
            print(f"Draft deferred: {error}")
            return None

        unshipped = repo.unshipped_commits(baseline, source)
        develop_prs = repo.paginate("pulls", state="closed", base=self.branch)
        merged_prs = PRFilter().get_snapshot_prs(develop_prs, unshipped, repo.config.main_branch, repo.config.full_name)
        if not merged_prs:
            print("No unshipped develop PRs; no new draft.")
            return None

        bump = VersionResolver(config.version_resolver).resolve_from_prs(merged_prs)
        tag = "v" + semver_format(semver_inc(version_key(previous), bump))
        builder = ChangelogBuilder(config.categories, config.change_template, config.change_title_escapes)
        notes = builder.build(merged_prs).strip()
        return self._save_draft(repo, releases, draft, tag, source, notes)

    def _prepared_snapshot(self, repo, draft, master, develop):
        tag = draft["tag_name"]
        branch = f"release/{tag}"
        try:
            head = repo.branch(branch)
        except HTTPError as error:
            if error.code == 404:
                return None
            raise

        source, _ = draft_snapshot(draft)
        try:
            if not isinstance(head, str) or not SHA.fullmatch(head):
                raise ReleaseError("GitHub did not return a valid release branch head.")
            if not repo.contains(source, develop) or not repo.contains(master, source):
                raise ReleaseError("The pinned snapshot must be on develop and contain master.")
            errors = candidate_errors(
                source, head, tag[1:], repo.commit(head),
                lambda base, tip, version: check_only_version_files_changed(repo, base, tip, version),
            )
            if errors:
                raise ReleaseError(" ".join(errors))
        except ReleaseError as error:
            raise ReleaseDrafterError(f"Cannot preserve {branch}; reconcile the branch and draft: {error}") from error
        _require_unreserved_tag(repo, tag)
        return source

    def _save_draft(self, repo, releases, draft, tag, source, notes):
        if any(release is not draft and release.get("tag_name") == tag for release in releases):
            raise ReleaseDrafterError(f"Another GitHub release already uses {tag}; resolve the tag conflict before drafting.")
        _require_unreserved_tag(repo, tag)
        if draft:
            if draft["tag_name"] == tag and draft_snapshot(draft) == (source, notes):
                return "Kept matching", draft, source

        payload = {"tag_name": tag, "target_commitish": self.branch, "name": tag,
                   "body": f"{notes}\n\n{DRAFT_OWNER_MARKER}\n<!-- source-sha: {source} -->\n",
                   "draft": True, "prerelease": False}
        if draft:
            result = repo.request(f"releases/{draft['id']}", "PATCH", payload)
        else:
            result = repo.request("releases", "POST", payload)
        self._validate_draft_identity(result)
        if draft and result["id"] != draft["id"]:
            raise ReleaseDrafterError("GitHub release response returned a different draft ID after update.")
        if (not self._eligible_draft(result) or result["tag_name"] != tag or not _is_managed(result)
                or draft_snapshot(result) != (source, notes)):
            raise ReleaseDrafterError("GitHub release response does not match the requested draft status, tag, target, or snapshot and notes.")
        return "Updated" if draft else "Created", result, source
