"""Polite fetching: robots.txt, a clear User-Agent, delays and size limits."""

from __future__ import annotations

import gzip
import io
import re
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from lxml import etree

from . import __version__
from .extract import parse_html

USER_AGENT = (
    f"SchemaDoctorBot/{__version__} (+https://github.com/realhamzamalik2/schema-doctor)"
)
MAX_BYTES = 5_000_000
MAX_SITEMAPS = 50
MAX_URLS = 200_000
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|svg|pdf|zip|mp4|css|js|xml|ico|woff2?)$", re.I)


class FetchError(Exception):
    pass


@dataclass
class Page:
    url: str
    status: int
    html: str


@dataclass
class Fetcher:
    delay: float = 1.0
    timeout: float = 20.0
    client: httpx.Client | None = None
    _robots: dict[str, RobotFileParser] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.client = self.client or httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en,ko;q=0.8"},
            timeout=self.timeout, follow_redirects=True,
        )

    def close(self) -> None:
        self.client.close()

    def _get(self, url: str) -> tuple[httpx.Response, bytes]:
        host = urlsplit(url).netloc
        wait = self._last.get(host, 0) + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            with self.client.stream("GET", url) as response:
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError(f"Larger than {MAX_BYTES // 1_000_000} MB, skipped")
                return response, body
        except httpx.HTTPError as exc:
            raise FetchError(f"Could not open the page: {exc}") from exc
        finally:
            self._last[host] = time.monotonic()

    def robots(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            parser = RobotFileParser()
            try:
                response, body = self._get(root + "/robots.txt")
                if response.status_code == 200:
                    parser.parse(body.decode("utf-8", "replace").splitlines())
                elif response.status_code >= 500:
                    parser.disallow_all = True  # the site is struggling, so stay away
                else:
                    parser.allow_all = True
            except FetchError:
                parser.allow_all = True
            parser.modified()
            crawl_delay = parser.crawl_delay(USER_AGENT)
            if crawl_delay:
                self.delay = max(self.delay, min(float(crawl_delay), 30))
            self._robots[root] = parser
        return self._robots[root]

    def allowed(self, url: str) -> bool:
        return self.robots(url).can_fetch(USER_AGENT, url)

    def page(self, url: str) -> Page:
        if not self.allowed(url):
            raise FetchError("robots.txt asks tools not to open this page")
        response, body = self._get(url)
        if response.status_code >= 400:
            raise FetchError(f"The site answered with status {response.status_code}")
        kind = response.headers.get("content-type", "text/html")
        if "html" not in kind:
            raise FetchError(f"Not an HTML page ({kind.split(';')[0]})")
        encoding = response.charset_encoding
        if not encoding:
            found = re.search(rb"charset=[\"']?([\w-]+)", body[:2048])
            encoding = found[1].decode() if found else "utf-8"
        try:
            html = body.decode(encoding, "replace")
        except LookupError:
            html = body.decode("utf-8", "replace")
        # lxml refuses text that carries an XML encoding declaration.
        html = re.sub(r"^\s*<\?xml[^>]*\?>", "", html)
        return Page(str(response.url), response.status_code, html)

    def discover(self, site: str, crawl_cap: int = 60) -> tuple[list[str], str, list[str]]:
        """Return (urls, where they came from, notes)."""
        parts = urlsplit(site)
        root = f"{parts.scheme}://{parts.netloc}"
        notes: list[str] = []
        named = self.robots(site).site_maps() or []
        queue = deque(named or [root + "/sitemap.xml", root + "/sitemap_index.xml"])
        seen: set[str] = set()
        urls: dict[str, None] = {}
        while queue and len(seen) < MAX_SITEMAPS and len(urls) < MAX_URLS:
            address = queue.popleft()
            if address in seen:
                continue
            seen.add(address)
            try:
                response, body = self._get(address)
            except FetchError as exc:
                notes.append(f"Sitemap {address}: {exc}")
                continue
            if response.status_code != 200:
                continue
            children, pages = read_sitemap(body)
            queue.extend(children)
            for u in pages:
                if same_site(u, site) and not SKIP_EXT.search(urlsplit(u).path):
                    urls[u] = None
        if queue:
            notes.append(f"Stopped after {len(seen)} sitemap files, so page counts are too low.")
        if urls:
            urls = {root + "/": None, **urls}
            return list(urls)[:MAX_URLS], f"sitemap ({len(seen)} file(s) read)", notes
        notes.append(
            f"No sitemap found. Followed links from the home page instead, up to {crawl_cap} pages."
        )
        return self._crawl(root + "/", crawl_cap), "links", notes

    def _crawl(self, start: str, cap: int) -> list[str]:
        queue, known, opened = deque([start]), {start: None}, 0
        while queue and opened < cap:
            url = queue.popleft()
            opened += 1
            try:
                page = self.page(url)
            except FetchError:
                continue
            for a in parse_html(page.html).iter("a"):
                target = urljoin(page.url, a.get("href") or "").split("#")[0]
                path = urlsplit(target).path
                if target not in known and same_site(target, start) and not SKIP_EXT.search(path):
                    known[target] = None
                    queue.append(target)
        return list(known)


def same_site(url: str, site: str) -> bool:
    a, b = urlsplit(url), urlsplit(site)
    return a.scheme in ("http", "https") and a.netloc.removeprefix("www.") == b.netloc.removeprefix(
        "www."
    )


def read_sitemap(body: bytes) -> tuple[list[str], list[str]]:
    """Return (child sitemaps, page URLs). Accepts XML, gzip and plain-text sitemaps."""
    if body[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as gz:
                body = gz.read(60_000_000)
        except OSError:
            return [], []
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)
    try:
        root = etree.fromstring(body, parser)
    except etree.XMLSyntaxError:
        root = None
    if root is None:
        lines = body.decode("utf-8", "replace").split()
        return [], [x for x in lines if x.startswith("http")]
    # Only <loc> directly under <url> or <sitemap>, so image and video entries are ignored.
    locs = [e.text.strip() for e in root.findall("./{*}*/{*}loc") if e.text]
    return (locs, []) if etree.QName(root).localname == "sitemapindex" else ([], locs)
