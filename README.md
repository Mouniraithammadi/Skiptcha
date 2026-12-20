# Skiptcha

*Skip the blocks. Get clean JSON.*

**Skiptcha** is a self-hosted web scraping and HTML-to-JSON extraction platform built to turn messy, modern web pages into clean, structured, **ML-ready data** — deployed across a two-tier public/private cloud architecture on AWS EC2.

Built by **Mounir**, **Aymane**, **Abderrahman**, and **Charaf Eddine**.

---

## Check the data path

Start with `GET /health` to confirm the API is responding. For a first conversion, use a local HTML fragment such as `<h2>Agadir</h2>` and inspect the resulting `h2` field. This isolates conversion from page loading.

| Question | Where to look |
| --- | --- |
| How are requests validated and routed? | [app.py](app.py) |
| How is the web interface served? | [front_app.py](front_app.py) |
| How are HTML elements represented in JSON? | [htmlJson.py](htmlJson.py) |

## 1. Problem Statement & Solution

### The Problem
When building datasets for **ML training, fine-tuning, NLP, or RAG pipelines**, raw web collection quickly hits three walls:
1. **Modern defenses & JS-heavy sites:** Standard HTTP clients (`curl`, `requests`) get blocked by TLS/HTTP2 fingerprinting or return empty JavaScript shells.
2. **Compute waste:** Running full headless browsers for every single URL is slow, RAM-heavy, and expensive.
3. **Noisy HTML:** Raw DOM responses require repetitive, brittle cleanup before they can be fed into downstream data or AI pipelines.

### Our Solution
**Skiptcha** unifies reliable page fetching and structured data extraction into one API platform:
- **4-Tier Escalating Fetch Engine (`smartScraper.py`):** Starts fast with Chrome TLS/HTTP2 impersonation (`curl_cffi`) and escalates only when needed to stealth Chrome (`patchright`), anti-detect Firefox (`camoufox`), or a managed unblocker fallback (ZenRows).
- **Auto-Detection (`/v1/detect`):** Probes a target URL once to find the cheapest, fastest working tier without wasting browser resources on static pages.
- **Clean HTML → JSON & Text (`htmlJson.py`):** Filters DOM trees with CSS selectors (`soupsieve`), strips boilerplate tags (`script`, `style`, `noscript`, `template`), and returns predictable JSON structures and clean text (`/v1/scrape`, `/v1/html2json`).
- **Visual & XHR Debugging:** Captures full-page screenshots, cookies, and background XHR traffic for modern SPAs and infinite-scroll pages.
- **Interactive Portal & Playground (`front_app.py`):** A dark-mode Flask documentation site and live API playground to test endpoints, inspect formatted responses, and generate cURL / Python / JavaScript snippets.

---

## 2. Project Architecture

### A. 4-Tier Escalating Data Pipeline

```mermaid
flowchart LR
    Req["POST /v1/scrape or /v1/detect"] --> L1["Tier 1: curl_cffi (Fast TLS/HTTP2 Impersonation)"]
    L1 -->|"Success"| Parse
    L1 -->|"Needs JS / Blocked"| L2["Tier 2: Patchright (Stealth Chrome)"]
    L2 -->|"Success"| Parse
    L2 -->|"Challenge / Loop"| L3["Tier 3: Camoufox (Anti-Detect Firefox)"]
    L3 -->|"Success"| Parse
    L3 -->|"Still Blocked"| L4["Tier 4: Managed Unblocker Fallback"]
    L4 --> Parse

    subgraph Parse["Data Cleaning & Structuring (htmlJson.py)"]
        direction TB
        CSS["CSS Selector Filter (soupsieve)"]
        Strip["Strip script / style / noscript / template"]
        Out["Output: Clean Text + Structured JSON Trees"]
        CSS --> Strip --> Out
    end

    Out --> ML["ML Training / Fine-Tuning / RAG / Pipelines"]
```

### B. End-to-End Cloud Architecture (AWS EC2 Split Two-Tier)

Only **Machine 1 (Public Gateway)** is exposed to clients. All external API requests enter through Nginx on `/api/*` and are forwarded to **Machine 2 (Private API & Scraper Engine)** on port `5000`.

```mermaid
flowchart TB
    User["Clients / ML Pipelines / Browsers"]

    subgraph PublicTier["Machine 1: Public Gateway (AWS EC2 t7i - 4 GiB / 20 GiB)"]
        direction TB
        PubSG["Public Security Group (Inbound: 80 / 443)"]
        Nginx["Nginx Reverse Proxy (:80)"]
        Flask["Flask Portal & Playground (front_app.py :8080)"]
        PubSG --> Nginx
        Nginx -->|"/ (Docs & UI)"| Flask
    end

    subgraph PrivateTier["Machine 2: Private API & Scraper Engine (AWS EC2 t7i - 4 GiB / 20 GiB)"]
        direction TB
        PrivSG["Private Security Group (Port 5000 ONLY from Machine 1)"]
        API["FastAPI Server (app.py :5000) — Auth, SSRF Guard, Semaphores"]
        Engine["4-Tier Scraper Engine (smartScraper.py)"]
        Parser["HTML-to-JSON Parser (htmlJson.py)"]
        PrivSG --> API
        API --> Engine
        Engine --> Parser
    end

    Web["Target Websites / SPAs"]

    User -->|"HTTP / HTTPS"| PubSG
    Nginx -->|"/api/*"| PrivSG
    Engine -->|"Outbound 80 / 443"| Web
    Parser -->|"Clean JSON / Text / Screenshots / XHR"| API
```

### Layer-by-Layer Summary

| Layer | Component | Responsibilities |
|---|---|---|
| **1. Gateway & UI** | Nginx + Flask (`front_app.py`) | Sole public entry point. Serves docs, authenticated Playground, and reverse-proxies `/api/*` to the private backend. No browsers run here. |
| **2. API & Guardrails** | FastAPI (`app.py`) | Enforces token authentication, SSRF target validation, concurrency semaphores (`max_browsers`, `max_http`, `queue_timeout`), and REST routes. |
| **3. Escalating Fetch** | `smartScraper.py` | Runs the lowest working tier (`curl_cffi` → `patchright` → `camoufox` → ZenRows fallback) with retry/scroll/wait controls. |
| **4. ML Data Structuring** | `htmlJson.py` | Validates CSS selectors, removes noisy tags, and converts HTML markup into clean text and predictable JSON trees. |

---

## 3. Deployment Model & Infrastructure

| Dimension | Model | Description |
|---|---|---|
| **Cloud Deployment Model** | **Public Cloud (Split Two-Tier)** | Hosted on AWS EC2 (`us-east-1`) using two dedicated instances separating the **public frontend/gateway** from the **private API/scraping backend**. |
| **Cloud Service Model** | **IaaS (Infrastructure as a Service)** | Provisioned on AWS EC2 where the team manages the OS, Nginx reverse proxy, Python runtimes, FastAPI/Flask services, and headless browsers. |

### Machine Specifications

| Role | Machine Type | RAM | Storage | Stack |
|---|---|---|---|---|
| **Machine 1 — Public Frontend & Gateway** | `t7i` | `4 GiB` | `20 GiB` | Nginx (`:80`), Flask (`front_app.py` on `:8080`) |
| **Machine 2 — Private API & Scraper Engine** | `t7i` | `4 GiB` | `20 GiB` | FastAPI (`app.py` on `:5000`), `smartScraper.py`, `htmlJson.py`, Chrome & Camoufox |

### Security Groups Configuration

1. **Public Security Group (Machine 1 — `<frontend-public-ip>`):**
   - **Inbound:** HTTP (`80`) and HTTPS (`443`) from `0.0.0.0/0` (plus SSH `22` restricted to admin).
   - **Outbound:** Forwards `/api/*` requests to `<private-api-ip>:5000`.
2. **Private Security Group (Machine 2 — `<private-api-ip>`, `<private-sg-id>`):**
   - **Inbound:** Allows **TCP port `5000` ONLY from Machine 1 (`<frontend-public-ip>/32`)**. Direct public traffic is blocked.
   - **Outbound:** Allows outbound `80` / `443` / DNS so the scraping engine and browsers can fetch target websites.

---

## 4. API Endpoints & Quick Start

**Authentication:** Send your API token via any of:
- `Authorization: Bearer <your-api-token>`
- `X-API-Key: <your-api-token>`
- `?token=<your-api-token>`

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | System health and active browser/HTTP concurrency slots |
| `GET` | `/v1/levels` | Available scraping tiers in the current environment |
| `POST` | `/v1/detect` | Auto-detect the lowest working tier for a target URL |
| `POST` / `GET` | `/v1/scrape` | Fetch HTML/text/cookies/screenshots/XHR and optionally extract structured JSON |
| `POST` | `/v1/html2json` | Convert raw or Base64 (`html_b64`) HTML into structured JSON |

### Example Request

```bash
curl -X POST "http://<your-domain>/api/v1/scrape" \
  -H "Authorization: Bearer <your-api-token>" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://quotes.toscrape.com/",
    "selector": ".quote",
    "html2json": true,
    "text": true
  }'
```

<details>
<summary><strong>Configuration &amp; Running Locally</strong></summary>

1. Configure `config.yaml` (or set matching environment variables `DOMAIN`, `API_PREFIX`, `API_TOKEN`, `SECRET_KEY`, `AUTH_EMAIL`, `AUTH_PASSWORD`, `ZENROWS_API_KEY`):
   - `domain: "http://<your-domain>"`
   - `api_prefix: "/api"`
   - Never commit real tokens, passwords, or session secrets to a public repository.
2. Start the backend API:
   ```bash
   python app.py        # listens on 0.0.0.0:5000 (docs at /docs)
   ```
3. Start the frontend portal & playground:
   ```bash
   python front_app.py  # listens on 0.0.0.0:8080 (proxied by Nginx on :80)
   ```
4. Nginx routing (`/etc/nginx/sites-available/skiptcha`):
   - `/` → `http://127.0.0.1:8080`
   - `/api/` → `http://<private-api-ip>:5000/`

</details>

---

## 5. Screenshots

Add your captured screenshots to `docs/screenshots/` and uncomment the table below to display them on GitHub:

<!--
| Interactive Playground (`/v1/scrape`) | Auto-Detection (`/v1/detect`) |
|---|---|
| ![Playground Scrape](docs/screenshots/playground-scrape.png) | ![Playground Detect](docs/screenshots/playground-detect.png) |

| HTML → JSON Extraction (`/v1/html2json`) | Scraping Levels (`/levels`) |
|---|---|
| ![HTML to JSON](docs/screenshots/html2json.png) | ![Scraping Levels](docs/screenshots/levels.png) |
-->

---

## 6. Future Enhancements

- **Load Balancing (AWS ALB / NLB):** Add TLS termination, health checks, high availability, and horizontal auto-scaling across multiple frontend and API worker instances.
- **Serverless Microservices (AWS Lambda):** Offload stateless tasks such as `/v1/html2json` parsing, Tier-1 fast HTTP (`curl_cffi`) workers, webhooks, and scheduled change monitors.
- **Queueing, Metering & Multi-Tenancy:** Introduce Redis job queues, token-bucket rate limiting, PostgreSQL for multi-tenant user accounts/API keys, and plan/credit enforcement.
- **AI Schema Extraction & Recipe Caching:** Add LLM-powered structured schema extraction (`OpenAI` / `Gemini`) paired with per-domain recipe caching to reuse extraction rules without repeated LLM calls.
- **Distributed Proxy Pool & Async Batch Jobs:** Support residential proxy rotation and asynchronous batch scraping (`POST /v1/jobs`) with webhook callbacks.

---

## 7. Team

| Name | Project |
|---|---|
| **Mounir** | Skiptcha |
| **Aymane** | Skiptcha |
| **Abderrahman** | Skiptcha |
| **Charaf Eddine** | Skiptcha |

---

## License

See [LICENSE](LICENSE) for details.

---

**Topics** · [python](https://github.com/topics/python) · [web-scraping](https://github.com/topics/web-scraping) · [html-to-json](https://github.com/topics/html-to-json) · [data-extraction](https://github.com/topics/data-extraction) · [api](https://github.com/topics/api)
