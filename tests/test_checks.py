import json

from schemadoc.audit import analyse_html
from schemadoc.extract import extract_blocks

URL = "https://shop.example/products/lamp"


def page(*blocks, body="<p>$70.00</p><button>Add to cart</button>"):
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(b)}</script>'
                      for b in blocks)
    return f"<html><head>{scripts}</head><body><h1>Lamp</h1>{body}</body></html>"


def lamp(price="70.00", **extra):
    return {"@context": "https://schema.org", "@type": "Product", "name": "Lamp",
            "offers": {"@type": "Offer", "price": price, "priceCurrency": "USD"}, **extra}


def codes(html, severity=None, **kw):
    return {i.code for i in analyse_html(html, URL, **kw).issues
            if severity is None or i.severity == severity}


def test_clean_page_has_no_errors():
    assert codes(page(lamp()), "error") == set()


def test_price_conflict_is_fixed_and_verified():
    result = analyse_html(page(lamp(), lamp("95")), URL)
    assert {"conflict.price", "truth.price"} <= {i.code for i in result.issues}
    assert result.fix.verified and result.fix.after_errors == 0
    assert result.fix.snippet["offers"]["price"] == "70"
    assert result.fix.template["offers"]["price"] == "{{offer.price}}"


def test_fix_asks_when_page_shows_several_prices():
    body = "<p>$70</p><p>$80</p><button>Add to cart</button>"
    fix = analyse_html(page(lamp("70"), lamp("80"), body=body), URL).fix
    assert not fix.verified and any("price" in q for q in fix.needs_choice)


def test_variants_with_different_sku_are_not_a_conflict():
    assert "conflict.price" not in codes(page(lamp(sku="A"), lamp("95", sku="B")))


def test_repeated_identical_block_is_only_information():
    assert codes(page(lamp(), lamp()), "error") == set()
    assert "duplicate.same" in codes(page(lamp(), lamp()), "info")


def test_product_group_price_range():
    group = {"@type": "ProductGroup", "name": "Lamp", "hasVariant": [
        {"@type": "Product", "name": "Lamp S", "offers": {"@type": "Offer", "price": p}}
        for p in (60, 90)]}
    assert "truth.price" not in codes(page(group))


def test_microdata_and_json_ld_disagree():
    micro = ('<div itemscope itemtype="https://schema.org/Product"><span itemprop="name">Lamp'
             '</span><div itemprop="offers" itemscope itemtype="https://schema.org/Offer">'
             '<meta itemprop="price" content="55"></div></div>')
    html = page(lamp(), body="<p>$70</p><button>Add to cart</button>" + micro)
    assert "conflict.price" in codes(html)


def test_rdfa_is_read():
    html = ('<div vocab="https://schema.org/" typeof="Product"><span property="name">Lamp</span>'
            '<div property="offers" typeof="Offer"><span property="price">70</span></div></div>')
    (block,) = extract_blocks(html)
    assert block.syntax == "rdfa"
    assert block.entities[0]["offers"]["price"] == "70"


def test_graph_references_are_followed():
    graph = {"@context": "https://schema.org", "@graph": [
        {"@type": "Product", "name": "Lamp", "offers": {"@id": "#o"}},
        {"@type": "Offer", "@id": "#o", "price": "99"}]}
    assert "truth.price" in codes(page(graph))


def test_broken_json_and_missing_properties():
    html = '<script type="application/ld+json">{"@type": "Product",}</script><h1>x</h1>'
    assert "syntax.invalid" in codes(html)
    assert "property.required" in codes(page({"@type": "LocalBusiness", "name": "A"}))


def test_schema_only_after_javascript():
    assert "render.only_after_js" in codes(page(), rendered_html=page(lamp()))
    assert "render.price_changes" in codes(
        page(lamp()), rendered_html=page(lamp("60"), body="<p>$60</p><button>Buy now</button>"))


def test_faq_is_information_not_error():
    faq = {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Why?"}]}
    assert "type.retired" in codes(page(faq), "info")


def test_korean_product_page():
    schema = lamp("129000")
    schema["offers"]["priceCurrency"] = "KRW"
    same = page(schema, body="<p>12만 9,000원</p><button>장바구니</button>")
    assert codes(same, "error") == set()
    assert "truth.price" in codes(page(schema, body="<p>99,000원</p><button>장바구니</button>"))


def _shop(price_html):
    return analyse_html(
        '<script type="application/ld+json">{"@type":"Product","name":"Desk","offers":{"@type":'
        '"Offer","price":"89900","priceCurrency":"KRW"}}</script><h1>Desk</h1>'
        f"{price_html}<button>장바구니</button>", "https://a.b/p/desk")


def test_member_price_first_is_a_note_not_an_error():
    page = _shop("<b>￦80,000</b><div>정가: ￦89,900</div>")
    assert {"truth.price_order"} <= {i.code for i in page.issues}
    assert not page.count("error")


def test_unread_price_is_admitted():
    page = _shop("")
    assert "truth.price_not_read" in {i.code for i in page.issues}
    assert next(r for r in page.facts if r.fact == "price").sources == 1
