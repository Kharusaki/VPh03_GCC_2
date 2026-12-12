from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Project root = parent of backend/
PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "settings.json"

_DEFAULTS: dict[str, Any] = {
    "db_path": "db/crm.sqlite3",
    "api_base_url": "http://127.0.0.1:8000",
    "api_host": "127.0.0.1",
    "api_port": 8000,
    "google_service_account_file": "",
    "google_oauth_client_secret_file": "",
    "google_drive_folder_id": "",
    "google_oauth_token_file": "config/google_oauth_token.json",
}


def load_config() -> dict[str, Any]:
    data = dict(_DEFAULTS)
    if CONFIG_PATH.is_file():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        except Exception:
            # Keep defaults if config is broken; caller can still operate.
            pass
    return data


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    cfg.update(updates)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cfg


def resolve_path(value: str | Path) -> Path:
    """Resolve a config path relative to project root unless it's absolute."""
    p = Path(value)
    if p.is_absolute():
        return p
    return (PROJECT_ROOT / p).resolve()


def get_db_path() -> Path:
    return resolve_path(load_config()["db_path"])


def get_api_base_url() -> str:
    return str(load_config()["api_base_url"]).rstrip("/")


def get_api_host() -> str:
    return str(load_config()["api_host"])


def get_api_port() -> int:
    return int(load_config()["api_port"])
