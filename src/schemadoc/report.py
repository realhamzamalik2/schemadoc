"""Write results as HTML, CSV or JSON."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from jinja2 import Environment, PackageLoader, select_autoescape

from .models import PageResult, SiteResult
from .rules import PAGE_TYPE_NAMES

env = Environment(
    loader=PackageLoader("schemadoc"), autoescape=select_autoescape(["html"]),
    trim_blocks=True, lstrip_blocks=True,
)
env.filters["pct"] = lambda x: f"{x * 100:.0f}%"
env.filters["pretty"] = lambda x: json.dumps(x, indent=2, ensure_ascii=False)
env.globals["type_names"] = PAGE_TYPE_NAMES


def _worst(page: PageResult) -> tuple[int, int]:
    return page.count("error"), page.count("warning")


def _examples(site: SiteResult) -> list[PageResult]:
    """Two pages per kind of error, so the report shows each problem without listing them all."""
    chosen: dict[str, PageResult] = {}
    seen: dict[str, int] = {}
    for page in sorted(site.pages, key=_worst, reverse=True):
        codes = {i.code for i in page.issues if i.severity != "info"}
        if any(seen.get(c, 0) < 2 for c in codes):
            chosen[page.url] = page
            for c in codes:
                seen[c] = seen.get(c, 0) + 1
    return list(chosen.values())[:25]


def site_html(site: SiteResult, **extra: str) -> str:
    """Pass `live` (a job id) to add buttons that only work in the web interface."""
    return env.get_template("site.html").render(site=site, examples=_examples(site), **extra)


def page_html(page: PageResult, **extra: str) -> str:
    return env.get_template("page.html").render(page=page, **extra)


def _safe(value: object) -> object:
    """Stop spreadsheet programs from running page text as a formula."""
    text = str(value)
    return "'" + text if text[:1] in "=+-@\t\r" else value


def issues_csv(pages: list[PageResult]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["url", "page_type", "severity", "code", "message", "where"])
    for page in pages:
        for i in page.issues:
            writer.writerow([_safe(v) for v in (
                page.url, page.page_type, i.severity, i.code, i.message, i.where)])
    return out.getvalue()


def groups_csv(site: SiteResult) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["page_type", "pattern", "pages_found", "estimated", "checked", "schema_type",
                     "pages_with_type", "share_of_checked", "at_least_95pct_confidence"])
    for g in site.groups:
        for c in g.coverage or [None]:
            writer.writerow([_safe(v) for v in (
                g.page_type, g.pattern, g.found, g.found_is_estimate, g.checked,
                *((c.type, c.pages, f"{c.share:.3f}", f"{c.at_least:.3f}") if c else
                  ("none", 0, 0, 0)))])
    return out.getvalue()


def save(result: SiteResult | PageResult, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    is_site = isinstance(result, SiteResult)
    match path.suffix.lower():
        case ".json":
            text = result.model_dump_json(indent=2)
        case ".csv":
            text = issues_csv(result.pages if is_site else [result])
        case ".html":
            text = site_html(result) if is_site else page_html(result)
        case other:
            raise ValueError(f"Cannot write '{other}' files. Use .html, .csv or .json")
    # The BOM lets Excel show Korean text correctly.
    path.write_text(text, encoding="utf-8-sig" if path.suffix.lower() == ".csv" else "utf-8",
                    newline="")
    if is_site and path.suffix.lower() == ".csv":
        path.with_name(path.stem + "-groups.csv").write_text(
            groups_csv(result), encoding="utf-8-sig", newline="")
