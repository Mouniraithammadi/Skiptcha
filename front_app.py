"""
front_app.py  -  Skiptcha Documentation Site (Flask, multi-page)

Configured via config.yaml:
  API port: 5000 (proxied via Nginx at <domain>/api)
  Frontend port: 8080
"""
import secrets
import time
from urllib.parse import urlparse
import requests as http_requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
import config_loader

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
app.secret_key = config_loader.SECRET_KEY
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


def _is_safe_next(target: str) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/") and not target.startswith("//")


@app.before_request
def require_login():
    if request.endpoint in ("login", "static", None):
        return None
    if "user" not in session:
        return redirect(url_for("login", next=request.full_path.rstrip("?") if request.query_string else request.path))
    return None


@app.context_processor
def inject_globals():
    cfg = config_loader.get_settings()
    return dict(
        token=cfg["API_TOKEN"],
        api_base=cfg["API_BASE"],
        public_url=cfg["PUBLIC_URL"],
        current_user=session.get("user"),
    )


# ── auth ─────────────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET", "POST"])
def login():
    if "user" in session:
        return redirect(url_for("home"))

    error = None
    email_val = ""
    next_url = request.args.get("next") or request.form.get("next") or ""

    if request.method == "POST":
        cfg = config_loader.get_settings()
        email_val = (request.form.get("email") or "").strip()
        password_val = request.form.get("password") or ""

        expected_email = cfg["AUTH_EMAIL"].strip()
        expected_password = cfg["AUTH_PASSWORD"]

        email_ok = secrets.compare_digest(email_val.lower().encode("utf-8"), expected_email.lower().encode("utf-8"))
        pass_ok = secrets.compare_digest(password_val.encode("utf-8"), expected_password.encode("utf-8"))

        if email_ok and pass_ok:
            session["user"] = expected_email
            target = next_url if _is_safe_next(next_url) else url_for("home")
            return redirect(target)

        error = "Invalid email or password. Please check your credentials and try again."
        return render_template("login.html", error=error, email=email_val, next_url=next_url), 401

    return render_template("login.html", error=error, email=email_val, next_url=next_url)


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ── pages ────────────────────────────────────────────────────────────────────
@app.route("/")
def home():           return render_template("index.html",   active="home")

@app.route("/auth")
def auth():           return render_template("auth.html",    active="auth")

@app.route("/cookies")
def cookies():        return render_template("cookies.html", active="cookies")

@app.route("/levels")
def levels():         return render_template("levels.html",  active="levels")

@app.route("/ep/health")
def ep_health():      return render_template("ep_health.html",   active="ep_health")

@app.route("/ep/levels")
def ep_levels():      return render_template("ep_levels.html",   active="ep_levels")

@app.route("/ep/detect")
def ep_detect():      return render_template("ep_detect.html",   active="ep_detect")

@app.route("/ep/scrape")
def ep_scrape():      return render_template("ep_scrape.html",   active="ep_scrape")

@app.route("/ep/html2json")
def ep_html2json():   return render_template("ep_html2json.html", active="ep_html2json")

@app.route("/errors")
def errors():         return render_template("errors.html",  active="errors")

@app.route("/tips")
def tips():           return render_template("tips.html",    active="tips")


ALLOWED_PLAYGROUND_PATHS = {
    "/health",
    "/v1/levels",
    "/v1/detect",
    "/v1/scrape",
    "/v1/html2json",
}


@app.route("/playground")
def playground():
    selected = request.args.get("endpoint", "/v1/scrape")
    if selected not in ALLOWED_PLAYGROUND_PATHS:
        selected = "/v1/scrape"
    return render_template("playground.html", active="playground", initial_endpoint=selected)


@app.route("/playground/run", methods=["POST"])
def playground_run():
    cfg = config_loader.get_settings()
    req_data = request.get_json(silent=True) or {}

    method = str(req_data.get("method", "POST")).upper()
    path = str(req_data.get("path", "/v1/scrape")).strip()
    if path not in ALLOWED_PLAYGROUND_PATHS:
        return jsonify({
            "status_code": 400,
            "client_elapsed_ms": 0,
            "data": {"success": False, "error": {"code": "invalid_endpoint", "message": f"Unsupported endpoint: {path}"}},
        })

    if method not in ("GET", "POST"):
        return jsonify({
            "status_code": 405,
            "client_elapsed_ms": 0,
            "data": {"success": False, "error": {"code": "method_not_allowed", "message": "Only GET and POST are supported."}},
        })

    token = (req_data.get("token") or cfg["API_TOKEN"]).strip()
    payload = req_data.get("payload")
    query_params = req_data.get("params") or {}

    target_url = f"http://127.0.0.1:{cfg['API_PORT']}{path}"
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # Match API timeout (up to 600s) with small buffer
    req_timeout = 320
    if isinstance(payload, dict) and isinstance(payload.get("timeout"), (int, float)):
        req_timeout = min(max(int(payload["timeout"]) + 20, 15), 620)
    elif isinstance(query_params, dict) and query_params.get("timeout"):
        try:
            req_timeout = min(max(int(query_params["timeout"]) + 20, 15), 620)
        except (TypeError, ValueError):
            pass

    t0 = time.monotonic()
    try:
        if method == "GET":
            resp = http_requests.get(target_url, params=query_params, headers=headers, timeout=req_timeout)
        else:
            headers["Content-Type"] = "application/json"
            resp = http_requests.post(target_url, json=payload or {}, headers=headers, timeout=req_timeout)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        try:
            body = resp.json()
        except ValueError:
            body = {"raw_text": resp.text}
        return jsonify({
            "status_code": resp.status_code,
            "client_elapsed_ms": elapsed_ms,
            "data": body,
        })
    except http_requests.Timeout:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return jsonify({
            "status_code": 504,
            "client_elapsed_ms": elapsed_ms,
            "data": {"success": False, "error": {"code": "timeout", "message": f"Playground request timed out after {req_timeout}s."}},
        })
    except http_requests.RequestException as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return jsonify({
            "status_code": 502,
            "client_elapsed_ms": elapsed_ms,
            "data": {"success": False, "error": {"code": "connection_error", "message": str(exc)}},
        })


if __name__ == "__main__":
    cfg = config_loader.get_settings()
    host = cfg["FRONT_HOST"]
    port = cfg["FRONT_PORT"]
    token = cfg["API_TOKEN"]
    print(f"\n  📄 Skiptcha Docs  →  {cfg['PUBLIC_URL']} (local :{port})")
    print(f"  🔌 API Base       →  {cfg['API_BASE']}")
    print(f"  🔑 Token          →  {token[:8]}{'*' * max(0, len(token) - 8)}\n")
    app.run(host=host, port=port, debug=True)
