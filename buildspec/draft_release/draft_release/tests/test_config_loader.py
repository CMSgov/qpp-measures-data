"""Tests for config_loader module."""
import pytest
import tempfile
import os
from pathlib import Path

from ..config_loader import Config, ConfigLoader, ConfigError


class TestConfigCreation:
    """Test Config dataclass creation."""

    def test_config_creation(self):
        """Test Config dataclass can be created with valid data."""
        categories = [
            {"title": "Features", "labels": ["feat"]},
            {"title": "Bug Fixes", "labels": ["fix"]},
        ]
        change_template = "- $TITLE @$AUTHOR (#$NUMBER)"
        version_resolver = {
            "major": {"labels": ["version:major"]},
            "minor": {"labels": ["version:minor"]},
            "patch": {"labels": ["version:patch"]},
            "default": "patch",
        }

        config = Config(
            categories=categories,
            change_template=change_template,
            version_resolver=version_resolver,
        )

        assert config.categories == categories
        assert config.change_template == change_template
        assert config.version_resolver == version_resolver


class TestConfigLoader:
    """Test ConfigLoader class."""

    def test_load_valid_config(self):
        """Test loading a valid YAML config file."""
        config_content = """
categories:
  - title: 'Features'
    labels:
      - 'notes:feature'
  - title: 'Bug Fixes'
    labels:
      - 'notes:bug-fix'

change-template: '- $TITLE @$AUTHOR (#$NUMBER)'

version-resolver:
  major:
    labels:
      - 'version:major'
  minor:
    labels:
      - 'version:minor'
  patch:
    labels:
      - 'version:patch'
  default: patch
"""
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yml", delete=False
        ) as f:
            f.write(config_content)
            temp_path = f.name

        try:
            loader = ConfigLoader(temp_path)
            config = loader.load()

            assert len(config.categories) == 2
            assert config.categories[0]["title"] == "Features"
            assert "notes:feature" in config.categories[0]["labels"]
            assert config.change_template == "- $TITLE @$AUTHOR (#$NUMBER)"
            assert "major" in config.version_resolver
            assert config.version_resolver["default"] == "patch"
        finally:
            os.unlink(temp_path)

    def test_load_missing_file(self):
        """Test loading a non-existent file raises ConfigError."""
        loader = ConfigLoader("/nonexistent/path/config.yml")

        with pytest.raises(ConfigError) as exc_info:
            loader.load()

        assert "not found" in str(exc_info.value).lower()

    def test_load_invalid_yaml(self):
        """Test loading invalid YAML raises ConfigError."""
        invalid_yaml = "this: is: invalid: yaml: structure:"
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yml", delete=False
        ) as f:
            f.write(invalid_yaml)
            temp_path = f.name

        try:
            loader = ConfigLoader(temp_path)

            with pytest.raises(ConfigError) as exc_info:
                loader.load()

            assert "yaml" in str(exc_info.value).lower()
        finally:
            os.unlink(temp_path)

    def test_build_label_to_bump_map(self):
        """Test building label to bump type mapping."""
        version_resolver = {
            "major": {"labels": ["version:major"]},
            "minor": {"labels": ["version:minor"]},
            "patch": {"labels": ["version:patch"]},
            "default": "patch",
        }

        result = ConfigLoader.build_label_to_bump_map(version_resolver)

        assert result["version:major"] == "major"
        assert result["version:minor"] == "minor"
        assert result["version:patch"] == "patch"

    def test_get_all_category_labels(self):
        """Test extracting all labels from categories."""
        categories = [
            {"title": "Features", "labels": ["notes:feature", "notes:enhancement"]},
            {"title": "Bug Fixes", "labels": ["notes:bug-fix"]},
            {"title": "Maintenance", "labels": ["notes:chore", "notes:dependencies"]},
        ]

        result = ConfigLoader.get_all_category_labels(categories)

        assert result == {
            "notes:feature",
            "notes:enhancement",
            "notes:bug-fix",
            "notes:chore",
            "notes:dependencies",
        }