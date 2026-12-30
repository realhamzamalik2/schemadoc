"""Site-wide checks: does every page describe the same organization?"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .extract import as_list, text_of, types_of, walk
from .models import Issue, PageResult
from .rules import base_type


def _values(node: dict[str, Any], prop: str) -> Any:
    if prop == "sameAs":
        links = {str(v).rstrip("/").lower() for v in as_list(node.get(prop)) if v}
        return tuple(sorted(links))
    if prop == "logo":
        logo = node.get("logo")
        return text_of(logo.get("url") or logo.get("@id")) if isinstance(logo, dict) else text_of(
            logo
        )
    value = text_of(node.get(prop))
    return value.rstrip("/") if prop == "url" else value


def _shown(value: Any) -> str:
    return ", ".join(value) if isinstance(value, tuple) else str(value)


def check_entities(pages: list[PageResult], site: str) -> list[Issue]:
    host = site.split("//")[-1].split("/")[0].removeprefix("www.")
    seen: dict[str, dict[Any, list[str]]] = defaultdict(lambda: defaultdict(list))
    for page in pages:
        found: dict[str, Any] = {}
        for block in page.blocks:
            for entity in block.entities:
                for _, node, prop in walk(entity):
                    if not any(base_type(t) == "Organization" for t in types_of(node)):
                        continue
                    if prop in ("brand", "manufacturer", "itemReviewed", "affiliation"):
                        continue
                    ident = f"{text_of(node.get('url'))} {text_of(node.get('@id'))}"
                    # Only the site's own organization, not partners it mentions.
                    if prop and host not in ident:
                        continue
                    for key in ("name", "url", "logo", "sameAs"):
                        value = _values(node, key)
                        if value:
                            found.setdefault(key, value)
        for key, value in found.items():
            seen[key][value].append(page.url)

    issues = []
    for key, values in seen.items():
        if len(values) < 2:
            continue
        ranked = sorted(values.items(), key=lambda kv: -len(kv[1]))
        # The home page is the natural reference. Without it, use the most common value.
        home = next((kv for kv in ranked for p in pages
                     if p.page_type == "home" and p.url in kv[1]), None)
        usual, usual_urls = home or ranked[0]
        ranked = [kv for kv in ranked if kv[0] != usual]
        total = sum(len(v) for v in values.values())
        odd = {_shown(v): urls[:3] for v, urls in ranked}
        issues.append(Issue(
            code=f"entity.{key}", severity="warning",
            message=f"Organization {key} is not the same across the site: "
                    f"{total - len(usual_urls)} of {total} pages differ from the "
                    + ("home page" if home else "most common value"),
            evidence={"reference": _shown(usual), "different": odd}))
    return issues


def dangling_ids(pages: list[PageResult]) -> list[Issue]:
    """References to an @id that none of the checked pages defines."""
    defined: set[str] = set()
    wanted: Counter[str] = Counter()

    def scan(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                scan(item)
        elif isinstance(node, dict):
            ident = node.get("@id")
            if isinstance(ident, str):
                if set(node) == {"@id"}:
                    wanted[ident] += 1
                else:
                    defined.add(ident)
            for value in node.values():
                scan(value)

    for page in pages:
        for block in page.blocks:
            scan(block.entities)
    missing = {i: n for i, n in wanted.items() if i not in defined and "#" in i}
    if not missing:
        return []
    return [Issue(
        code="graph.dangling", severity="warning",
        message=f"{len(missing)} @id link(s) point to something none of the checked pages defines",
        evidence={"ids": sorted(missing, key=lambda i: -missing[i])[:5]})]
