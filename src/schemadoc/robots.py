"""robots.txt rules, matched the way RFC 9309 describes.

Python's own parser looks for a rule's bot name anywhere inside ours, so a rule for a bot called
"DOC" would also stop a tool with "Doc" in its name. It also ignores `*` and `$` in paths.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

MAX_CHARS = 512_000  # RFC 9309 asks readers to handle at least 500 KiB


def _normal(path: str) -> str:
    return quote(unquote(path), safe="/*$?&=:@!,;+()'~%")


def _matches(rule: str, path: str) -> bool:
    """Match `*` and a final `$` one part at a time, so a rule full of stars stays fast."""
    parts = rule.removesuffix("$").split("*")
    if not path.startswith(parts[0]):
        return False
    at = len(parts[0])
    if not rule.endswith("$"):
        for part in parts[1:]:
            found = path.find(part, at)
            if found < 0:
                return False
            at = found + len(part)
        return True
    if len(parts) == 1:
        return at == len(path)
    for part in parts[1:-1]:
        found = path.find(part, at)
        if found < 0:
            return False
        at = found + len(part)
    return len(path) - at >= len(parts[-1]) and path.endswith(parts[-1])


@dataclass
class Robots:
    disallow_all: bool = False
    rules: list[tuple[bool, str, str]] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)
    crawl_delay: float | None = None

    @classmethod
    def parse(cls, text: str, bot: str) -> Robots:
        """Keep the rules for `bot`, or the rules for everyone when it is not named."""
        robots = cls()
        groups: dict[str, list[tuple[str, str]]] = {}
        names: list[str] = []
        in_rules = False
        for line in text[:MAX_CHARS].lstrip("\ufeff").splitlines():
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
                robots.rules.append((key == "allow", value, _normal(value)))
        return robots

    def allowed(self, url: str) -> bool:
        if self.disallow_all:
            return False
        parts = urlsplit(url)
        path = _normal((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        # The longest matching rule wins, and "allow" wins a tie.
        hits = [(len(rule), allow) for allow, rule, normal in self.rules
                if _matches(normal, path)]
        return max(hits)[1] if hits else True
