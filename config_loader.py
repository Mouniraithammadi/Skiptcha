"""
config_loader.py - Helper to load centralized configuration from config.yaml
with environment variable overrides.
"""
import os
import yaml

CONFIG_PATH = os.path.join(os.path.dirname(__file__), "config.yaml")

def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    else:
        data = {}
    return data

_cfg = load_config()

# API Settings
API_CFG = _cfg.get("api", {})
API_HOST = os.getenv("API_HOST", API_CFG.get("host", "0.0.0.0"))
API_PORT = int(os.getenv("PORT", os.getenv("API_PORT", API_CFG.get("port", 5000))))
API_DOMAIN = os.getenv("API_DOMAIN", API_CFG.get("domain", "localhost"))
API_TOKEN = os.getenv("API_TOKEN", API_CFG.get("token", "sk_skiptcha_static_token_change_me"))

# Base URL calculation (for documentation / testing)
API_BASE = os.getenv("API_BASE", f"http://{API_DOMAIN}:{API_PORT}")

# Frontend Settings
FRONT_CFG = _cfg.get("frontend", {})
FRONT_HOST = os.getenv("FRONT_HOST", FRONT_CFG.get("host", "0.0.0.0"))
FRONT_PORT = int(os.getenv("FRONT_PORT", FRONT_CFG.get("port", 8080)))
FRONT_DOMAIN = os.getenv("FRONT_DOMAIN", FRONT_CFG.get("domain", "localhost"))

