"""These tests open a real browser. They are skipped where none is installed."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("playwright")
from schemadoc import render  # noqa: E402
from schemadoc.audit import check_page  # noqa: E402
from schemadoc.fetch import Fetcher, FetchError  # noqa: E402

PAGE = b"""<h1>Lamp</h1><p id=p></p><button>Add to cart</button><script>
document.getElementById('p').textContent = '$40.00';
document.head.insertAdjacentHTML('beforeend', '<script type="application/ld+json">' +
 '{"@type":"Product","name":"Lamp","offers":{"@type":"Offer","price":"40"}}<\\/script>');
fetch('http://localhost:PORT/router');</script>"""


@pytest.fixture()
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE.replace(b"PORT", str(self.server.server_port).encode()))

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def browser():
    try:
        renderer = render.Renderer()
    except FetchError as exc:
        pytest.skip(str(exc))
    yield renderer
    renderer.close()


def test_schema_and_price_that_need_javascript(server, browser):
    page = check_page(server[0] + "/products/1", Fetcher(delay=0), browser)
    price = next(f for f in page.facts if f.fact == "price")
    assert price.cells["Visible text"] == [] and price.cells["Visible text after JS"] == ["40"]
    assert any(i.code.startswith("render.") for i in page.issues)


def test_scripts_on_a_public_page_cannot_reach_the_home_network(server, browser, monkeypatch):
    monkeypatch.setattr(render, "is_private", lambda host: host == "localhost")
    browser.html(server[0] + "/products/1")
    assert "/router" not in server[1]


def test_a_page_that_does_not_open(browser):
    with pytest.raises(FetchError):
        browser.html("http://127.0.0.1:9/")
