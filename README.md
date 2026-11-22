# Skiptcha

*Skip the blocks. Get clean JSON.*

A developer API platform for reliable web page fetching and structured data extraction.

- **Skiptcha Fetch**: the URL-to-HTML API. URL in, fully rendered HTML out. Handles JavaScript, waits, clicks, scrolling, proxies, and block avoidance.
- **Skiptcha Extract**: the HTML-to-JSON API. HTML or URL in, clean structured JSON out, using a schema or AI.
- **Chain mode**: URL to HTML to JSON in a single request (Fetch + Extract).

Later: website change alerts (webhook, Telegram, WhatsApp, email).

Owner: Mounir
Status: Planning (Phase 1)
Domain: to be registered
Infrastructure: Hetzner

---

## 1. Goals

1. Ship a working Skiptcha Fetch on a single machine as fast as possible.
2. Add Skiptcha Extract and chain mode.
3. Add a free tier, credit-based usage limits, docs, and a landing page.
4. Add billing and scale workers.
5. Be cheaper than ScrapingBee, Firecrawl, and Apify at scale.

## 2. Positioning and legal notes

- Product promise: "reliable rendering that avoids blocks". The name Skiptcha is a brand, not a guarantee: do not promise "solves any CAPTCHA" in docs, pricing, or marketing.
- CAPTCHAs are avoided mostly by not triggering them (stealth browser, good proxies, realistic fingerprints). Actual CAPTCHA solving is an optional paid add-on through a third-party solver.
- Publish terms of service and an acceptable-use policy before the first public user. Forbid abuse, illegal targets, and login-protected personal data.
- Block requests to private IP ranges and internal hosts (SSRF protection).

## 3. Architecture

### Public zone (internet-facing)

| Component | Role |
|---|---|
| Public server | Reverse proxy with TLS, API gateway, auth (API keys), rate limiting |
| Website | Landing page, docs, playground |
| Dashboard | API keys, usage, logs, billing |

Only this server accepts outside traffic (ports 80 and 443).

### Private zone (Hetzner private network, no public access)

| Component | Role |
|---|---|
| Queue and cache | Redis: job queue, rate-limit counters, short-lived result cache |
| Database | PostgreSQL: users, keys, plans, usage, jobs, billing state |
| Browser workers | Headless browser pool, scaled by adding machines |
| Extraction workers | Parsing, schema validation, LLM calls |
| Object storage | Large results, screenshots, long crawl outputs |
| Monitoring | Metrics, logs, alerts |

### Networking and security

- Public server reaches private machines over private IPs only.
- Workers have no inbound internet access; outbound goes through the proxy layer.
- SSH only through a VPN or bastion (WireGuard or Tailscale).
- Firewall default deny; open only what each machine needs.
- Secrets in environment files or a secrets manager, never in git.
- Daily encrypted database backups to object storage.

### Starter machine layout

| Machine | Zone | Role |
|---|---|---|
| VPS 1 (small) | Public | Gateway, site, dashboard |
| VPS 2 (small) | Private | PostgreSQL and Redis |
| VPS 3 (medium or large) | Private | Browser workers |
| VPS 4 (small) | Private | Extraction workers and monitoring |

Scale plan: add browser worker machines when queue wait time grows.

### Proxy layer

- Buy residential and datacenter proxies from a provider; do not self-host at first.
- Support country selection per request.
- Track success rate per domain and per proxy type.

## 4. Client-facing API

Base URL: `https://api.<your-domain>/v1`
Auth: `Authorization: Bearer <API_KEY>`

### Skiptcha Fetch (URL to HTML)

| Endpoint | Purpose |
|---|---|
| `POST /fetch` | Quick synchronous fetch, returns HTML |
| `POST /jobs` | Long-running or asynchronous fetch, returns a job ID |
| `GET /jobs/{id}` | Job status and result |
| `DELETE /jobs/{id}` | Cancel a job |
| `POST /sessions` | Open a multi-step browser session |
| `POST /sessions/{id}/actions` | Run actions inside a session |
| `DELETE /sessions/{id}` | Close the session |

Skiptcha Fetch options:

- `url` (required)
- `render_js`: true or false
- `browser`: chromium or firefox
- `wait_for_selector`
- `wait_until`: load, domcontentloaded, networkidle
- `wait_ms`
- `actions`: ordered list of click, scroll, type, wait, press key
- `headers`, `cookies`, `user_agent`
- `proxy_type`: none, datacenter, residential
- `country`
- `timeout`
- `screenshot`: true or false
- `webhook_url`: called when an async job finishes

### Skiptcha Extract (HTML to JSON)

| Endpoint | Purpose |
|---|---|
| `POST /extract` | HTML or URL plus schema, returns JSON |
| `POST /fetch-extract` | Chain mode: URL to HTML to JSON |

Skiptcha Extract modes:

- **Schema mode**: client lists fields and types (for example title, price, reviews as a list of author and rating). Predictable and cheap.
- **Auto mode**: AI decides the JSON structure. Flexible but costs more.
- **Recipe cache**: successful extraction rules are saved per site, so repeat calls skip the LLM.

### Account API

| Endpoint | Purpose |
|---|---|
| `GET /usage` | Credits used and remaining |
| `GET /requests` | Request history |
| `POST /keys` / `DELETE /keys/{id}` | Manage API keys |
| `POST /webhooks` | Manage webhooks |

### Standard response fields

- `status`, `job_id`, `credits_used`, `duration_ms`, `final_url`, `http_status`
- Clear error codes: invalid_request, auth_failed, quota_exceeded, rate_limited, target_blocked, timeout, internal_error

## 5. Credits, plans, and billing

### Credit costs (starting point, tune after measuring real costs)

| Action | Credits |
|---|---|
| Skiptcha Fetch, no JS | 1 |
| Fetch with JS rendering | 5 |
| Datacenter proxy | +1 |
| Residential proxy | +10 |
| Skiptcha Extract, schema mode | 2 |
| Skiptcha Extract, auto (AI) mode | 5 |
| Screenshot | +1 |

### Plans

| Plan | Credits per month | Concurrency | Notes |
|---|---|---|---|
| Free | 500 | 1 | No residential proxies |
| Starter | to define | 5 | |
| Pro | to define | 20 | |
| Business | to define | 50+ | |

- Limit concurrency per plan, not only volume; concurrency is what costs machines.
- Check credits at the gateway before running a job. Count in Redis, sync to PostgreSQL.
- Failed requests caused by our side are refunded automatically.

### Payments

- Stripe does not support merchant accounts in Morocco. Evaluate Paddle, Lemon Squeezy, or Polar (merchant of record, they handle VAT). Confirm payouts to Morocco first.
- Phase 1 to 3: manual plan upgrades. Automate billing in Phase 4.

## 6. Operations

- **Monitoring**: uptime, success rate per domain, queue length, browser memory, cost per request, proxy spend.
- **Browser hygiene**: recycle browsers on a schedule, hard timeouts, one isolated context per job.
- **Abuse protection**: response size caps, per-key rate limits, domain denylist, anomaly alerts.
- **Logging**: structured logs with request IDs; do not store full page content longer than needed.
- **Backups**: daily database backups, tested restore.

## 7. Roadmap

| Phase | Weeks | Goal | Done when |
|---|---|---|---|
| 1 | 1-2 | Working Skiptcha Fetch | URL to HTML works on one machine with manual API keys |
| 2 | 3-4 | Skiptcha Extract | Schema mode and chain mode work; basic dashboard |
| 3 | 5-6 | Productize | Free tier, credits, docs, landing page, public/private network split |
| 4 | 7-8 | Charge money | Billing, plans, webhooks, monitoring and alerts |
| 5 | 9+ | Grow | Better proxies, change-alert product, autoscaling workers |

## 8. Risks

1. Anti-bot systems change often; success rate varies by site. Measure and be honest in the docs.
2. Residential proxy bandwidth is expensive; price it into credits.
3. LLM costs; default to schema mode and recipe caching.
4. Legal exposure; keep terms of service and abuse policy current.
5. Single-person maintenance load; automate deploys and alerts early.

## 9. Repository structure (suggested)

```
/
  README.md
  docs/            architecture notes, API spec, pricing decisions
  infra/           server setup notes, firewall rules, network diagram
  gateway/         public API, auth, rate limiting, metering
  workers-browser/ Skiptcha Fetch jobs and session handling
  workers-extract/ Skiptcha Extract: schema and AI extraction
  dashboard/       customer web app
  website/         landing page and docs site
  ops/             monitoring, backup, deploy scripts
```

## 10. Working notes for Claude (use this README as project context)

When helping with this project:

- Stack preference: Python for backend and workers.
- Give complete, implementation-ready output, not high-level advice.
- Work inside the existing structure above; do not restructure without being asked.
- Be concise and direct.
- Flag legal, cost, or reliability risks briefly when relevant.
- Product names: **Skiptcha** (brand), **Skiptcha Fetch** (URL to HTML), **Skiptcha Extract** (HTML to JSON). Use these names consistently.
- Current phase: **Phase 1** (Skiptcha Fetch on one machine).

## 11. Open decisions

- [x] Product name: Skiptcha (Skiptcha Fetch, Skiptcha Extract)
- [ ] Domain (skiptcha.com / .dev / .io), PyPI, npm, and GitHub name availability, plus a quick trademark check
- [ ] Payment provider and payout method for Morocco
- [ ] Proxy provider
- [ ] LLM provider and model for extraction
- [ ] Final plan prices and credit amounts
- [ ] Hetzner machine sizes and monthly budget
