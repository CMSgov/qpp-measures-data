---
title: "[QPPA-12447] Migrate qpp-measures-data PR Label Validation, Release Drafting, and npm Publishing from GitHub Actions to AWS CodeBuild - CMS OC JIRA"
source: "https://jira.cms.gov/browse/QPPA-12447"
author:
published: 2026-12-22
created: 2026-12-28
description:
tags:
  - "clippings"
---
Migrate the existing qpp-measures-data GitHub Actions release automation to AWS CodeBuild, following the release framework recently implemented in [qpp-shared-logger-node](https://github.com/CMSgov/qpp-shared-logger-node "Follow link") under **[~~QPPA-12360~~](https://jira.cms.gov/browse/QPPA-12360 "Implement buildspec file - Shared Logger Draft Release")**.

This effort will standardize the release process across QPP shared libraries while preserving the repository-specific release requirements and downstream integrations.

### Scope

- **PR Label Validation:** Migrate release notes and semantic version label enforcement to CodeBuild, retaining measures, MVP, and benchmark-specific labels.
- **Release Drafting:** Automate GitHub draft release creation, release note categorization, and semantic version resolution based on merged PRs.
- **Release Preparation:** Introduce automated release branch creation, package version updates, and release PRs targeting master.
- **npm Publication:** Implement stable and beta publication workflows using npm staging and manual 2FA approval, consistent with the shared logger implementation.
- **Post-Release Automation:** Preserve Slack notifications, downstream repository dispatches to qpp-submissions-api, beta version tracking, and branch synchronization.
- **Infrastructure and Cleanup:** Configure the necessary CodeBuild projects, webhooks, permissions, and credentials, and retire the superseded GitHub Actions workflows.

### Acceptance Criteria

- \[ \] PR label validation is enforced through CodeBuild.
- \[ \] GitHub draft releases are automatically generated and updated on pushes to develop.
- \[ \] Release notes retain existing repository-specific categories and versioning rules.
- \[ \] Stable releases follow the shared logger's release PR, npm staging, approval, finalization, and backfill process.
- \[ \] Beta releases can be initiated manually through CodeBuild.
- \[ \] Existing downstream notifications and integrations remain functional.
- \[ \] Stable and beta release workflows are validated end-to-end.
- \[ \] Superseded GitHub Actions workflows are removed or disabled.
- \[ \] Release documentation is updated to reflect the new process, including manual approval and recovery procedures.

### Reference

- **Related Jira:** [~~QPPA-12360~~](https://jira.cms.gov/browse/QPPA-12360 "Implement buildspec file - Shared Logger Draft Release")
- **Reference Implementation:** [qpp-shared-logger-node Release Process](https://github.com/CMSgov/qpp-shared-logger-node/blob/develop/docs/RELEASE_PROCESS.md "Follow link")