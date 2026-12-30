"""Local web interface. It listens on this computer only."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .audit import check_page, check_site
from .demo import demo_shop
from .fetch import Fetcher, FetchError
from .models import PageResult, SiteResult
from .render import Renderer
from .report import env, issues_csv, page_html, site_html

app = FastAPI(title="SchemaDoc", docs_url=None, redoc_url=None)
# Other websites open in the same browser must not be able to use this tool.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@dataclass
class Job:
    title: str
    text: str = "Starting"
    done: int = 0
    total: int = 0
    result: SiteResult | PageResult | None = None
    error: str = ""


JOBS: OrderedDict[str, Job] = OrderedDict()
RUNNING = threading.Lock()  # one check at a time, to be kind to 8 GB of memory


def _work(job: Job, mode: str, url: str, max_pages: int, render: bool) -> None:
    def progress(text: str, done: int, total: int) -> None:
        job.text, job.done, job.total = text, done, total

    if RUNNING.locked():
        job.text = "Waiting for the other check to finish"
    with RUNNING:
        try:
            if mode == "page":
                job.text = "Opening the page"
                renderer = Renderer() if render else None
                try:
                    result = check_page(url, Fetcher(), renderer)
                finally:
                    if renderer:
                        renderer.close()
                if result.error:
                    raise FetchError(result.error)
                job.result = result
            else:
                extra = {"max_pages": max_pages, "render_per_group": 3 if render else 0,
                         "progress": progress}
                if mode == "demo":
                    with demo_shop() as root:
                        job.result = check_site(root, Fetcher(delay=0), **extra)
                else:
                    job.result = check_site(url, Fetcher(), **extra)
        except FetchError as exc:
            job.error = str(exc)
        except Exception as exc:  # show it instead of leaving the progress bar stuck
            job.error = f"Something went wrong: {type(exc).__name__}: {exc}"


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return env.get_template("home.html").render(live="")


@app.post("/start")
def start(
    mode: str = Form("site"), url: str = Form(""), max_pages: int = Form(100),
    render: bool = Form(False),
) -> RedirectResponse:
    url = url.strip()
    if mode != "demo":
        if "://" not in url:
            url = "https://" + url
        if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
            raise HTTPException(400, "Please enter a website address")
    job_id = uuid.uuid4().hex[:12]
    job = JOBS[job_id] = Job(title="the demo shop" if mode == "demo" else url)
    while len(JOBS) > 10:
        JOBS.popitem(last=False)
    limit = min(max(max_pages, 1), 500)
    threading.Thread(target=_work, args=(job, mode, url, limit, render), daemon=True).start()
    return RedirectResponse(f"/job/{job_id}", status_code=303)


def _job(job_id: str) -> Job:
    if job_id not in JOBS:
        raise HTTPException(404, "This check is no longer in memory. Please run it again.")
    return JOBS[job_id]


@app.get("/job/{job_id}", response_class=HTMLResponse)
def job_page(job_id: str) -> str:
    job = _job(job_id)
    if isinstance(job.result, SiteResult):
        return site_html(job.result, live=job_id, name=job.title)
    if isinstance(job.result, PageResult):
        return page_html(job.result, live=job_id)
    return env.get_template("wait.html").render(job=job, job_id=job_id, live=job_id)


@app.get("/job/{job_id}/status")
def status(job_id: str) -> JSONResponse:
    job = _job(job_id)
    return JSONResponse({"text": job.text, "done": job.done, "total": job.total,
                         "error": job.error, "ready": job.result is not None})


@app.get("/job/{job_id}/export.{kind}")
def export(job_id: str, kind: str) -> Response:
    job = _job(job_id)
    result = job.result
    if result is None:
        raise HTTPException(409, "Not finished yet")
    if kind == "json":
        body, media = result.model_dump_json(indent=2), "application/json"
    elif kind == "csv":
        pages = result.pages if isinstance(result, SiteResult) else [result]
        body, media = "\ufeff" + issues_csv(pages), "text/csv; charset=utf-8"
    elif kind == "html":
        is_site = isinstance(result, SiteResult)
        body = site_html(result, name=job.title) if is_site else page_html(result)
        media = "text/html; charset=utf-8"
    else:
        raise HTTPException(404)
    return Response(body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="schemadoc.{kind}"'})
