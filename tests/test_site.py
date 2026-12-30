import httpx
import pytest

from schemadoc.audit import analyse_html, check_page, check_site
from schemadoc.demo import PRODUCTS, SCORED, demo_shop, expected_codes, product
from schemadoc.fetch import Fetcher, FetchError, read_sitemap
from schemadoc.grouping import url_patterns
from schemadoc.report import groups_csv, issues_csv, site_html
from schemadoc.robots import Robots
from schemadoc.sampling import likely_range, lower_bound


@pytest.fixture(scope="module")
def site():
    with demo_shop() as root:
        yield check_site(root, Fetcher(delay=0))


def test_planted_mistakes_are_found_without_false_alarms():
    """Static checks only. The two JavaScript mistakes are covered in test_checks."""
    for no in range(1, PRODUCTS + 1):
        if no % 24 in (22, 23):
            continue
        result = analyse_html(product(no, "http://shop.test"), f"http://shop.test/view.php?no={no}")
        found = {i.code for i in result.issues if i.code in SCORED and i.severity != "info"}
        assert found == expected_codes(no), no


def test_shared_address_is_split_by_content(site):
    kinds = {g.page_type for g in site.groups if g.pattern == "/view.php?no=*"}
    assert kinds == {"product", "article"}
    article = next(g for g in site.groups if g.page_type == "article")
    assert article.found_low <= 60 <= article.found_high


def test_small_part_of_the_site_is_opened(site):
    assert site.urls_found == 316
    assert site.pages_checked < 80


def test_organization_difference_is_found(site):
    assert {"entity.logo", "entity.sameAs"} <= {i.code for i in site.site_issues}


def test_reports(site):
    html = site_html(site)
    assert "Schema map of" in html and "Product (PDP)" in html
    assert "page_type" in groups_csv(site) and "truth.price" in issues_csv(site.pages)


def test_page_limit():
    with demo_shop() as root:
        assert check_site(root, Fetcher(delay=0), max_pages=10).pages_checked == 10


def test_robots_is_respected():
    with demo_shop() as root:
        fetcher = Fetcher(delay=0)
        fetcher.robots(root).disallow_all = True
        with pytest.raises(FetchError):
            fetcher.page(root + "/")


def test_url_patterns():
    urls = [f"https://a.b/products/item-{i}" for i in range(20)] + ["https://a.b/about"]
    urls += [f"https://a.b/shop?cat=shoes&no={i}" for i in range(9)]
    patterns = url_patterns(urls)
    assert patterns[urls[0]] == "/products/*"
    assert patterns["https://a.b/about"] == "/about"
    assert patterns["https://a.b/shop?cat=shoes&no=3"] == "/shop?cat=shoes&no=*"


def test_sampling_maths():
    assert lower_bound(30, 30, 12_400) == pytest.approx(0.905, abs=0.001)
    assert lower_bound(12, 12, 12) == 1
    assert lower_bound(0, 20, 100) == 0
    low, high = likely_range(4, 40, 300)
    assert low < 30 < high


def test_sitemap_ignores_image_entries():
    ns = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:i="http://x/image"'
    body = (f"<urlset {ns}><url><loc>https://a.b/1</loc><i:image><i:loc>https://a.b/1.jpg</i:loc>"
            "</i:image></url></urlset>")
    assert read_sitemap(body.encode()) == ([], ["https://a.b/1"])


def test_csv_does_not_run_formulas():
    page = analyse_html("<h1>x</h1>", "=cmd()")
    page.issues = [page.issues[0]] if page.issues else page.issues
    assert "\n=cmd" not in issues_csv([page])


def test_robots_rules():
    text = """\ufeffUser-agent: DOC
Disallow: /

User-agent: *
Disallow: /w/
Disallow: /*.pdf$
Disallow: /shop
Allow: /shop/open
Crawl-delay: 2
Sitemap: https://a.b/map.xml"""
    robots = Robots.parse(text, "SchemaDocBot")
    assert robots.allowed("https://a.b/wiki/Page")
    assert not robots.allowed("https://a.b/w/index.php")
    assert not robots.allowed("https://a.b/x.pdf")
    assert robots.allowed("https://a.b/x.pdf?y")
    assert not robots.allowed("https://a.b/shop/closed")
    assert robots.allowed("https://a.b/shop/open/1")
    assert robots.sitemaps == ["https://a.b/map.xml"] and robots.crawl_delay == 2
    assert not Robots.parse(text, "doc").allowed("https://a.b/")


def test_languages_share_a_pattern():
    urls = [f"https://a.b/{x}/docs/{i}{i}{i}{i}" for x in ("en-US", "de", "ko") for i in range(4)]
    assert set(url_patterns(urls).values()) == {"/*/docs/*"}


def test_fold_out_menu_is_not_a_faq():
    menu = "<details><summary>Guides</summary></details>" * 5
    asked = "<details><summary>Can I return it?</summary></details>" * 5
    for body, kind in ((menu, "other"), (f"<nav>{asked}</nav>", "other"), (asked, "faq")):
        assert analyse_html(f"<h1>x</h1>{body}", "https://a.b/docs/x").page_type == kind


def test_stops_when_the_site_asks_for_fewer_requests():
    calls = []

    def answer(request):
        calls.append(request.url.path)
        if request.url.path == "/sitemap.xml":
            rows = "".join(f"<url><loc>http://a.b/products/{i}</loc></url>" for i in range(50))
            return httpx.Response(200, text=f'<urlset xmlns="http://x">{rows}</urlset>')
        return httpx.Response(404 if request.url.path == "/robots.txt" else 429)

    fetcher = Fetcher(delay=0, client=httpx.Client(transport=httpx.MockTransport(answer)))
    fetcher._slow_down = lambda r, slow=fetcher._slow_down: (slow(r), setattr(fetcher, "delay", 0))
    with pytest.raises(FetchError, match="fewer requests"):
        check_site("http://a.b", fetcher)
    assert len([c for c in calls if c not in ("/robots.txt", "/sitemap.xml",
                                              "/sitemap_index.xml")]) <= 5


def test_article_that_sells_something_is_an_article():
    body = "<h1>Our new shoe</h1><p>$98.00</p><button>Add to cart</button><article>x</article>"
    assert analyse_html(body, "https://a.b/blogs/news/shoe").page_type == "article"
    assert analyse_html(body, "https://a.b/products/shoe").page_type == "product"
    assert analyse_html("<h1>Men</h1>", "https://a.b/collections/men").page_type == "category"
    assert analyse_html("<h1>Sinks</h1>", "https://a.b/kr/cat/sinks-1/").page_type == "category"
    room = "<h1>A small kitchen</h1><p>$98.00</p><button>Add to cart</button>"
    assert analyse_html(room, "https://a.b/rooms/kitchen/gallery/small").page_type != "product"


def _site(answer):
    return Fetcher(delay=0, client=httpx.Client(
        transport=httpx.MockTransport(answer), follow_redirects=True))


def test_wrong_address_gives_a_clear_error():
    def answer(request):
        raise httpx.ConnectError("[Errno 11001] getaddrinfo failed")

    with pytest.raises(FetchError, match="not found. Check the spelling"):
        check_site("https://no-such-site.test", _site(answer))


def test_other_addresses_in_the_sitemap_are_mentioned():
    def answer(request):
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text='<urlset xmlns="http://x"><url><loc>https://a.b/</loc>'
                                  "</url><url><loc>https://geo.a.b/x</loc></url></urlset>")
        return httpx.Response(200, html="<h1>Hi</h1>")

    notes = check_site("https://a.b", _site(answer)).notes
    assert any("1 page(s) on geo.a.b" in n for n in notes)


def test_redirect_and_missing_schema_are_mentioned():
    def answer(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(404 if "robots" in request.url.path else 200, html="<h1>Hi</h1>")

    codes = {i.code for i in check_page("https://a.b/old", _site(answer)).issues}
    assert {"fetch.redirect", "missing.any"} <= codes


def test_a_folder_limits_the_check():
    asked = []

    def answer(request):
        path = request.url.path
        asked.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="Sitemap: https://x.example/sitemap.xml")
        if path == "/sitemap.xml":
            names = ["prod-lt-LT.xml", "prod-ko-KR.xml", "cat-ko-KR.xml"]
            return httpx.Response(200, text="<sitemapindex>" + "".join(
                f"<sitemap><loc>https://x.example/{n}</loc></sitemap>" for n in names)
                + "</sitemapindex>")
        if path.endswith(".xml"):
            kind, language, country = path[1:-4].split("-")
            return httpx.Response(200, text="<urlset>" + "".join(
                f"<url><loc>https://x.example/{country.lower()}/{language}/{kind}/{n}</loc></url>"
                for n in range(3)) + "</urlset>")
        return httpx.Response(200, html="<h1>Page</h1>")

    result = check_site("https://x.example/kr/ko/", _site(answer))
    assert result.urls_found == 7
    assert {p.url.split("/")[3] for p in result.pages} == {"kr"}
    assert result.pages[0].url == "https://x.example/kr/ko/"
    assert "/prod-lt-LT.xml" not in asked
    assert any("Only pages under /kr/ko/" in n for n in result.notes)

    # One page is not a folder, so the whole website is checked.
    result = check_site("https://x.example/kr/ko/prod/1", _site(answer))
    assert any("whole website" in n for n in result.notes)


def test_groups_that_were_not_opened_are_folded(site):
    group = site.groups[0].model_copy(update={"checked": 0, "coverage": [], "pattern": "/shut/*"})
    page = site_html(site.model_copy(update={"groups": [*site.groups, group]}))
    assert "1 more address group(s)" in page and page.index("/shut/*") > page.index("</table>")
    assert "more address group(s)" not in site_html(site)


def test_www_is_tried_when_the_short_address_is_silent():
    def answer(request):
        if request.url.host == "x.example":
            raise httpx.ConnectTimeout("timed out")
        return httpx.Response(200 if request.url.path == "/" else 404, html="<h1>Shop</h1>")

    result = check_site("x.example", _site(answer))
    assert result.site == "https://www.x.example" and result.pages_checked == 1
    assert any(n.startswith("x.example did not answer") for n in result.notes)
    page = check_page("https://x.example/", _site(answer))
    assert page.url == "https://www.x.example/"
    assert "fetch.www" in {i.code for i in page.issues}


def test_product_page_that_loads_its_price_later():
    body = "<h1>Air purifier</h1><p>Clean air.</p>"
    assert analyse_html(body, "https://a.b/product/air-purifier/fs063psdam").page_type == "product"
    assert analyse_html(body, "https://a.b/product/air-purifier").page_type == "other"
    assert analyse_html(body, "https://a.b/home").page_type == "home"


def test_many_product_shelves_are_one_group():
    urls = [f"https://a.b/{top}/{name}s/item{n}000" for top in ("product", "about")
            for name in "abcdefghijkl" for n in range(6)]
    patterns = set(url_patterns(urls).values())
    assert "/product/*/*" in patterns and "/about/as/*" in patterns


def test_model_numbers_and_shelves():
    body = "<h1>Air conditioner</h1><p>399,000원</p><button>구매하기</button>"
    assert analyse_html(body, "https://a.b/business/tvs").page_type == "product"
    assert analyse_html(body, "https://a.b/business/tvs", None,
                        frozenset({"/business/tvs"})).page_type == "category"
    plain = "<article><h1>Air conditioner</h1></article>"
    assert analyse_html(plain, "https://a.b/business/ac/fq18fn9be2").page_type == "product"
    assert analyse_html(plain, "https://a.b/story/life/clothing-tips-043").page_type != "product"
    assert analyse_html(plain, "https://a.b/business/tvs/m875skv282s__").page_type == "product"
    assert analyse_html(body, "https://a.b/story/tower2-ac-function-guide").page_type != "product"
    assert analyse_html(plain, "https://a.b/story/8e55cc31ab").page_type != "product"
