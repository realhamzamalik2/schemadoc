"""A made-up furniture shop with planted schema mistakes, for the demo and for scoring.

Products and journal posts share one unclear address, /view.php?no=123, as many older shops do.
The shop also has harmless look-alikes (variants, instalments, related items) that a careless
checker would report by mistake.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PRODUCTS = 240
POSTS = 60
ITEMS = ["Oak Side Table", "Linen Floor Lamp", "Walnut Desk", "Rattan Chair", "Pine Bookshelf",
         "Ceramic Stool", "Birch Bed Frame", "Steel Coat Rack"]

# slot (product number modulo 24) -> planted mistake and the codes a good checker should report
MISTAKES: dict[int, tuple[str, set[str]]] = {
    1: ("two blocks, two prices", {"conflict.price", "truth.price"}),
    4: ("schema price is out of date", {"truth.price"}),
    7: ("sold out, schema says in stock", {"truth.availability"}),
    9: ("review plugin adds a second rating", {"conflict.rating", "conflict.review_count",
                                              "truth.rating"}),
    11: ("schema has the crossed-out price", {"truth.price"}),
    13: ("trailing comma breaks the block", {"syntax.invalid", "missing.type"}),
    15: ("rating not shown anywhere", {"truth.rating"}),
    17: ("offer without a price", {"property.required"}),
    19: ("Korean price is out of date", {"truth.price"}),
    21: ("wrong currency", {"truth.currency"}),
    22: ("schema only after JavaScript", {"render.only_after_js"}),
    23: ("JavaScript changes the price", {"render.price_changes"}),
}
TRAPS = {
    2: "same block twice, same values",
    5: "Korean price written as 12만 9,000원",
    6: "monthly instalments shown",
    8: "price range with variants",
    10: "correctly sold out",
    14: "sale price, correct schema",
}
SCORED = {c for _, codes in MISTAKES.values() for c in codes}


def _page(title: str, body: str, blocks: list[object], head: str = "") -> str:
    scripts = "".join(
        '<script type="application/ld+json">'
        + (b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)) + "</script>\n"
        for b in blocks
    )
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{escape(title)}"
        f"</title>{head}\n{scripts}<style>body{{font:16px system-ui;max-width:860px;margin:2rem "
        "auto;padding:0 1rem}del{color:#777}</style></head><body><header><a href='/'>Nordhem Demo"
        f"</a> <a href='/category/tables'>Tables</a></header><main>{body}</main>"
        "<footer>Nordhem Demo is a made-up shop. Free delivery over $500.</footer></body></html>"
    )


def _org(root: str, old: bool = False) -> dict:
    return {
        "@context": "https://schema.org", "@type": "Organization", "@id": f"{root}/#org",
        "name": "Nordhem Demo", "url": root,
        "logo": f"{root}/{'old-logo' if old else 'logo'}.png",
        "sameAs": ["https://www.example.com/nordhem-old"] if old else [
            "https://www.example.com/nordhem", "https://social.example/nordhem"],
    }


def _crumbs(root: str, name: str) -> dict:
    return {
        "@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": root + "/"},
            {"@type": "ListItem", "position": 2, "name": name}],
    }


def product(no: int, root: str) -> str:
    slot, name = no % 24, f"{ITEMS[no % len(ITEMS)]} {no}"
    price = 80 + (no * 7) % 400
    korean = slot in (5, 19)
    won = 129_000
    amount, currency = (won, "KRW") if korean else (price, "USD")
    schema: dict = {
        "@context": "https://schema.org", "@type": "Product", "name": name, "sku": f"NH-{no}",
        "image": f"{root}/img/{no}.jpg", "description": f"{name} made for small rooms.",
        "brand": {"@type": "Brand", "name": "Nordhem"},
        "offers": {"@type": "Offer", "price": str(amount), "priceCurrency": currency,
                   "availability": "https://schema.org/InStock"},
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.6",
                            "reviewCount": 20 + no},
    }
    offer = schema["offers"]
    shown = "<b>12만 9,000원</b>" if korean else f"<b>${price}.00</b>"
    button, rating, extra, after = "<button>Add to cart</button>", "4.6 out of 5", "", ""
    blocks: list[object] = [_crumbs(root, name)]

    if slot == 1:
        blocks.append({"@context": "https://schema.org", "@type": "Product", "name": name,
                       "offers": {"@type": "Offer", "price": price + 40, "priceCurrency": "USD"}})
    elif slot == 2:
        blocks.append(schema)
    elif slot == 4:
        offer["price"] = str(price - 15)
    elif slot == 6:
        extra = f"<p>or ${price // 4}/month for 4 months. Save $10 with the app.</p>"
    elif slot in (7, 10):
        button = "<button disabled>Sold out</button>"
        if slot == 10:
            offer["availability"] = "https://schema.org/OutOfStock"
    elif slot == 8:
        schema["offers"] = {"@type": "AggregateOffer", "lowPrice": price, "highPrice": price + 90,
                            "priceCurrency": "USD", "offerCount": 3}
    elif slot == 9:
        extra = (
            '<div itemscope itemtype="https://schema.org/Product">'
            f'<meta itemprop="name" content="{name}">'
            '<div itemprop="aggregateRating" itemscope '
            'itemtype="https://schema.org/AggregateRating"><meta itemprop="ratingValue" '
            'content="4.9"><meta itemprop="reviewCount" content="312"></div></div>')
    elif slot in (11, 14):
        shown = f"<del>${price + 60}.00</del> <b>${price}.00</b>"
        if slot == 11:
            offer["price"] = str(price + 60)
    elif slot == 15:
        rating = "No reviews yet"
    elif slot == 17:
        del offer["price"]
    elif slot == 19:
        offer["price"] = "119000"
    elif slot == 21:
        offer["priceCurrency"] = "KRW"
    if slot == 13:
        blocks.append(json.dumps(schema)[:-1] + ",}")
    elif slot == 22:
        after = ("<script>const s=document.createElement('script');s.type='application/ld+json';"
                 f"s.textContent={json.dumps(json.dumps(schema))};document.head.append(s)</script>")
    else:
        blocks.append(schema)
    if slot == 23:
        after = (
            "<script>const n=[...document.querySelectorAll('script[type=\"application/ld+json\"]')]"
            ".pop();const d=JSON.parse(n.textContent);d.offers.price='" + str(price - 20)
            + "';n.textContent=JSON.stringify(d);"
            f"document.querySelector('#price').innerHTML='<b>${price - 20}.00</b>'</script>")
    body = (
        f"<h1>{name}</h1><p id='price'>{shown}</p><p>{rating}</p>{extra}{button}"
        f"<p>{name} made for small rooms.</p><h2>You may also like</h2><ul>"
        + "".join(f"<li><a href='/view.php?no={(no + k) % PRODUCTS + 1}'>{ITEMS[k]}</a> "
                  f"${99 + k * 10}.00</li>" for k in range(4))
        + f"</ul>{after}")
    return _page(name, body, blocks)


def post(no: int, root: str) -> str:
    title = f"How to care for wood, part {no - 1000}"
    schema = {
        "@context": "https://schema.org", "@type": "BlogPosting", "headline": title,
        "datePublished": "2026-10-02", "dateModified": "2026-11-02",
        "image": f"{root}/img/post.jpg", "author": {"@type": "Person", "name": "Demo Writer"},
        "publisher": _org(root, old=True),
    }
    text = "<p>" + "Wipe the surface with a soft cloth and keep it away from strong sun. " * 22
    body = (f"<article><h1>{title}</h1><time datetime='2026-10-02'>2 Oct 2026</time>"
            f"{text}</p></article>")
    return _page(title, body, [schema, _crumbs(root, title)],
                 "<meta property='og:type' content='article'>")


def category(name: str, root: str) -> str:
    cards = "".join(
        f"<li class='card'><a href='/view.php?no={k + 1}'><img src='/i.jpg' alt=''>"
        f"{ITEMS[k % 8]}</a><p>${90 + k * 5}.00</p></li>" for k in range(12))
    return _page(name.title(), f"<h1>{name.title()}</h1><ul>{cards}</ul>",
                 [_crumbs(root, name.title())])


def faq(name: str, root: str) -> str:
    qs = ["How long is delivery?", "Can I return an item?", "Do you ship abroad?"]
    schema = {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q,
         "acceptedAnswer": {"@type": "Answer", "text": "Please see our policy."}} for q in qs]}
    body = f"<h1>{name.title()}</h1>" + "".join(
        f"<details><summary>{q}</summary>Please see our policy.</details>" for q in qs)
    return _page(name.title(), body, [schema])


CATEGORIES = ["tables", "lamps", "chairs", "beds", "shelves", "storage", "desks", "outdoor",
              "kids", "office", "sale", "new"]
HELP = ["delivery", "returns", "payment"]


def respond(path: str, root: str) -> tuple[int, str, str]:
    parts = urlsplit(path)
    if parts.path == "/robots.txt":
        return 200, "text/plain", f"User-agent: *\nAllow: /\nSitemap: {root}/sitemap.xml\n"
    if parts.path == "/sitemap.xml":
        urls = [f"{root}/", *(f"{root}/view.php?no={n}" for n in range(1, PRODUCTS + 1)),
                *(f"{root}/view.php?no={1000 + n}" for n in range(1, POSTS + 1)),
                *(f"{root}/category/{c}" for c in CATEGORIES), *(f"{root}/help/{h}" for h in HELP)]
        rows = "".join(f"<url><loc>{escape(u)}</loc></url>" for u in urls)
        return 200, "application/xml", (
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>')
    kind = "text/html; charset=utf-8"
    if parts.path == "/":
        site = {"@context": "https://schema.org", "@type": "WebSite", "name": "Nordhem Demo",
                "url": root + "/"}
        return 200, kind, _page("Nordhem Demo", "<h1>Furniture for small rooms</h1>",
                                [_org(root), site])
    if parts.path == "/view.php":
        no = int(parse_qs(parts.query).get("no", ["0"])[0])
        if 1 <= no <= PRODUCTS:
            return 200, kind, product(no, root)
        if 1000 < no <= 1000 + POSTS:
            return 200, kind, post(no, root)
    if parts.path.startswith("/category/") and parts.path[10:] in CATEGORIES:
        return 200, kind, category(parts.path[10:], root)
    if parts.path.startswith("/help/") and parts.path[6:] in HELP:
        return 200, kind, faq(parts.path[6:], root)
    return 404, kind, "<h1>Not found</h1>"


def expected_codes(no: int) -> set[str]:
    return MISTAKES.get(no % 24, ("", set()))[1]


@contextmanager
def demo_shop(port: int = 0) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            root = f"http://{self.headers.get('Host')}"
            status, kind, text = respond(self.path, root)
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
