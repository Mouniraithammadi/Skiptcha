"""
app.py - Skiptcha scraping API (FastAPI).

Run:    uvicorn app:app --host 0.0.0.0 --port 8000        (docs: http://localhost:8000/docs)
Auth:   Authorization: Bearer <token>   (or X-API-Key: <token>, or ?token=<token>)

Environment variables
  API_TOKEN          static API token (default below - CHANGE IT)
  MAX_BROWSERS       parallel Chrome/Firefox sessions            (default 2)
  MAX_HTTP           parallel level-1 requests                   (default 20)
  QUEUE_TIMEOUT      seconds a request may wait for a free slot  (default 120)
  PROXIES            comma-separated default proxies (http://user:pass@host:port)
  ZENROWS_API_KEY    enables level 4 (unblocker)
  ALLOW_PRIVATE_URLS set to 1 to allow localhost/private targets (dev only)

Endpoints
  GET  /health
  GET  /v1/levels
  POST /v1/detect    find the working level for a URL (always climbs the ladder)
  POST /v1/scrape    run on "level" if given; otherwise detect first and return the level
  GET  /v1/scrape    same as POST, scrape.do-style query parameters
Run with ONE worker per machine (the concurrency limits live in the process).
"""
from __future__ import annotations

import helpers.date_helper
import helpers.file_helper
import helpers.string_helper
import helpers.validation_helper


import asyncio
import base64
import ipaddress
import logging
import os
import secrets
import socket
import tempfile
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Union
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

import smartScraper
from htmlJson import SelectorError, extract, validate_selector
from smartScraper import CookieError, ServerBusy
import config_loader

log = logging.getLogger("skiptcha")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

DEFAULT_TOKEN = config_loader.API_TOKEN
API_TOKEN = config_loader.API_TOKEN
ALLOW_PRIVATE = os.getenv("ALLOW_PRIVATE_URLS") == "1"
DEFAULT_PROXIES = [p.strip() for p in os.getenv("PROXIES", "").split(",") if p.strip()]

# error code -> HTTP status of OUR api response
STATUS_FOR = {
    "unauthorized": 401, "invalid_request": 422, "invalid_url": 422, "invalid_cookies": 422,
    "invalid_selector": 422, "invalid_proxy": 422, "invalid_level": 422,
    "forbidden_target": 403, "not_found": 404, "method_not_allowed": 405,
    "selector_not_found": 404,
    "blocked": 502, "level_failed": 502, "tier_error": 502,
    "timeout": 504, "server_busy": 503, "level_unavailable": 503, "internal_error": 500,
}


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class ApiError(Exception):
    def __init__(self, code: str, message: str, status: Optional[int] = None,
                 headers: Optional[dict] = None, extra: Optional[dict] = None):
        self.code, self.message = code, message
        self.status = status or STATUS_FOR.get(code, 400)
        self.headers, self.extra = headers, extra or {}


def error_response(code: str, message: str, status: Optional[int] = None,
                   headers: Optional[dict] = None, **extra: Any) -> JSONResponse:
    body = {"success": False, **extra, "error": {"code": code, "message": message}}
    return JSONResponse(jsonable_encoder(body), status_code=status or STATUS_FOR.get(code, 400),
                        headers=headers)


# --------------------------------------------------------------------------
# Auth (static token for now)
# --------------------------------------------------------------------------
async def require_token(
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    token: Optional[str] = Query(None, description="API token (alternative to the Authorization header)"),
) -> None:
    supplied = None
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    supplied = supplied or x_api_key or token
    if not supplied or not secrets.compare_digest(supplied.encode(), API_TOKEN.encode()):
        raise ApiError("unauthorized",
                       "Missing or invalid API token. Send 'Authorization: Bearer <token>'.",
                       headers={"WWW-Authenticate": "Bearer"})


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class DetectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(..., description="Page to fetch (http/https).")
    cookies: Optional[Union[str, Dict[str, Any], List[Any]]] = Field(
        None, description='Optional. "a=1; b=2", {"a": "1"}, or a list of cookie objects '
                          '(browser-export format: name, value, domain, path, ...).')
    selector: Optional[str] = Field(None, description="CSS selector: return only the matching elements.")
    html2json: bool = Field(False, description="Return the HTML structure as JSON in `data`.")
    text: bool = Field(False, description="Also return the visible text in `text`.")
    keep_attrs: bool = Field(True, description="html2json: keep attributes (class, href, ...).")
    wait_selector: Optional[str] = Field(None, description="Browser levels: wait until this selector exists.")
    wait_text: Optional[str] = Field(None, description="Browser levels: wait until this text is on the page.")
    sleep: float = Field(0, ge=0, le=60, description="Browser levels: extra seconds to wait after load.")
    scroll: bool = Field(False, description="Browser levels: scroll to load lazy / infinite-scroll content.")
    max_scrolls: int = Field(30, ge=1, le=100)
    timeout: int = Field(300, ge=5, le=600, description="Navigation timeout in seconds (default 300 = 5 minutes).")
    proxy: Optional[str] = Field(None, description="Your own proxy: http://user:pass@host:port")
    retries: int = Field(2, ge=1, le=5, description="Attempts per level (matters with proxies).")
    return_cookies: bool = Field(False, description="Return the cookies the session ended with.")
    capture_xhr: bool = Field(False, description="Return JSON XHR/fetch responses seen by the browser.")
    screenshot: bool = Field(False, description="Browser levels: return a full-page PNG (base64).")


class ScrapeRequest(DetectRequest):
    level: Optional[int] = Field(
        None, ge=1, le=4,
        description="1=http 2=chrome 3=firefox 4=unblocker. If omitted the API detects the level first.")
    escalate: bool = Field(False, description="With `level`: if it fails, try higher levels.")


class Html2JsonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    html: Optional[str] = Field(None, description="Raw HTML string to parse.")
    html_b64: Optional[str] = Field(None, description="Base64-encoded HTML string (avoids all quote/backslash escaping issues).")
    keep_attrs: bool = Field(True, description="Keep element attributes (class, href, id, ...).")
    clean_escapes: bool = Field(True, description="Automatically unescape backslash-escaped quotes (\") from JSON input.")
    selector: Optional[str] = Field(None, description="Optional CSS selector to extract matching elements before converting.")


class Html2JsonResponse(BaseModel):
    success: bool
    data: Any = Field(..., description="Converted JSON tree or list of objects if selector was used.")
    matches: Optional[int] = Field(None, description="Count of matched elements when selector is used.")
    error: Optional[ErrorBody] = None


class ErrorBody(BaseModel):
    code: str
    message: str


class ScrapeResponse(BaseModel):
    success: bool
    url: Optional[str] = None
    final_url: Optional[str] = None
    status_code: Optional[int] = Field(None, description="HTTP status returned by the target site.")
    level: Optional[int] = None
    level_name: Optional[str] = None
    html: Optional[str] = None
    elements: Optional[List[str]] = Field(None, description="List of HTML strings for all matched elements when selector is used.")
    data: Optional[Any] = Field(None, description="html2json output (list of objects when `selector` is used).")
    text: Optional[str] = None
    matches: Optional[int] = None
    cookies: Optional[List[Any]] = None
    xhr: Optional[List[Any]] = None
    screenshot: Optional[str] = Field(None, description="base64 PNG")
    captcha_widgets: Optional[List[str]] = None
    elapsed_ms: Optional[int] = None
    attempts: Optional[List[Any]] = None
    error: Optional[ErrorBody] = None


# --------------------------------------------------------------------------
# URL / proxy safety (this service fetches arbitrary URLs for its clients)
# --------------------------------------------------------------------------
async def assert_public_host(raw_url: str, what: str = "url") -> None:
    p = urlparse(raw_url)
    if p.scheme not in ("http", "https", "socks5", "socks5h", "socks4") or not p.hostname:
        code = "invalid_proxy" if what == "proxy" else "invalid_url"
        raise ApiError(code, f"{what} must look like http(s)://host[:port]/...")
    if what == "url" and p.scheme not in ("http", "https"):
        raise ApiError("invalid_url", "url must start with http:// or https://")
    if ALLOW_PRIVATE:
        return
    host = p.hostname
    try:
        ips = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            infos = await asyncio.to_thread(socket.getaddrinfo, host, p.port or 443,
                                            type=socket.SOCK_STREAM)
        except socket.gaierror:
            raise ApiError("invalid_url" if what == "url" else "invalid_proxy",
                           f"Cannot resolve host '{host}'.") from None
        ips = {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}
    for ip in ips:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise ApiError("forbidden_target",
                           f"{what} points to a private or non-public address; this is not allowed.")


# --------------------------------------------------------------------------
# Core job runner (shared by detect / scrape POST / scrape GET)
# --------------------------------------------------------------------------
async def run_job(req: DetectRequest, *, level: Optional[int] = None,
                  escalate: bool = False) -> JSONResponse:
    await assert_public_host(req.url, "url")
    if req.proxy:
        await assert_public_host(req.proxy, "proxy")
    if req.selector:
        try:
            validate_selector(req.selector)
        except SelectorError as e:
            raise ApiError("invalid_selector", str(e)) from None

    proxies = [req.proxy] if req.proxy else list(DEFAULT_PROXIES)
    shot_path = None
    if req.screenshot:
        fd, shot_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)

    t0 = time.monotonic()
    try:
        res = await smartScraper.fetch(
            req.url, level=level, escalate=escalate, cookies=req.cookies,
            selector=req.selector, wait_selector=req.wait_selector, wait_text=req.wait_text,
            wait=req.sleep, scroll=req.scroll, max_scrolls=req.max_scrolls, timeout=req.timeout,
            retries=req.retries, proxies=proxies, capture_xhr=req.capture_xhr, screenshot=shot_path)
        shot_b64 = None
        if shot_path and os.path.getsize(shot_path) > 0:
            with open(shot_path, "rb") as f:
                shot_b64 = base64.b64encode(f.read()).decode()
    except CookieError as e:
        raise ApiError("invalid_cookies", str(e)) from None
    except SelectorError as e:
        raise ApiError("invalid_selector", str(e)) from None
    except ServerBusy as e:
        raise ApiError("server_busy", f"{e}. Retry shortly.", headers={"Retry-After": "10"}) from None
    except ValueError as e:
        raise ApiError("invalid_request", str(e)) from None
    finally:
        if shot_path:
            try:
                os.remove(shot_path)
            except OSError:
                pass

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    meta = {
        "url": req.url, "final_url": res.final_url or req.url, "status_code": res.status or None,
        "level": res.level or None, "level_name": res.tier or None,
        "elapsed_ms": elapsed_ms, "attempts": res.attempts,
    }
    host = urlparse(req.url).hostname
    log.info("job host=%s level=%s ok=%s status=%s code=%s %dms",
             host, res.level, res.ok, res.status, res.error_code, elapsed_ms)

    if not res.ok:
        extra = dict(meta)
        if res.block_reason:
            extra["block_reason"] = res.block_reason
        if shot_b64:
            extra["screenshot"] = shot_b64
        return error_response(res.error_code or "blocked", res.error_message or "Request failed.", **extra)

    # ---- success: selector / html2json / text (CPU work off the event loop) ----
    try:
        ext = await asyncio.to_thread(extract, res.html, req.selector, as_json=req.html2json,
                                      as_text=req.text, attrs=req.keep_attrs)
    except SelectorError as e:
        raise ApiError("invalid_selector", str(e)) from None

    if req.selector and ext["matches"] == 0:
        return error_response(
            "selector_not_found",
            f"Selector {req.selector!r} matched nothing on the page (level {res.level}/{res.tier}, "
            f"target status {res.status}).", **meta)

    body: dict = {"success": True, **meta}
    if req.html2json:
        body["data"] = ext["data"]
    else:
        body["html"] = ext["html"]
    if req.text:
        body["text"] = ext["text"]
    if req.selector:
        body["matches"] = ext["matches"]
        body["elements"] = ext.get("elements", [])
    if res.captcha_widgets:
        body["captcha_widgets"] = res.captcha_widgets
    if req.return_cookies:
        body["cookies"] = res.cookies
    if req.capture_xhr:
        body["xhr"] = res.xhr
    if shot_b64:
        body["screenshot"] = shot_b64
    return JSONResponse(jsonable_encoder(body))


# --------------------------------------------------------------------------
# App
# --------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_: FastAPI):
    if API_TOKEN == DEFAULT_TOKEN:
        log.warning("Using the built-in default API token. Set API_TOKEN before exposing this server.")
    log.info("levels available: %s | max browsers: %s | default proxies: %d",
             [f"{lv}={smartScraper.LEVELS[lv]}" for lv in smartScraper.available_levels()],
             smartScraper.MAX_BROWSERS, len(DEFAULT_PROXIES))
    yield


app = FastAPI(
    title="Skiptcha Scraping API",
    version="1.0.0",
    description="Fetch any public URL through the lightest level that works. "
                "Use /v1/detect (or /v1/scrape without `level`) once to learn a URL's level, "
                "then send that `level` to /v1/scrape to run it directly. The service stores nothing.",
    lifespan=lifespan,
)


@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError):
    return error_response(exc.code, exc.message, exc.status, exc.headers, **exc.extra)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError):
    details = [{"field": ".".join(str(x) for x in e["loc"] if x not in ("body", "query")),
                "message": e["msg"]} for e in exc.errors()]
    first = details[0] if details else {"field": "", "message": "invalid request"}
    return error_response("invalid_request",
                          f"{first['field'] or 'request'}: {first['message']}", 422, details=details)


@app.exception_handler(StarletteHTTPException)
async def _http_error(_: Request, exc: StarletteHTTPException):
    code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "invalid_request")
    return error_response(code, str(exc.detail), exc.status_code)


@app.exception_handler(Exception)
async def _unhandled(_: Request, exc: Exception):
    log.exception("unhandled error")
    return error_response("internal_error", "Unexpected server error.", 500)


@app.get("/health")
async def health():
    return {"status": "ok", "levels_available": smartScraper.available_levels()}


@app.get("/v1/levels", dependencies=[Depends(require_token)])
async def levels():
    avail = set(smartScraper.available_levels())
    return {"levels": [{"level": lv, "name": name, "available": lv in avail,
                        "description": smartScraper.LEVEL_INFO[lv]}
                       for lv, name in smartScraper.LEVELS.items()],
            "max_browsers": smartScraper.MAX_BROWSERS}


@app.post("/v1/detect", response_model=ScrapeResponse, response_model_exclude_none=True,
          dependencies=[Depends(require_token)],
          summary="Find the lowest working level for a URL (and return the page)")
async def detect(req: DetectRequest):
    return await run_job(req)


@app.post("/v1/scrape", response_model=ScrapeResponse, response_model_exclude_none=True,
          dependencies=[Depends(require_token)],
          summary="Scrape a URL on a given level (or detect the level first)")
async def scrape(req: ScrapeRequest):
    return await run_job(req, level=req.level, escalate=req.escalate)


@app.get("/v1/scrape", response_model=ScrapeResponse, response_model_exclude_none=True,
         dependencies=[Depends(require_token)], summary="Same as POST /v1/scrape, via query parameters")
async def scrape_get(
    url: str = Query(...),
    level: Optional[int] = Query(None),
    escalate: bool = Query(False),
    cookies: Optional[str] = Query(None, description='"a=1; b=2"'),
    selector: Optional[str] = Query(None),
    html2json: bool = Query(False),
    text: bool = Query(False),
    keep_attrs: bool = Query(True),
    wait_selector: Optional[str] = Query(None),
    wait_text: Optional[str] = Query(None),
    sleep: float = Query(0),
    scroll: bool = Query(False),
    timeout: int = Query(300, description="Navigation timeout in seconds (e.g. 300 for 5 minutes)"),
    proxy: Optional[str] = Query(None),
    retries: int = Query(2),
    return_cookies: bool = Query(False),
    capture_xhr: bool = Query(False),
    screenshot: bool = Query(False),
):
    try:
        req = ScrapeRequest(url=url, level=level, escalate=escalate, cookies=cookies,
                            selector=selector, html2json=html2json, text=text, keep_attrs=keep_attrs,
                            wait_selector=wait_selector, wait_text=wait_text, sleep=sleep,
                            scroll=scroll, timeout=timeout, proxy=proxy, retries=retries,
                            return_cookies=return_cookies, capture_xhr=capture_xhr,
                            screenshot=screenshot)
    except ValidationError as e:
        first = e.errors()[0]
        raise ApiError("invalid_request", f"{'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None
    return await run_job(req, level=req.level, escalate=req.escalate)


@app.post("/v1/html2json", response_model=Html2JsonResponse, response_model_exclude_none=True,
          dependencies=[Depends(require_token)], summary="Convert raw HTML into a structured JSON tree")
@app.post("/html2json", response_model=Html2JsonResponse, response_model_exclude_none=True,
          dependencies=[Depends(require_token)], include_in_schema=False)
async def html_to_json(req: Html2JsonRequest):
    raw_html = req.html or ""
    if req.html_b64:
        try:
            raw_html = base64.b64decode(req.html_b64).decode("utf-8", errors="replace")
        except Exception as e:
            raise ApiError("invalid_request", f"Invalid base64 in html_b64: {e}") from None
    elif not raw_html:
        raise ApiError("invalid_request", "Field 'html' or 'html_b64' is required.")

    if req.clean_escapes and raw_html:
        raw_html = raw_html.replace(r'\"', '"').replace(r"\'", "'")

    if req.selector:
        try:
            validate_selector(req.selector)
        except SelectorError as e:
            raise ApiError("invalid_selector", str(e)) from None

    try:
        ext = await asyncio.to_thread(
            extract, raw_html, req.selector, as_json=True, attrs=req.keep_attrs
        )
    except SelectorError as e:
        raise ApiError("invalid_selector", str(e)) from None
    except Exception as e:
        raise ApiError("invalid_request", f"Failed to parse HTML: {e}") from None

    body: dict = {"success": True, "data": ext["data"]}
    if req.selector is not None:
        body["matches"] = ext["matches"]
    return JSONResponse(jsonable_encoder(body))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host=config_loader.API_HOST, port=config_loader.API_PORT, workers=1)
