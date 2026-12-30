"""Put it together: check one page, or map a whole site from a sample."""

from __future__ import annotations

import math
import random
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from urllib.parse import urlsplit

from .checks import (
    check_conflicts,
    check_properties,
    check_render,
    check_syntax,
    check_truth,
    fact_matrix,
    find_products,
)
from .entity import check_entities, dangling_ids
from .extract import extract_blocks, types_of
from .fetch import Fetcher, FetchError
from .fix import build_fix
from .grouping import classify, url_patterns
from .models import (
    SEVERITY_ORDER,
    Block,
    GroupIssue,
    Issue,
    PageGroup,
    PageResult,
    SiteResult,
    TypeCoverage,
)
from .render import Renderer
from .rules import EXPECTED, base_type
from .sampling import likely_range, lower_bound
from .visible import VisiblePage, read_visible

Progress = Callable[[str, int, int], None]


def _page_issues(blocks: list[Block], view: VisiblePage, page_type: str) -> list[Issue]:
    products = find_products(blocks)
    return [
        *check_syntax(blocks), *check_properties(blocks), *check_conflicts(products),
        *check_truth(products, view, page_type),
    ]


def analyse_html(html: str, url: str, rendered_html: str | None = None,
                 folders: frozenset[str] = frozenset()) -> PageResult:
    """Check one page. Pass `rendered_html` to compare before and after JavaScript."""
    raw_blocks, raw_view = extract_blocks(html, url), read_visible(html)
    js_blocks = extract_blocks(rendered_html, url) if rendered_html else None
    js_view = read_visible(rendered_html) if rendered_html else None
    # The rendered page is what a visitor ends up with, so judge that one when we have it.
    final_html = rendered_html or html
    blocks = js_blocks if js_blocks is not None else raw_blocks
    view = js_view or raw_view
    page_type, reason = classify(
        url, final_html, view, urlsplit(url).path.rstrip("/") in folders)

    issues = _page_issues(blocks, view, page_type)
    if js_blocks is not None and js_view is not None:
        issues += check_render(raw_blocks, js_blocks, raw_view, js_view)
    types = list(dict.fromkeys(t for b in blocks for e in b.entities for t in types_of(e)))
    for name, severity in EXPECTED.get(page_type, []):
        if name == "Article" and {"Blog", "CollectionPage"} & set(types):
            continue  # a list of articles, not one article
        if not any(base_type(t) == name for t in types) and not (
            name == "Product" and "ProductGroup" in types
        ) and not (name == "Organization" and any(
            # A personal site is about a person, and a shop can use a LocalBusiness type.
            t in ("Person", "ProfilePage") or base_type(t) == "LocalBusiness" for t in types
        )):
            issues.append(Issue(code="missing.type", severity=severity,
                                message=f"No {name} schema on this {page_type} page",
                                evidence={"type": name}))
    issues.sort(key=lambda i: (SEVERITY_ORDER[i.severity], i.code))

    result = PageResult(
        url=url, page_type=page_type, type_reason=reason, title=view.title or view.h1,
        types=types, blocks=blocks, issues=issues, rendered=rendered_html is not None,
    )
    if page_type == "product":
        result.facts = fact_matrix(html, raw_blocks, raw_view, js_blocks, js_view)
        result.fix = build_fix(
            final_html, url, blocks, view, [i for i in issues if not i.code.startswith("render.")],
            lambda fixed: _page_issues(extract_blocks(fixed, url), read_visible(fixed), page_type),
        )
    return result


def _address(url: str) -> tuple[str, str, str]:
    """An address without the parts that sites often tidy up: http, www and the last slash."""
    parts = urlsplit(url)
    return parts.netloc.removeprefix("www."), parts.path.rstrip("/"), parts.query


def check_page(url: str, fetcher: Fetcher, renderer: Renderer | None = None,
               folders: frozenset[str] = frozenset()) -> PageResult:
    entered, url = url, fetcher.reach(url)
    try:
        page = fetcher.page(url)
    except FetchError as exc:
        return PageResult(url=url, status=0, error=str(exc))
    rendered = None
    render_error = None
    if renderer:
        try:
            rendered = renderer.html(page.url)
        except FetchError as exc:
            render_error = str(exc)
    try:
        result = analyse_html(page.html, page.url, rendered, folders)
    except Exception as exc:  # one strange page must not stop the check of a whole website
        return PageResult(url=url, status=0,
                          error=f"The page code could not be read ({type(exc).__name__})")
    if _address(page.url) != _address(url):
        result.issues.append(Issue(code="fetch.redirect", severity="info",
                                   message=f"The address {url} now leads to this page"))
    if url != entered:
        result.issues.append(Issue(code="fetch.www", severity="info",
                                   message=f"{urlsplit(entered).netloc} did not answer, so "
                                   f"{urlsplit(url).netloc} was checked"))
    if not result.blocks:
        result.issues.append(Issue(code="missing.any", severity="info",
                                   message="No schema of any kind was found on this page"))
    if render_error:
        result.issues.append(Issue(code="render.failed", severity="info", message=render_error))
    return result


def _signature(page: PageResult) -> tuple:
    problems = {i.code for i in page.issues if i.severity == "error"}
    return page.page_type, tuple(sorted(page.types)), tuple(sorted(problems))


def check_site(
    site: str, fetcher: Fetcher, *, max_pages: int = 100, sample: int = 20, max_sample: int = 40,
    render_per_group: int = 0, seed: int = 7, progress: Progress | None = None,
) -> SiteResult:
    """Map a site without opening every page.

    1. Read the sitemap and group addresses by pattern.
    2. Open random pages from each group, with more turns for larger groups.
    3. After `sample` pages, stop a group whose pages all look the same. Keep opening pages, up
       to `max_sample`, while they differ.
    4. Split a group when its pages turn out to be different kinds of page.
    """
    started = time.monotonic()
    say = progress or (lambda *_: None)
    if "://" not in site:
        site = "https://" + site
    say("Reading the sitemap", 0, 0)
    entered, site = site, fetcher.reach(site)
    urls, source, notes = fetcher.discover(site, progress=say)
    if site != entered:
        notes.append(f"{urlsplit(entered).netloc} did not answer, so {urlsplit(site).netloc} "
                     "was checked.")
    patterns = url_patterns(urls)
    members: dict[str, list[str]] = defaultdict(list)
    for url, pattern in patterns.items():
        members[pattern].append(url)
    below = Counter(urlsplit(u).path.rstrip("/").rsplit("/", 1)[0] for u in urls)
    folders = frozenset(path for path, count in below.items() if path and count >= 5)
    rng = random.Random(seed)
    queues = {}
    for pattern, group in members.items():
        order = group[:]
        rng.shuffle(order)
        queues[pattern] = order
    first = patterns[urls[0]]  # the home page, or the start of the folder that was entered
    queues[first].remove(urls[0])
    queues[first].append(urls[0])

    results: dict[str, list[PageResult]] = {p: [] for p in members}
    opened = 0
    active = sorted(members, key=lambda p: (p != first, -len(members[p])))
    if len(active) > max_pages:
        notes.append(f"{len(active)} address patterns found, more than the page limit. "
                     "Only the largest were opened.")
    renderer = Renderer() if render_per_group else None
    try:
        while active and opened < max_pages and not fetcher.refused:
            # Large groups get more turns, but far fewer than their size, so that a small group
            # is not crowded out. The home page goes first.
            pattern = max(active, key=lambda p: (
                p == first and not results[p], math.sqrt(len(members[p])) / (len(results[p]) + 1)))
            got = results[pattern]
            usable = [r for r in got if not r.error]
            uniform = len({_signature(r) for r in usable}) <= 1
            limit = sample if uniform else max_sample
            if not queues[pattern] or len(got) >= limit:
                active.remove(pattern)
                continue
            url = queues[pattern].pop()
            use_js = renderer if len(usable) < render_per_group else None
            slower = " (going slower, as the site asked)" if fetcher.too_many else ""
            say(f"Checking {urlsplit(url).path or '/'}{slower}", opened, max_pages)
            got.append(check_page(url, fetcher, use_js, folders))
            opened += 1
    finally:
        if renderer:
            renderer.close()

    pages = [r for group in results.values() for r in group]
    good = [p for p in pages if not p.error]
    if not good:
        raise FetchError(
            "The site asked for fewer requests. Please try again later." if fetcher.refused
            else pages[0].error if pages else "No pages found on this website.")
    groups = [
        g for pattern, (group_urls, group) in _join_small(results, members).items()
        for g in _summarise(pattern, group_urls, group)
    ]
    rank = list(EXPECTED) + ["faq", "other"]
    groups.sort(key=lambda g: (rank.index(g.page_type), -g.found))
    if fetcher.refused:
        notes.append("Stopped early because the site asked for fewer requests (status 429).")
    elif opened >= max_pages and active:
        notes.append(f"Stopped at the limit of {max_pages} pages.")
    failed = Counter(p.error for p in pages if p.error)
    notes += [f"{n} page(s) not checked: {why}" for why, n in failed.items()]
    return SiteResult(
        site=site, source=source, urls_found=len(urls), pages_checked=len(good),
        pages_failed=len(pages) - len(good), rendered_pages=sum(p.rendered for p in good),
        seconds=round(time.monotonic() - started, 1), groups=groups,
        site_issues=[*check_entities(good, site), *dangling_ids(good)], pages=good, notes=notes,
    )


def _summarise(pattern: str, urls: list[str], checked: list[PageResult]) -> list[PageGroup]:
    if not checked:
        return [PageGroup(pattern=pattern, page_type="other", found=len(urls), checked=0)]
    by_type: dict[str, list[PageResult]] = defaultdict(list)
    for page in checked:
        by_type[page.page_type].append(page)
    # One odd page is noise. Two or more of the same other kind means the address is shared.
    main = max(by_type, key=lambda t: len(by_type[t]))
    for kind in list(by_type):
        if kind != main and len(by_type[kind]) < 2 and len(checked) > 3:
            by_type[main] += by_type.pop(kind)
    pattern = pattern.split(" [")[0]
    out = []
    for kind, pages in by_type.items():
        split = len(by_type) > 1
        exact = len(checked) == len(urls)
        found = len(pages) if exact else round(len(urls) * len(pages) / len(checked))
        group = _group(pattern, kind, found, split and not exact, pages)
        if group.found_is_estimate:
            group.found_low, group.found_high = likely_range(len(pages), len(checked), len(urls))
        out.append(group)
    return out


def _join_small(
    results: dict[str, list[PageResult]], members: dict[str, list[str]]
) -> dict[str, tuple[list[str], list[PageResult]]]:
    """Put single pages such as /help/delivery and /help/returns into one /help/... group."""
    out: dict[str, tuple[list[str], list[PageResult]]] = {}
    for pattern, checked in results.items():
        good = [p for p in checked if not p.error]
        label = pattern
        if len(members[pattern]) == 1 and good and good[0].page_type != "home":
            parent = urlsplit(pattern).path.rsplit("/", 1)[0]
            label = f"{parent}/... [{good[0].page_type}]"
        urls, pages = out.setdefault(label, ([], []))
        urls += members[pattern]
        pages += good
    return out


def _group(
    pattern: str, kind: str, found: int, estimate: bool, pages: list[PageResult]
) -> PageGroup:
    counts = Counter(t for p in pages for t in set(p.types))
    total = max(found, len(pages))
    # With an estimated group size, never treat the sample as a full count.
    population = total + 1 if estimate else total
    coverage = [
        TypeCoverage(type=t, pages=n, checked=len(pages),
                     at_least=lower_bound(n, len(pages), population))
        for t, n in counts.most_common()
    ]
    present = {base_type(t) for t in counts} | ({"Product"} if "ProductGroup" in counts else set())
    missing = [t for t, _ in EXPECTED.get(kind, []) if t not in present]
    hits: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for page in pages:
        for issue in page.issues:
            text = GROUP_TEXT.get(issue.code, issue.message)
            key = (issue.severity, issue.code, text)
            if page.url not in hits[key]:
                hits[key].append(page.url)
    issues = [
        GroupIssue(severity=s, code=c, message=m, pages=len(u), examples=u[:3])
        for (s, c, m), u in hits.items()
    ]
    issues.sort(key=lambda i: (SEVERITY_ORDER[i.severity], -i.pages))
    return PageGroup(
        pattern=pattern, page_type=kind, found=total, found_is_estimate=estimate,
        checked=len(pages), coverage=coverage, missing_types=missing, issues=issues,
        urls=[p.url for p in pages],
    )


# Page messages carry page values. For a group we need one line that covers them all.
GROUP_TEXT = {
    "truth.price_order": "The page shows another price before the schema price",
    "fetch.redirect": "The address in the sitemap leads to another page",
    "syntax.invalid": "A block cannot be read, so everything in it is lost",
    "conflict.price": "Two blocks give the same product different prices",
    "conflict.currency": "Two blocks give the same product different currencies",
    "conflict.availability": "Two blocks disagree about stock for the same product",
    "conflict.rating": "Two blocks give the same product different ratings",
    "conflict.review_count": "Two blocks give the same product different review counts",
    "conflict.brand": "Two blocks give the same product different brands",
    "duplicate.same": "The same product is described more than once, with matching values",
    "truth.price": "The schema price is not the price visitors see",
    "truth.currency": "The schema currency is not the one visitors see",
    "truth.availability": "The schema stock status does not match the page",
    "truth.rating": "The schema rating is not visible on the page",
    "render.price_changes": "JavaScript changes the schema price",
    "render.availability_changes": "JavaScript changes the schema stock status",
    "render.price_text": "The visible price appears only after JavaScript runs",
    "price.expired": "priceValidUntil is in the past",
}
