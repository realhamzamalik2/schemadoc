"""Group pages: first by URL pattern (free), then by what the page looks like (needs a fetch)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import parse_qsl, unquote, urlsplit

import lxml.html

from .extract import open_graph, parse_html
from .visible import VisiblePage

ID_LIKE = re.compile(r"^(\d+|[0-9a-f]{8,}|.*\d{4,}.*|[A-Z0-9_-]{8,})(\.\w{2,5})?$")
MANY = 10  # more distinct names than this in one place means it is a slot, not a section
PRODUCT_URL = re.compile(r"/(products?|goods|item|dp|p|shop/detail)(/|$|_view|\.)", re.I)
CATEGORY_URL = re.compile(r"/(cat|categor(y|ies)|collections?|c|list|goods_list)(/|$|\.)", re.I)
CATEGORY_WORD = re.compile(r"/(cat|categor(y|ies)|collections)(/|$)", re.I)
ARTICLE_URL = re.compile(r"/(blog|news|articles?|journal|story|stories|magazine|posts?)(/|$)", re.I)
LANGUAGE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2,4})?$")
GALLERY_URL = re.compile(r"/(gallery|galleries|inspirations?|lookbooks?|rooms)/", re.I)
HOME_PATH = re.compile(r"/((?!tv|pc)[a-z]{2}([-/][a-zA-Z]{2})?/?)?((index|home|main)(\.\w+)?/?)?")
# Such as fq18fn9be2 or 75qned65-wa, but not a random id made of 0-9 and a-f.
MODEL_NUMBER = re.compile(
    r"(?=[a-z]*\d)(?=\d*[a-z])(?=[^-_]*[g-z])[a-z0-9]{5,}([-_]+[a-z0-9]+){0,2}[-_]*", re.I)
FAQ_URL = re.compile(r"/(faq|help|support)(/|$|s\b)", re.I)


def url_patterns(urls: list[str]) -> dict[str, str]:
    """Map each URL to a pattern such as /products/* or /view.php?no=*."""
    split = {u: urlsplit(u) for u in urls}
    parts = {u: [unquote(p) for p in s.path.split("/") if p] for u, s in split.items()}
    out: dict[str, list[str]] = {u: [] for u in urls}

    def collapse(members: list[str], depth: int) -> None:
        here = [u for u in members if len(parts[u]) > depth]
        if not here:
            return
        names = Counter(parts[u][depth] for u in here)
        deeper = {parts[u][depth] for u in here if len(parts[u]) > depth + 1}
        buckets: dict[str, list[str]] = defaultdict(list)
        crowded = len(names) > MANY
        # /en/docs, /de/docs and /ja/docs are one template in several languages.
        languages = {n for n in names if depth == 0 and LANGUAGE.match(n)}
        languages = languages if len(languages) >= 3 else set()
        for u in here:
            name = parts[u][depth]
            is_section = name in deeper and names[name] >= 5
            slot = name in languages or ID_LIKE.match(name) or (crowded and not is_section)
            buckets["*" if slot else name].append(u)
        for label, group in buckets.items():
            for u in group:
                out[u].append(label)
            collapse(group, depth + 1)

    collapse(urls, 0)

    # /product/tvs/*, /product/dryers/* and twenty more are one template: /product/*/*.
    shelves: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for labels in out.values():
        if len(labels) >= 3 and labels[-1] == "*":
            shelves[tuple(labels[:-2])].add(labels[-2])
    for labels in out.values():
        parent = tuple(labels[:-2])
        if len(shelves.get(parent, ())) > MANY and labels[-1] == "*" and (
            PRODUCT_URL.search("/" + "/".join(parent) + "/")
        ):
            labels[-2] = "*"

    values: dict[tuple[str, str], set[str]] = defaultdict(set)
    queries = {u: parse_qsl(s.query) for u, s in split.items()}
    for u in urls:
        for key, value in queries[u]:
            values["/".join(out[u]), key].add(value)
    result = {}
    for u in urls:
        path = "/" + "/".join(out[u])
        query = "&".join(
            f"{k}={v if len(values['/'.join(out[u]), k]) <= 5 and not v.isdigit() else '*'}"
            for k, v in sorted(queries[u])
        )
        result[u] = path + (f"?{query}" if query else "")
    return result


def _cards(doc: lxml.html.HtmlElement) -> int:
    """Largest set of repeated siblings that each hold a link and an image or price."""
    best = 0
    for parent in doc.iter("ul", "ol", "div", "section", "main", "tbody"):
        shapes = Counter(
            (c.tag, c.get("class", ""))
            for c in parent
            if isinstance(c.tag, str)
            and c.tag not in ("nav", "header", "footer")
            and c.find(".//a") is not None
            and (c.find(".//img") is not None or re.search(r"[$€£₩]|\d원", c.text_content()))
        )
        if shapes:
            best = max(best, shapes.most_common(1)[0][1])
    return best


def _asks_questions(doc: lxml.html.HtmlElement) -> bool:
    """True when half of the headings in the page itself, and at least three, ask something.

    Fold-out menus use the same tags, so anything inside navigation is skipped.
    """
    questions = others = 0
    for e in doc.iter("h2", "h3", "h4", "h5", "dt", "summary", "button"):
        text = e.text_content().strip()
        if not text or any(p.tag in ("nav", "aside", "header", "footer")
                           for p in e.iterancestors()):
            continue
        if text.endswith(("?", "\uff1f")):
            questions += 1
        elif e.tag != "button":
            others += 1
    return questions >= 3 and questions >= others


def classify(
    url: str, html: str, view: VisiblePage, has_pages_below: bool = False
) -> tuple[str, str]:
    """Page type and the reason. Schema is not used, so missing schema can still be reported."""
    parts = urlsplit(url)
    path = parts.path or "/"
    if HOME_PATH.fullmatch(path) and not parts.query:
        return "home", "site root"
    doc = parse_html(html)
    og = open_graph(html)
    score: dict[str, int] = Counter()
    why: dict[str, list[str]] = defaultdict(list)

    def add(kind: str, points: int, reason: str) -> None:
        score[kind] += points
        why[kind].append(reason)

    cards = _cards(doc)
    prices = len([p for p in view.prices if not p.struck])
    if view.buyable:
        add("product", 3, "buy button")
    elif view.availability == "OutOfStock":
        add("product", 2, "sold-out label")
    if 1 <= prices <= 4 and view.h1:
        add("product", 2, "one main price")
    if og.get("og:type", "").startswith("product") or "product:price:amount" in og:
        add("product", 2, "Open Graph says product")
    model = view.h1 and MODEL_NUMBER.fullmatch(path.rstrip("/").rsplit("/", 1)[-1])
    if not prices and not model and not PRODUCT_URL.search(path):
        add("product", -3, "no price")
    if PRODUCT_URL.search(path):
        add("product", 2, "product URL")
        if view.h1 and re.search(r"\d", path.rstrip("/").rsplit("/", 1)[-1]):
            add("product", 1, "product code in URL")
    if cards >= 6 and prices >= 5:
        add("category", 4, f"{cards} product cards")
    if CATEGORY_URL.search(path):
        # Shops that load their lists with JavaScript show no cards, only this clear address.
        add("category", 3 if CATEGORY_WORD.search(path) else 2, "category URL")
    if model:
        add("product", 3, "model number in URL")
    if has_pages_below and score["product"] >= 3:
        add("product", -3, "pages below it")
        add("category", 3, "sells things and has pages below it")
    if doc.find(".//article") is not None:
        add("article", 1, "article tag")
    if og.get("og:type") == "article":
        add("article", 2, "Open Graph says article")
    if doc.find(".//time") is not None or re.search(r"\b(published|posted) ", view.main_text, re.I):
        add("article", 1, "date shown")
    if len(view.main_text) > 1200 and prices <= 1:
        add("article", 1, "long text")
    if ARTICLE_URL.search(path):
        add("article", 2, "article URL")
        if not PRODUCT_URL.search(path):
            add("product", -3, "article URL")  # posts often show a product to buy
    if GALLERY_URL.search(path) and not PRODUCT_URL.search(path):
        add("product", -3, "gallery URL")  # room photos often link to products to buy
    if _asks_questions(doc):
        add("faq", 3, "list of questions")
    if FAQ_URL.search(path):
        add("faq", 2, "help URL")
    if not score:
        return "other", "no strong signal"
    kind = max(score, key=lambda k: score[k])
    if score[kind] < 3:
        return "other", f"weak signal: {', '.join(why[kind])}"
    return kind, ", ".join(why[kind])
