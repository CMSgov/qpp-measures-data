"""Tests for changelog_builder module."""

from pathlib import Path

import pytest

from ..changelog_builder import ChangeRenderer, ChangelogBuilder
from ..config_loader import ConfigLoader


@pytest.mark.parametrize("benchmark", [False, True])
def test_measures_categories_and_escaping(benchmark):
    config = ConfigLoader(Path(__file__).parents[2] / "config.yml").load()
    builder = ChangelogBuilder(config.categories, config.change_template, config.change_title_escapes)
    labels = ["notes:measure-update", "notes:mvp-update"]
    if benchmark:
        labels.append("notes:benchmark-update")
    pr = {"number": 42, "title": r"Update \<*_& $AUTHOR $NUMBER", "user": {"login": "janedoe"},
          "labels": [{"name": label} for label in labels]}

    entry = r"- Update \\\<\*\_\& $AUTHOR $NUMBER @janedoe (#42)"
    expected = f"## 📏 Measure & MVP Updates\n\n{entry}"
    if benchmark:
        expected += f"\n\n## 📍 Benchmark Updates\n\n{entry}"
    assert builder.build([pr]) == expected


def test_all_five_measures_categories_in_legacy_order():
    # Golden text from the Measures Data release contract; keep independent
    # of the retiring Actions files and of the config being exercised.
    config = ConfigLoader(Path(__file__).parents[2] / "config.yml").load()
    builder = ChangelogBuilder(config.categories, config.change_template, config.change_title_escapes)
    changes = [
        ("Maintenance", ["notes:chore"]),
        ("Dependencies", ["notes:dependencies"]),
        ("Fix", ["notes:bug-fix"]),
        ("Feature", ["notes:feature"]),
        ("Improve", ["notes:enhancement"]),
        ("Benchmarks", ["notes:benchmark-update"]),
        ("Measures", ["notes:measure-update"]),
        ("MVPs", ["notes:mvp-update"]),
    ]
    pulls = [{"number": number, "title": title, "user": {"login": "octocat"},
              "labels": [{"name": label} for label in labels]}
             for number, (title, labels) in enumerate(changes, 1)]
    assert builder.build(pulls) == (
        "## 📏 Measure & MVP Updates\n\n- Measures @octocat (#7)\n- MVPs @octocat (#8)"
        "\n\n## 📍 Benchmark Updates\n\n- Benchmarks @octocat (#6)"
        "\n\n## 🚀 Features\n\n- Feature @octocat (#4)\n- Improve @octocat (#5)"
        "\n\n## 🐛 Bug Fixes\n\n- Fix @octocat (#3)"
        "\n\n## 🧰 Maintenance\n\n- Maintenance @octocat (#1)\n- Dependencies @octocat (#2)"
    )


def test_matches_published_measures_release_example():
    config = ConfigLoader(Path(__file__).parents[2] / "config.yml").load()
    builder = ChangelogBuilder(config.categories, config.change_template, config.change_title_escapes)
    pr = {"number": 1105, "title": "QPPA-12156 & QPPA-12157: PY24 QCDR & Quality Strata Updates",
          "user": {"login": "john-manack"}, "labels": [{"name": "notes:measure-update"}]}
    bot_pr = {"number": 1103, "title": "chore(deps): bump @types/papaparse from 5.5.2 to 5.5.3",
              "user": {"login": "dependabot[bot]", "type": "Bot", "html_url": "https://github.com/apps/dependabot"},
              "labels": [{"name": "notes:dependencies"}]}
    assert builder.build([bot_pr, pr]) == (
        "## 📏 Measure & MVP Updates\n\n"
        r"- QPPA-12156 \& QPPA-12157: PY24 QCDR \& Quality Strata Updates @john-manack (#1105)"
        "\n\n## 🧰 Maintenance\n\n"
        "- chore(deps): bump @types/papaparse from 5.5.2 to 5.5.3 @[dependabot[bot]](https://github.com/apps/dependabot) (#1103)"
    )


def test_preserves_inline_code_and_uses_ghost_for_deleted_author():
    pr = {"number": 42, "title": "Update `A_B` & docs", "user": None}
    assert ChangeRenderer("- $TITLE @$AUTHOR (#$NUMBER)", "_&").render(pr) == (
        r"- Update `A_B` \& docs @ghost (#42)"
    )


class TestChangeRenderer:
    """Tests for ChangeRenderer class."""

    def test_render_pr_basic(self):
        """Test rendering a PR with basic placeholders."""
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        renderer = ChangeRenderer(template)

        pr = {
            "title": "Add new feature",
            "user": {"login": "johndoe"},
            "number": 123,
            "labels": []
        }

        result = renderer.render(pr)
        assert result == "- Add new feature @johndoe (#123)"

    def test_render_pr_with_special_chars(self):
        """Test rendering a PR with special characters in title."""
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        renderer = ChangeRenderer(template)

        pr = {
            "title": "Fix: Handle edge case with 'quotes' and \"double quotes\"",
            "user": {"login": "jane_doe"},
            "number": 456,
            "labels": []
        }

        result = renderer.render(pr)
        assert result == "- Fix: Handle edge case with 'quotes' and \"double quotes\" @jane_doe (#456)"


class TestChangelogBuilder:
    """Tests for ChangelogBuilder class."""

    def test_build_with_categories(self):
        """Test building changelog with categorized PRs."""
        categories = [
            {"title": "Features", "labels": ["enhancement", "feature"]},
            {"title": "Bug Fixes", "labels": ["bug", "fix"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Add login feature",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}]
            },
            {
                "title": "Fix memory leak",
                "user": {"login": "bob"},
                "number": 2,
                "labels": [{"name": "bug"}]
            },
        ]

        result = builder.build(prs)

        assert "## Features" in result
        assert "- Add login feature @alice (#1)" in result
        assert "## Bug Fixes" in result
        assert "- Fix memory leak @bob (#2)" in result

    def test_build_with_uncategorized(self):
        """Test building changelog with uncategorized PRs."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Add login feature",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}]
            },
            {
                "title": "Update README",
                "user": {"login": "charlie"},
                "number": 3,
                "labels": [{"name": "docs"}]
            },
        ]

        result = builder.build(prs)

        assert "## Features" in result
        assert "- Add login feature @alice (#1)" in result
        assert "- Update README @charlie (#3)" in result

    def test_build_empty_prs(self):
        """Test building changelog with empty PR list."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        result = builder.build([])

        assert result == "* No changes"

    def test_build_no_matching_categories(self):
        """Test building changelog when no PRs match any category."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Update docs",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "docs"}]
            },
        ]

        result = builder.build(prs)

        assert result == "- Update docs @alice (#1)"

    def test_build_pr_in_multiple_categories(self):
        """Test that PRs can appear in multiple categories."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
            {"title": "Internal", "labels": ["refactor", "internal"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Refactor and enhance auth",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}, {"name": "refactor"}]
            },
        ]

        result = builder.build(prs)

        # PR should appear in both categories
        assert result.count("- Refactor and enhance auth @alice (#1)") == 2
        assert "## Features" in result
        assert "## Internal" in result
