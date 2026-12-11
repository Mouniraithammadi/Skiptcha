"""
config_loader.py - Helper to load centralized configuration from config.yaml
with environment variable overrides.
"""
import os
from urllib.parse import urlparse
import yaml

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")


def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _normalize_domain_url(raw: str) -> str:
    val = (raw or "http://localhost").strip().rstrip("/")
    if not val.startswith(("http://", "https://")):
        val = f"http://{val}"
    return val


def _normalize_prefix(raw: str) -> str:
    val = (raw or "").strip()
    if not val or val == "/":
        return ""
    return "/" + val.strip("/")


def _extract_host(url: str) -> str:
    return urlparse(url).hostname or "localhost"


def get_settings() -> dict:
    cfg = load_config()
    api_cfg = cfg.get("api", {})
    front_cfg = cfg.get("frontend", {})
    auth_cfg = front_cfg.get("auth", {})

    raw_domain = os.getenv(
        "DOMAIN",
        cfg.get("domain") or front_cfg.get("domain") or api_cfg.get("domain") or "http://44.200.241.47",
    )
    public_url = _normalize_domain_url(raw_domain)
    api_prefix = _normalize_prefix(os.getenv("API_PREFIX", cfg.get("api_prefix", "/api")))

    api_host = os.getenv("API_HOST", api_cfg.get("host", "0.0.0.0"))
    api_port = int(os.getenv("PORT", os.getenv("API_PORT", api_cfg.get("port", 5000))))
    api_domain = os.getenv("API_DOMAIN", api_cfg.get("domain", _extract_host(public_url)))
    api_token = os.getenv("API_TOKEN", api_cfg.get("token", "sk_skiptcha_static_token_change_me"))
    api_base = os.getenv("API_BASE", f"{public_url}{api_prefix}").rstrip("/")

    front_host = os.getenv("FRONT_HOST", front_cfg.get("host", "0.0.0.0"))
    front_port = int(os.getenv("FRONT_PORT", front_cfg.get("port", 8080)))
    front_domain = os.getenv("FRONT_DOMAIN", front_cfg.get("domain", _extract_host(public_url)))
    secret_key = os.getenv("SECRET_KEY", front_cfg.get("secret_key", "skiptcha-session-secret-change-in-prod"))

    auth_email = os.getenv("AUTH_EMAIL", auth_cfg.get("email", "mounir@gmail.com"))
    auth_password = os.getenv("AUTH_PASSWORD", str(auth_cfg.get("password", "123456789")))

    return {
        "PUBLIC_URL": public_url,
        "API_PREFIX": api_prefix,
        "API_CFG": api_cfg,
        "API_HOST": api_host,
        "API_PORT": api_port,
        "API_DOMAIN": api_domain,
        "API_TOKEN": api_token,
        "API_BASE": api_base,
        "FRONT_CFG": front_cfg,
        "FRONT_HOST": front_host,
        "FRONT_PORT": front_port,
        "FRONT_DOMAIN": front_domain,
        "SECRET_KEY": secret_key,
        "AUTH_EMAIL": auth_email,
        "AUTH_PASSWORD": auth_password,
    }


_settings = get_settings()

PUBLIC_URL = _settings["PUBLIC_URL"]
API_PREFIX = _settings["API_PREFIX"]
API_CFG = _settings["API_CFG"]
API_HOST = _settings["API_HOST"]
API_PORT = _settings["API_PORT"]
API_DOMAIN = _settings["API_DOMAIN"]
API_TOKEN = _settings["API_TOKEN"]
API_BASE = _settings["API_BASE"]

FRONT_CFG = _settings["FRONT_CFG"]
FRONT_HOST = _settings["FRONT_HOST"]
FRONT_PORT = _settings["FRONT_PORT"]
FRONT_DOMAIN = _settings["FRONT_DOMAIN"]
SECRET_KEY = _settings["SECRET_KEY"]
AUTH_EMAIL = _settings["AUTH_EMAIL"]
AUTH_PASSWORD = _settings["AUTH_PASSWORD"]
