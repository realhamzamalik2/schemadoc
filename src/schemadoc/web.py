"""Local web interface. It listens on this computer only."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as AnyHTTPException

from .audit import check_page, check_site
from .demo import demo_shop
from .fetch import Fetcher, FetchError, clean_address
from .models import PageResult, SiteResult
from .render import Renderer
from .report import env, issues_csv, page_html, site_html

app = FastAPI(title="SchemaDoc", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
HEADERS = {
    # The page needs nothing from the internet, so the browser may not load anything from it.
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src "
    "'unsafe-inline'; img-src data:; connect-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",  # "no-referrer" would hide who sent our own form
    "Cache-Control": "no-store",
}


@app.middleware("http")
async def protect(request: Request, call_next) -> Response:
    """Other websites open in the same browser must not be able to start a check."""
    origin = request.headers.get("origin")
    own = f"http://{request.headers.get('host')}"
    if request.method == "POST" and (
        (origin is not None and origin != own)
        or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")
    ):
        return HTMLResponse("This request came from another website.", 403, headers=HEADERS)
    response = await call_next(request)
    response.headers.update(HEADERS)
    return response


def _message(text: str, status: int, url: str = "") -> HTMLResponse:
    body = env.get_template("home.html").render(live="", error=text, url=url[:300])
    return HTMLResponse(body, status)


@app.exception_handler(AnyHTTPException)
def http_error(request: Request, exc: AnyHTTPException) -> Response:
    if request.url.path.endswith("/status"):
        return JSONResponse({"error": exc.detail}, exc.status_code)
    known = {404: "This page does not exist.", 405: "This page does not exist."}
    text = exc.detail if isinstance(exc, HTTPException) else known.get(exc.status_code, exc.detail)
    return _message(text, exc.status_code)


@app.exception_handler(RequestValidationError)
def form_error(request: Request, exc: RequestValidationError) -> Response:
    return _message("The page limit must be a number from 1 to 500.", 400)


@dataclass
class Job:
    title: str
    text: str = "Starting"
    done: int = 0
    total: int = 0
    result: SiteResult | PageResult | None = None
    error: str = ""
    stopped: bool = False


JOBS: OrderedDict[str, Job] = OrderedDict()
STOPPED = "You stopped this check."
RUNNING = threading.Lock()  # one check at a time, to be kind to 8 GB of memory


def _work(job: Job, mode: str, url: str, max_pages: int, render: bool) -> None:
    def progress(text: str, done: int, total: int) -> None:
        if job.stopped:
            raise FetchError(STOPPED)
        job.text, job.done, job.total = text, done, total

    while not RUNNING.acquire(timeout=0.5):
        if job.stopped:
            return
        job.text = "Waiting for the other check to finish"
    try:
        if job.stopped:
            return
        try:
            if mode == "page":
                job.text = "Opening the page"
                renderer = Renderer() if render else None
                try:
                    result = check_page(url, Fetcher(stopped=lambda: job.stopped), renderer)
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
                    job.result = check_site(url, Fetcher(stopped=lambda: job.stopped),
                                            **extra)
        except FetchError as exc:
            job.error = str(exc)
        except Exception as exc:  # show it instead of leaving the progress bar stuck
            job.error = f"Something went wrong: {type(exc).__name__}: {exc}"
    finally:
        if job.stopped:  # whatever came after the click no longer matters
            job.result, job.error = None, STOPPED
        RUNNING.release()


@app.get("/", response_class=HTMLResponse)
def home() -> str:
    return env.get_template("home.html").render(live="")


@app.post("/start")
def start(
    mode: Literal["site", "page", "demo"] = Form("site"), url: str = Form(""),
    max_pages: int = Form(100), render: bool = Form(False),
) -> Response:
    if mode != "demo":
        try:
            url = clean_address(url)
        except FetchError as exc:
            return _message(str(exc), 400, url)
    job_id = uuid.uuid4().hex[:12]
    job = JOBS[job_id] = Job(title="the demo shop" if mode == "demo" else url)
    # Forget old results, but never a check that is still running.
    for old in [k for k, j in JOBS.items() if j.result or j.error][: max(0, len(JOBS) - 10)]:
        del JOBS[old]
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


@app.post("/job/{job_id}/stop")
def stop(job_id: str) -> Response:
    job = _job(job_id)
    if job.result is None and not job.error:
        job.stopped, job.error = True, STOPPED
    return RedirectResponse(f"/job/{job_id}", status_code=303)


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
