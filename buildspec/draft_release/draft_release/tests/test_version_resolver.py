"""Tests for version_resolver module."""

from pathlib import Path

import pytest

from ..config_loader import ConfigLoader
from ..version_resolver import (
    PRLabelExtractor,
    VersionResolver,
)


@pytest.mark.parametrize(("labels", "expected"), [
    (["version:minor", "version:major", "version:patch"], "major"),
    (["version:minor", "version:patch"], "minor"),
    (["version:patch"], "patch"),
    (["notes:measure-update"], "patch"),
])
def test_highest_bump(labels, expected):
    config = ConfigLoader(Path(__file__).parents[2] / "config.yml").load()
    prs = [{"labels": [{"name": label}]} for label in labels]
    assert VersionResolver(config.version_resolver).resolve_from_prs(prs) == expected


class TestVersionResolver:
    """Tests for VersionResolver class."""

    def test_resolve_from_prs_major(self):
        """Test resolving major version bump from PR labels."""
        config = {
            "patch": {"labels": ["fix", "bugfix"]},
            "minor": {"labels": ["feat", "feature"]},
            "major": {"labels": ["breaking", "breaking-change"]},
            "default": "patch",
        }
        resolver = VersionResolver(config)

        prs = [
            {"labels": [{"name": "feat"}]},
            {"labels": [{"name": "breaking"}]},
        ]

        result = resolver.resolve_from_prs(prs)
        assert result == "major"

    def test_resolve_from_prs_minor(self):
        """Test resolving minor version bump from PR labels."""
        config = {
            "patch": {"labels": ["fix", "bugfix"]},
            "minor": {"labels": ["feat", "feature"]},
            "major": {"labels": ["breaking", "breaking-change"]},
            "default": "patch",
        }
        resolver = VersionResolver(config)

        prs = [
            {"labels": [{"name": "fix"}]},
            {"labels": [{"name": "feat"}]},
        ]

        result = resolver.resolve_from_prs(prs)
        assert result == "minor"

    def test_resolve_from_prs_default_when_no_labels(self):
        """Test default when PRs have no labels."""
        config = {
            "patch": {"labels": ["fix", "bugfix"]},
            "minor": {"labels": ["feat", "feature"]},
            "major": {"labels": ["breaking", "breaking-change"]},
            "default": "patch",
        }
        resolver = VersionResolver(config)

        prs = [
            {"labels": []},
            {"labels": []},
        ]

        result = resolver.resolve_from_prs(prs)
        assert result == "patch"

    def test_resolve_from_prs_default_when_no_matching_labels(self):
        """Test default when PR labels don't match any configured labels."""
        config = {
            "patch": {"labels": ["fix", "bugfix"]},
            "minor": {"labels": ["feat", "feature"]},
            "major": {"labels": ["breaking", "breaking-change"]},
            "default": "minor",
        }
        resolver = VersionResolver(config)

        prs = [
            {"labels": [{"name": "docs"}]},
            {"labels": [{"name": "refactor"}]},
        ]

        result = resolver.resolve_from_prs(prs)
        assert result == "minor"


class TestPRLabelExtractor:
    """Tests for PRLabelExtractor class."""

    def test_extract_bump_from_pr(self):
        """Test extracting bump type from PR with matching label."""
        extractor = PRLabelExtractor()
        label_to_bump = {
            "fix": "patch",
            "feat": "minor",
            "breaking": "major",
        }

        pr = {"labels": [{"name": "feat"}]}

        result = extractor.extract_bump_from_pr(pr, label_to_bump)
        assert result == "minor"

    def test_extract_bump_from_pr_no_match(self):
        """Test extracting bump when no label matches."""
        extractor = PRLabelExtractor()
        label_to_bump = {
            "fix": "patch",
            "feat": "minor",
            "breaking": "major",
        }

        pr = {"labels": [{"name": "docs"}]}

        result = extractor.extract_bump_from_pr(pr, label_to_bump)
        assert result is None

    def test_extract_bump_from_pr_empty_labels(self):
        """Test extracting bump when PR has empty labels list."""
        extractor = PRLabelExtractor()
        label_to_bump = {
            "fix": "patch",
            "feat": "minor",
            "breaking": "major",
        }

        pr = {"labels": []}

        result = extractor.extract_bump_from_pr(pr, label_to_bump)
        assert result is None


class TestFullResolveFlow:
    """Integration tests for full resolve flow."""

    def test_full_resolve_flow(self):
        """Test full flow from config to resolved version."""
        config = {
            "patch": {"labels": ["fix", "bugfix", "hotfix"]},
            "minor": {"labels": ["feat", "feature", "enhancement"]},
            "major": {"labels": ["breaking", "breaking-change", "major"]},
            "default": "patch",
        }
        resolver = VersionResolver(config)

        # Multiple PRs with different bump types
        prs = [
            {"labels": [{"name": "fix"}]},
            {"labels": [{"name": "enhancement"}]},
            {"labels": [{"name": "docs"}]},
        ]

        result = resolver.resolve_from_prs(prs)
        # minor (2) > patch (1), so should return minor
        assert result == "minor"

    def test_has_category_label(self):
        """Test checking if PR has a category label."""
        extractor = PRLabelExtractor()
        category_labels = {"feat", "feature", "enhancement"}

        pr_with_label = {"labels": [{"name": "feat"}]}
        pr_without_label = {"labels": [{"name": "fix"}]}
        pr_empty_labels = {"labels": []}

        assert extractor.has_category_label(pr_with_label, category_labels) is True
        assert extractor.has_category_label(pr_without_label, category_labels) is False
        assert extractor.has_category_label(pr_empty_labels, category_labels) is False
