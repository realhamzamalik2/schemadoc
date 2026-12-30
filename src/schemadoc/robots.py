"""robots.txt rules, matched the way RFC 9309 describes.

Python's own parser looks for a rule's bot name anywhere inside ours, so a rule for a bot called
"DOC" would also stop a tool with "Doc" in its name. It also ignores `*` and `$` in paths.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit


def _normal(path: str) -> str:
    return quote(unquote(path), safe="/*$?&=:@!,;+()'~%")


def _pattern(path: str) -> re.Pattern[str]:
    end = path.endswith("$")
    body = ".*".join(re.escape(part) for part in _normal(path.removesuffix("$")).split("*"))
    return re.compile(body + ("$" if end else ""))


@dataclass
class Robots:
    disallow_all: bool = False
    rules: list[tuple[bool, str, re.Pattern[str]]] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)
    crawl_delay: float | None = None

    @classmethod
    def parse(cls, text: str, bot: str) -> Robots:
        """Keep the rules for `bot`, or the rules for everyone when it is not named."""
        robots = cls()
        groups: dict[str, list[tuple[str, str]]] = {}
        names: list[str] = []
        in_rules = False
        for line in text.lstrip("\ufeff").splitlines():
            key, colon, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not colon:
                continue
            if key == "sitemap":
                robots.sitemaps.append(value)
            elif key == "user-agent":
                if in_rules:
                    names, in_rules = [], False
                names.append(value.split("/")[0].strip().lower())
                groups.setdefault(names[-1], [])
            elif key in ("allow", "disallow", "crawl-delay"):
                in_rules = True
                for name in names:
                    groups[name].append((key, value))
        for key, value in groups.get(bot.lower(), groups.get("*", [])):
            if key == "crawl-delay":
                try:
                    robots.crawl_delay = float(value)
                except ValueError:
                    pass
            elif value:
                robots.rules.append((key == "allow", value, _pattern(value)))
        return robots

    def allowed(self, url: str) -> bool:
        if self.disallow_all:
            return False
        parts = urlsplit(url)
        path = _normal((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        # The longest matching rule wins, and "allow" wins a tie.
        hits = [(len(rule), allow) for allow, rule, pattern in self.rules if pattern.match(path)]
        return max(hits)[1] if hits else True
