"""
scrape_linkedin.py - Scrape LinkedIn content search results using Skiptcha API with scroll mode and CSS selector extraction.

Target URL:
https://www.linkedin.com/search/results/content/?keywords=offer%20stage%20&origin=CLUSTER_EXPANSION
"""

import os
import sys
import json
import requests
from pathlib import Path

# Load credentials and configuration from config_loader if available
try:
    import config_loader
    DEFAULT_API_BASE = config_loader.API_BASE
    DEFAULT_TOKEN = config_loader.API_TOKEN
except ImportError:
    DEFAULT_API_BASE = os.getenv("API_BASE", "http://localhost:5000")
    DEFAULT_TOKEN = os.getenv("API_TOKEN", "sk_skiptcha_static_token_change_me")

# Target selector requested
SELECTOR = (
    "#expandedAvcIlSz_dt5GbQVkkzw19_aZAfziSzeUowC4OkzdBtMFeedType_FLAGSHIP_SEARCH "
    "> div > div.cfsayq.cfskdg > div > a > div > div > div "
    "> div.cfsayy.cfsg2u.cfsh9k.cfsh8x.cfsh9a.cfsg6m.cfskdg "
    "> div.cfsayy.cfsg2u.cfsh9k.cfsh8u.cfsh9a.cfsg6e.cfskdg > a"
)


def scrape_linkedin_search(
    target_url: str = "https://www.linkedin.com/search/results/content/?keywords=offer%20stage%20&origin=CLUSTER_EXPANSION",
    selector: str = SELECTOR,
    api_base: str = DEFAULT_API_BASE,
    api_token: str = DEFAULT_TOKEN,
    max_scrolls: int = 15,
    linkedin_cookie: str = None,
    save_html_path: str = "linkedin_results.html",
    timeout: int = 300,
) -> dict:
    """
    Sends a scraping request to the Skiptcha /v1/scrape API using scroll mode
    and extracts elements matching the given CSS selector.

    Args:
        target_url: The URL of the LinkedIn search page.
        selector: CSS selector to extract from the page.
        api_base: Base URL for Skiptcha API (e.g. http://localhost:5000).
        api_token: Bearer token for authentication.
        max_scrolls: Number of scroll passes to trigger infinite loading.
        linkedin_cookie: Optional session cookie string or dictionary (e.g. 'li_at=...').
        save_html_path: Path to write the matched HTML output to.
        timeout: HTTP request timeout in seconds.

    Returns:
        The JSON response dictionary returned by Skiptcha API.
    """
    endpoint = f"{api_base.rstrip('/')}/v1/scrape"

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    payload = {
        "url": target_url,
        "selector": selector,      # Extract only elements matching this CSS selector
        "wait_selector": selector, # Browser waits until the selector appears in the DOM
        "text": True,              # Return visible text of the matched element(s)
        "scroll": True,            # Enables infinite scroll
        "max_scrolls": max_scrolls,# Number of scroll iterations
        "level": 2,                # Level 2 = Chrome browser (supports scrolling)
        "escalate": True,          # Escalate to higher level if blocked
        "timeout": timeout,
        "return_cookies": True,
    }

    # If LinkedIn session cookie is provided, pass it along
    cookie_value = linkedin_cookie or os.getenv("LINKEDIN_COOKIE")
    if cookie_value:
        payload["cookies"] = cookie_value

    print(f"[*] Sending scrape request to: {endpoint}")
    print(f"[*] Target URL : {target_url}")
    print(f"[*] Selector   : {selector}")
    print(f"[*] Scroll mode: True (max_scrolls={max_scrolls})")

    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=timeout + 30)
    except requests.exceptions.ConnectionError:
        print(f"[!] Error: Unable to connect to Skiptcha API at {api_base}. Ensure the server is running.")
        return {}
    except requests.exceptions.Timeout:
        print("[!] Error: Request to Skiptcha API timed out.")
        return {}

    try:
        result = response.json()
    except json.JSONDecodeError:
        print(f"[!] Invalid JSON returned by API (Status {response.status_code}):\n{response.text[:300]}")
        return {}

    if response.status_code == 200 and result.get("success"):
        print("\n[+] Scraping successful!")
        print(f"    - Execution level : {result.get('level')} ({result.get('level_name')})")
        print(f"    - Matches count   : {result.get('matches')}")
        print(f"    - Elapsed time    : {result.get('elapsed_ms')} ms")

        matched_text = result.get("text", "")
        if matched_text:
            print(f"    - Extracted text  : {matched_text.strip()[:200]}...")

        matched_html = result.get("html", "")
        if save_html_path and matched_html:
            output_file = Path(save_html_path)
            output_file.write_text(matched_html, encoding="utf-8")
            print(f"[+] Saved matched HTML to: {output_file.resolve()}")

    else:
        err_info = result.get("error", {})
        print(f"\n[-] Scraping failed (HTTP {response.status_code})")
        print(f"    - Error code   : {err_info.get('code')}")
        print(f"    - Error message: {err_info.get('message')}")
        if result.get("block_reason"):
            print(f"    - Block reason : {result.get('block_reason')}")

    return result


if __name__ == "__main__":
    TARGET_URL = (
        "https://www.linkedin.com/search/results/content/"
        "?keywords=offer%20stage%20&origin=CLUSTER_EXPANSION"
    )

    # Optional: pass your 'li_at' cookie if LinkedIn redirects to login
    LINKEDIN_COOKIE = os.getenv("LINKEDIN_COOKIE", None)

    scrape_linkedin_search(
        target_url=TARGET_URL,
        selector=SELECTOR,
        max_scrolls=15,
        linkedin_cookie=LINKEDIN_COOKIE,
        save_html_path="linkedin_results.html",
    )
