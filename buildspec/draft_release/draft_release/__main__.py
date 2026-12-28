#!/usr/bin/env python3
"""CLI entry point for draft release script.

Replicates release-drafter behavior using the GitHub REST API.

Requires:
  - uv package manager (https://docs.astral.sh/uv/)
  - Active virtual environment (uv venv)
  - GITHUB_TOKEN or GH_PAT env var (GitHub PAT with contents:write, pull-requests:read)
  - PyYAML package (uv pip install pyyaml)

Usage:
  uv run python -m draft_release

Or with activated venv:
  source .venv/bin/activate
  python -m draft_release
"""
import os
import shutil
import sys

from release_config import load


def _enforce_uv_environment():
    """Ensure running under uv with active virtual environment."""
    errors = []

    if not shutil.which("uv"):
        errors.append(
            "uv is required but not found.\n"
            "Install: https://docs.astral.sh/uv/getting-started/installation/"
        )

    if sys.prefix == sys.base_prefix:
        errors.append(
            "This script requires an active virtual environment.\n"
            "Create and activate:\n"
            "  uv venv\n"
            "  source .venv/bin/activate  # Linux/macOS\n"
            "  .venv\\Scripts\\activate     # Windows"
        )

    if errors:
        print("=" * 60, file=sys.stderr)
        print("ENVIRONMENT ERROR", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        for error in errors:
            print(f"\n{error}", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        sys.exit(1)


_enforce_uv_environment()

from .release_drafter import ReleaseDrafter, ReleaseDrafterError


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_PAT", "")
    debug = "--debug" in sys.argv

    if not token:
        print("ERROR: GITHUB_TOKEN or GH_PAT env var is required.", file=sys.stderr)
        return 1

    try:
        config = load()
        drafter = ReleaseDrafter(
            token=token,
            owner=config.owner,
            repo=config.repo,
            branch=config.base_branch,
        )
        release_url = drafter.run(debug=debug)
        if release_url:
            print(f"Current draft release: {release_url}")
        return 0
    except ReleaseDrafterError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"ERROR: Unexpected error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
