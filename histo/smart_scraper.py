#!/usr/bin/env python3
"""
smart_scraper.py - tiered, anti-bot-aware page fetcher (no login support).

Escalation ladder (mode=auto), cheapest first:
  1. http       curl_cffi with Chrome TLS/HTTP2 impersonation  (levels 0-2, 8)
  2. chrome     patchright (undetected Playwright) + real Chrome (levels 3-7, 9)
  3. firefox    Camoufox (anti-detect Firefox), different engine/fingerprint
  4. unblocker  optional paid API (ZenRows) if ZENROWS_API_KEY is set

Each tier is retried with a different proxy (if you pass several), results are
validated (block-page detection, empty JS shells), and the pipeline escalates
automatically until a real page comes back.

Library use:
    from smart_scraper import fetch_sync
    res = fetch_sync("https://example.com", scroll=True)
    print(res.ok, res.tier, res.status, len(res.html))

CLI:
    python smart_scraper.py https://example.com
    python smart_scraper.py URL --mode chrome --scroll --wait-selector ".item" -o page.html
    python smart_scraper.py URL --proxy http://user:pass@host:port --proxy http://...
"""
from __future__ import annotations

import argparse
import asyncio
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

try:
    from curl_cffi import requests as cffi
except ImportError:  # tier 1 and unblocker disabled
    cffi = None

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
# Data classes
# --------------------------------------------------------------------------
@dataclass
class Options:
    mode: str = "auto"               # auto | http | chrome | firefox | unblocker
    timeout: int = 45                # navigation timeout (s)
    challenge_timeout: int = 45      # how long to wait for a challenge to clear (s)
    retries: int = 2                 # attempts per tier (new proxy each time)
    proxies: list = field(default_factory=list)
    headless: Optional[bool] = None  # None = auto (headed under Xvfb if possible)
    profile_dir: Optional[str] = None  # keep cookies between runs (per domain)
    wait_selector: Optional[str] = None
    wait_text: Optional[str] = None
    wait: float = 0.0                # extra fixed wait after load (s)
    scroll: bool = False             # scroll to trigger lazy load / infinite scroll
    max_scrolls: int = 30
    screenshot: Optional[str] = None
    capture_xhr: bool = False        # collect JSON XHR/fetch responses
    locale: str = "en-US"
    timezone: Optional[str] = None   # e.g. "America/New_York" (match your proxy!)
    impersonate: str = "chrome"      # curl_cffi profile
    warmup: Optional[bool] = None    # None = only after a block; True/False = force
    _after_block: bool = False       # internal: previous attempt was blocked
    debug_dir: Optional[str] = None  # on block: save html + screenshot here
    verbose: bool = False


@dataclass
class Result:
    url: str
    final_url: str = ""
    status: int = 0
    html: str = ""
    title: str = ""
    tier: str = ""
    ok: bool = False
    block_reason: Optional[str] = None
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
        print(f"[smart_scraper] {msg}", file=sys.stderr, flush=True)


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
# Tier 1: HTTP with browser TLS impersonation
# --------------------------------------------------------------------------
async def tier_http(url: str, o: Options, proxy: Optional[str]) -> Result:
    if cffi is None:
        raise RuntimeError("curl_cffi not installed (pip install curl_cffi)")

    def _go():
        return cffi.get(
            url,
            impersonate=o.impersonate,
            timeout=o.timeout,
            allow_redirects=True,
            proxies={"http": proxy, "https": proxy} if proxy else None,
            headers={"Accept-Language": f"{o.locale},en;q=0.9"},
        )

    r = await asyncio.to_thread(_go)
    html = r.text or ""
    res = Result(url=url, final_url=str(r.url), status=r.status_code, html=html)
    with suppress(Exception):
        res.cookies = [{"name": k, "value": v} for k, v in r.cookies.get_dict().items()]
    res.block_reason = detect_block(r.status_code, html)
    if not res.block_reason and looks_like_js_shell(r.status_code, html):
        res.block_reason = "needs_js"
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
    same = 0
    last = 0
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
                xhr.append({"url": resp.url, "status": resp.status, "body": body[:300_000]})

    def on_response(resp):
        with suppress(Exception):
            if resp.request.is_navigation_request() and resp.frame == page.main_frame:
                nav["status"] = resp.status
        if o.capture_xhr:
            tasks.append(asyncio.ensure_future(_grab(resp)))

    page.on("response", on_response)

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
        # Cloudflare usually clears by itself; DataDome/PX/Kasada/Imperva pages
        # won't, so don't burn the full timeout on them.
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
        if o.wait_selector:
            with suppress(Exception):
                await page.wait_for_selector(o.wait_selector, timeout=o.timeout * 1000)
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


def _maybe_start_display(o: Options):
    """On a headless Linux server run Chrome *headed* inside Xvfb (stealthier)."""
    if not sys.platform.startswith("linux") or os.environ.get("DISPLAY") or o.headless:
        return None
    with suppress(Exception):
        from pyvirtualdisplay import Display
        d = Display(visible=False, size=(1920, 1080))
        d.start()
        return d
    return None


# --------------------------------------------------------------------------
# Tier 2: real Chrome driven by patchright (undetected Playwright fork)
# --------------------------------------------------------------------------
async def tier_chrome(url: str, o: Options, proxy: Optional[str]) -> Result:
    from patchright.async_api import async_playwright

    display = _maybe_start_display(o)
    headless = o.headless if o.headless is not None else (
        sys.platform.startswith("linux") and not os.environ.get("DISPLAY"))
    _log(o, f"chrome: headless={headless} DISPLAY={os.environ.get('DISPLAY')!r} xvfb={'yes' if display else 'no'}")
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
        if display:
            with suppress(Exception):
                display.stop()


# --------------------------------------------------------------------------
# Tier 3: Camoufox (anti-detect Firefox) - different engine, different fingerprint
# --------------------------------------------------------------------------
async def tier_firefox(url: str, o: Options, proxy: Optional[str]) -> Result:
    from camoufox.async_api import AsyncCamoufox

    # Display strategy (WSL/desktop: use the existing display; server: Xvfb; else headless)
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
# Tier 4: managed unblocker API (optional, last resort => highest success rate)
# --------------------------------------------------------------------------
async def tier_unblocker(url: str, o: Options, proxy: Optional[str]) -> Result:
    key = os.getenv("ZENROWS_API_KEY")
    if not key or cffi is None:
        raise RuntimeError("set ZENROWS_API_KEY (and install curl_cffi) to use the unblocker tier")
    params = {"apikey": key, "url": url, "js_render": "true",
              "antibot": "true", "premium_proxy": "true"}
    if o.wait_selector:
        params["wait_for"] = o.wait_selector
    r = await asyncio.to_thread(lambda: cffi.get("https://api.zenrows.com/v1/",
                                                 params=params, timeout=120))
    html = r.text or ""
    res = Result(url=url, final_url=url, status=r.status_code, html=html, title=_title(html))
    res.block_reason = detect_block(r.status_code, html)
    return res


TIERS = {"http": tier_http, "chrome": tier_chrome,
         "firefox": tier_firefox, "unblocker": tier_unblocker}


# --------------------------------------------------------------------------
# Orchestrator
# --------------------------------------------------------------------------
async def fetch(url: str, **kw) -> Result:
    o = Options(**kw)
    if o.mode == "auto":
        order = ["http", "chrome", "firefox"]
        if os.getenv("ZENROWS_API_KEY"):
            order.append("unblocker")
    else:
        order = [o.mode]

    t_start = time.monotonic()
    best: Optional[Result] = None
    logs: list[str] = []

    for tier in order:
        for attempt in range(1, o.retries + 1):
            proxy = random.choice(o.proxies) if o.proxies else None
            o._after_block = best is not None and not best.ok
            _log(o, f"tier={tier} attempt={attempt} proxy={proxy or '-'}")
            try:
                res = await asyncio.wait_for(
                    TIERS[tier](url, o, proxy),
                    timeout=o.timeout + o.challenge_timeout + 90)
            except Exception as e:
                logs.append(f"{tier}#{attempt}: error {type(e).__name__}: {str(e)[:100]}")
                _log(o, logs[-1])
                if isinstance(e, (ImportError, RuntimeError)):
                    break  # tier unavailable, don't retry
                await asyncio.sleep(min(2 ** attempt, 8) + random.random())
                continue

            res.tier, res.proxy = tier, proxy
            res.captcha_widgets = detect_widgets(res.html)
            # in forced single-tier http mode a JS shell is still "a result"
            if res.block_reason == "needs_js" and o.mode == "http":
                res.block_reason = None
            res.ok = res.block_reason is None
            logs.append(f"{tier}#{attempt}: status={res.status} "
                        f"block={res.block_reason} len={len(res.html)}")
            _log(o, logs[-1])
            best = res
            if res.ok:
                res.elapsed = time.monotonic() - t_start
                res.attempts = logs
                return res
            if res.status == 429:
                await asyncio.sleep(min(2 ** attempt, 20) + random.random())
            if tier == "http" and not o.proxies:
                break  # identical retry would give identical block
            if tier in ("chrome", "firefox") and not o.proxies:
                break  # same IP + same fingerprint -> same block; go to the next tier
            if res.block_reason == "needs_js":
                break

    if best is None:
        best = Result(url=url, block_reason="all_tiers_failed")
    best.elapsed = time.monotonic() - t_start
    best.attempts = logs
    best.ok = False
    return best


def fetch_sync(url: str, **kw) -> Result:
    return asyncio.run(fetch(url, **kw))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Tiered anti-bot-aware page fetcher")
    ap.add_argument("url")
    ap.add_argument("--mode", default="auto", choices=["auto", "http", "chrome", "firefox", "unblocker"])
    ap.add_argument("--proxy", action="append", default=[], help="repeatable: http://user:pass@host:port")
    ap.add_argument("--proxies-file", help="one proxy per line")
    ap.add_argument("--timeout", type=int, default=45)
    ap.add_argument("--challenge-timeout", type=int, default=45)
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--headless", action="store_true", default=None)
    ap.add_argument("--profile-dir", help="persist cookies/session per domain")
    ap.add_argument("--wait-selector")
    ap.add_argument("--wait-text")
    ap.add_argument("--wait", type=float, default=0.0)
    ap.add_argument("--scroll", action="store_true")
    ap.add_argument("--max-scrolls", type=int, default=30)
    ap.add_argument("--screenshot")
    ap.add_argument("--capture-xhr", action="store_true")
    ap.add_argument("--locale", default="en-US")
    ap.add_argument("--warmup", action="store_true", help="always visit the site origin first")
    ap.add_argument("--no-warmup", action="store_true", help="never visit the site origin first")
    ap.add_argument("--debug-dir", help="on block, save html + screenshot here")
    ap.add_argument("--timezone")
    ap.add_argument("-o", "--out", help="write HTML to this file")
    ap.add_argument("--json", action="store_true", help="print result metadata as JSON")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    proxies = list(a.proxy)
    if a.proxies_file:
        with open(a.proxies_file) as f:
            proxies += [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]

    res = fetch_sync(
        a.url, mode=a.mode, proxies=proxies, timeout=a.timeout,
        challenge_timeout=a.challenge_timeout, retries=a.retries, headless=a.headless,
        profile_dir=a.profile_dir, wait_selector=a.wait_selector, wait_text=a.wait_text,
        wait=a.wait, scroll=a.scroll, max_scrolls=a.max_scrolls, screenshot=a.screenshot,
        capture_xhr=a.capture_xhr, warmup=True if a.warmup else (False if a.no_warmup else None), debug_dir=a.debug_dir, locale=a.locale, timezone=a.timezone, verbose=a.verbose)

    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(res.html)
    if a.json:
        print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(f"ok={res.ok} tier={res.tier} status={res.status} block={res.block_reason} "
              f"len={len(res.html)} time={res.elapsed:.1f}s title={res.title!r}")
        if not a.out and res.ok:
            print(res.html[:1500])
    sys.exit(0 if res.ok else 1)


if __name__ == "__main__":
    main()