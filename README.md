# Skiptcha

*Skip the blocks. Get clean JSON.*

A developer platform and anti-bot bypass API for reliable web page fetching and structured HTML-to-JSON extraction, deployed across a two-machine public/private cloud architecture.

---

## 1. Problem Statement & Solution

### The Problem
Modern websites increasingly deploy anti-bot defenses—such as TLS/HTTP2 fingerprinting, JavaScript challenges, headless browser detection, Cloudflare Turnstile, DataDome, PerimeterX, Akamai, and Kasada. Standard HTTP clients (`curl`, `requests`) get blocked immediately, while spinning up full headless browsers for every single URL is slow, memory-heavy, and expensive. Additionally, raw HTML responses require brittle, repetitive scraping logic to turn DOM trees into usable data.

### Our Solution
**Skiptcha** solves both problems through a unified scraping and extraction platform:
- **4-Tier Escalating Fetch Engine (`smartScraper.py`):** Starts with fast Chrome TLS/HTTP2 impersonation (`curl_cffi`) and escalates only when needed to stealth Chrome (`patchright`), anti-detect Firefox (`camoufox`), or managed unblocker fallback (ZenRows).
- **Auto-Detection (`/v1/detect`):** Automatically probes a target URL to find the cheapest, fastest working tier without wasting browser resources.
- **HTML-to-JSON Parser (`htmlJson.py`):** Filters content with CSS selectors and converts HTML markup directly into clean, predictable JSON structures (`/v1/scrape` and `/v1/html2json`).
- **Interactive Portal (`front_app.py`):** A Flask-based documentation site and API playground for testing endpoints and generating cURL commands.

---

## 2. Deployment Model & Service Model

| Dimension | Model | Description |
|---|---|---|
| **Cloud Deployment Model** | **Public Cloud (Split Two-Tier)** | Hosted on AWS EC2 (`us-east-1`) using two dedicated virtual machines separating the **public-facing frontend/gateway** from the **private API/scraping backend**. |
| **Cloud Service Model** | **IaaS (Infrastructure as a Service)** | Provisioned on AWS EC2 instances where we manage the OS, Nginx reverse proxy, Python environments, FastAPI/Flask services, and headless browsers (`patchright`, `camoufox`) to deliver Skiptcha as an API platform. |

---

## 3. Infrastructure & Machine Specifications

The platform runs on **2 × AWS EC2 `t7i` machines**, each provisioned with **4 GiB RAM** and **20 GiB storage**:

| Role | Machine Type | vRAM | Storage | Software Stack | Responsibilities |
|---|---|---|---|---|---|
| **Machine 1 — Public Frontend & Gateway** | `t7i` | `4 GiB` | `20 GiB` | Nginx (`:80`), Flask (`front_app.py` on `:8080`) | Serves the public web UI/playground and acts as the sole reverse-proxy entry point for `/api/*`. No browsers or scraping engine run here. |
| **Machine 2 — Private API & Scraper Engine** | `t7i` | `4 GiB` | `20 GiB` | FastAPI (`app.py` on `:5000`), `smartScraper.py`, `htmlJson.py`, Chrome & Camoufox | Executes all scraping tiers, browser pools, concurrency semaphores, SSRF checks, and HTML-to-JSON parsing in isolation. |

---

## 4. Deployment Architecture & Security Groups

### Network & Reverse-Proxy Architecture

Only **Machine 1 (Frontend)** is exposed to end users. All external API calls pass through Nginx on `/api/*` and are forwarded to **Machine 2 (Private API)** on port `5000`:

```
                          Public Internet / Clients
                                      │
                                      ▼
┌──────────────────────────────────────────────────────────────────────────┐
│  Machine 1: Public Frontend & Gateway (44.200.241.47 — t7i, 4G / 20GiB)  │
│  Security Group: Public SG (Inbound: 80/443 from 0.0.0.0/0)              │
│                                                                          │
│  ┌────────────────────────────────────────────────────────────────────┐  │
│  │  Nginx Reverse Proxy (:80) [/etc/nginx/sites-available/skiptcha]   │  │
│  │  ├── /       ──► Local Flask Frontend (127.0.0.1:8080)             │  │
│  │  └── /api/*  ──► Private API Machine  (44.220.83.136:5000)         │  │
│  └────────────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────┬────────────────────────────────────┘
                                      │  Allowed only from 44.200.241.47/32
                                      ▼  on TCP port 5000
┌──────────────────────────────────────────────────────────────────────────┐
│  Machine 2: Private API & Scraper (44.220.83.136 — t7i, 4G / 20GiB)      │
│  Security Group: Private SG (sg-0b09a013f2d964b90)                       │
│                                                                          │
│  • FastAPI Server (app.py on 0.0.0.0:5000)                               │
│  • 4-Tier Scraper Engine (smartScraper.py: HTTP, Chrome, Firefox, ZenRows)│
│  • HTML-to-JSON Parser (htmlJson.py)                                     │
└──────────────────────────────────────────────────────────────────────────┘
```

### Security Groups Configuration

We isolate the two tiers using **two distinct AWS Security Groups**:

1. **Public Security Group (Frontend Machine — `44.200.241.47`):**
   - **Inbound:** Allows public web traffic on ports `80` (HTTP) and `443` (HTTPS) from `0.0.0.0/0` (plus SSH `22` restricted to admin).
   - **Outbound:** Allows outbound traffic to forward `/api/*` requests to `44.220.83.136:5000`.

2. **Private Security Group (API Machine — `sg-0b09a013f2d964b90` on `44.220.83.136`):**
   - **Inbound:** Allows **TCP port `5000` ONLY from the Frontend Machine (`44.200.241.47/32`)**. Direct public traffic to the API machine is blocked.
   - **Outbound:** Allows outbound traffic (`80`/`443`/DNS) so the scraping engine and headless browsers can fetch external target websites.

<details>
<summary><strong>Quick Reference: Endpoints, Configuration &amp; Running Locally</strong></summary>

- **Base API URL (via Nginx gateway):** `http://<frontend-domain>/api` (configured in [`config.yaml`](config.yaml))
- **Auth:** `Authorization: Bearer <token>`, `X-API-Key: <token>`, or `?token=<token>`
- **Core Endpoints:**
  - `GET /health` — System health and active browser/HTTP slot counts
  - `GET /v1/levels` — Available scraping tiers in the current environment
  - `POST /v1/detect` — Auto-detect the lowest working tier for a URL
  - `POST /v1/scrape` / `GET /v1/scrape` — Fetch page HTML/text/cookies and optionally extract structured JSON
  - `POST /v1/html2json` — Convert raw or Base64 (`html_b64`) HTML into structured JSON
- **Split-Machine Config (`config.yaml`):**
  - `api.upstream_url: "http://44.220.83.136:5000"` routes the Playground (`front_app.py`) to the private API machine.
  - Nginx (`/etc/nginx/sites-available/skiptcha`) proxies `/api/` to `http://44.220.83.136:5000/` and `/` to `http://127.0.0.1:8080`.
- **Running Each Machine:**
  - **API Machine:** `python app.py` (listens on `0.0.0.0:5000`)
  - **Frontend Machine:** `python front_app.py` (listens on `0.0.0.0:8080`, fronted by Nginx on `:80`)

</details>

---

## 5. Future Enhancements

- **Load Balancer (AWS ALB / NLB):** Place an Application Load Balancer in front of multiple frontend/gateway and API worker instances to provide HTTPS/TLS termination, health checks, high availability, and horizontal auto-scaling under traffic spikes.
- **Serverless Microservices with AWS Lambda:** Decouple lightweight, stateless tasks from the EC2 instances and run them as AWS Lambda microservices—such as:
  - `/v1/html2json` DOM-to-JSON parsing
  - Tier-1 fast HTTP (`curl_cffi`) fetch workers
  - Asynchronous job dispatching, webhook notifications, and scheduled page-change monitors
- **Queueing, Metering & Multi-Tenancy:** Introduce Redis job queues and token-bucket rate limiting, PostgreSQL for multi-tenant user accounts and API key management, and credit/plan enforcement.
- **AI Schema Extraction & Recipe Caching:** Add LLM-powered structured schema extraction (`OpenAI` / `Gemini`) paired with per-domain recipe caching to reuse CSS/extraction rules without repeated LLM calls.
- **Distributed Proxy Pool & Async Batch Jobs:** Integrate residential proxy rotation and asynchronous batch scraping (`POST /v1/jobs`) with webhook callbacks.
