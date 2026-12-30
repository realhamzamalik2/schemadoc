"""Polite fetching: robots.txt, a clear User-Agent, delays and size limits."""

from __future__ import annotations

import gzip
import io
import ipaddress
import re
import socket
import time
import zlib
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import urljoin, urlsplit

import httpx
from lxml import etree

from . import __version__
from .extract import parse_html
from .robots import Robots

BOT_NAME = "SchemaDocBot"
USER_AGENT = (
    f"{BOT_NAME}/{__version__} (+https://github.com/realhamzamalik2/schemadoc)"
)
MAX_BYTES = 5_000_000
MAX_SITEMAPS = 50
MAX_URLS = 200_000
SITEMAP_BYTES = 50_000_000  # the limit in the sitemap standard
SITEMAP_SECONDS = 60
PAGE_SECONDS = 60  # a page that is still arriving after this is skipped
SKIP_EXT = re.compile(
    r"\.(jpe?g|png|gif|webp|svg|pdf|zip|mp4|css|js|xml|ico|woff2?|md|txt|json)$", re.I)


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
    refused: bool = False  # the site kept answering "too many requests"
    too_many: int = 0
    stopped: Callable[[], bool] = lambda: False  # asked often, so a slow site can be left
    _pause: int = 0  # extra wait before the next request, asked for by the site
    _robots: dict[str, Robots] = field(default_factory=dict)
    _entered: set[str] = field(default_factory=set)  # hosts the person asked for
    _silent: set[str] = field(default_factory=set)  # sites that did not answer at all
    _last: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.client = self.client or httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en,ko;q=0.8"},
            event_hooks={"request": [self._guard]},
            timeout=httpx.Timeout(self.timeout, connect=10), follow_redirects=True,
        )

    def close(self) -> None:
        self.client.close()

    def _guard(self, request: httpx.Request) -> None:
        """A public website must not send this tool to a device on the home or office network."""
        host = request.url.host
        if host not in self._entered and is_private(host):
            raise FetchError("The website points to a private network address, so it was not "
                             "opened")

    def _get(self, url: str, limit: int = MAX_BYTES) -> tuple[httpx.Response, bytes]:
        host = urlsplit(url).netloc
        wait = self._last.get(host, 0) + max(self.delay, self._pause) - time.monotonic()
        self._pause = 0
        until = time.monotonic() + wait
        while (left := until - time.monotonic()) > 0 and not self.stopped():
            time.sleep(min(left, 0.3))
        if self.stopped():
            raise FetchError("Stopped")
        try:
            with self.client.stream("GET", url) as response:
                body, started = bytearray(), time.monotonic()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise FetchError(f"Larger than {limit // 1_000_000} MB, skipped")
                    if self.stopped():
                        raise FetchError("Stopped")
                    if time.monotonic() - started > PAGE_SECONDS:
                        raise FetchError("The website took too long to answer.")
                self._slow_down(response)
                return response, bytes(body)
        except httpx.HTTPError as exc:
            raise FetchError(_plain(exc)) from exc
        except (httpx.InvalidURL, ValueError) as exc:
            raise FetchError("This is not a valid website address.") from exc
        finally:
            self._last[host] = time.monotonic()

    def _slow_down(self, response: httpx.Response) -> None:
        """Pause and go slower when the site says "too many requests". Give up the fifth time."""
        if response.status_code != 429:
            return
        self.too_many += 1
        self.refused = self.too_many >= 5
        self.delay = max(self.delay, min(self.delay * 2, 8))
        asked = response.headers.get("retry-after", "")
        self._pause = min(int(asked), 30) if asked.isdigit() else 0

    def robots(self, url: str) -> Robots:
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            robots = Robots()
            try:
                response, body = self._get(root + "/robots.txt")
                if response.status_code == 200:
                    robots = Robots.parse(body.decode("utf-8", "replace"), BOT_NAME)
                elif response.status_code >= 500:
                    robots.disallow_all = True  # the site is struggling, so stay away
            except FetchError:
                self._silent.add(root)
            if robots.crawl_delay:
                self.delay = max(self.delay, min(robots.crawl_delay, 30))
            self._robots[root] = robots
        return self._robots[root]

    def reach(self, url: str) -> str:
        """Add or drop "www." when only the other form of the address answers."""
        parts = urlsplit(url)
        self._entered.add(parts.hostname or "")
        self.robots(url)
        if f"{parts.scheme}://{parts.netloc}" not in self._silent:
            return url
        host = parts.netloc
        other = parts._replace(
            netloc=host.removeprefix("www.") if host.startswith("www.") else "www." + host)
        self.robots(other.geturl())
        silent = f"{other.scheme}://{other.netloc}" in self._silent
        return url if silent else other.geturl()

    def allowed(self, url: str) -> bool:
        return self.robots(url).allowed(url)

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

    def discover(
        self, site: str, crawl_cap: int = 60,
        progress: Callable[[str, int, int], None] = lambda *_: None,
    ) -> tuple[list[str], str, list[str]]:
        """Return (urls, where they came from, notes). The first URL is where the site starts.

        If `site` is a folder such as example.com/kr/ko/, only that folder is listed.
        """
        parts = urlsplit(site)
        folder = parts.path.rstrip("/") + "/"
        root = f"{parts.scheme}://{parts.netloc}"
        notes: list[str] = []
        named = [u for u in self.robots(site).sitemaps if _readable(u)]
        queue = deque(named or [root + "/sitemap.xml", root + "/sitemap_index.xml"])
        seen: set[str] = set()
        urls: dict[str, None] = {}
        elsewhere: Counter[str] = Counter()
        stop = time.monotonic() + SITEMAP_SECONDS
        while (queue and len(seen) < MAX_SITEMAPS and len(urls) < MAX_URLS
               and time.monotonic() < stop):
            address = queue.popleft()
            if address in seen:
                continue
            seen.add(address)
            progress(f"Reading the sitemap (file {len(seen)}, {len(urls):,} pages listed)", 0, 0)
            try:
                response, body = self._get(address, SITEMAP_BYTES)
            except FetchError as exc:
                notes.append(f"Sitemap {address}: {exc}")
                continue
            if response.status_code != 200:
                continue
            children, pages = ([u for u in found if _readable(u)] for found in read_sitemap(body))
            queue.extend(children)
            # Large sites name their files by country, so read the ones for this folder first,
            # and leave out the others once these have listed pages.
            queue = deque(sorted(queue, key=lambda u: not _names_folder(u, folder)))
            for u in pages:
                if same_site(u, site) and not SKIP_EXT.search(urlsplit(u).path):
                    urls[u] = None
                elif not same_site(u, site):
                    elsewhere[urlsplit(u).netloc] += 1
            if (folder != "/" and _names_folder(address, folder) and _inside(urls, folder)
                    and not (queue and _names_folder(queue[0], folder))):
                queue.clear()
        if queue:
            notes.append(f"Stopped after {len(seen)} sitemap files, so page counts are too low.")
        for host, count in elsewhere.most_common(3):
            notes.append(f"The sitemap also lists {count:,} page(s) on {host}. Check that address "
                         "separately.")
        if urls:
            start = root + "/"
            if folder != "/":
                inside = _inside(urls, folder)
                if inside:
                    start = next((u for u in inside if urlsplit(u).path + "/" in (
                        folder, folder + "/")), root + parts.path)
                    urls = dict.fromkeys(inside)
                    notes.append(f"Only pages under {folder} were counted, because you entered "
                                 "that address.")
                else:
                    notes.append(f"The sitemap lists no pages under {folder}, so the whole "
                                 "website was checked.")
            urls = {start: None, **urls}
            return list(urls)[:MAX_URLS], f"sitemap ({len(seen)} file(s) read)", notes
        notes.append(
            f"No sitemap found. Followed links from the home page instead, up to {crawl_cap} pages."
        )
        return self._crawl(root + "/", crawl_cap, progress), "links", notes

    def _crawl(
        self, start: str, cap: int, progress: Callable[[str, int, int], None]
    ) -> list[str]:
        queue, known, opened = deque([start]), {start: None}, 0
        while queue and opened < cap:
            url = queue.popleft()
            opened += 1
            progress("No sitemap found, following links", opened, cap)
            try:
                page = self.page(url)
            except FetchError:
                continue
            for a in parse_html(page.html).iter("a"):
                try:
                    target = urljoin(page.url, a.get("href") or "").split("#")[0]
                except ValueError:
                    continue  # a broken link, such as http://[
                path = urlsplit(target).path
                if target not in known and same_site(target, start) and not SKIP_EXT.search(path):
                    known[target] = None
                    queue.append(target)
        return list(known)


def clean_address(text: str) -> str:
    """Turn what a person typed into a web address, or say what is wrong with it."""
    url = text.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").encode("idna").decode()
        parts.port  # noqa: B018  (raises ValueError for a bad port)
    except (ValueError, UnicodeError):
        host = ""
    if len(url) > 2000 or not re.fullmatch(r"[A-Za-z0-9._-]+|[0-9a-fA-F:]+", host) or (
        parts.scheme not in ("http", "https")
    ):
        raise FetchError("Please enter a website address, such as example.com")
    if parts.username or parts.password:
        raise FetchError("Please leave the user name and password out of the address")
    return url


@lru_cache(maxsize=2000)
def is_private(host: str) -> bool:
    """True for this computer and for addresses inside a home or office network."""
    try:
        found = {ipaddress.ip_address(host.strip("[]").split("%")[0])}
    except ValueError:
        if host.lower().rstrip(".").endswith("localhost"):
            return True
        try:
            found = {ipaddress.ip_address(x[4][0].split("%")[0])
                     for x in socket.getaddrinfo(host, None)}
        except (OSError, ValueError):
            return False  # it cannot be opened either
    return any(not ip.is_global for ip in found)


def _readable(url: str) -> bool:
    try:
        return bool(urlsplit(url).hostname)
    except ValueError:
        return False


def _plain(exc: httpx.HTTPError) -> str:
    """Say what went wrong in words a person can act on."""
    text = str(exc).lower()
    if "getaddrinfo" in text or "name or service" in text or "name resolution" in text:
        return "This website address was not found. Check the spelling."
    if "certificate" in text:
        return "The website's security certificate is not valid, so it was not opened."
    if isinstance(exc, httpx.TimeoutException):
        return "The website took too long to answer."
    return f"Could not open the page: {exc or type(exc).__name__}"


def _inside(urls: dict[str, None], folder: str) -> list[str]:
    """The addresses in a folder. A page on its own is not a folder."""
    found = [u for u in urls if (urlsplit(u).path + "/").startswith(folder)]
    return found if any(urlsplit(u).path.rstrip("/") + "/" != folder for u in found) else []


def _names_folder(address: str, folder: str) -> bool:
    """True if a sitemap file name has every part of the folder, as prod-ko-KR.xml has kr/ko."""
    words = re.split(r"[^a-z0-9]+", urlsplit(address).path.lower())
    return all(part in words for part in re.split(r"[^a-z0-9]+", folder.lower()) if part)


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
        except (OSError, EOFError, zlib.error):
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
