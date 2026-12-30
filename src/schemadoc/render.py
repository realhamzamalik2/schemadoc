"""Optional JavaScript rendering with Playwright."""

from __future__ import annotations

from urllib.parse import urlsplit

from .fetch import USER_AGENT, FetchError, is_private


class Renderer:
    """Keeps one browser open for the whole run. Images and fonts are blocked to save memory."""

    def __init__(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise FetchError(
                "JavaScript rendering needs: pip install 'schemadoc[render]'"
            ) from exc
        self._pw = sync_playwright().start()
        # Use Chrome or Edge if Playwright's own browser is not downloaded. That saves disk space.
        failure = ""
        for channel in (None, "chrome", "msedge"):
            try:
                self._browser = self._pw.chromium.launch(channel=channel)
                break
            except Exception as exc:
                failure = failure or str(exc).splitlines()[0]
        else:
            self._pw.stop()
            raise FetchError(f"Could not start a browser: {failure}")
        self._context = self._browser.new_context(user_agent=USER_AGENT)
        self._public = False
        self._context.route("**/*", self._filter)

    def _filter(self, route) -> None:
        """Skip heavy files, and keep public pages away from devices on the home network."""
        heavy = route.request.resource_type in ("image", "font", "media")
        if heavy or (self._public and is_private(urlsplit(route.request.url).hostname or "")):
            route.abort()
        else:
            route.continue_()

    def html(self, url: str) -> str:
        self._public = not is_private(urlsplit(url).hostname or "")
        page = self._context.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25_000)
            try:
                page.wait_for_load_state("networkidle", timeout=5_000)
            except Exception:
                pass  # busy pages never go quiet; use what is there
            return page.content()
        except Exception as exc:
            raise FetchError(f"Rendering failed: {str(exc).splitlines()[0]}") from exc
        finally:
            page.close()

    def close(self) -> None:
        self._browser.close()
        self._pw.stop()
