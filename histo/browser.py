"""
browser.py - Browser automation wrapper using Playwright (Firefox-focused, human-like).

Adds:
  - Consistent, realistic fingerprint profile (UA, platform, screen, locale, timezone, headers)
  - Removal of automation flags (navigator.webdriver, etc.)
  - Human-like helpers: delays, mouse movement, clicking, typing, scrolling
"""

import math
import random
import time
from typing import Optional, Union, Dict, Any, Tuple, List

from playwright.sync_api import (
    sync_playwright, Playwright, Browser as PlaywrightBrowser,
    BrowserContext, Page, Response,
)

# --------------------------------------------------------------------------- #
# Fingerprint profiles (keep every field consistent with the others!)
# --------------------------------------------------------------------------- #
OS_PROFILES: Dict[str, Dict[str, Any]] = {
    "windows": {
        "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:{v}.0) Gecko/20100101 Firefox/{v}.0",
        "platform": "Win32",
        "screens": [(1920, 1080), (1536, 864), (1366, 768), (2560, 1440)],
        "scale": [1, 1.25, 1.5],
    },
    "mac": {
        "ua": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:{v}.0) Gecko/20100101 Firefox/{v}.0",
        "platform": "MacIntel",
        "screens": [(1440, 900), (1512, 982), (1728, 1117)],
        "scale": [2],
    },
    "linux": {
        "ua": "Mozilla/5.0 (X11; Linux x86_64; rv:{v}.0) Gecko/20100101 Firefox/{v}.0",
        "platform": "Linux x86_64",
        "screens": [(1920, 1080), (1600, 900), (1366, 768)],
        "scale": [1],
    },
}

DEFAULT_FIREFOX_PREFS: Dict[str, Any] = {
    "dom.webdriver.enabled": False,
    "media.peerconnection.ice.default_address_only": True,  # limit WebRTC local IP leak
    "privacy.trackingprotection.enabled": False,
    "datareporting.healthreport.uploadEnabled": False,
    "browser.shell.checkDefaultBrowser": False,
    "network.http.speculative-parallel-limit": 0,
}


class Browser:
    """
    Browser class wrapping Playwright to handle navigation and page retrieval.

    Args:
        browser_name (str): 'chromium', 'firefox', or 'webkit'. Default is 'firefox'.
        headless (bool): Run headless. NOTE: headed (False) is harder to detect;
                         on a server use `xvfb-run python script.py`.
        stealth (bool): Apply fingerprint + anti-automation patches. Default True.
        os_name (str): 'windows', 'mac' or 'linux' - OS to present. Default 'windows'.
        locale (str): e.g. 'en-US'. Should match your proxy/IP country.
        timezone (str): e.g. 'America/New_York'. Should match your proxy/IP country.
        proxy (dict): Playwright proxy dict {"server": ..., "username": ..., "password": ...}.
        seed (int): Optional seed to get the same fingerprint every run (per account/profile).
        **kwargs: Additional launch options passed to Playwright's browser launch.
    """

    def __init__(
        self,
        browser_name: str = "firefox",
        headless: bool = True,
        stealth: bool = True,
        os_name: str = "windows",
        locale: str = "en-US",
        timezone: str = "America/New_York",
        proxy: Optional[Dict[str, str]] = None,
        seed: Optional[int] = None,
        **kwargs: Any
    ):
        self.browser_name: str = browser_name.lower().strip()
        self.headless: bool = headless
        self.stealth: bool = stealth
        self.os_name: str = os_name if os_name in OS_PROFILES else "windows"
        self.locale: str = locale
        self.timezone: str = timezone
        self.proxy = proxy
        self.rng = random.Random(seed)
        self.launch_kwargs: Dict[str, Any] = kwargs

        self.playwright: Optional[Playwright] = None
        self.browser: Optional[PlaywrightBrowser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

        self._mouse_pos: Tuple[float, float] = (0.0, 0.0)
        self.fingerprint: Dict[str, Any] = {}

    # ------------------------------------------------------------------ #
    # Setup
    # ------------------------------------------------------------------ #
    def _get_browser_type(self):
        """Get the appropriate Playwright browser type launcher."""
        if not self.playwright:
            raise RuntimeError("Playwright has not been initialized.")

        name = self.browser_name
        if "chromium" in name or "chrome" in name:
            return self.playwright.chromium
        elif "firefox" in name:
            return self.playwright.firefox
        elif "webkit" in name or "safari" in name:
            return self.playwright.webkit
        else:
            raise ValueError(
                f"Unsupported browser '{self.browser_name}'. Please use 'chromium', 'firefox', or 'webkit'."
            )

    def _build_fingerprint(self) -> Dict[str, Any]:
        """Build a consistent fingerprint; UA version always matches the real engine."""
        prof = OS_PROFILES[self.os_name]
        major = self.browser.version.split(".")[0] if self.browser else "133"
        width, height = self.rng.choice(prof["screens"])
        # Viewport = screen minus browser chrome / taskbar, like a real window
        viewport = {"width": width - self.rng.choice([0, 0, 16]),
                    "height": height - self.rng.choice([85, 100, 120, 140])}
        return {
            "user_agent": prof["ua"].format(v=major),
            "platform": prof["platform"],
            "screen": {"width": width, "height": height},
            "viewport": viewport,
            "device_scale_factor": self.rng.choice(prof["scale"]),
            "hardware_concurrency": self.rng.choice([4, 8, 8, 12, 16]),
            "languages": [self.locale, self.locale.split("-")[0]],
        }

    def _init_script(self) -> str:
        fp = self.fingerprint
        return f"""
        (() => {{
            const def = (obj, prop, value) => {{
                try {{ Object.defineProperty(obj, prop, {{ get: () => value, configurable: true }}); }} catch (e) {{}}
            }};
            const nav = Navigator.prototype;
            def(nav, 'webdriver', false);
            def(nav, 'platform', {fp['platform']!r});
            def(nav, 'hardwareConcurrency', {fp['hardware_concurrency']});
            def(nav, 'languages', Object.freeze({fp['languages']!r}));
            // Remove common automation leftovers
            for (const k of Object.keys(window)) {{
                if (/^(__playwright|__pw_|_playwright|callPhantom|_phantom|__nightmare)/.test(k)) {{
                    try {{ delete window[k]; }} catch (e) {{}}
                }}
            }}
        }})();
        """

    def start(self) -> "Browser":
        """Start Playwright and launch the browser instance if not already running."""
        if self.playwright is None:
            self.playwright = sync_playwright().start()

        if self.browser is None:
            browser_type = self._get_browser_type()
            launch_kwargs = dict(self.launch_kwargs)

            if self.stealth and "firefox" in self.browser_name:
                prefs = dict(DEFAULT_FIREFOX_PREFS)
                prefs.update(launch_kwargs.pop("firefox_user_prefs", {}) or {})
                launch_kwargs["firefox_user_prefs"] = prefs
            if self.proxy:
                launch_kwargs["proxy"] = self.proxy

            self.browser = browser_type.launch(headless=self.headless, **launch_kwargs)

            ctx_opts: Dict[str, Any] = {}
            if self.stealth:
                self.fingerprint = self._build_fingerprint()
                fp = self.fingerprint
                ctx_opts.update(
                    user_agent=fp["user_agent"],
                    viewport=fp["viewport"],
                    screen=fp["screen"],
                    device_scale_factor=fp["device_scale_factor"],
                    locale=self.locale,
                    timezone_id=self.timezone,
                    color_scheme="light",
                    has_touch=False,
                    is_mobile=False,
                    java_script_enabled=True,
                    extra_http_headers={
                        "Accept-Language": f"{self.locale},{self.locale.split('-')[0]};q=0.9",
                    },
                )
            self.context = self.browser.new_context(**ctx_opts)
            if self.stealth:
                self.context.add_init_script(self._init_script())
            self.page = self.context.new_page()

        return self

    # ------------------------------------------------------------------ #
    # Human-like helpers
    # ------------------------------------------------------------------ #
    def sleep(self, low: float = 0.4, high: float = 1.4):
        """Random human-ish pause (log-normal-ish: mostly short, sometimes long)."""
        t = self.rng.uniform(low, high)
        if self.rng.random() < 0.08:
            t += self.rng.uniform(0.8, 2.5)
        time.sleep(t)

    def move_mouse(self, x: float, y: float, steps: Optional[int] = None):
        """Move the mouse along a curved (bezier) path with jitter and variable speed."""
        self._ensure_started()
        x0, y0 = self._mouse_pos
        dist = math.hypot(x - x0, y - y0)
        steps = steps or max(12, min(60, int(dist / 12)))

        # Random control points for a cubic bezier
        c1 = (x0 + (x - x0) * 0.3 + self.rng.uniform(-80, 80),
              y0 + (y - y0) * 0.3 + self.rng.uniform(-80, 80))
        c2 = (x0 + (x - x0) * 0.7 + self.rng.uniform(-60, 60),
              y0 + (y - y0) * 0.7 + self.rng.uniform(-60, 60))

        for i in range(1, steps + 1):
            t = i / steps
            t = t * t * (3 - 2 * t)  # ease in/out
            bx = ((1 - t) ** 3 * x0 + 3 * (1 - t) ** 2 * t * c1[0]
                  + 3 * (1 - t) * t ** 2 * c2[0] + t ** 3 * x)
            by = ((1 - t) ** 3 * y0 + 3 * (1 - t) ** 2 * t * c1[1]
                  + 3 * (1 - t) * t ** 2 * c2[1] + t ** 3 * y)
            self.page.mouse.move(bx + self.rng.uniform(-0.6, 0.6),
                                 by + self.rng.uniform(-0.6, 0.6))
            time.sleep(self.rng.uniform(0.002, 0.012))
        self._mouse_pos = (x, y)

    def click(self, selector: str, **kwargs: Any):
        """Move to a random point inside the element, pause, then click."""
        self._ensure_started()
        el = self.page.locator(selector).first
        el.scroll_into_view_if_needed()
        box = el.bounding_box()
        if not box:
            return el.click(**kwargs)
        x = box["x"] + box["width"] * self.rng.uniform(0.25, 0.75)
        y = box["y"] + box["height"] * self.rng.uniform(0.3, 0.7)
        self.move_mouse(x, y)
        self.sleep(0.08, 0.3)
        self.page.mouse.down()
        time.sleep(self.rng.uniform(0.04, 0.14))
        self.page.mouse.up()

    def type(self, selector: str, text: str, mistakes: bool = True):
        """Type with variable per-key delay and occasional corrected typos."""
        self._ensure_started()
        self.click(selector)
        for ch in text:
            if mistakes and ch.isalpha() and self.rng.random() < 0.02:
                self.page.keyboard.type(self.rng.choice("abcdefghijklmnopqrstuvwxyz"))
                time.sleep(self.rng.uniform(0.1, 0.3))
                self.page.keyboard.press("Backspace")
                time.sleep(self.rng.uniform(0.05, 0.2))
            self.page.keyboard.type(ch)
            time.sleep(self.rng.uniform(0.05, 0.22))
            if ch == " " and self.rng.random() < 0.1:
                time.sleep(self.rng.uniform(0.2, 0.6))

    def scroll(self, total: Optional[int] = None):
        """Scroll down in uneven chunks, occasionally scrolling back up a bit."""
        self._ensure_started()
        total = total or self.rng.randint(600, 2500)
        done = 0
        while done < total:
            chunk = self.rng.randint(80, 320)
            self.page.mouse.wheel(0, chunk)
            done += chunk
            time.sleep(self.rng.uniform(0.05, 0.35))
            if self.rng.random() < 0.1:
                self.page.mouse.wheel(0, -self.rng.randint(40, 150))
                time.sleep(self.rng.uniform(0.2, 0.6))

    def idle_behavior(self):
        """Small random mouse wandering + scroll, like someone reading the page."""
        vp = self.page.viewport_size or {"width": 1280, "height": 720}
        for _ in range(self.rng.randint(1, 3)):
            self.move_mouse(self.rng.uniform(50, vp["width"] - 50),
                            self.rng.uniform(50, vp["height"] - 50))
            self.sleep(0.2, 0.8)
        self.scroll()

    def _ensure_started(self):
        if self.page is None:
            self.start()

    # ------------------------------------------------------------------ #
    # Navigation
    # ------------------------------------------------------------------ #
    def run_url(
        self,
        url: str,
        request_method: str = "GET",
        wait_until_load: bool = False,
        timeout: Optional[float] = None,
        humanize: bool = True,
        **kwargs: Any
    ) -> Union[Response, str, None]:
        """
        Navigate to or request a URL.

        Args:
            url (str): The destination URL.
            request_method (str): HTTP request method. Defaults to 'GET'.
            wait_until_load (bool): If True, waits for load and returns the HTML.
                                   If False, returns the first request response.
            timeout (float, optional): Maximum navigation time in milliseconds.
            humanize (bool): Add a random pause before and light human behavior after
                             navigation (GET + wait_until_load only). Default True.
            **kwargs: Additional parameters passed to page.goto() or page.request.fetch().
        """
        self._ensure_started()

        method = request_method.upper().strip()
        nav_options: Dict[str, Any] = dict(kwargs)
        if timeout is not None:
            nav_options["timeout"] = timeout

        if method == "GET":
            if humanize:
                self.sleep(0.3, 1.2)
            if wait_until_load:
                nav_options["wait_until"] = "load"
                self.page.goto(url, **nav_options)
                if humanize:
                    self.sleep(0.5, 1.5)
                    self.idle_behavior()
                return self.page.content()
            else:
                nav_options.setdefault("wait_until", "commit")
                return self.page.goto(url, **nav_options)
        else:
            fetch_options = dict(kwargs)
            if timeout is not None:
                fetch_options["timeout"] = timeout
            fetch_options["method"] = method

            response = self.page.request.fetch(url, **fetch_options)
            if wait_until_load:
                return response.text()
            return response

    # Alias for convenience and compatibility
    run = run_url
    request = run_url

    def close(self):
        """Close page, context, browser, and stop Playwright."""
        if self.page:
            try:
                self.page.close()
            except Exception:
                pass
            self.page = None

        if self.context:
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None

        if self.browser:
            try:
                self.browser.close()
            except Exception:
                pass
            self.browser = None

        if self.playwright:
            try:
                self.playwright.stop()
            except Exception:
                pass
            self.playwright = None

    def __enter__(self) -> "Browser":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# Provide lowercase alias as requested by user ("class called browser")
browser = Browser

__all__ = ["Browser", "browser"]


if __name__ == "__main__":
    # Example: headed Firefox (run with `xvfb-run python browser.py` on a server)
    with Browser(headless=False, os_name="windows", locale="en-US",
                 timezone="America/New_York") as b:
        html = b.run_url("https://example.com", wait_until_load=True)
        print(b.fingerprint)
        print(len(html))