"""Semver utility functions."""
import re

SEMVER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def semver_coerce(tag: str) -> tuple[int, int, int] | None:
    """Extract (major, minor, patch) from a tag string, or None if invalid."""
    m = SEMVER_RE.search(tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def semver_format(version: tuple[int, int, int]) -> str:
    """Format a (major, minor, patch) tuple as a dotted string."""
    return f"{version[0]}.{version[1]}.{version[2]}"


def semver_inc(version: tuple[int, int, int], bump: str) -> tuple[int, int, int]:
    """Increment a semver tuple by the given bump type."""
    if bump not in ("major", "minor", "patch"):
        raise ValueError(f"Invalid bump type: {bump}")
    major, minor, patch = version
    if bump == "major":
        return (major + 1, 0, 0)
    if bump == "minor":
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)