"""Hostile and broken input: from the person, from other websites, and from the pages checked."""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from schemadoc import web
from schemadoc.audit import analyse_html, check_page, check_site
from schemadoc.cli import main
from schemadoc.fetch import Fetcher, FetchError, clean_address, is_private, read_sitemap
from schemadoc.report import page_html
from schemadoc.visible import find_prices


def site(answer):
    fetcher = Fetcher(delay=0)
    fetcher.client = httpx.Client(
        transport=httpx.MockTransport(answer), follow_redirects=True,
        event_hooks={"request": [fetcher._guard]})
    return fetcher


@pytest.mark.parametrize("text", [
    "", "  ", "' OR 1=1 --", "'; DROP TABLE users; --", "<script>alert(1)</script>",
    "javascript:alert(1)", "file:///etc/passwd", "ftp://a.b", "http://[bad", "http://",
    "https://a b.com", "http://a:99999/", "\x00", "a" * 5000, "http://me:pw@a.b", "http://a..b",
])
def test_bad_addresses_are_refused(text, monkeypatch):
    with pytest.raises(FetchError):
        clean_address(text)
    monkeypatch.setattr(web, "_work", lambda *_: pytest.fail("a check was started"))
    answer = TestClient(web.app).post("/start", data={"url": text})
    assert answer.status_code == 400 and 'role="alert"' in answer.text
    assert "<script>alert" not in answer.text


def test_good_addresses_are_accepted():
    assert clean_address(" example.com ") == "https://example.com"
    assert clean_address("http://한국.kr/제품?a=1") == "http://한국.kr/제품?a=1"
    assert clean_address("http://localhost:3000/") == "http://localhost:3000/"


def test_other_websites_cannot_start_a_check(monkeypatch):
    monkeypatch.setattr(web, "_work", lambda *_: None)
    client = TestClient(web.app, base_url="http://127.0.0.1:8330")
    send = {"url": "/start", "data": {"url": "a.example"}, "follow_redirects": False}
    assert client.post(**send, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post(**send, headers={"Origin": "null"}).status_code == 403
    assert client.post(**send, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post(**send, headers={"Origin": "http://127.0.0.1:8330"}).status_code == 303
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert "frame-ancestors 'none'" in client.get("/").headers["content-security-policy"]
    # With "no-referrer", browsers send "Origin: null" for our own form, which would be refused.
    assert client.get("/").headers["referrer-policy"] == "same-origin"


def test_unknown_pages_and_wrong_numbers():
    client = TestClient(web.app)
    for path in ("/nothing", "/job/x", "/job/x/export.json", "/job/%2e%2e%2fetc", "/openapi.json"):
        assert client.get(path).status_code == 404
    assert client.get("/job/x/status").json()["error"]
    answer = client.post("/start", data={"url": "a.example", "max_pages": "many"})
    assert answer.status_code == 400 and "number from 1 to 500" in answer.text


def test_running_checks_are_never_forgotten(monkeypatch):
    monkeypatch.setattr(web, "_work", lambda *_: None)
    monkeypatch.setattr(web, "JOBS", type(web.JOBS)())
    client = TestClient(web.app)
    for n in range(12):
        client.post("/start", data={"url": f"a{n}.example"}, follow_redirects=False)
    assert len(web.JOBS) == 12
    for job in web.JOBS.values():
        job.error = "stopped"
    client.post("/start", data={"url": "b.example"}, follow_redirects=False)
    assert len(web.JOBS) == 10


def test_page_code_cannot_run_in_the_report():
    evil = "<img src=x onerror=alert(1)>"
    data = {"@type": "Product", "name": evil, "sku": '"><svg onload=alert(1)>',
            "url": "javascript:alert(1)", "offers": {"@type": "Offer", "price": "6"}}
    html = (f"<title>&lt;script&gt;alert(1)&lt;/script&gt;</title><h1>{evil}</h1><p>$5</p>"
            f'<script type="application/ld+json">{json.dumps(data)}</script>')
    report = page_html(analyse_html(html, "https://a.b/products/1"))
    for bad in (evil, "<svg onload", "<script>alert", 'href="javascript'):
        assert bad not in report


def test_a_public_site_cannot_reach_the_home_network():
    def answer(request):
        assert request.url.host != "192.168.0.1"
        return httpx.Response(302, headers={"Location": "http://192.168.0.1/admin"})

    assert "private network" in check_page("https://x.example/", site(answer)).error
    assert is_private("127.0.0.1") and is_private("10.0.0.5") and is_private("::1")
    assert is_private("app.localhost") and not is_private("8.8.8.8")


@pytest.mark.parametrize("block", [
    "[" * 100_000, '{"@type":"Product","x":' * 900 + "1" + "}" * 900,
    "null", '"text"', '[null,1,[{"@type":null}]]',
    '{"@type":["Product",5,null],"offers":"free","name":{"a":1},"aggregateRating":[1]}',
    '{"@type":"Product","offers":[{"price":{"x":1}},{"price":"NaN"},{"price":-5},{"price":null}]}',
    '{"@type":"BreadcrumbList","itemListElement":[null,3,{"position":"a"},{"item":3}]}',
])
def test_strange_schema_does_not_stop_the_check(block):
    html = f'<h1>P</h1><p>$5</p><script type="application/ld+json">{block}</script>'
    page = analyse_html(html, "https://a.b/products/1")
    assert page_html(page) and page.model_dump_json()


def test_strange_text_is_read_quickly():
    started = time.monotonic()
    for text in ("1" * 200_000, "1," * 100_000, "111 " * 50_000, "만 " * 50_000):
        find_prices(text)
    assert time.monotonic() - started < 5


def test_one_broken_page_or_link_does_not_stop_the_site(monkeypatch):
    def answer(request):
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text="<urlset>" + "".join(
                f"<url><loc>{u}</loc></url>" for u in
                ("http://[bad", "not a link", "https://x.example/a", "https://x.example/b"))
                + "</urlset>")
        return httpx.Response(200, html="<h1>Page</h1>")

    real = analyse_html

    def sometimes(html, url, *rest):
        if url.endswith("/a"):
            raise RecursionError
        return real(html, url, *rest)

    monkeypatch.setattr("schemadoc.audit.analyse_html", sometimes)
    result = check_site("https://x.example", site(answer))
    assert result.pages_checked == 2 and result.pages_failed == 1


def test_sitemap_cannot_read_files_or_grow():
    xxe = (b'<!DOCTYPE l [<!ENTITY a SYSTEM "file:///etc/passwd">]>'
           b"<urlset><url><loc>&a;</loc></url></urlset>")
    assert "root:" not in str(read_sitemap(xxe))


def test_command_line(tmp_path, capsys):
    out = tmp_path / "r.html"
    assert main(["demo", "--max-pages", "12", "--out", str(out),
                 "--out", str(tmp_path / "r.csv"), "--out", str(tmp_path / "r.json")]) == 0
    assert "Schema map of" in out.read_text(encoding="utf-8")
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))["pages_checked"] == 12
    assert (tmp_path / "r-groups.csv").exists()
    assert "12 of 316 pages checked" in capsys.readouterr().out
    assert main(["check", "http://[bad"]) == 2
    assert main(["demo", "--out", "report.exe"]) == 2
