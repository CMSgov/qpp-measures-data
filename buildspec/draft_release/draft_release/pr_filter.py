"""Select develop PRs first included in the candidate snapshot."""

from release_validation import STABLE_BRANCH


class PRFilter:
    def get_snapshot_prs(self, prs, unshipped_commits, main_branch, repo):
        selected = []
        seen = set()
        for pr in prs:
            if not pr.get("merged_at") or pr.get("merge_commit_sha") not in unshipped_commits:
                continue
            head = pr["head"]
            same_repo = (head.get("repo") or {}).get("full_name") == repo
            if same_repo and (head["ref"] == main_branch or STABLE_BRANCH.fullmatch(head["ref"])):
                continue
            if pr["number"] not in seen:
                selected.append(pr)
                seen.add(pr["number"])
        return sorted(selected, key=lambda pr: (pr["merged_at"], pr["number"]), reverse=True)
