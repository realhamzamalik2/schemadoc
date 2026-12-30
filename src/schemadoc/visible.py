"""What a visitor can read: prices, stock wording and text, in English and Korean."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import lxml.html

from .extract import parse_html

SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head", "iframe"}
STRUCK_TAGS = {"del", "s", "strike"}
STRUCK_CLASS = re.compile(
    r"(^|[-_ ])(was|old|strike|striked|compare|consumer|original|before|list-?price)([-_ ]|$)", re.I
)
HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
HEADINGS = {"h1", "h2", "h3", "h4", "h5"}
RELATED = re.compile(
    r"related|you may also|you might also|recommend|customers also|recently viewed|"
    r"similar (items|products)|more from|함께|추천|연관|관련\s*상품|최근\s*본|비슷한",
    re.I,
)

# Every repeat has a limit, so a page full of digits cannot keep the tool busy for minutes.
NUM = (r"(?<!\d)(?:\d{1,3}(?:[.,\s\u00a0]\d{3}){1,4}(?:[.,]\d{1,2})?|"
       r"\d{1,12}(?:[.,]\d{1,2})?)")
MAN = re.compile(
    r"(?<!\d)(\d{1,6}(?:\.\d{1,2})?)\s*만\s*(?:(\d{1,3}(?:,\d{3})|\d{1,4})|(\d)\s*천)?\s*원"
)
WON = re.compile(rf"({NUM})\s*원")
BEFORE = re.compile(rf"(US\$|\$|€|£|₩|¥|₹|\b(?:USD|EUR|GBP|KRW|JPY)\b)\s?({NUM})")
AFTER = re.compile(rf"({NUM})\s?(€|£|\b(?:USD|EUR|GBP|KRW|JPY)\b)")
CURRENCY = {"$": "USD", "US$": "USD", "€": "EUR", "£": "GBP", "₩": "KRW", "¥": "JPY", "₹": "INR"}
# Korean and Japanese pages often use full-width signs and digits, such as ￦ for ₩.
WIDE = str.maketrans("￦￥＄￡，．０１２３４５６７８９", "₩¥$£,.0123456789")

# Money that is on the page but is not the price of the product.
NOT_PRICE_BEFORE = re.compile(
    r"(save|over|above|off|coupon|points?|from only|shipping|delivery|월|할인|적립|쿠폰|"
    r"배송비|배송료|택배(배송)?|설치비)\s*:?\s*$",
    re.I,
)
NOT_PRICE_AFTER = re.compile(
    r"^\s*(/\s*mo|per month|a month|off\b|discount|credit|이상|할인|적립|쿠폰|이하|x\s*\d|씩)", re.I
)

# "Before the discount" marks an old price, even when it is not crossed out in the page code.
OLD_LABEL = re.compile(r"할인\s*전\s*(기준가|가격|금액|판매가)?\s*:?\s*$")

SOLD_OUT = re.compile(
    r"\b(sold out|out of stock|currently unavailable|notify me)\b|품절|재입고\s*알림|판매\s*종료",
    re.I,
)
BUYABLE = re.compile(
    r"\b(add to (cart|bag|basket)|buy now)\b|장바구니|바로\s*구매|구매하기", re.I
)
# Windows that open later, with texts such as "added to your cart".
POPUP = re.compile(r"(^|[-_ ])(pop|popup|modal|dialog|action-sheet|toast)([-_ ]|$)", re.I)
IN_STOCK = re.compile(r"\bin stock\b|재고\s*있음|당일\s*발송", re.I)


@dataclass
class Price:
    amount: float
    currency: str
    text: str
    struck: bool = False


@dataclass
class VisiblePage:
    title: str = ""
    h1: str = ""
    text: str = ""
    main_text: str = ""  # text before any "related products" section
    prices: list[Price] = field(default_factory=list)  # from the main part only
    all_price_count: int = 0
    availability: str | None = None
    buyable: bool = False
    links: int = 0

    @property
    def main_price(self) -> Price | None:
        return next((p for p in self.prices if not p.struck), None)


def parse_number(raw: str) -> float | None:
    """Read 1,299.00 and 1.299,00 and 1 299,00 as the same number."""
    s = re.sub(r"[\s\u00a0]", "", raw)
    if "," in s and "." in s:
        dec = max(s.rfind(","), s.rfind("."))
        s = re.sub(r"[.,]", "", s[:dec]) + "." + s[dec + 1 :]
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        head, _, tail = s.rpartition(sep)
        s = head.replace(sep, "") + (tail if len(tail) == 3 else "." + tail)
    try:
        return float(s)
    except ValueError:
        return None


def schema_number(value: object) -> float | None:
    """Schema prices should use a dot for decimals, but accept common mistakes."""
    if isinstance(value, int | float):
        return float(value)
    raw = re.sub(r"[^\d.,]", "", str(value or ""))
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return float(raw)
    return parse_number(raw) if raw else None


def find_prices(text: str, struck: bool = False) -> list[Price]:
    found: list[tuple[int, int, float, str, bool]] = []

    def add(m: re.Match[str], amount: float | None, currency: str) -> None:
        # "3원색" means three primary colours. Nothing costs less than 10 won.
        if amount is None or (currency == "KRW" and amount < 10) or any(
            m.start() < e and s < m.end() for s, e, *_ in found
        ):
            return
        if NOT_PRICE_BEFORE.search(text[max(0, m.start() - 18) : m.start()]):
            return
        if NOT_PRICE_AFTER.search(text[m.end() : m.end() + 14]):
            return
        old = struck or bool(OLD_LABEL.search(text[max(0, m.start() - 18) : m.start()]))
        found.append((m.start(), m.end(), amount, currency, old))

    for m in MAN.finditer(text):
        amount = float(m[1]) * 10_000
        if m[2]:
            amount += float(m[2].replace(",", ""))
        elif m[3]:
            amount += float(m[3]) * 1_000
        add(m, amount, "KRW")
    for m in WON.finditer(text):
        add(m, parse_number(m[1]), "KRW")
    for m in BEFORE.finditer(text):
        add(m, parse_number(m[2]), CURRENCY.get(m[1], m[1]))
    for m in AFTER.finditer(text):
        add(m, parse_number(m[1]), CURRENCY.get(m[2], m[2]))
    return [Price(a, c, text[s:e], old) for s, e, a, c, old in sorted(found)]


def _hidden(el: lxml.html.HtmlElement) -> bool:
    return (
        el.get("hidden") is not None
        # On a span this only hides text from screen readers. Shops do it with the styled price.
        or (el.get("aria-hidden") == "true" and el.tag not in INLINE)
        or bool(HIDDEN_STYLE.search(el.get("style") or ""))
    )


INLINE = {"span", "b", "strong", "em", "i", "small", "a", "sup", "sub", "font", "bdi", "mark"}


def _buy_button(el: lxml.html.HtmlElement) -> bool:
    """A button or link to buy this product. A link to the cart itself does not count."""
    is_button = el.tag in ("button", "input", "a") or el.get("role") == "button" or (
        re.search(r"btn|button", el.get("class") or "", re.I))
    if not is_button:
        return False
    words = (el.get("value") if el.tag == "input" else el.text_content()) or ""
    words = re.sub(r"\s+", " ", words).strip()
    to_cart = re.search(r"/(cart|basket)\b(?!.*\badd)", el.get("href") or "", re.I)
    return len(words) <= 60 and bool(BUYABLE.search(words)) and not to_cart


def read_visible(html: str) -> VisiblePage:
    doc = parse_html(html)
    page = VisiblePage(title=(doc.findtext(".//title") or "").strip())
    runs: list[tuple[str, bool, bool]] = []  # text, struck, in related section
    state = {"related": False}
    heading_at: list[int] = []

    def push(text: str | None, struck: bool) -> None:
        if text and text.strip():
            runs.append((re.sub(r"\s+", " ", text.translate(WIDE)), struck, state["related"]))

    def visit(el: lxml.html.HtmlElement, struck: bool) -> None:
        if not isinstance(el.tag, str) or el.tag in SKIP_TAGS or _hidden(el):
            return
        struck = struck or el.tag in STRUCK_TAGS or bool(STRUCK_CLASS.search(el.get("class") or ""))
        if el.tag in HEADINGS:
            words = re.sub(r"\s+", " ", el.text_content()).strip()
            if el.tag == "h1" and not page.h1:
                page.h1 = words
                heading_at.append(len(runs))
                state["related"] = False
            elif el.tag != "h1" and RELATED.search(words):
                state["related"] = True
        if el.tag == "footer":
            state["related"] = True
        if el.tag == "a":
            page.links += 1
        # Menus often hold a cart link or a promotion, which say nothing about this page.
        menu = el.tag in ("nav", "dialog") or (
            (el.tag == "header" or POPUP.search(el.get("class") or ""))
            and el.tag != "body" and el.find(".//h1") is None
        )
        before, state["related"] = state["related"], state["related"] or menu
        if not state["related"] and not page.buyable:
            page.buyable = _buy_button(el)
        if el.tag == "input" and el.get("type") in ("submit", "button"):
            push(el.get("value"), struck)
        if el.tag not in INLINE:
            runs.append(("\n", struck, state["related"]))
        push(el.text, struck)
        for child in el:
            visit(child, struck)
            push(child.tail, struck)
        if el.tag not in INLINE:
            runs.append(("\n", struck, state["related"]))
        if menu:
            state["related"] = before

    body = doc.find("body")
    visit(body if body is not None else doc, False)

    def join(items: list[tuple[str, bool, bool]]) -> str:
        return re.sub(r"\s*\n\s*", "\n", "".join(t for t, _, _ in items)).strip()

    page.text = join(runs)
    main = [r for r in runs if not r[2]]
    page.main_text = join(main)

    # Join neighbouring text with the same struck state, so "<b>39,000</b>원" stays one price.
    buf, buf_struck = "", False
    for text, struck, _ in [*main, ("\n", True, False)]:
        if (text == "\n" or struck != buf_struck) and buf:
            page.prices += find_prices(buf, buf_struck)
            buf = ""
        if text != "\n":
            buf, buf_struck = buf + text, struck
    # The first price after the heading is the best guess for the main one.
    if heading_at:
        early = len(find_prices(join([r for r in runs[: heading_at[0]] if not r[2]])))
        page.prices = page.prices[early:] + page.prices[:early]
    page.all_price_count = sum(len(find_prices(line)) for line in page.text.split("\n"))

    sold, buy = bool(SOLD_OUT.search(page.main_text)), page.buyable
    if sold and not buy:
        page.availability = "OutOfStock"
    elif (buy or IN_STOCK.search(page.main_text)) and not sold:
        page.availability = "InStock"
    return page
