# Draft Release Script

Automated release drafting for qpp-measures-data using the GitHub API. Ported from `CMSgov/qpp-shared-logger-node` at `fab33ef`.

## Overview

This script replicates release-drafter behavior by:
- Fetching merged PRs since the last release
- Determining version bump from PR labels
- Generating categorized changelog
- Creating draft GitHub releases

## Project Structure

```
buildspec/draft_release/
├── pyproject.toml          # Project metadata and tool config
├── uv.lock                 # Locked dependencies
├── config.yml              # Release drafter configuration
├── README.md
└── draft_release/          # Python package
    ├── __init__.py
    ├── __main__.py         # CLI entry point
    ├── semver_utils.py     # Semver parsing and manipulation
    ├── github_client.py    # GitHub API client with error handling
    ├── config_loader.py    # YAML configuration loading
    ├── version_resolver.py # Determines version bump from PR labels
    ├── changelog_builder.py# Generates changelog from PRs
    ├── pr_filter.py        # Filters PRs by the unpublished commit range
    ├── release_drafter.py  # Main orchestrator
    └── tests/
        └── test_*.py
```

## Prerequisites

- [uv](https://docs.astral.sh/uv/) - Modern Python package manager
- GitHub personal access token with `contents:write` and `pull-requests:read` permissions

## Installation

### 1. Install uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

See: https://docs.astral.sh/uv/getting-started/installation/

### 2. Install dependencies

```bash
cd buildspec/draft_release
uv sync
```

## Usage

```bash
cd buildspec/draft_release
export GITHUB_TOKEN=your_github_token_here
export PYTHONPATH="$(cd ../../scripts && pwd)"
uv run python -m draft_release
```

With debug output:

```bash
uv run python -m draft_release --debug
```

## Environment Variables

- `GITHUB_TOKEN` or `GH_PAT`: GitHub personal access token with:
  - `contents:write` permission
  - `pull-requests:read` permission

- `GITHUB_OWNER`: GitHub repository owner (default: `CMSgov`).
- `GITHUB_REPO`: GitHub repository name (default: `qpp-measures-data`).
- `RELEASE_BASE_BRANCH`: branch targeted by draft releases (default: `develop`).
- `RELEASE_MAIN_BRANCH`: stable release branch checked against npm (default: `master`).
- `PYTHONPATH`: this repository's `scripts/` directory, which provides the shared release validation. The CodeBuild buildspec sets it automatically.

## Configuration

Edit `config.yml` to customize:

```yaml
# Categories for organizing release notes
categories:
  - title: '🚀 Features'
    labels:
      - 'notes:feature'
      - 'notes:enhancement'
  - title: '🐛 Bug Fixes'
    labels:
      - 'notes:bug-fix'

# Template for each changelog entry
change-template: '- $TITLE @$AUTHOR (#$NUMBER)'
change-title-escapes: '\<*_&'

# Version bump rules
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
```

## How It Works

1. Acquire the shared `automation/stable-release-draft-lock` ref and preserve any active release PR's draft.
2. Read the remote `develop` commit once. Verify the last stable version against npm, GitHub and `master`. If publication or backfill is pending, defer drafting.
3. Use commit ancestry to find merged `develop` PRs in that snapshot that have not shipped. Exclude same-repository release and backfill PRs.
4. Resolve the bump from labels and build the changelog. Create a stable `develop` draft with the pinned SHA or refresh one identified by the Measures Data ownership marker immediately before the source marker. Keep an exact match. Existing Git tags, conflicting releases, unmanaged stable `develop` drafts and ambiguous candidates stop the job. With no unshipped PRs, create no draft.

Before cutover, pause and drain the old writers, and have a maintainer review any existing stable `develop` drafts and linked release PRs. Resolve ownership and version conflicts explicitly: preserve human drafts outside the stable `develop` draft selection and free any conflicting tag. Retire obsolete automation drafts only with maintainer approval. Do not add ownership markers to existing drafts to bypass reconciliation. The new job leaves unidentified drafts unchanged.

## PR Labels

### Version Labels (determine bump type):
- `version:major` - Breaking changes (x.0.0)
- `version:minor` - New features (0.x.0)
- `version:patch` - Bug fixes (0.0.x)

### Category Labels (organize changelog):
- `notes:measure-update` and `notes:mvp-update` - Measure & MVP Updates
- `notes:benchmark-update` - Benchmark Updates
- `notes:feature` - New features
- `notes:enhancement` - Improvements
- `notes:bug-fix` - Bug fixes
- `notes:chore` - Maintenance
- `notes:dependencies` - Dependency updates

## Testing

```bash
cd buildspec/draft_release
uv run --extra dev pytest
```

Run a specific test file:

```bash
uv run --extra dev pytest draft_release/tests/test_semver.py -v
```

## API Usage

```python
from draft_release import ReleaseDrafter

drafter = ReleaseDrafter(
    token="your_token",
    config_path="path/to/config.yml",
    branch="develop",
    owner="CMSgov",
    repo="qpp-measures-data"
)

release_url = drafter.run()
print(f"Created: {release_url}")
```

## Error Handling

The CLI exits nonzero on configuration, API or release-state errors, including lock contention. It logs a deferred run when publication or backfill is pending, and logs the snapshot SHA, version and draft ID after successfully releasing the lock for a created, updated or preserved draft.
