"""
front_app.py  -  Skiptcha Documentation Site (Flask, multi-page)

Configured via config.yaml:
  API port: 5000
  Frontend port: 8080
"""
import os
from flask import Flask, render_template
import config_loader

app = Flask(__name__)

TOKEN   = config_loader.API_TOKEN
APIBASE = config_loader.API_BASE

CTX = dict(token=TOKEN, api_base=APIBASE)

# ── pages ────────────────────────────────────────────────────────────────────
@app.route("/")
def home():           return render_template("index.html",   active="home",    **CTX)

@app.route("/auth")
def auth():           return render_template("auth.html",    active="auth",    **CTX)

@app.route("/cookies")
def cookies():        return render_template("cookies.html", active="cookies", **CTX)

@app.route("/levels")
def levels():         return render_template("levels.html",  active="levels",  **CTX)

@app.route("/ep/health")
def ep_health():      return render_template("ep_health.html",   active="ep_health",   **CTX)

@app.route("/ep/levels")
def ep_levels():      return render_template("ep_levels.html",   active="ep_levels",   **CTX)

@app.route("/ep/detect")
def ep_detect():      return render_template("ep_detect.html",   active="ep_detect",   **CTX)

@app.route("/ep/scrape")
def ep_scrape():      return render_template("ep_scrape.html",   active="ep_scrape",   **CTX)

@app.route("/ep/html2json")
def ep_html2json():   return render_template("ep_html2json.html", active="ep_html2json", **CTX)

@app.route("/errors")
def errors():         return render_template("errors.html",  active="errors",  **CTX)

@app.route("/tips")
def tips():           return render_template("tips.html",    active="tips",    **CTX)


if __name__ == "__main__":
    host = config_loader.FRONT_HOST
    port = config_loader.FRONT_PORT
    print(f"\n  📄 Skiptcha Docs  →  http://{config_loader.FRONT_DOMAIN}:{port}")
    print(f"  🔌 API server     →  {APIBASE}")
    print(f"  🔑 Token          →  {TOKEN[:8]}{'*' * (len(TOKEN)-8)}\n")
    app.run(host=host, port=port, debug=True)
