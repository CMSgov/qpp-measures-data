"""Version resolver module for determining semver bump type from PR labels."""

from typing import Optional


class VersionResolver:
    """Resolves semver bump type from PR labels."""

    PRIORITY_MAP = {"patch": 1, "minor": 2, "major": 3}

    def __init__(self, version_resolver_config: dict):
        self._config = version_resolver_config
        self._label_to_key: dict[str, str] = {}
        for key in ("patch", "minor", "major"):
            for label in version_resolver_config.get(key, {}).get("labels", []):
                self._label_to_key[label] = key
        self._default = version_resolver_config.get("default", "patch")

    def resolve_from_prs(self, prs: list[dict]) -> str:
        priorities = []
        for pr in prs:
            for label in pr.get("labels", []):
                label_name = label.get("name", "")
                if label_name in self._label_to_key:
                    key = self._label_to_key[label_name]
                    priorities.append(self.PRIORITY_MAP[key])

        if not priorities:
            return self._default

        max_priority = max(priorities)
        for k, v in self.PRIORITY_MAP.items():
            if v == max_priority:
                return k

        return self._default


class PRLabelExtractor:
    """Extracts version bump information from PR labels."""

    def extract_bump_from_pr(
        self, pr: dict, label_to_bump: dict[str, str]
    ) -> Optional[str]:
        for label in pr.get("labels", []):
            label_name = label.get("name", "")
            if label_name in label_to_bump:
                return label_to_bump[label_name]
        return None

    def has_category_label(self, pr: dict, category_labels: set[str]) -> bool:
        for label in pr.get("labels", []):
            label_name = label.get("name", "")
            if label_name in category_labels:
                return True
        return False