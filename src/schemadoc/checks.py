"""Checks for one page: complete, consistent, and true to what the visitor sees."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from .extract import as_list, open_graph, short, text_of, types_of, walk
from .models import Block, FactRow, Issue
from .rules import RULES, base_type
from .visible import VisiblePage, schema_number

RELATION_PROPS = {
    "isRelatedTo", "isSimilarTo", "isAccessoryOrSparePartFor", "itemListElement", "itemReviewed",
    "hasVariant", "isVariantOf", "about", "mentions",
}
PRODUCT_TYPES = {"Product", "ProductGroup"}
FACTS = ["name", "price", "currency", "availability", "rating", "review_count", "brand"]


def norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


@dataclass
class ProductClaim:
    """What one structured-data block says about one product."""

    source: str
    syntax: str
    node: dict[str, Any]
    name: str = ""
    prices: list[float] = field(default_factory=list)
    is_range: bool = False
    currency: str = ""
    availability: str = ""
    rating: float | None = None
    review_count: float | None = None
    brand: str = ""
    ids: dict[str, str] = field(default_factory=dict)

    def value(self, fact: str) -> str:
        if fact == "price":
            nums = [fmt(p) for p in self.prices]
            return " to ".join(nums) if self.is_range else " / ".join(dict.fromkeys(nums))
        raw = getattr(self, fact)
        return fmt(raw) if isinstance(raw, float) else (raw or "")


def fmt(n: float) -> str:
    return f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}".rstrip("0")


def product_claim(node: dict[str, Any], block: Block) -> ProductClaim:
    c = ProductClaim(source=block.label, syntax=block.syntax, node=node)
    c.name, c.brand = text_of(node.get("name")), text_of(node.get("brand"))
    states: set[str] = set()
    offers = as_list(node.get("offers"))
    for variant in as_list(node.get("hasVariant")):  # a ProductGroup keeps its offers here
        if isinstance(variant, dict):
            offers = offers + as_list(variant.get("offers"))
    for offer in [o for o in offers if isinstance(o, dict)]:
        if "AggregateOffer" in types_of(offer) or "lowPrice" in offer:
            bounds = [schema_number(offer.get(k)) for k in ("lowPrice", "highPrice")]
            c.prices += [b for b in bounds if b is not None]
            c.is_range = len(set(c.prices)) > 1
        else:
            price, spec = offer.get("price"), offer.get("priceSpecification")
            if price is None and spec:
                price = next((s.get("price") for s in as_list(spec) if isinstance(s, dict)), None)
            number = schema_number(price)
            if number is not None:
                c.prices.append(number)
        spec0 = next((s for s in as_list(offer.get("priceSpecification")) if isinstance(s, dict)),
                     {})
        c.currency = c.currency or text_of(offer.get("priceCurrency") or spec0.get("priceCurrency"))
        if offer.get("availability"):
            states.add(short(text_of(offer["availability"])).replace(" ", ""))
    if node.get("hasVariant") and len(set(c.prices)) > 1:
        c.prices, c.is_range = [min(c.prices), max(c.prices)], True
    if len(states) == 1:
        c.availability = states.pop()
    rating = next((r for r in as_list(node.get("aggregateRating")) if isinstance(r, dict)), None)
    if rating:
        c.rating = schema_number(rating.get("ratingValue"))
        c.review_count = schema_number(rating.get("reviewCount") or rating.get("ratingCount"))
    for key in ("sku", "gtin", "gtin13", "gtin14", "gtin12", "gtin8", "mpn", "@id"):
        if text_of(node.get(key)):
            c.ids[key] = text_of(node[key])
    return c


def find_products(blocks: list[Block]) -> list[ProductClaim]:
    """Products the page is about. Related items, list items and variants are left out."""
    out = []
    for block in blocks:
        for entity in block.entities:
            candidates = [entity]
            main = entity.get("mainEntity")
            if isinstance(main, dict) and "@ref" not in main:
                candidates.append(main)
            for node in candidates:
                if PRODUCT_TYPES & set(types_of(node)):
                    out.append(product_claim(node, block))
    return out


def same_product(a: ProductClaim, b: ProductClaim) -> bool:
    for key in ("sku", "gtin13", "gtin", "mpn"):
        if key in a.ids and key in b.ids:
            return a.ids[key] == b.ids[key]
    if a.ids.get("@id") and a.ids.get("@id") == b.ids.get("@id"):
        return True
    return bool(a.name) and norm(a.name) == norm(b.name)


def main_products(products: list[ProductClaim], view: VisiblePage) -> list[ProductClaim]:
    """The claims about the product this page sells, matched on the page heading."""
    if not products:
        return []
    head = norm(view.h1 or view.title)
    lead = next(
        (p for p in products if p.name and head and (norm(p.name) in head or head in norm(p.name))),
        products[0] if len({norm(p.name) for p in products}) == 1 else None,
    )
    return [p for p in products if lead is p or (lead and same_product(lead, p))]


# --- individual checks -------------------------------------------------------------------------


def check_syntax(blocks: list[Block]) -> list[Issue]:
    return [
        Issue(code="syntax.invalid", severity="error", where=b.label,
              message="This block cannot be read, so everything in it is lost.",
              evidence={"problem": b.error, "line": b.line})
        for b in blocks
        if b.error
    ]


def _has(node: dict[str, Any], need: str | tuple[str, ...]) -> bool:
    names = (need,) if isinstance(need, str) else need
    return any(node.get(n) not in (None, "", [], {}) for n in names)


def check_properties(blocks: list[Block]) -> list[Issue]:
    issues, noted = [], set()
    for block in blocks:
        for entity in block.entities:
            for path, node, prop in walk(entity):
                if node.get("@ref"):
                    continue  # already checked where it is defined
                for name in types_of(node):
                    rule = RULES.get(base_type(name))
                    if not rule or (prop in RELATION_PROPS and name in PRODUCT_TYPES):
                        continue
                    if set(node) <= {"@type", "@id", "name", "url"} and prop:
                        continue  # a short reference, not a full description
                    where = f"{block.label}: {path}"
                    for severity, needs in (
                        ("error", rule.required), ("info", rule.recommended)
                    ):
                        for need in needs:
                            if not _has(node, need):
                                label = need if isinstance(need, str) else " or ".join(need[:3])
                                kind = "required" if severity == "error" else "recommended"
                                issues.append(Issue(
                                    code=f"property.{kind}", severity=severity, where=where,
                                    message=f"{name} is missing {kind} property: {label}",
                                    evidence={"type": name, "property": label, "doc": rule.doc}))
                    if rule.note and name not in noted:
                        noted.add(name)
                        issues.append(Issue(code="type.retired", severity="info",
                                            message=f"{name}: {rule.note}", where=where))
                    issues += _special(name, node, where, prop)
    return _join_repeats(issues)


def _join_repeats(issues: list[Issue]) -> list[Issue]:
    """A list page can repeat one gap 50 times. Say it once, with the count."""
    first: dict[tuple[str, str], Issue] = {}
    for issue in issues:
        key = issue.code, issue.message
        if key in first:
            first[key].evidence["times"] = first[key].evidence.get("times", 1) + 1
        else:
            first[key] = issue
    return list(first.values())


def _special(name: str, node: dict[str, Any], where: str, prop: str) -> list[Issue]:
    out: list[Issue] = []
    base = base_type(name)
    if base == "BreadcrumbList":
        items = [i for i in as_list(node.get("itemListElement")) if isinstance(i, dict)]
        if items and len(items) < 2:
            out.append(Issue(code="breadcrumb.short", severity="warning", where=where,
                             message="Breadcrumb has only one step. Google needs at least two."))
        for i, item in enumerate(items):
            inner = item.get("item")
            named = item.get("name") or (isinstance(inner, dict) and inner.get("name"))
            if not named or not item.get("position") or (not inner and i < len(items) - 1):
                out.append(Issue(code="property.required", severity="error", where=where,
                                 message="Breadcrumb step is missing position, name or item",
                                 evidence={"step": i + 1}))
                break
    if base in ("Organization", "LocalBusiness") and (
        node.get("aggregateRating") or node.get("review")
    ):
        out.append(Issue(code="rating.self_serving", severity="warning", where=where,
                         message=f"{name} rates itself. Google does not show stars for reviews a "
                                 "business controls about itself."))
    if name in ("Offer", "AggregateOffer"):
        until = text_of(node.get("priceValidUntil"))[:10]
        try:
            if until and dt.date.fromisoformat(until) < dt.date.today():
                out.append(Issue(code="price.expired", severity="warning", where=where,
                                 message=f"priceValidUntil is in the past ({until}). "
                                         "The listing may stop showing.",
                                 evidence={"priceValidUntil": until}))
        except ValueError:
            pass
    return out


def check_conflicts(products: list[ProductClaim]) -> list[Issue]:
    issues: list[Issue] = []
    seen: set[int] = set()
    for i, a in enumerate(products):
        if i in seen:
            continue
        group = [a]
        for j in range(i + 1, len(products)):
            if same_product(a, products[j]):
                group.append(products[j])
                seen.add(j)
        ratings = [r for p in group for r in as_list(p.node.get("aggregateRating"))]
        if len(group) == 1 and len(ratings) < 2:
            continue
        clash = False
        for fact in ("price", "currency", "availability", "rating", "review_count", "brand"):
            values = {p.source: p.value(fact) for p in group if p.value(fact)}
            if fact == "brand":
                differs = len({norm(v) for v in values.values()}) > 1
            else:
                differs = len(set(values.values())) > 1
            if fact == "price" and differs and any(p.is_range for p in group):
                # One block may give the range and another the selected variant.
                lo = max(min(p.prices) for p in group if p.prices)
                hi = min(max(p.prices) for p in group if p.prices)
                differs = lo > hi
            if differs:
                clash = True
                issues.append(Issue(
                    code=f"conflict.{fact}", severity="error" if fact != "brand" else "warning",
                    where=", ".join(values), evidence={"product": a.name, "values": values},
                    message=f"Blocks disagree about the {fact.replace('_', ' ')} of the same "
                            "product: " + " vs ".join(dict.fromkeys(values.values()))))
        if not clash and len(group) > 1:
            issues.append(Issue(code="duplicate.same", severity="info", where=group[-1].source,
                                message=f"The same product is described {len(group)} times. "
                                        "The values agree, but one block is safer to maintain."))
    return issues


def check_truth(products: list[ProductClaim], view: VisiblePage, page_type: str) -> list[Issue]:
    """Compare the main product's claims with the text a visitor reads."""
    issues: list[Issue] = []
    if page_type != "product":
        return issues
    main = view.main_price
    shown = {p.amount for p in view.prices if not p.struck}
    struck = {p.amount for p in view.prices if p.struck}
    for claim in main_products(products, view):
        prices = set(claim.prices)
        if prices and main:
            in_range = claim.is_range and min(prices) <= main.amount <= max(prices)
            if not in_range and prices & shown and main.amount not in prices:
                issues.append(Issue(
                    code="truth.price_order", severity="info", where=claim.source,
                    message=f"Schema says {claim.value('price')}. The page shows it too, but "
                            f"{main.text} comes first. It may be a member or sale price.",
                    evidence={"schema": claim.value("price"), "visible": main.text}))
            if not in_range and not prices & shown:
                old = bool(prices & struck)
                issues.append(Issue(
                    code="truth.price", severity="error", where=claim.source,
                    message=f"Schema says {claim.value('price')}, but the page shows {main.text}"
                            + (". The schema has the old, crossed-out price." if old else ""),
                    evidence={"schema": claim.value("price"), "visible": main.text,
                              "old_price": old}))
            elif claim.currency and claim.currency.upper() != main.currency and (
                main.amount in prices
            ):
                issues.append(Issue(
                    code="truth.currency", severity="error", where=claim.source,
                    message=f"Schema currency is {claim.currency}, but the page shows {main.text}",
                    evidence={"schema": claim.currency, "visible": main.currency}))
        elif prices:
            issues.append(Issue(
                code="truth.price_not_read", severity="info", where=claim.source,
                message="No visible price could be read, so the schema price was not checked "
                        "against the page", evidence={"schema": claim.value("price")}))
        if claim.availability and view.availability:
            stock = claim.availability in ("InStock", "LimitedAvailability", "OnlineOnly",
                                           "InStoreOnly")
            gone = claim.availability in ("OutOfStock", "SoldOut", "Discontinued")
            if (stock and view.availability == "OutOfStock") or (
                gone and view.availability == "InStock"
            ):
                issues.append(Issue(
                    code="truth.availability", severity="error", where=claim.source,
                    message=f"Schema says {claim.availability}, but the page reads as "
                            f"{view.availability}",
                    evidence={"schema": claim.availability, "visible": view.availability}))
        if claim.rating is not None and not rating_visible(claim.rating, view.text):
            issues.append(Issue(
                code="truth.rating", severity="warning", where=claim.source,
                message=f"Schema rating {fmt(claim.rating)} is not visible on the page",
                evidence={"schema": claim.rating}))
    return issues


def rating_visible(rating: float, text: str) -> bool:
    forms = {fmt(rating), f"{rating:.1f}", f"{rating:.2f}"}
    return any(re.search(rf"(?<![\d.,]){re.escape(f)}(?![\d,]|\.\d)", text) for f in forms)


def _claims_by_syntax(blocks: list[Block], view: VisiblePage) -> dict[str, list[ProductClaim]]:
    out: dict[str, list[ProductClaim]] = {}
    for claim in main_products(find_products(blocks), view):
        out.setdefault(claim.syntax, []).append(claim)
    return out


def _visible_value(
    view: VisiblePage, fact: str, hint: float | None, claims: list[ProductClaim]
) -> str:
    if fact == "name":
        return view.h1
    if fact == "price":
        # Pages also show add-on prices. If the schema price is among those shown, use that one.
        shown = [p.amount for p in view.prices if not p.struck]
        for claim in claims:
            if claim.is_range and any(min(claim.prices) <= s <= max(claim.prices) for s in shown):
                return claim.value("price")
            match = next((p for p in claim.prices if p in shown), None)
            if match is not None:
                return fmt(match)
        return fmt(view.main_price.amount) if view.main_price else ""
    if fact == "currency":
        return view.main_price.currency if view.main_price else ""
    if fact == "availability":
        return view.availability or ""
    if fact == "rating" and hint is not None and rating_visible(hint, view.text):
        return fmt(hint)
    return ""


def fact_matrix(
    raw_html: str, raw_blocks: list[Block], raw_view: VisiblePage,
    js_blocks: list[Block] | None, js_view: VisiblePage | None,
) -> list[FactRow]:
    """One row per fact, one column per place a machine could read it from."""
    sides: list[tuple[str, list[Block], VisiblePage]] = [("", raw_blocks, raw_view)]
    if js_blocks is not None and js_view is not None:
        sides.append((" after JS", js_blocks, js_view))
    rows = []
    og = open_graph(raw_html)
    og_values = {
        "price": og.get("product:price:amount") or og.get("og:price:amount", ""),
        "currency": og.get("product:price:currency") or og.get("og:price:currency", ""),
    }
    for fact in FACTS:
        cells: dict[str, list[str]] = {}
        for suffix, blocks, view in sides:
            by_syntax = _claims_by_syntax(blocks, view)
            hint = next((c.rating for cs in by_syntax.values() for c in cs
                         if c.rating is not None), None)
            claims = [c for cs in by_syntax.values() for c in cs]
            seen = _visible_value(view, fact, hint, claims)
            cells[f"Visible text{suffix}"] = [seen] if seen else []
            for syntax, label in (
                ("json-ld", "JSON-LD"), ("microdata", "Microdata"), ("rdfa", "RDFa")
            ):
                if syntax in by_syntax:
                    values = [c.value(fact) for c in by_syntax[syntax] if c.value(fact)]
                    cells[f"{label}{suffix}"] = list(dict.fromkeys(values))
                elif syntax == "json-ld":
                    cells[f"{label}{suffix}"] = []
            if not suffix and any(og_values.values()):
                value = og_values.get(fact, "")
                number = schema_number(value) if fact == "price" and value else None
                shown = fmt(number) if number is not None else value
                cells["Open Graph"] = [shown] if shown else []
        flat = {norm(v) if fact in ("name", "brand") else v for vs in cells.values() for v in vs}
        if flat:
            rows.append(FactRow(fact=fact, cells=cells, agree=len(flat) <= 1))
    return rows


def check_render(
    raw: list[Block], js: list[Block], raw_view: VisiblePage, js_view: VisiblePage
) -> list[Issue]:
    issues: list[Issue] = []
    before = {t for b in raw for e in b.entities for t in types_of(e)}
    after = {t for b in js for e in b.entities for t in types_of(e)}
    for name in sorted(after - before):
        issues.append(Issue(
            code="render.only_after_js", severity="warning",
            message=f"{name} schema appears only after JavaScript runs. Readers that do not run "
                    "JavaScript will not see it.", evidence={"type": name}))
    a = main_products(find_products(raw), raw_view)
    b = main_products(find_products(js), js_view)
    if a and b:
        for fact in ("price", "availability"):
            old = {c.value(fact) for c in a if c.value(fact)}
            new = {c.value(fact) for c in b if c.value(fact)}
            if old and new and not old & new:
                issues.append(Issue(
                    code=f"render.{fact}_changes", severity="error",
                    message=f"JavaScript changes the schema {fact} from {', '.join(sorted(old))} "
                            f"to {', '.join(sorted(new))}",
                    evidence={"before": sorted(old), "after": sorted(new)}))
    if not raw_view.main_price and js_view.main_price:
        issues.append(Issue(
            code="render.price_text", severity="warning",
            message=f"The visible price ({js_view.main_price.text}) appears only after "
                    "JavaScript runs"))
    return issues
