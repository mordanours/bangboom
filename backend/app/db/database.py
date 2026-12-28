from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app import config

SCHEMA_SQL_PATH = Path(__file__).resolve().parent / "schema.sql"

DEFAULT_SETTINGS = {
    "daily_token_cap": "500000",
    "max_tool_steps": "8",
    "search_provider": "auto",
    "search_api_key_enc": "",
    "searxng_base_url": "",
    "feishu_webhook_url": "",
    "feishu_secret_enc": "",
    "bark_url_enc": "",
    "timezone": "Asia/Shanghai",
    "sft_logging_enabled": "false",
    "sft_redact_pii": "true",
}

DEFAULT_PROVIDERS = [
    (
        "prov_deepseek",
        "DeepSeek / OpenAI 兼容",
        "openai",
        "https://api.deepseek.com/v1",
        "",
        "deepseek-flash",
        "deepseek-v4-pro",
        1,
        1,
    ),
    (
        "prov_claude",
        "Anthropic Claude",
        "anthropic",
        "https://api.anthropic.com",
        "",
        "claude-3-5-haiku-latest",
        "claude-sonnet-4-20250514",
        0,
        1,
    ),
    (
        "prov_ollama",
        "Local / Tunnel Ollama",
        "ollama",
        config.OLLAMA_BASE_URL,
        "",
        "qwen3.5:4b",
        "qwen3.5:4b",
        0,
        1,
    ),
]


def new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:10]
    return f"{prefix}_{token}" if prefix else token


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    config.ensure_data_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    config.ensure_data_dirs()
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.executescript(schema_sql)
        provider_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(llm_providers)").fetchall()
        }
        if "supports_vision" not in provider_cols:
            conn.execute("ALTER TABLE llm_providers ADD COLUMN supports_vision INTEGER DEFAULT NULL")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO system_settings (key, value_text, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, value, now),
            )
        for row in DEFAULT_PROVIDERS:
            conn.execute(
                """
                INSERT OR IGNORE INTO llm_providers
                (id, name, protocol, base_url, api_key_enc, fast_model, strong_model,
                 is_default, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*row, now, now),
            )


def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT value_text FROM system_settings WHERE key = ?",
            (key,),
        ).fetchone()
    return row["value_text"] if row else default


def set_setting(key: str, value: str) -> None:
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO system_settings (key, value_text, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
            """,
            (key, value, now),
        )


def get_all_settings() -> dict[str, str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value_text FROM system_settings").fetchall()
    return {row["key"]: row["value_text"] for row in rows}
