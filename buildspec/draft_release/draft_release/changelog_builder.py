"""Changelog builder module for generating changelog content from categorized PRs."""

import re
from string import Template


class ChangeRenderer:
    """Renders individual PRs using a template."""

    def __init__(self, template: str, title_escapes: str = ""):
        self.template = Template(template)
        self.title_escapes = str.maketrans({character: "\\" + character for character in title_escapes})
        self.escape_inline_code = "`" in title_escapes

    def render(self, pr: dict) -> str:
        title = pr["title"]
        if self.escape_inline_code:
            title = title.translate(self.title_escapes)
        else:
            # Release Drafter leaves the contents of inline code intact.
            parts = re.split(r"(`[^\n]*?`)", title)
            parts[::2] = [part.translate(self.title_escapes) for part in parts[::2]]
            title = "".join(parts)
        user = pr.get("user") or {}
        author = user.get("login", "ghost")
        if user.get("type") == "Bot":
            author = f"[{author}]({user['html_url']})"
        return self.template.substitute(TITLE=title, AUTHOR=author, NUMBER=pr["number"])


class ChangelogBuilder:
    """Builds changelog from categorized PRs."""

    def __init__(self, categories: list[dict], change_template: str, change_title_escapes: str = ""):
        self.categories = categories
        self.renderer = ChangeRenderer(change_template, change_title_escapes)
        self.all_category_labels = set()
        for cat in categories:
            self.all_category_labels.update(cat["labels"])

    def build(self, prs: list[dict]) -> str:
        if not prs:
            return "* No changes"

        uncategorized = [
            pr
            for pr in prs
            if not any(label["name"] in self.all_category_labels for label in pr["labels"])
        ]
        sections = ["\n".join(self.renderer.render(pr) for pr in uncategorized)] if uncategorized else []
        for cat in self.categories:
            matching = [
                pr
                for pr in prs
                if any(label["name"] in cat["labels"] for label in pr["labels"])
            ]
            if matching:
                entries = "\n".join(self.renderer.render(pr) for pr in matching)
                sections.append(f"## {cat['title']}\n\n{entries}")

        return "\n\n".join(sections) if sections else "* No changes"
