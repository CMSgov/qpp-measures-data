"""Configuration loader for draft_release YAML config files."""
from dataclasses import dataclass
from pathlib import Path

import yaml


class ConfigError(Exception):
    """Raised when configuration loading fails."""

    pass


@dataclass
class Config:
    """Configuration data loaded from YAML file."""

    categories: list[dict]
    change_template: str
    version_resolver: dict
    change_title_escapes: str = ""


class ConfigLoader:
    """Loads and parses YAML configuration files."""

    def __init__(self, config_path: str):
        self.config_path = Path(config_path)

    def load(self) -> Config:
        if not self.config_path.exists():
            raise ConfigError(f"Config file not found: {self.config_path}")

        try:
            with open(self.config_path) as f:
                data = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise ConfigError(f"Invalid YAML: {e}") from e

        return Config(
            categories=data.get("categories", []),
            change_template=data.get("change-template", ""),
            version_resolver=data.get("version-resolver", {}),
            change_title_escapes=data.get("change-title-escapes", ""),
        )

    @staticmethod
    def build_label_to_bump_map(version_resolver: dict) -> dict[str, str]:
        label_map = {}
        for bump_type, config in version_resolver.items():
            if bump_type == "default":
                continue
            labels = config.get("labels", [])
            for label in labels:
                label_map[label] = bump_type
        return label_map

    @staticmethod
    def get_all_category_labels(categories: list[dict]) -> set[str]:
        labels = set()
        for category in categories:
            category_labels = category.get("labels", [])
            labels.update(category_labels)
        return labels
