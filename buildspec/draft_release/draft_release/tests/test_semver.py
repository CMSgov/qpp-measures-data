"""Tests for semver utilities."""
import pytest

from ..semver_utils import semver_coerce, semver_format, semver_inc


class TestSemverCoerce:
    def test_semver_coerce_with_v_prefix(self):
        """Extract semver from tag with v prefix."""
        result = semver_coerce("v1.2.3")
        assert result == (1, 2, 3)

    def test_semver_coerce_without_v_prefix(self):
        """Extract semver from tag without v prefix."""
        result = semver_coerce("2.0.0")
        assert result == (2, 0, 0)

    def test_semver_coerce_invalid(self):
        """Return None for invalid semver string."""
        result = semver_coerce("invalid")
        assert result is None


class TestSemverFormat:
    def test_semver_format(self):
        """Format tuple as dotted string."""
        result = semver_format((1, 2, 3))
        assert result == "1.2.3"


class TestSemverInc:
    def test_semver_inc_major(self):
        """Increment major version."""
        result = semver_inc((1, 2, 3), "major")
        assert result == (2, 0, 0)

    def test_semver_inc_minor(self):
        """Increment minor version."""
        result = semver_inc((1, 2, 3), "minor")
        assert result == (1, 3, 0)

    def test_semver_inc_patch(self):
        """Increment patch version."""
        result = semver_inc((1, 2, 3), "patch")
        assert result == (1, 2, 4)

    def test_semver_inc_invalid(self):
        """Raise ValueError for invalid bump type."""
        with pytest.raises(ValueError):
            semver_inc((1, 2, 3), "invalid")