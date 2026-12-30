"""Command line: schemadoc check | site | demo | web"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .audit import check_page, check_site
from .demo import demo_shop
from .fetch import Fetcher, FetchError
from .models import PageResult, SiteResult
from .render import Renderer
from .report import save
from .rules import PAGE_TYPE_NAMES

MARK = {"error": "ERROR", "warning": "WARN ", "info": "info "}


def print_page(page: PageResult) -> None:
    if page.error:
        print(f"Not checked: {page.error}")
        return
    print(f"\n{page.url}\n{PAGE_TYPE_NAMES[page.page_type]} ({page.type_reason})")
    print(f"Schema: {', '.join(page.types) or 'none'}\n")
    for row in page.facts:
        cells = " | ".join(f"{k}: {' / '.join(v) or '-'}" for k, v in row.cells.items())
        print(f"  {'ok      ' if row.agree else 'DISAGREE'} {row.fact:<13} {cells}")
    print()
    for i in page.issues:
        print(f"  {MARK[i.severity]} {i.message}")
    if page.fix:
        state = "checked, no errors left" if page.fix.verified else "needs your input"
        print(f"\n  Fix ({state}):")
        for line in page.fix.decisions:
            print(f"    - {line}")
        for line in page.fix.needs_choice:
            print(f"    ? You need to choose: {line}")


def print_site(site: SiteResult) -> None:
    print(f"\n{site.site}: {site.pages_checked} of {site.urls_found} pages checked "
          f"in {site.seconds}s. Pages come from: {site.source}\n")
    for g in site.groups:
        size = f"{g.found_low} to {g.found_high}" if g.found_is_estimate else str(g.found)
        print(f"{PAGE_TYPE_NAMES[g.page_type]:<15} {g.pattern}  "
              f"({g.checked} of {size} checked)")
        types = ", ".join(f"{c.type} {c.share:.0%} (at least {c.at_least:.0%})"
                          for c in g.coverage)
        print(f"    Schema: {types or 'none'}")
        for i in [i for i in g.issues if i.severity != "info"][:8]:
            print(f"    {MARK[i.severity]} {i.message}: {i.pages} page(s)")
    for i in site.site_issues:
        print(f"Site-wide {MARK[i.severity]} {i.message}")
    for note in site.notes:
        print(f"Note: {note}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="schemadoc", description="Map a website's schema by page type and check it is true.")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", type=Path, action="append", default=[],
                       help="save a .html, .csv or .json report (can be repeated)")
        p.add_argument("--delay", type=float, default=1.0, help="seconds between requests")

    page = sub.add_parser("check", help="check one page")
    page.add_argument("url")
    page.add_argument("--render", action="store_true", help="also compare after JavaScript")
    common(page)

    for name, text in (("site", "map a whole website from a sample"),
                       ("demo", "run on the built-in demo shop")):
        site = sub.add_parser(name, help=text)
        if name == "site":
            site.add_argument("url")
        site.add_argument("--max-pages", type=int, default=100)
        site.add_argument("--sample", type=int, default=20, help="pages per group")
        site.add_argument("--max-sample", type=int, default=40,
                          help="pages per group when the pages differ")
        site.add_argument("--render-per-group", type=int, default=0,
                          help="open this many pages per group with JavaScript too")
        common(site)

    web = sub.add_parser("web", help="start the local web interface")
    web.add_argument("--port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # Korean text on Windows
    args = build_parser().parse_args(argv)
    if args.command == "web":
        import uvicorn

        print(f"Open http://127.0.0.1:{args.port} in your browser. Press Ctrl+C to stop.")
        uvicorn.run("schema_doctor.web:app", host="127.0.0.1", port=args.port,
                    log_level="warning")
        return 0
    if bad := [p for p in args.out if p.suffix.lower() not in (".html", ".csv", ".json")]:
        print(f"Cannot write {bad[0]}. Use .html, .csv or .json", file=sys.stderr)
        return 2
    try:
        if args.command == "check":
            fetcher = Fetcher(delay=args.delay)
            renderer = Renderer() if args.render else None
            url = args.url if "://" in args.url else "https://" + args.url
            try:
                result: PageResult | SiteResult = check_page(url, fetcher, renderer)
            finally:
                if renderer:
                    renderer.close()
            print_page(result)
            failed = bool(result.error)
        else:
            def run(root: str, delay: float) -> SiteResult:
                return check_site(
                    root, Fetcher(delay=delay), max_pages=args.max_pages, sample=args.sample,
                    max_sample=args.max_sample, render_per_group=args.render_per_group,
                    progress=lambda text, n, of: print(
                        f"\r{n:>4}/{of or '?'} {text[:60]:<60}", end="", file=sys.stderr))

            if args.command == "demo":
                with demo_shop() as root:
                    result = run(root, 0)
            else:
                result = run(args.url, args.delay)
            print(file=sys.stderr)
            print_site(result)
            failed = not result.pages_checked
        for path in args.out:
            save(result, path)
            print(f"Saved {path}")
    except (FetchError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
