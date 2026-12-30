"""Build one corrected Product block, then prove it by checking the page again."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

import lxml.html
from lxml import etree

from .checks import PRODUCT_TYPES, ProductClaim, find_products, main_products, rating_visible
from .extract import as_list, parse_html, types_of
from .models import Block, Fix, Issue
from .visible import VisiblePage, schema_number

FIXABLE = ("conflict.", "truth.", "duplicate.", "property.required", "render.")


def _merge(products: list[ProductClaim]) -> dict[str, Any]:
    ordered = sorted(products, key=lambda p: (p.syntax != "json-ld", -len(p.node)))
    out: dict[str, Any] = {}
    for claim in ordered:
        for key, value in claim.node.items():
            if key != "@ref" and value not in (None, "", [], {}):
                out.setdefault(key, copy.deepcopy(value))
    return out


def _num(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:.2f}"


def _drop_refs(value: Any) -> Any:
    if isinstance(value, list):
        return [_drop_refs(v) for v in value]
    if isinstance(value, dict):
        return {k: _drop_refs(v) for k, v in value.items() if k != "@ref"}
    return value


def _replace_products(html: str, snippet: dict[str, Any]) -> str:
    """Page HTML with its old Product markup removed and the new block added."""
    doc = parse_html(html)

    def strip(data: Any) -> Any:
        if isinstance(data, list):
            return [s for s in (strip(d) for d in data) if s]
        if isinstance(data, dict):
            if "@graph" in data:
                return {**data, "@graph": strip(data["@graph"])}
            if PRODUCT_TYPES & set(types_of(data)):
                return None
        return data

    for script in list(doc.iter("script")):
        if (script.get("type") or "").lower().startswith("application/ld+json"):
            try:
                kept = strip(json.loads(script.text or "", strict=False))
            except json.JSONDecodeError:
                continue
            if kept:
                script.text = json.dumps(kept, ensure_ascii=False)
            else:
                script.drop_tree()
    for el in doc.xpath("//*[@itemscope]"):
        if any(t in (el.get("itemtype") or "") for t in PRODUCT_TYPES):
            for node in el.iter():
                for attr in ("itemscope", "itemtype", "itemprop", "itemid"):
                    node.attrib.pop(attr, None)
    for el in doc.xpath("//*[@typeof]"):
        if any(t in el.get("typeof") for t in PRODUCT_TYPES):
            for node in el.iter():
                for attr in ("typeof", "property", "vocab", "resource"):
                    node.attrib.pop(attr, None)
    home = doc.find("body")
    script = etree.SubElement(doc if home is None else home, "script")
    script.set("type", "application/ld+json")
    script.text = json.dumps(snippet, ensure_ascii=False)
    return lxml.html.tostring(doc, encoding="unicode")


def _template(snippet: dict[str, Any]) -> dict[str, Any]:
    """The same block with page values swapped for {{placeholders}}, for the site template."""
    out = copy.deepcopy(snippet)
    for key in ("name", "description", "image", "sku", "mpn", "gtin", "gtin13", "url", "@id"):
        if key in out:
            out[key] = "{{{{product.{}}}}}".format(key.strip("@"))
    for offer in [o for o in as_list(out.get("offers")) if isinstance(o, dict)]:
        for key in ("price", "lowPrice", "highPrice", "availability", "priceValidUntil", "url"):
            if key in offer:
                offer[key] = f"{{{{offer.{key}}}}}"
    for rating in [r for r in as_list(out.get("aggregateRating")) if isinstance(r, dict)]:
        for key in ("ratingValue", "reviewCount", "ratingCount"):
            if key in rating:
                rating[key] = f"{{{{rating.{key}}}}}"
    if out.get("review"):
        out["review"] = "{{product.reviews}}"
    return out


def build_fix(
    html: str, url: str, blocks: list[Block], view: VisiblePage, issues: list[Issue],
    recheck: Callable[[str], list[Issue]],
) -> Fix | None:
    """`html` is the page after JavaScript if it was rendered, otherwise the raw page."""
    if not any(i.code.startswith(FIXABLE) and i.severity != "info" for i in issues):
        return None
    products = main_products(find_products(blocks), view)
    if not products or any("ProductGroup" in types_of(p.node) for p in products):
        return None
    node = _drop_refs(_merge(products))
    node["@type"] = "Product"
    decisions, ask = [], []

    offers = [o for o in as_list(node.get("offers")) if isinstance(o, dict)]
    single = len(offers) <= 1 and not any(p.is_range for p in products)
    main = view.main_price
    if single:
        offer = offers[0] if offers else {"@type": "Offer"}
        claimed = {p for c in products for p in c.prices}
        visible = {p.amount for p in view.prices if not p.struck}
        if main and len(visible) == 1:
            if claimed != {main.amount}:
                decisions.append(f"Price set to {main.text}, the only current price visitors see")
            offer.pop("priceSpecification", None)
            offer["price"], offer["priceCurrency"] = _num(main.amount), main.currency
        elif len(claimed) > 1:
            offer.pop("price", None)
            ask.append(f"price (the page shows {len(visible)} different current prices)")
        states = {c.availability for c in products if c.availability}
        if view.availability and states != {view.availability}:
            offer["availability"] = f"https://schema.org/{view.availability}"
            decisions.append(f"Availability set to {view.availability}, as the page reads")
        elif len(states) > 1:
            offer.pop("availability", None)
            ask.append("availability (blocks disagree and the page does not say)")
        elif offer.get("availability"):
            offer["availability"] = "https://schema.org/" + next(iter(states), "InStock")
        node["offers"] = offer

    ratings = {(c.rating, c.review_count) for c in products if c.rating is not None}
    ratings |= {
        (schema_number(r.get("ratingValue")),
         schema_number(r.get("reviewCount") or r.get("ratingCount")))
        for c in products for r in as_list(c.node.get("aggregateRating")) if isinstance(r, dict)
    }
    shown = [r for r in ratings if r[0] is not None and rating_visible(r[0], view.text)]
    if ratings and len(shown) == 1:
        if len(ratings) > 1:
            decisions.append(f"Kept rating {shown[0][0]:g}, the one shown on the page")
        node["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": f"{shown[0][0]:g}"}
        if shown[0][1]:
            node["aggregateRating"]["reviewCount"] = _num(shown[0][1])
    elif ratings:
        node.pop("aggregateRating", None)
        ask.append("rating (removed, because no single rating is visible on the page)")

    if len(products) > 1:
        decisions.insert(0, f"Merged {len(products)} Product blocks into one")
    if not node.get("name") and view.h1:
        node["name"] = view.h1
        decisions.append("Name taken from the page heading")

    snippet = {"@context": "https://schema.org", **node}
    before = [i for i in issues if i.severity == "error"]
    after = [i for i in recheck(_replace_products(html, snippet)) if i.severity == "error"]
    return Fix(
        snippet=snippet, template=_template(snippet), needs_choice=ask, decisions=decisions,
        before_errors=len(before), after_errors=len(after),
        verified=not after and not ask,
    )

