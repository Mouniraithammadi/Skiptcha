#!/usr/bin/env python3
"""
test_levels.py - checks smart_scraper against every obstacle level.

For each test URL it runs:
  * BASELINE: plain stdlib urllib (python User-Agent, no JS)  -> shows the obstacle is real
  * SMART:    smart_scraper.fetch()                           -> shows whether the browser got through

Usage:
    python test_levels.py                       # synthetic suite (stable test sites)
    python test_levels.py --realworld           # + real protected sites (results vary by IP)
    python test_levels.py --levels 3,7,9        # only some levels
    python test_levels.py --mode chrome         # force one tier
    python test_levels.py --proxy http://user:pass@host:port
    python test_levels.py -v                    # show tier-by-tier logs

Writes report_levels.json. Exit code 0 only if every selected test passed.
Note: sites like scrapingcourse.com / sannysoft change their markup sometimes; if a
test fails, open the saved page in ./test_output/ before blaming the scraper.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Optional

from histo.smart_scraper import Result, fetch, visible_text


@dataclass
class Case:
    level: int
    name: str
    url: str
    check: Callable[[Result], bool]
    opts: dict = field(default_factory=dict)
    note: str = ""
    realworld: bool = False
    mode: Optional[str] = None   # force a tier (fingerprint tests need a real browser)


def has(*needles: str, any_of: bool = False) -> Callable[[Result], bool]:
    def _c(r: Result) -> bool:
        low = r.html.lower()
        hits = [n.lower() in low for n in needles]
        return any(hits) if any_of else all(hits)
    return _c


def count_ge(pattern: str, n: int) -> Callable[[Result], bool]:
    return lambda r: len(re.findall(pattern, r.html)) >= n


def widget_detected(r: Result) -> bool:
    return r.status < 400 and bool(r.captcha_widgets)


def sannysoft(r: Result) -> bool:
    m = re.search(r'id="webdriver-result"[^>]*>([^<]*)', r.html)
    return bool(m and "passed" in m.group(1).lower())


def real_page(name: str, min_text: int = 1500) -> Callable[[Result], bool]:
    """Real-world sites: got a non-blocked page with real content."""
    return lambda r: r.ok and len(visible_text(r.html)) >= min_text and name in r.html.lower()


CASES = [
    # ---- Level 0: nothing -------------------------------------------------
    Case(0, "plain html", "https://example.com", has("Example Domain")),
    Case(0, "static quotes", "https://quotes.toscrape.com/", has("Quotes to Scrape")),
    # ---- Level 1: header / UA checks ---------------------------------------
    Case(1, "UA must look like a browser", "https://httpbin.org/headers",
         lambda r: "mozilla" in r.html.lower() and "python" not in r.html.lower(),
         note="baseline urllib sends 'Python-urllib'"),
    # ---- Level 3: JavaScript rendering -------------------------------------
    Case(3, "js-rendered quotes", "https://quotes.toscrape.com/js/", has("Albert Einstein"),
         note="HTML is empty until JS runs"),
    Case(3, "infinite scroll", "https://quotes.toscrape.com/scroll",
         count_ge(r'class="quote"', 20), {"scroll": True},
         note="needs scrolling to load >10 quotes"),
    Case(3, "delayed content", "https://quotes.toscrape.com/js-delayed/",
         has("Albert Einstein"), {"wait_selector": ".quote"},
         note="quotes appear ~10s after load"),
    Case(3, "js rendering product grid", "https://www.scrapingcourse.com/javascript-rendering",
         has("Hoodie")),
    # ---- Level 5/6/7: captcha widgets (detect, not solve) --------------------
    Case(6, "reCAPTCHA v2 demo loads", "https://www.google.com/recaptcha/api2/demo",
         widget_detected, note="widget detection only; solving needs a solver service"),
    Case(6, "hCaptcha demo loads", "https://accounts.hcaptcha.com/demo",
         widget_detected, note="widget detection only"),
    Case(7, "Turnstile demo loads", "https://nopecha.com/demo/turnstile",
         widget_detected, note="widget detection only"),
    # ---- Level 7/8: fingerprint & bot detection ----------------------------
    Case(7, "sannysoft webdriver test", "https://bot.sannysoft.com", sannysoft,
         mode="chrome", note="JS-rendered results -> must run in a real browser"),
    Case(7, "headless detection", "https://arh.antoinevastel.com/bots/areyouheadless",
         has("You are not Chrome headless"), mode="chrome",
         note="needs a browser; site often returns 502 when its server is down"),
    Case(8, "TLS/HTTP2 fingerprint", "https://tls.peet.ws/api/all",
         lambda r: '"ja3"' in r.html and "headlesschrome" not in r.html.lower(),
         note="JA3 must be present and not HeadlessChrome"),
    # ---- Level 9: enterprise anti-bot --------------------------------------
    Case(9, "Cloudflare challenge", "https://www.scrapingcourse.com/cloudflare-challenge",
         has("bypassed")),
    Case(9, "Anti-bot challenge", "https://www.scrapingcourse.com/antibot-challenge",
         has("bypassed")),
    Case(9, "Cloudflare (nowsecure)", "https://nowsecure.nl", has("nowsecure")),
    # ---- Real-world protected sites (opt-in, IP-dependent) -------------------
    Case(9, "DataDome: leboncoin", "https://www.leboncoin.fr/", real_page("leboncoin"), realworld=True),
    Case(9, "PerimeterX: zillow", "https://www.zillow.com/", real_page("zillow"), realworld=True),
    Case(9, "Kasada: realestate.com.au", "https://www.realestate.com.au/", real_page("realestate"), realworld=True),
    Case(9, "DataDome: g2", "https://www.g2.com/", real_page("g2"), realworld=True),
    Case(9, "Cloudflare: indeed", "https://www.indeed.com/", real_page("indeed"), realworld=True),
    Case(9, "Akamai: nike", "https://www.nike.com/", real_page("nike"), realworld=True),
]


def baseline(case: Case) -> tuple[bool, str]:
    """What a naive script gets: urllib, default UA, no JS."""
    try:
        req = urllib.request.Request(case.url)  # default 'Python-urllib/x.y' UA
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", "replace")
            r = Result(url=case.url, status=resp.status, html=body)
            from smart_scraper import detect_widgets
            r.captcha_widgets = detect_widgets(body)
            return case.check(r), f"HTTP {resp.status}"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e)[:50]}"


async def run(args) -> int:
    levels = {int(x) for x in args.levels.split(",")} if args.levels else None
    cases = [c for c in CASES
             if (args.realworld or not c.realworld) and (levels is None or c.level in levels)]
    if args.name:
        cases = [c for c in cases if args.name.lower() in c.name.lower()]
    os.makedirs("test_output", exist_ok=True)

    rows = []
    print(f"\nRunning {len(cases)} tests (mode={args.mode}) ...\n")
    for i, c in enumerate(cases, 1):
        print(f"[{i}/{len(cases)}] L{c.level} {c.name} ...", end=" ", flush=True)
        base_ok, base_info = (None, "skipped") if args.no_baseline else baseline(c)

        t = time.monotonic()
        res = await fetch(c.url, mode=c.mode or args.mode, proxies=args.proxy, verbose=args.verbose,
                          headless=args.headless or None, **c.opts)
        passed = bool(c.check(res)) and res.status < 400
        dt = time.monotonic() - t

        slug = re.sub(r"\W+", "_", c.name.lower())
        with open(f"test_output/L{c.level}_{slug}.html", "w", encoding="utf-8") as f:
            f.write(res.html)

        verdict = "PASS" if passed else "FAIL"
        print(f"{verdict}  (tier={res.tier or '-'}, {dt:.1f}s, baseline={'ok' if base_ok else base_info})")
        rows.append({
            "level": c.level, "name": c.name, "url": c.url, "passed": passed,
            "tier": res.tier, "status": res.status, "block_reason": res.block_reason,
            "seconds": round(dt, 1), "baseline_passed": base_ok, "baseline_info": base_info,
            "widgets": res.captcha_widgets, "attempts": res.attempts, "note": c.note,
        })

    # ---- summary ------------------------------------------------------------
    print("\n" + "=" * 86)
    print(f"{'LVL':<4}{'TEST':<34}{'BASELINE':<10}{'SMART':<8}{'TIER':<11}{'TIME':<7}")
    print("-" * 86)
    for r in rows:
        b = "-" if r["baseline_passed"] is None else ("pass" if r["baseline_passed"] else "FAIL")
        print(f"{r['level']:<4}{r['name'][:33]:<34}{b:<10}{'PASS' if r['passed'] else 'FAIL':<8}"
              f"{(r['tier'] or '-'):<11}{r['seconds']:<7}")
    print("=" * 86)
    total = len(rows)
    ok = sum(r["passed"] for r in rows)
    base_ok = sum(1 for r in rows if r["baseline_passed"])
    print(f"smart_scraper: {ok}/{total} passed ({100 * ok / max(total, 1):.0f}%)"
          f"   |   naive urllib: {base_ok}/{total}")
    by_level: dict[int, list[bool]] = {}
    for r in rows:
        by_level.setdefault(r["level"], []).append(r["passed"])
    print("per level: " + "  ".join(f"L{lv}: {sum(v)}/{len(v)}" for lv, v in sorted(by_level.items())))
    failed = [r for r in rows if not r["passed"]]
    for r in failed:
        print(f"  x L{r['level']} {r['name']}: block={r['block_reason']} status={r['status']} "
              f"-> {r['attempts'][-1] if r['attempts'] else 'no attempts'}")
    with open("report_levels.json", "w") as f:
        json.dump(rows, f, indent=2)
    print("\nreport: report_levels.json | saved pages: ./test_output/")
    return 0 if not failed else 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="auto", choices=["auto", "http", "chrome", "firefox", "unblocker"])
    ap.add_argument("--levels", help="comma list, e.g. 3,7,9")
    ap.add_argument("--name", help="only tests whose name contains this text")
    ap.add_argument("--realworld", action="store_true", help="include real protected sites")
    ap.add_argument("--proxy", action="append", default=[])
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--no-baseline", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == "__main__":
    main()