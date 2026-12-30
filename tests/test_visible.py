import pytest

from schemadoc.visible import find_prices, parse_number, read_visible


@pytest.mark.parametrize(("text", "amount", "currency"), [
    ("$1,299.00", 1299, "USD"), ("1.299,00 €", 1299, "EUR"), ("₩39,000", 39000, "KRW"),
    ("39,000원", 39000, "KRW"), ("12만 9,000원", 129000, "KRW"), ("129만원", 1290000, "KRW"),
    ("3만 9천원", 39000, "KRW"), ("KRW 15,000", 15000, "KRW"),
])
def test_prices(text, amount, currency):
    (price,) = find_prices(text)
    assert (price.amount, price.currency) == (amount, currency)


@pytest.mark.parametrize("text", [
    "Save $10 today", "$25/month", "Free delivery over $50", "5,000원 할인",
    "50,000원 이상 무료배송", "월 12,000원",
])
def test_money_that_is_not_the_price(text):
    assert find_prices(text) == []


def test_number_styles():
    assert parse_number("1,299") == parse_number("1.299") == parse_number("1 299,00") == 1299
    assert parse_number("12.5") == 12.5


def test_hidden_struck_and_related_prices():
    page = read_visible(
        "<body><h1>Lamp</h1><p style='display:none'>$5</p><del>$90</del> <b>$70</b>"
        "<button>Buy now</button><h2>You may also like</h2><p>$33</p></body>")
    assert [(p.amount, p.struck) for p in page.prices] == [(90, True), (70, False)]
    assert page.main_price.amount == 70 and page.availability == "InStock"


def test_price_split_over_tags_and_korean_sold_out():
    page = read_visible("<h1>의자</h1><p><b>39,000</b>원</p><button>품절</button>")
    assert page.main_price.amount == 39000
    assert page.availability == "OutOfStock"


def test_korean_shop_markup_with_full_width_won_and_hidden_span():
    page = read_visible(
        "<h1>책장</h1><span aria-hidden='true'><span>￦</span><span>80,000</span></span>"
        "<span class='sr'>가격 ￦ 80000</span><div>정가: ￦89,900</div>")
    assert page.main_price.amount == 80_000 and page.main_price.currency == "KRW"
    assert 89_900 in {p.amount for p in page.prices}


def test_menu_hidden_from_screen_readers_is_skipped():
    assert not read_visible("<h1>x</h1><div aria-hidden='true'>$5.00</div>").prices


def test_parts_that_react_sends_late_are_read_in_place():
    html = """<body><header><a>장바구니</a></header><main><template id="B:0"></template></main>
    <footer>LG</footer><div hidden id="S:0"><h1>물걸레</h1>
    <p><span>할인 전 기준가</span>12,100원</p>
    <span><span>할인율</span>5%</span><em>11,400</em><span>원</span>
    <dl><dt>택배배송 3,000원</dt></dl></div></body>"""
    page = read_visible(html)
    assert page.h1 == "물걸레" and page.main_price.amount == 11400
    assert [p.amount for p in page.prices if not p.struck] == [11400]
    assert not page.buyable  # the cart link is in the menu


def test_three_primary_colours_is_not_a_price():
    assert find_prices("정밀 컬러 기술로 3원색") == []


@pytest.mark.parametrize(("html", "buyable"), [
    ("<button>구매하기</button>", True),
    ('<a href="#none" onclick="buy()">장바구니</a>', True),
    ('<div class="btn_buy">바로구매</div>', True),
    ('<input type="submit" value="Add to cart">', True),
    ('<a href="/shop/cart/index"><em>장바구니</em></a>', False),
    ("<p>최종 금액은 장바구니에서 확인이 가능합니다.</p>", False),
    ('<article class="action-sheet cart-action"><button>장바구니에 담았습니다</button></article>',
     False),
])
def test_only_a_real_buy_button_counts(html, buyable):
    assert read_visible(f"<h1>세탁기</h1>{html}").buyable is buyable
