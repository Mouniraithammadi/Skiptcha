#!/usr/bin/env python3
"""
smartScraper.py - leveled, anti-bot-aware page fetcher (no login flows).

LEVELS (the "level id" the API hands to clients; the service stores nothing):
  1  http        curl_cffi + Chrome TLS/HTTP2 impersonation (no JavaScript)
  2  chrome      real Chrome via patchright (JS, waits, scrolling, challenges)
  3  firefox     Camoufox anti-detect Firefox (different engine/fingerprint)
  4  unblocker   ZenRows managed API (only if ZENROWS_API_KEY is set)

Calling it
  fetch(url)                          detect: climb 1 -> 4, return the first level that works
  fetch(url, level=2)                 run ONLY level 2 (strict)
  fetch(url, level=2, escalate=True)  run level 2, and if it fails try 3, 4 (never lower)

"Works" = not a block/challenge page, not an empty JS shell, and - if you pass
selector / wait_selector - that selector really exists in the HTML we got back.

Cookies: pass a "a=1; b=2" string, {"a": "1"} dict, or a browser-export list of
cookie objects. Without cookies everything runs normally.

CLI:
  python smartScraper.py URL -v
  python smartScraper.py URL --level 2 --selector "div.user" --html2json
  python smartScraper.py URL --cookies "sid=abc; theme=dark" --sleep 3
"""
from __future__ import annotations

import argparse
import asyncio
import atexit
import contextlib
import importlib.util
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field, asdict
from typing import Any, Optional
from urllib.parse import urlparse, unquote

from htmlJson import SelectorError, extract, has_selector, validate_selector

try:
    from curl_cffi import requests as cffi
except ImportError:  # level 1 and 4 unavailable
    cffi = None

# --------------------------------------------------------------------------
# Levels
# --------------------------------------------------------------------------
LEVELS = {1: "http", 2: "chrome", 3: "firefox", 4: "unblocker"}
LEVEL_INFO = {
    1: "curl_cffi with Chrome TLS/HTTP2 impersonation (fast, no JavaScript)",
    2: "real Chrome via patchright (JavaScript, waits, scrolling, challenges)",
    3: "Camoufox anti-detect Firefox (different engine and fingerprint)",
    4: "managed unblocker API (ZenRows, needs ZENROWS_API_KEY)",
}
NAME_TO_LEVEL = {v: k for k, v in LEVELS.items()}


def level_available(level: int) -> bool:
    if level == 1:
        return cffi is not None
    if level == 2:
        return importlib.util.find_spec("patchright") is not None
    if level == 3:
        return importlib.util.find_spec("camoufox") is not None
    if level == 4:
        return bool(os.getenv("ZENROWS_API_KEY")) and cffi is not None
    return False


def available_levels() -> list[int]:
    return [lv for lv in LEVELS if level_available(lv)]


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
class CookieError(ValueError):
    """Cookies could not be understood."""


class ServerBusy(RuntimeError):
    """All browser/http slots stayed busy for too long."""


class LevelUnavailable(RuntimeError):
    """The requested level is not installed/configured on this server."""


# --------------------------------------------------------------------------
# Block / challenge detection
# --------------------------------------------------------------------------
# (vendor, lowercase substring, only_when_page_is_short)
BLOCK_MARKERS = [
    ("cloudflare", "<title>just a moment", False),
    ("cloudflare", "<title>attention required! | cloudflare", False),
    ("cloudflare", "checking your browser before accessing", False),
    ("cloudflare", "enable javascript and cookies to continue", False),
    ("cloudflare", "cf-browser-verification", False),
    ("cloudflare", "verify you are human", True),
    ("cloudflare", "verifying you are human", True),
    ("datadome", "captcha-delivery.com", False),
    ("datadome", "geo.captcha-delivery", False),
    ("imperva", "_incapsula_resource", False),
    ("imperva", "incapsula incident id", False),
    ("imperva", "pardon our interruption", False),
    ("perimeterx", "px-captcha", True),
    ("perimeterx", "press & hold", True),
    ("akamai", "errors.edgesuite.net", False),
    ("akamai", "you don't have permission to access", True),
    ("kasada", "/ips.js", True),
    ("cloudfront", "the request could not be satisfied", True),
    ("generic", "unusual traffic from your computer network", True),
    ("generic", "access denied", True),
    ("generic", "are you a robot", True),
    ("generic", "request blocked", True),
]
HARD_STATUS = {401, 403, 407, 429, 451, 502, 503, 504}

_SCRIPT_STYLE = re.compile(r"<(script|style|noscript)\b.*?</\1>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def visible_text(html: str) -> str:
    return _WS.sub(" ", _TAGS.sub(" ", _SCRIPT_STYLE.sub(" ", html))).strip()


def detect_block(status: Optional[int], html: str) -> Optional[str]:
    """Return a reason string if this looks like a block/challenge page."""
    low = html[:400_000].lower()
    short = len(visible_text(html)) < 3000
    for vendor, marker, short_only in BLOCK_MARKERS:
        if marker in low and (short or not short_only):
            return vendor
    if status in HARD_STATUS:
        return f"http_{status}"
    return None


def looks_like_js_shell(status: Optional[int], html: str) -> bool:
    """HTML came back but the real content is rendered by JS."""
    if status and status >= 400:
        return False
    text = visible_text(html)
    if len(text) < 200 and re.search(r"<script", html, re.I):
        return True
    if re.search(r"enable javascript|requires javascript", html, re.I) and len(text) < 800:
        return True
    return False


def detect_widgets(html: str) -> list[str]:
    low = html.lower()
    out = []
    if "google.com/recaptcha" in low or "g-recaptcha" in low:
        out.append("recaptcha")
    if "hcaptcha.com" in low or "h-captcha" in low:
        out.append("hcaptcha")
    if "challenges.cloudflare.com/turnstile" in low or "cf-turnstile" in low:
        out.append("turnstile")
    return out


# --------------------------------------------------------------------------
# Cookies
# --------------------------------------------------------------------------
_COOKIE_FIELDS = {"name", "value", "domain", "path", "url", "expires", "expirationDate",
                  "secure", "httpOnly", "sameSite", "hostOnly", "session", "storeId", "id"}
_SAMESITE = {"strict": "Strict", "lax": "Lax", "none": "None", "no_restriction": "None"}


def _cookie_obj(c: dict, origin: str) -> dict:
    name, value = c.get("name"), c.get("value")
    if not name or value is None:
        raise CookieError("cookie objects need non-empty 'name' and a 'value'")
    item: dict[str, Any] = {"name": str(name), "value": str(value)}
    if c.get("domain"):
        item["domain"] = str(c["domain"])
        item["path"] = str(c.get("path") or "/")
    else:
        item["url"] = origin
    if c.get("secure") is not None:
        item["secure"] = bool(c["secure"])
    if c.get("httpOnly") is not None:
        item["httpOnly"] = bool(c["httpOnly"])
    exp = c.get("expires", c.get("expirationDate"))
    if isinstance(exp, (int, float)) and exp > 0:
        item["expires"] = float(exp)
    ss = _SAMESITE.get(str(c.get("sameSite", "")).lower())
    if ss:
        item["sameSite"] = ss
    return item


def normalize_cookies(raw: Any, url: str) -> list[dict]:
    """Accepts 'a=1; b=2' | {'a': '1'} | one cookie object | [cookie objects / strings].
    Returns Playwright-style cookie dicts. Empty/None -> []."""
    if raw is None or raw == "" or raw == [] or raw == {}:
        return []
    u = urlparse(url)
    origin = f"{u.scheme}://{u.netloc}/"
    out: list[dict] = []

    def from_header(s: str) -> None:
        for part in s.split(";"):
            part = part.strip()
            if not part:
                continue
            if "=" not in part:
                raise CookieError(f"bad cookie fragment {part[:30]!r} (expected name=value)")
            k, v = part.split("=", 1)
            if not k.strip():
                raise CookieError("cookie with empty name")
            out.append({"name": k.strip(), "value": v.strip(), "url": origin})

    if isinstance(raw, str):
        from_header(raw)
    elif isinstance(raw, dict):
        if "name" in raw and "value" in raw and set(raw) <= _COOKIE_FIELDS:
            out.append(_cookie_obj(raw, origin))
        else:
            for k, v in raw.items():
                out.append({"name": str(k), "value": str(v), "url": origin})
    elif isinstance(raw, list):
        for c in raw:
            if isinstance(c, str):
                from_header(c)
            elif isinstance(c, dict):
                out.append(_cookie_obj(c, origin))
            else:
                raise CookieError("cookie list items must be objects or 'name=value' strings")
    else:
        raise CookieError("cookies must be a string, an object, or a list")
    return out


def _cookies_for_http(cookies: list[dict], host: str) -> dict:
    jar = {}
    host = (host or "").lower()
    for c in cookies:
        dom = (c.get("domain") or "").lstrip(".").lower()
        if dom and not (host == dom or host.endswith("." + dom)):
            continue
        jar[c["name"]] = c["value"]
    return jar


# --------------------------------------------------------------------------
# Data classes
# --------------------------------------------------------------------------
@dataclass
class Options:
    level: Optional[int] = None      # None = detect (climb the ladder)
    escalate: bool = False           # with level: allow trying HIGHER levels if it fails
    mode: str = "auto"               # legacy: auto|http|chrome|firefox|unblocker
    timeout: int = 45                # navigation timeout (s)
    challenge_timeout: int = 45      # how long to wait for a challenge to clear (s)
    retries: int = 2                 # attempts per level (new proxy each time)
    proxies: list = field(default_factory=list)
    headless: Optional[bool] = None  # None = auto (headed under Xvfb if possible)
    profile_dir: Optional[str] = None
    cookies: Any = None              # str | dict | list (see normalize_cookies)
    selector: Optional[str] = None   # CSS selector the caller wants; page is "usable" only if present
    wait_selector: Optional[str] = None
    wait_text: Optional[str] = None
    wait: float = 0.0                # extra sleep after load (s), browser levels + unblocker
    scroll: bool = False
    max_scrolls: int = 30
    screenshot: Optional[str] = None
    capture_xhr: bool = False
    locale: str = "en-US"
    timezone: Optional[str] = None
    impersonate: str = "chrome"
    warmup: Optional[bool] = None    # None = only after a block; True/False = force
    debug_dir: Optional[str] = None
    verbose: bool = False
    _cookies: list = field(default_factory=list)   # internal: normalized cookies
    _after_block: bool = False                     # internal


@dataclass
class Result:
    url: str
    final_url: str = ""
    status: int = 0
    html: str = ""
    title: str = ""
    level: int = 0
    tier: str = ""
    ok: bool = False
    block_reason: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    selector_found: Optional[bool] = None
    elapsed: float = 0.0
    proxy: Optional[str] = None
    cookies: list = field(default_factory=list)
    xhr: list = field(default_factory=list)
    captcha_widgets: list = field(default_factory=list)
    attempts: list = field(default_factory=list)

    def to_dict(self, with_html: bool = False) -> dict:
        d = asdict(self)
        if not with_html:
            d["html"] = f"<{len(self.html)} chars>"
        return d


def _log(o: Options, msg: str) -> None:
    if o.verbose:
        print(f"[smartScraper] {msg}", file=sys.stderr, flush=True)


def _proxy_dict(p: str) -> dict:
    u = urlparse(p)
    d = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        d["username"] = unquote(u.username)
        d["password"] = unquote(u.password or "")
    return d


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return _WS.sub(" ", m.group(1)).strip() if m else ""


# --------------------------------------------------------------------------
# Concurrency limits (browsers are heavy: protect the server)
# --------------------------------------------------------------------------
MAX_HTTP = int(os.getenv("MAX_HTTP", "20"))
MAX_BROWSERS = int(os.getenv("MAX_BROWSERS", "2"))
QUEUE_TIMEOUT = float(os.getenv("QUEUE_TIMEOUT", "120"))
_SEMS: dict = {}


def _sem(level: int) -> asyncio.Semaphore:
    kind = "browser" if level in (2, 3) else "http"
    key = (id(asyncio.get_running_loop()), kind)
    if key not in _SEMS:
        _SEMS[key] = asyncio.Semaphore(MAX_BROWSERS if kind == "browser" else MAX_HTTP)
    return _SEMS[key]


@contextlib.asynccontextmanager
async def _slot(level: int):
    sem = _sem(level)
    try:
        await asyncio.wait_for(sem.acquire(), QUEUE_TIMEOUT)
    except asyncio.TimeoutError:
        raise ServerBusy(f"all level-{level} slots busy for {QUEUE_TIMEOUT:.0f}s") from None
    try:
        yield
    finally:
        sem.release()


# --------------------------------------------------------------------------
# Level 1: HTTP with browser TLS impersonation
# --------------------------------------------------------------------------
async def tier_http(url: str, o: Options, proxy: Optional[str]) -> Result:
    if cffi is None:
        raise ImportError("curl_cffi not installed (pip install curl_cffi)")
    jar = _cookies_for_http(o._cookies, urlparse(url).hostname or "")

    def _go():
        return cffi.get(
            url,
            impersonate=o.impersonate,
            timeout=o.timeout,
            allow_redirects=True,
            proxies={"http": proxy, "https": proxy} if proxy else None,
            headers={"Accept-Language": f"{o.locale},en;q=0.9"},
            cookies=jar or None,
        )

    r = await asyncio.to_thread(_go)
    html = r.text or ""
    res = Result(url=url, final_url=str(r.url), status=r.status_code, html=html, title=_title(html))
    with suppress(Exception):
        res.cookies = [{"name": k, "value": v} for k, v in r.cookies.get_dict().items()]
    res.block_reason = detect_block(r.status_code, html)
    return res


# --------------------------------------------------------------------------
# Browser helpers (shared by Chrome/patchright and Firefox/Camoufox)
# --------------------------------------------------------------------------
async def _human_click(page, x: float, y: float) -> None:
    await page.mouse.move(x + random.uniform(-90, 90), y + random.uniform(-60, 60),
                          steps=random.randint(8, 15))
    await page.mouse.move(x, y, steps=random.randint(12, 25))
    await asyncio.sleep(random.uniform(0.15, 0.45))
    await page.mouse.down()
    await asyncio.sleep(random.uniform(0.05, 0.15))
    await page.mouse.up()


async def _try_challenge(page, reason: str) -> Optional[str]:
    """Best-effort interaction with Turnstile / PerimeterX press-and-hold."""
    with suppress(Exception):
        for sel in ("iframe[src*='challenges.cloudflare.com']", "iframe[src*='turnstile']"):
            el = await page.query_selector(sel)
            if el:
                box = await el.bounding_box()
                if box and box["width"] > 0:
                    await _human_click(page, box["x"] + random.uniform(24, 40),
                                       box["y"] + box["height"] / 2)
                    return "turnstile_click"
        if reason == "perimeterx":
            el = await page.query_selector("#px-captcha")
            if el:
                box = await el.bounding_box()
                if box:
                    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    await page.mouse.move(cx + random.uniform(-40, 40), cy + random.uniform(-20, 20),
                                          steps=random.randint(10, 20))
                    await page.mouse.move(cx, cy, steps=10)
                    await page.mouse.down()
                    end = time.monotonic() + random.uniform(7, 10)
                    while time.monotonic() < end:
                        await page.mouse.move(cx + random.uniform(-2, 2), cy + random.uniform(-2, 2))
                        await asyncio.sleep(random.uniform(0.2, 0.5))
                    await page.mouse.up()
                    return "px_press_hold"
    return None


async def _content(page) -> str:
    for _ in range(6):
        try:
            return await page.content()
        except Exception:  # page is navigating
            await asyncio.sleep(0.5)
    return ""


async def _auto_scroll(page, max_scrolls: int) -> None:
    same, last = 0, 0
    for _ in range(max_scrolls):
        with suppress(Exception):
            h = await page.evaluate("document.documentElement.scrollHeight")
            await page.mouse.wheel(0, random.randint(900, 1400))
            await page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            await asyncio.sleep(random.uniform(0.7, 1.2))
            same = same + 1 if h == last else 0
            last = h
            if same >= 3:
                break
    with suppress(Exception):
        await page.evaluate("window.scrollTo(0, 0)")


async def _dom_stable(page, max_wait: float = 8.0) -> None:
    end = time.monotonic() + max_wait
    prev, stable = -1, 0
    while time.monotonic() < end and stable < 2:
        with suppress(Exception):
            n = await page.evaluate("document.documentElement.outerHTML.length")
            stable = stable + 1 if n == prev else 0
            prev = n
        await asyncio.sleep(0.7)


async def _idle_behavior(page, seconds: float) -> None:
    """Look alive: random mouse movement and small scrolls."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with suppress(Exception):
            await page.mouse.move(random.randint(100, 1100), random.randint(100, 600),
                                  steps=random.randint(10, 25))
            if random.random() < 0.5:
                await page.mouse.wheel(0, random.randint(150, 500))
        await asyncio.sleep(random.uniform(0.3, 0.9))


async def _apply_cookies(ctx, cookies: list, o: Options) -> None:
    if not cookies:
        return
    try:
        await ctx.add_cookies(cookies)
    except Exception as e:
        _log(o, f"bulk add_cookies failed ({str(e)[:80]}); adding one by one")
        for c in cookies:
            with suppress(Exception):
                await ctx.add_cookies([c])


async def drive_page(page, url: str, o: Options) -> Result:
    """Navigate, survive challenges, wait for content, return a Result."""
    xhr: list = []
    tasks: list = []
    nav = {"status": 0}

    async def _grab(resp):
        with suppress(Exception):
            if resp.request.resource_type in ("xhr", "fetch") and \
                    "json" in (resp.headers.get("content-type", "")):
                body = await resp.text()
                if len(xhr) < 30:
                    xhr.append({"url": resp.url, "status": resp.status, "body": body[:100_000]})

    def on_response(resp):
        with suppress(Exception):
            if resp.request.is_navigation_request() and resp.frame == page.main_frame:
                nav["status"] = resp.status
        if o.capture_xhr:
            tasks.append(asyncio.ensure_future(_grab(resp)))

    page.on("response", on_response)
    await _apply_cookies(page.context, o._cookies, o)

    # --- optional warm-up (cookies/referer/behaviour score) -----------------
    referer = None
    pu = urlparse(url)
    do_warm = o.warmup if o.warmup is not None else o._after_block
    if do_warm and pu.path not in ("", "/"):
        origin = f"{pu.scheme}://{pu.netloc}/"
        try:
            _log(o, f"warm-up: {origin}")
            await page.goto(origin, wait_until="domcontentloaded", timeout=o.timeout * 1000)
            await _idle_behavior(page, random.uniform(3, 5))
            referer = origin
        except Exception as e:
            _log(o, f"warm-up skipped: {type(e).__name__}")

    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=o.timeout * 1000,
                        **({"referer": referer} if referer else {}))
    except Exception as e:
        _log(o, f"goto warning: {type(e).__name__}: {str(e)[:120]}")

    # --- wait out / interact with anti-bot challenges -----------------------
    t0 = time.monotonic()
    clicks, last_click = 0, 0.0
    reason = None
    while True:
        html = await _content(page)
        reason = detect_block(None, html)
        if not reason:
            break
        # Cloudflare usually clears by itself; DataDome/PX/Kasada/Imperva pages won't.
        limit = o.challenge_timeout if reason == "cloudflare" else min(o.challenge_timeout, 25)
        if time.monotonic() - t0 > limit:
            break
        if clicks < 5 and time.monotonic() - last_click > 5:
            act = await _try_challenge(page, reason)
            if act:
                clicks += 1
                last_click = time.monotonic()
                _log(o, f"challenge '{reason}': {act}")
        await asyncio.sleep(random.uniform(1.0, 2.0))

    # --- wait for the real content ------------------------------------------
    if not reason:
        with suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=min(o.timeout, 10) * 1000)
        wait_sel = o.wait_selector or o.selector
        if wait_sel:
            t = o.timeout if o.wait_selector else min(o.timeout, 15)
            with suppress(Exception):
                await page.wait_for_selector(wait_sel, state="attached", timeout=t * 1000)
        if o.wait_text:
            with suppress(Exception):
                await page.wait_for_function(
                    "t => document.body && document.body.innerText.includes(t)",
                    arg=o.wait_text, timeout=o.timeout * 1000)
        if o.scroll:
            await _auto_scroll(page, o.max_scrolls)
        if o.wait:
            await asyncio.sleep(o.wait)
        await _dom_stable(page)

    html = await _content(page)
    res = Result(url=url, final_url=page.url, status=nav["status"] or 200, html=html)
    res.title = _title(html)
    res.block_reason = detect_block(None, html) or (
        f"http_{nav['status']}" if nav["status"] in HARD_STATUS and reason else None)
    with suppress(Exception):
        res.cookies = await page.context.cookies()
    if o.screenshot:
        with suppress(Exception):
            await page.screenshot(path=o.screenshot, full_page=True)
    if tasks:
        with suppress(Exception):
            await asyncio.wait(tasks, timeout=5)
    res.xhr = xhr
    if res.block_reason:
        _log(o, f"BLOCKED by {res.block_reason}; page says: {visible_text(html)[:200]!r}")
        if o.debug_dir:
            os.makedirs(o.debug_dir, exist_ok=True)
            base = os.path.join(o.debug_dir, (urlparse(url).hostname or "page") + f"_{int(time.time())}")
            with suppress(Exception):
                with open(base + ".html", "w", encoding="utf-8") as f:
                    f.write(html)
                await page.screenshot(path=base + ".png", full_page=True)
                _log(o, f"debug saved: {base}.html/.png")
    return res


# One shared virtual display for the whole process (Xvfb) instead of one per request.
_DISPLAY = {"tried": False, "obj": None}


def _ensure_display(o: Options) -> None:
    """On a headless Linux server run Chrome *headed* inside Xvfb (stealthier)."""
    if not sys.platform.startswith("linux") or os.environ.get("DISPLAY") or o.headless:
        return
    if _DISPLAY["tried"]:
        return
    _DISPLAY["tried"] = True
    with suppress(Exception):
        from pyvirtualdisplay import Display
        d = Display(visible=False, size=(1920, 1080))
        d.start()
        _DISPLAY["obj"] = d
        def _stop():
            with suppress(Exception):
                d.stop()
        atexit.register(_stop)


# --------------------------------------------------------------------------
# Level 2: real Chrome driven by patchright (undetected Playwright fork)
# --------------------------------------------------------------------------
async def tier_chrome(url: str, o: Options, proxy: Optional[str]) -> Result:
    from patchright.async_api import async_playwright

    _ensure_display(o)
    headless = o.headless if o.headless is not None else (
        sys.platform.startswith("linux") and not os.environ.get("DISPLAY"))
    _log(o, f"chrome: headless={headless} DISPLAY={os.environ.get('DISPLAY')!r}")
    tmp = None
    if o.profile_dir:
        prof = os.path.join(o.profile_dir, urlparse(url).hostname or "default")
        os.makedirs(prof, exist_ok=True)
    else:
        tmp = tempfile.mkdtemp(prefix="ss_chrome_")
        prof = tmp

    args = ["--disable-dev-shm-usage"]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        args.append("--no-sandbox")
    kw: dict[str, Any] = dict(user_data_dir=prof, headless=headless, locale=o.locale, args=args)
    if headless:
        w, h = random.choice([(1920, 1080), (1536, 864), (1440, 900)])
        kw["viewport"] = {"width": w, "height": h}
    else:
        kw["no_viewport"] = True
    if o.timezone:
        kw["timezone_id"] = o.timezone
    if proxy:
        kw["proxy"] = _proxy_dict(proxy)

    try:
        async with async_playwright() as p:
            try:
                ctx = await p.chromium.launch_persistent_context(channel="chrome", **kw)
            except Exception as e:  # Chrome not installed -> bundled Chromium
                _log(o, f"chrome channel failed ({str(e)[:80]}), using chromium")
                ctx = await p.chromium.launch_persistent_context(**kw)
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                return await drive_page(page, url, o)
            finally:
                with suppress(Exception):
                    await ctx.close()
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# Level 3: Camoufox (anti-detect Firefox)
# --------------------------------------------------------------------------
async def tier_firefox(url: str, o: Options, proxy: Optional[str]) -> Result:
    from camoufox.async_api import AsyncCamoufox

    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if o.headless is True:
        modes: list = [True]
    elif has_display:
        modes = [False, True]
    elif sys.platform.startswith("linux") and shutil.which("Xvfb"):
        modes = ["virtual", True]
    else:
        modes = [True]

    last_err: Optional[Exception] = None
    for mode in modes:
        for geoip in ([True, False] if proxy else [False]):
            kw: dict[str, Any] = dict(headless=mode, humanize=True, locale=o.locale, block_webrtc=True)
            if proxy:
                kw["proxy"] = _proxy_dict(proxy)
                kw["geoip"] = geoip  # needs: pip install "camoufox[geoip]"
            _log(o, f"firefox: headless={mode!r} geoip={geoip if proxy else '-'}")
            cm = AsyncCamoufox(**kw)
            try:
                browser = await cm.__aenter__()
            except Exception as e:  # e.g. Xvfb failed -> try next mode
                last_err = e
                _log(o, f"firefox launch failed ({type(e).__name__}: {str(e)[:80]})")
                with suppress(Exception):
                    await cm.__aexit__(None, None, None)
                continue
            try:
                page = await browser.new_page()
                return await drive_page(page, url, o)
            finally:
                with suppress(Exception):
                    await cm.__aexit__(None, None, None)
    raise RuntimeError(f"camoufox could not start: {last_err}")


# --------------------------------------------------------------------------
# Level 4: managed unblocker API (optional, last resort)
# --------------------------------------------------------------------------
async def tier_unblocker(url: str, o: Options, proxy: Optional[str]) -> Result:
    key = os.getenv("ZENROWS_API_KEY")
    if not key or cffi is None:
        raise ImportError("set ZENROWS_API_KEY (and install curl_cffi) to use level 4")
    params = {"apikey": key, "url": url, "js_render": "true",
              "antibot": "true", "premium_proxy": "true"}
    if o.wait_selector or o.selector:
        params["wait_for"] = o.wait_selector or o.selector
    if o.wait:
        params["wait"] = int(min(o.wait, 30) * 1000)
    headers = {}
    if o._cookies:
        jar = _cookies_for_http(o._cookies, urlparse(url).hostname or "")
        if jar:  # forwarded by ZenRows when custom_headers=true (check provider docs for limits)
            params["custom_headers"] = "true"
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in jar.items())
    r = await asyncio.to_thread(lambda: cffi.get("https://api.zenrows.com/v1/", params=params,
                                                 headers=headers or None, timeout=120))
    html = r.text or ""
    res = Result(url=url, final_url=url, status=r.status_code, html=html, title=_title(html))
    res.block_reason = detect_block(r.status_code, html)
    return res


TIERS = {1: tier_http, 2: tier_chrome, 3: tier_firefox, 4: tier_unblocker}


# --------------------------------------------------------------------------
# Orchestrator
# --------------------------------------------------------------------------
async def _run_level(level: int, url: str, o: Options, proxy: Optional[str]) -> Result:
    async with _slot(level):
        return await asyncio.wait_for(
            TIERS[level](url, o, proxy),
            timeout=o.timeout + o.challenge_timeout + 90)


def _evaluate(res: Result, o: Options, level: int, forced: bool) -> None:
    """Decide whether this level's page is actually usable."""
    res.captcha_widgets = detect_widgets(res.html)
    expect = o.wait_selector or o.selector
    # Detect mode only: an empty JS shell on level 1 means "needs a browser".
    if res.block_reason is None and level == 1 and not forced and not expect \
            and looks_like_js_shell(res.status, res.html):
        res.block_reason = "needs_js"
    # The selector the caller asked for must really be in the HTML.
    if res.block_reason is None and expect and res.status not in (404, 410):
        found = has_selector(res.html, expect)
        res.selector_found = found
        if found is False or (found is None and level == 1):
            res.block_reason = "needs_js" if level == 1 else "selector_not_found"
    res.ok = res.block_reason is None


def _failure_info(res: Result, o: Options, forced: bool, expect: Optional[str]) -> tuple[str, str]:
    reason = res.block_reason or "unknown"
    name = LEVELS.get(res.level, "?")
    if reason == "selector_not_found" or (reason == "needs_js" and expect):
        hint = " Level 1 cannot run JavaScript; try level 2 or send escalate=true." if res.level == 1 else ""
        return "selector_not_found", \
            f"Selector {expect!r} was not found on the page (level {res.level}/{name}).{hint}"
    if forced and not o.escalate:
        return "level_failed", (f"Level {res.level} ({name}) failed: {reason}. "
                                f"Re-run detect to find a working level, or send escalate=true.")
    return "blocked", f"All levels failed; the last was level {res.level} ({name}): {reason}."


async def fetch(url: str, **kw) -> Result:
    """Raises CookieError / SelectorError / ValueError for bad input and ServerBusy when
    overloaded. Every other outcome is a Result (check .ok / .error_code)."""
    o = Options(**kw)
    o._cookies = normalize_cookies(o.cookies, url)
    if o.selector:
        validate_selector(o.selector)
    if o.mode != "auto":
        if o.mode not in NAME_TO_LEVEL:
            raise ValueError(f"unknown mode {o.mode!r}")
        o.level = NAME_TO_LEVEL[o.mode]

    forced = o.level is not None
    avail = available_levels()
    if forced:
        if o.level not in LEVELS:
            raise ValueError(f"unknown level {o.level!r}; valid levels: {sorted(LEVELS)}")
        order = [o.level] + ([lv for lv in avail if lv > o.level] if o.escalate else [])
    else:
        order = list(avail)

    t_start = time.monotonic()
    attempts: list[dict] = []
    best: Optional[Result] = None
    last_exc: Optional[BaseException] = None
    expect = o.wait_selector or o.selector
    stop = False

    for level in order:
        if level not in avail:
            attempts.append({"level": level, "name": LEVELS[level], "error": "level_unavailable"})
            last_exc = LevelUnavailable(f"level {level} ({LEVELS[level]}) is not available on this server")
            continue
        for attempt in range(1, o.retries + 1):
            proxy = random.choice(o.proxies) if o.proxies else None
            o._after_block = best is not None and not best.ok
            t_try = time.monotonic()
            _log(o, f"level={level}({LEVELS[level]}) attempt={attempt} proxy={proxy or '-'}")
            try:
                res = await _run_level(level, url, o, proxy)
            except ServerBusy:
                raise
            except Exception as e:  # includes timeouts
                last_exc = e
                attempts.append({"level": level, "name": LEVELS[level],
                                 "error": f"{type(e).__name__}: {str(e)[:120]}",
                                 "ms": int((time.monotonic() - t_try) * 1000)})
                _log(o, f"  error: {attempts[-1]['error']}")
                if isinstance(e, ImportError):
                    break
                if attempt < o.retries:
                    await asyncio.sleep(min(2 ** attempt, 8) + random.random())
                continue

            res.level, res.tier, res.proxy = level, LEVELS[level], proxy
            _evaluate(res, o, level, forced)
            attempts.append({"level": level, "name": LEVELS[level], "status": res.status,
                             "block": res.block_reason, "proxy": bool(proxy),
                             "ms": int((time.monotonic() - t_try) * 1000)})
            _log(o, f"  status={res.status} block={res.block_reason} len={len(res.html)}")
            best = res
            if res.ok:
                res.attempts, res.elapsed = attempts, time.monotonic() - t_start
                return res
            if res.block_reason == "selector_not_found":
                stop = True  # page loaded fine in a browser; higher levels won't invent the element
                break
            if res.status == 429:
                await asyncio.sleep(min(2 ** attempt, 20) + random.random())
            # Same IP + same fingerprint -> same block. Only retry when a proxy can change that
            # (the unblocker rotates IPs by itself).
            if level != 4 and not o.proxies:
                break
            if res.block_reason == "needs_js":
                break
        if stop:
            break

    # ---- nothing worked ------------------------------------------------------
    if best is None:
        if isinstance(last_exc, LevelUnavailable) or not order:
            code = "level_unavailable"
        elif isinstance(last_exc, (asyncio.TimeoutError, TimeoutError)):
            code = "timeout"
        else:
            code = "tier_error"
        msg = (str(last_exc) or type(last_exc).__name__) if last_exc else "no level is available"
        res = Result(url=url, level=order[0] if order else 0,
                     tier=LEVELS.get(order[0], "") if order else "")
        res.error_code, res.error_message = code, msg[:300]
    else:
        res = best
        res.error_code, res.error_message = _failure_info(res, o, forced, expect)
    res.ok = False
    res.attempts, res.elapsed = attempts, time.monotonic() - t_start
    return res


def fetch_sync(url: str, **kw) -> Result:
    return asyncio.run(fetch(url, **kw))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _load_cookies_arg(v: Optional[str]) -> Any:
    if not v:
        return None
    if v.startswith("@"):
        with open(v[1:], encoding="utf-8") as f:
            return json.load(f)
    return v


def main() -> None:
    ap = argparse.ArgumentParser(description="Leveled anti-bot-aware page fetcher")
    ap.add_argument("url")
    ap.add_argument("--level", type=int, choices=[1, 2, 3, 4], help="run only this level (default: detect)")
    ap.add_argument("--escalate", action="store_true", help="with --level: try higher levels if it fails")
    ap.add_argument("--mode", default="auto", choices=["auto", "http", "chrome", "firefox", "unblocker"],
                    help="legacy alias for --level")
    ap.add_argument("--cookies", help='"a=1; b=2" or @cookies.json')
    ap.add_argument("--selector", help="CSS selector: return only the matching elements")
    ap.add_argument("--html2json", action="store_true", help="return the HTML structure as JSON")
    ap.add_argument("--text", action="store_true", help="return visible text only")
    ap.add_argument("--proxy", action="append", default=[], help="repeatable: http://user:pass@host:port")
    ap.add_argument("--proxies-file", help="one proxy per line")
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--challenge-timeout", type=int, default=45)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--headless", action="store_true", default=None)
    ap.add_argument("--profile-dir", help="persist cookies/session per domain")
    ap.add_argument("--wait-selector")
    ap.add_argument("--wait-text")
    ap.add_argument("--sleep", "--wait", dest="wait", type=float, default=0.0, help="extra seconds to wait")
    ap.add_argument("--scroll", action="store_true")
    ap.add_argument("--max-scrolls", type=int, default=30)
    ap.add_argument("--screenshot")
    ap.add_argument("--capture-xhr", action="store_true")
    ap.add_argument("--locale", default="en-US")
    ap.add_argument("--warmup", action="store_true", help="always visit the site origin first")
    ap.add_argument("--no-warmup", action="store_true", help="never visit the site origin first")
    ap.add_argument("--debug-dir", help="on block, save html + screenshot here")
    ap.add_argument("--timezone")
    ap.add_argument("-o", "--out", help="write the output to this file")
    ap.add_argument("--json", action="store_true", help="print result metadata as JSON")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    proxies = list(a.proxy)
    if a.proxies_file:
        with open(a.proxies_file) as f:
            proxies += [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]

    try:
        res = fetch_sync(
            a.url, level=a.level, escalate=a.escalate, mode=a.mode,
            cookies=_load_cookies_arg(a.cookies), selector=a.selector, proxies=proxies,
            timeout=a.timeout, challenge_timeout=a.challenge_timeout, retries=a.retries,
            headless=a.headless, profile_dir=a.profile_dir, wait_selector=a.wait_selector,
            wait_text=a.wait_text, wait=a.wait, scroll=a.scroll, max_scrolls=a.max_scrolls,
            screenshot=a.screenshot, capture_xhr=a.capture_xhr, locale=a.locale,
            warmup=True if a.warmup else (False if a.no_warmup else None),
            debug_dir=a.debug_dir, timezone=a.timezone, verbose=a.verbose)
    except (CookieError, SelectorError, ValueError, ServerBusy) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)

    output = res.html
    if res.ok and (a.selector or a.html2json or a.text):
        ext = extract(res.html, a.selector, as_json=a.html2json, as_text=a.text)
        if a.selector and ext["matches"] == 0:
            res.ok, res.error_code = False, "selector_not_found"
            res.error_message = f"Selector {a.selector!r} matched nothing"
        elif a.html2json:
            output = json.dumps(ext["data"], indent=2, ensure_ascii=False)
        elif a.text:
            output = ext["text"]
        else:
            output = ext["html"]

    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(output)
    if a.json:
        print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False, default=str))
    else:
        print(f"ok={res.ok} level={res.level}({res.tier}) status={res.status} "
              f"block={res.block_reason} error={res.error_code} len={len(res.html)} "
              f"time={res.elapsed:.1f}s title={res.title!r}")
        if res.error_message:
            print(f"  {res.error_message}")
        if not a.out and res.ok:
            print(output[:3000])
    sys.exit(0 if res.ok else 1)


if __name__ == "__main__":
    main()
