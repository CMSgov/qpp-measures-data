from ..pr_filter import PRFilter


def test_snapshot_filter_excludes_shipped_changes_future_changes_and_backfill():
    local_repo = {"full_name": "CMSgov/logger"}
    prs = [
        {"number": 1, "merged_at": "2026-12-01T00:00:00Z", "merge_commit_sha": "shipped", "head": {"ref": "feature"}},
        {"number": 2, "merged_at": "2026-12-02T00:00:00Z", "merge_commit_sha": "unshipped", "head": {"ref": "feature"}},
        {"number": 3, "merged_at": "2026-12-03T00:00:00Z", "merge_commit_sha": "sync", "head": {"ref": "master", "repo": local_repo}},
        {"number": 4, "merged_at": "2026-12-04T00:00:00Z", "merge_commit_sha": "future", "head": {"ref": "feature"}},
        {"number": 5, "merged_at": "2026-12-04T00:00:00Z", "merge_commit_sha": "legacy", "head": {"ref": "release/v1.2.3", "repo": local_repo}},
        {"number": 6, "merged_at": "2026-12-04T00:00:00Z", "merge_commit_sha": "fork", "head": {"ref": "master", "repo": {"full_name": "fork/logger"}}},
        {"number": 7, "merged_at": None, "merge_commit_sha": "unmerged", "head": {"ref": "feature"}},
    ]
    result = PRFilter().get_snapshot_prs(prs, {"unshipped", "sync", "legacy", "fork", "unmerged"}, "master", "CMSgov/logger")
    assert [pr["number"] for pr in result] == [6, 2]


def test_snapshot_filter_deduplicates_paginated_results_and_orders_by_merge_time():
    first = {"number": 5, "merged_at": "2026-12-02T00:00:00Z", "merge_commit_sha": "a", "head": {"ref": "feature"}}
    newest = {"number": 1, "merged_at": "2026-12-03T00:00:00Z", "merge_commit_sha": "b", "head": {"ref": "other"}}
    assert PRFilter().get_snapshot_prs([first, newest, first], {"a", "b"}, "master", "CMSgov/qpp-measures-data") == [newest, first]
