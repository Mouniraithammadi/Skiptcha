# Skiptcha

*Skip the blocks. Get clean JSON.*

A high-performance developer platform and anti-bot bypass API for reliable web page fetching and structured data extraction.

- **Skiptcha Fetch**: The leveled URL-to-HTML engine. Automatically climbs from fast HTTP impersonation to stealth Chrome and Camoufox Firefox, evading Cloudflare, DataDome, PerimeterX, Akamai, and Kasada.
- **Skiptcha Extract**: Integrated HTML-to-JSON structural parser. Filter with CSS selectors or convert raw DOM hierarchies directly into clean JSON objects.
- **Auto-Detection Engine**: Automatically probes target URLs (`/v1/detect`) to find the cheapest, fastest working tier without wasting browser resources.
- **Interactive Documentation**: Built-in developer portal and reference app powered by Flask (`front_app.py`).

---

## 1. Project Progress & Status

| Phase | Milestone | Status | Details |
|---|---|---|---|
| **Phase 1** | **Core Fetch Engine & API** | **Completed** | 4-tier engine (`curl_cffi`, `patchright`, `camoufox`, unblocker), FastAPI service, auto-ladder climbing, SSRF protection, cookie retention, concurrency semaphores. |
| **Phase 2** | **Extract & Structured JSON** | **In Progress (Core Ready)** | CSS selector extraction & HTML-to-JSON structural parser (`htmlJson.py`) integrated into `/v1/scrape`. Schema-based LLM extraction and recipe caching planned next. |
| **Phase 3** | **Productization & Multi-Tenant** | **Up Next** | Multi-tenant API keys, Redis queue & token bucket metering, PostgreSQL storage, public gateway separation on Hetzner VPS. |
| **Phase 4** | **Monetization & Billing** | **Planned** | Merchant of record integration (Polar / Lemon Squeezy / Paddle with Morocco payout support), usage tier enforcement, webhooks. |
| **Phase 5** | **Scale & Growth** | **Planned** | Distributed worker clusters, residential proxy pool rotation, change-alert engine (Telegram / Webhooks). |

---

## 2. System Architecture

```
                    ┌───────────────────────────────────────────┐
                    │               Client Request              │
                    └─────────────────────┬─────────────────────┘
                                          │
                  ┌───────────────────────▼────────────────────────┐
                  │   Skiptcha API (FastAPI) [app.py :5000]        │
                  │   • Bearer / X-API-Key / ?token Auth           │
                  │   • Concurrency Semaphores (Browsers / HTTP)   │
                  │   • SSRF Protection (Block internal IPs)       │
                  └───────┬───────────────────────────────┬────────┘
                          │                               │
        /v1/detect        │                               │  /v1/scrape
   (Auto-detect cheapest) │                               │  (Target level or auto)
                          ▼                               ▼
       ┌─────────────────────────────────────────────────────────────┐
       │             Smart Scraper Engine [smartScraper.py]          │
       ├─────────────────────────────────────────────────────────────┤
       │ Level 1: HTTP (curl_cffi Chrome TLS/HTTP2 Impersonation)    │
       │ Level 2: Chrome (Patchright Stealth, JS, Waits, Scrolling)   │
       │ Level 3: Firefox (Camoufox Anti-Detect Browser Engine)      │
       │ Level 4: Unblocker Fallback (ZenRows Managed API)           │
       └──────────────────────────────┬──────────────────────────────┘
                                      │
                                      ▼
       ┌─────────────────────────────────────────────────────────────┐
       │             HTML-to-JSON Parser [htmlJson.py]               │
       │ • CSS Selector extraction • Tag-attribute tree generation   │
       │ • Standalone endpoint: POST /v1/html2json                   │
       │ • Base64 input (html_b64) & auto quote sanitization        │
       └──────────────────────────────┬──────────────────────────────┘
                                      │
                                      ▼
                        Clean HTML or Structured JSON
```

### Supporting Components

- **Documentation Portal (`front_app.py`)**: Multi-page Flask app on port `8080` providing interactive guides, cURL generators, endpoint specs, and error references.
- **Central Configuration (`config.yaml` & `config_loader.py`)**: Unified configuration loader with environment variable overrides for ports, hosts, tokens, and pool sizes.
- **Test Harness (`histo/testSmart.py`)**: 17+ benchmark tests across challenge levels (L0 to L9) against real-world anti-bot targets.

---

## 3. The 4-Tier Scraping Ladder

Skiptcha uses an escalating ladder to keep latency and compute costs low by defaulting to the fastest tier that can successfully load the target:

| Level | Name | Technology | Best Used For | Speed |
|:---:|---|---|---|:---:|
| **1** | `http` | `curl_cffi` (Chrome TLS & HTTP/2 JA3/JA4 spoofing) | Static pages, server-rendered sites, APIs, simple UA checks | ~0.2s - 0.8s |
| **2** | `chrome` | Real Chrome via `patchright` (stealth driver) | Client-side JS rendering, infinite scroll, Cloudflare Turnstile, reCAPTCHA v2 | ~2s - 6s |
| **3** | `firefox` | `camoufox` (custom C++ fingerprint-injected Firefox) | Advanced heuristics, WebDriver-fingerprint checks, hardened targets | ~3s - 8s |
| **4** | `unblocker` | ZenRows managed API (requires `ZENROWS_API_KEY`) | Aggressive enterprise anti-bot (Akamai, DataDome, PerimeterX, Kasada) | Variable |

### Automatic Detection (`/v1/detect`)
Pass any URL to `/v1/detect`. Skiptcha tests the URL starting from Level 1, automatically checks for anti-bot signatures and empty JS skeletons, and returns the lowest working level and response time.

---

## 4. API Reference

Base URL: `http://localhost:5000` (configurable via `config.yaml`)  
Auth: `Authorization: Bearer <token>`, `X-API-Key: <token>`, or `?token=<token>`

### Core Endpoints

#### 1. System Health
```http
GET /health
```
Returns system status, active browser slots, and active HTTP connections.

#### 2. Available Levels
```http
GET /v1/levels
```
Lists active scraping levels installed and available in the current environment.

#### 3. Detect Working Level
```http
POST /v1/detect
Content-Type: application/json

{
  "url": "https://quotes.toscrape.com/js/",
  "wait_selector": "div.quote",
  "timeout": 45
}
```
**Response:**
```json
{
  "success": true,
  "level": 2,
  "level_name": "chrome",
  "status": 200,
  "elapsed_seconds": 3.82,
  "ladder_steps": [
    "http: needs_js (empty shell)",
    "chrome: success"
  ]
}
```

#### 4. Scrape & Extract (POST)
```http
POST /v1/scrape
Content-Type: application/json

{
  "url": "https://quotes.toscrape.com/js/",
  "level": 2,
  "escalate": true,
  "selector": ".quote",
  "html2json": true,
  "keep_attrs": true,
  "text": true,
  "scroll": false,
  "sleep": 1,
  "timeout": 60,
  "return_cookies": true
}
```
**Key Request Fields:**
- `url` (str, required): The target URL to fetch.
- `level` (int, 1-4, optional): Specific tier. If omitted, runs auto-detect ladder first.
- `escalate` (bool, default `true`): If the selected level is blocked, automatically try higher levels.
- `selector` (str, optional): CSS selector to filter returned content. When present, returns an `elements` array and `matches` count.
- `html2json` (bool, default `false`): Convert matched HTML into structured JSON format in `data`.
- `keep_attrs` (bool, default `true`): Include HTML tag attributes in JSON output.
- `text` (bool, default `false`): Return clean, human-visible text in `text`.
- `scroll` (bool, default `false`): Automatically scroll down to trigger lazy-loaded / infinite content.
- `max_scrolls` (int, default `30`): Maximum scroll increments.
- `sleep` (float, default `0`): Extra seconds to wait after page load.
- `wait_selector` (str, optional): Wait until a CSS selector appears in the DOM.
- `wait_text` (str, optional): Wait until specific text is present in the body.
- `cookies` (str | dict | list, optional): Custom session cookies to inject.
- `return_cookies` (bool, default `false`): Return cookies captured at the end of the session.
- `proxy` (str, optional): Custom upstream proxy (`http://user:pass@host:port`).
- `timeout` (int, default `300`): Navigation timeout in seconds (supports long tasks).

**Response Fields:**
- `success` (bool): `true` on successful fetch.
- `elements` (list of str): **List of all matched HTML element strings** (e.g. `[item]` if 1 match, `[item1, item2, ...]` if many).
- `matches` (int): Number of elements matched by `selector`.
- `data` (list | dict): Converted JSON tree when `html2json: true`.
- `html` (str): Raw page or matched HTML.
- `text` (str): Clean text content when `text: true`.

#### 5. Scrape (GET)
Convenient URL-query endpoint for quick scripts and cURL:
```http
GET /v1/scrape?url=https://example.com&level=1&html2json=true&token=YOUR_TOKEN
```

#### 6. Standalone HTML-to-JSON Converter (POST)
```http
POST /v1/html2json
Content-Type: application/json

{
  "html": "<div class=\"user\"><h2>Mounir</h2><a href=\"/profile\">Profile</a></div>",
  "keep_attrs": true
}
```
**Handling Quotes & Complex HTML:**
- **Base64 (`html_b64`)**: Pass Base64-encoded HTML to avoid escaping quotes (`"`), newlines, or backslashes entirely:
  ```json
  {
    "html_b64": "PGRpdiBjbGFzcz0idXNlciI+PGgyPk1vdW5pcjwvaDI+PC9kaXY+",
    "keep_attrs": true
  }
  ```
- **Automatic Escape Cleaning (`clean_escapes: true`)**: Enabled by default to sanitize extraneous backslashes (`\"` → `"`) caused by JSON double-escaping.
- **Selective Conversion (`selector`)**: Pass a CSS selector to convert only matching elements into a JSON array in `data`.

---

## 5. HTML-to-JSON Extraction (`htmlJson.py`)

Skiptcha features a clean DOM-to-JSON converter that turns HTML markup into predictable nested dictionaries:

```html
<div class="user">
  <h2>Mounir</h2>
  <p>Developer</p>
</div>
```
Transforms to:
```json
{
  "div": [
    {"h2": "Mounir"},
    {"p": "Developer"}
  ],
  "class": "user"
}
```
- Tag name is always the first key.
- Element attributes become sibling keys (or `@name` if colliding with the tag name).
- Non-content tags (`<script>`, `<style>`, `<noscript>`) are stripped automatically.
- Accessible via parameter `html2json: true` in `/v1/scrape` or via the dedicated endpoint `/v1/html2json`.

---

## 6. Configuration

All settings are managed via [`config.yaml`](file:///c:/Users/hp/Desktop/project_py/Skiptcha/config.yaml) and can be overridden via environment variables:

```yaml
api:
  host: "0.0.0.0"
  port: 5000
  domain: "localhost"
  token: "YOUR_SECURE_TOKEN"
  max_browsers: 2          # Max parallel Chrome/Firefox browser contexts
  max_http: 20             # Max parallel Level 1 HTTP requests
  queue_timeout: 120       # Queue wait timeout before returning 503 Server Busy
  allow_private_urls: false # SSRF block for 127.0.0.1, 10.0.0.0/8, 192.168.0.0/16

frontend:
  host: "0.0.0.0"
  port: 8080
  domain: "localhost"
```

### Environment Variable Overrides
- `API_TOKEN`: Overrides authentication token.
- `PORT` or `API_PORT`: API server port.
- `FRONT_PORT`: Documentation UI port.
- `ZENROWS_API_KEY`: Activates Level 4 unblocker fallback.
- `PROXIES`: Comma-separated default proxy pool.
- `ALLOW_PRIVATE_URLS`: Set to `1` to allow internal addresses during local development.

---

## 7. Quickstart

### 1. Installation
Clone the repository and install dependencies in a virtual environment:
```bash
git clone https://github.com/your-repo/skiptcha.git
cd Skiptcha

python -m venv venv
# Windows:
venv\Scripts\activate
# Linux/macOS:
source venv/bin/activate

pip install -r requirements.txt
patchright install chromium
camoufox fetch
```

### 2. Start the API Server
```bash
python app.py
```
API runs on `http://localhost:5000` (FastAPI Swagger docs available at `http://localhost:5000/docs`).

### 3. Start the Interactive Documentation Portal
In a separate terminal:
```bash
python front_app.py
```
Docs portal runs on `http://localhost:8080`.

---

## 8. CLI Usage

The scraper core can be used directly from the command line:

```bash
# Basic fetch with verbose logging
python smartScraper.py https://example.com -v

# Target specific level with CSS extraction to JSON
python smartScraper.py https://quotes.toscrape.com/js/ --level 2 --selector ".quote" --html2json

# Run with custom cookies and post-load sleep
python smartScraper.py https://httpbin.org/cookies --cookies "session=abc123" --sleep 2
```

---

## 9. Testing & Anti-Bot Validation

A benchmark test suite is located in `histo/testSmart.py` covering tests against live challenge pages:

```bash
python histo/testSmart.py
```
Tests validate bypass capabilities against:
- Static HTML (L0)
- Browser User-Agent verification (L1)
- Client-side JS rendering, delayed loading, and infinite scroll (L3)
- Turnstile, hCaptcha, and reCAPTCHA challenge loading (L6-L7)
- TLS / HTTP2 fingerprinting (L8)
- Enterprise anti-bot challenges: Cloudflare, DataDome, PerimeterX, Akamai, Kasada (L9)

---

## 10. Roadmap & Upcoming Steps

- [x] **Phase 1: Fetch Engine**
  - [x] Level 1 (`curl_cffi` TLS/HTTP2 impersonation)
  - [x] Level 2 (`patchright` stealth Chrome)
  - [x] Level 3 (`camoufox` stealth Firefox)
  - [x] Level 4 (`ZenRows` fallback)
  - [x] `/v1/detect` smart ladder climbing
  - [x] Semaphore concurrency limits & queue management
  - [x] Centralized configuration (`config.yaml`)
  - [x] Interactive Flask documentation UI
- [ ] **Phase 2: Extraction & Schemas**
  - [x] CSS Selector filtering
  - [x] HTML-to-JSON DOM transformer
  - [ ] Schema-based LLM extraction mode (OpenAI / Gemini structured outputs)
  - [ ] Per-domain recipe caching (reuse extraction rules without calling LLMs)
- [ ] **Phase 3: Multi-Tenant Platform**
  - [ ] Redis token bucket rate limiting & job queues
  - [ ] PostgreSQL user accounts & API key management
  - [ ] Credit metering & plan enforcement
  - [ ] Public gateway reverse proxy deployment on Hetzner
- [ ] **Phase 4: Billing & Growth**
  - [ ] Payment gateway integration supporting Morocco payouts (Polar / Lemon Squeezy / Paddle)
  - [ ] Webhook notifications & asynchronous batch jobs (`POST /v1/jobs`)
