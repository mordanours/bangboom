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
    "max_tool_steps": "30",
    "search_provider": "auto",
    "search_api_key_enc": "",
    "searxng_base_url": "",
    "shared_search_enabled": "false",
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

_TENANT_TABLES = (
    "llm_providers",
    "spaces",
    "messages",
    "conversation_summaries",
    "artifacts",
    "reminders",
    "tasks",
    "approvals",
    "task_chain_grants",
    "space_action_grants",
    "token_usage_daily",
    "progress_plans",
    "progress_lessons",
    "credential_vault",
    "scheduled_jobs",
    "connectors",
    "oauth_states",
    "feishu_event_dedup",
    "tool_call_logs",
)

_REBUILD_DDL: dict[str, tuple[str, list[str]]] = {
    "spaces": (
        """
        CREATE TABLE spaces_new (
            id             TEXT PRIMARY KEY,
            user_id        TEXT NOT NULL DEFAULT 'usr_admin',
            slug           TEXT NOT NULL,
            name           TEXT NOT NULL,
            icon           TEXT NOT NULL DEFAULT 'Sparkles',
            description    TEXT NOT NULL,
            board_json     TEXT NOT NULL DEFAULT '{}',
            status         TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived')),
            source_msg_id  TEXT,
            created_at     TEXT NOT NULL,
            updated_at     TEXT NOT NULL,
            UNIQUE(user_id, slug)
        )
        """,
        [
            "id",
            "user_id",
            "slug",
            "name",
            "icon",
            "description",
            "board_json",
            "status",
            "source_msg_id",
            "created_at",
            "updated_at",
        ],
    ),
    "artifacts": (
        """
        CREATE TABLE artifacts_new (
            id           TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL DEFAULT 'usr_admin',
            space_id     TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            title        TEXT NOT NULL,
            rel_path     TEXT NOT NULL,
            mime_type    TEXT NOT NULL DEFAULT 'text/markdown',
            size_bytes   INTEGER NOT NULL DEFAULT 0,
            summary      TEXT NOT NULL DEFAULT '',
            source_type  TEXT NOT NULL CHECK(source_type IN ('agent_generated', 'user_upload', 'web_clip')),
            created_at   TEXT NOT NULL,
            updated_at   TEXT NOT NULL,
            UNIQUE(user_id, rel_path)
        )
        """,
        [
            "id",
            "user_id",
            "space_id",
            "title",
            "rel_path",
            "mime_type",
            "size_bytes",
            "summary",
            "source_type",
            "created_at",
            "updated_at",
        ],
    ),
    "token_usage_daily": (
        """
        CREATE TABLE token_usage_daily_new (
            date_cst       TEXT NOT NULL,
            user_id        TEXT NOT NULL DEFAULT 'usr_admin',
            provider_id    TEXT NOT NULL,
            input_tokens   INTEGER NOT NULL DEFAULT 0,
            output_tokens  INTEGER NOT NULL DEFAULT 0,
            tool_steps     INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (date_cst, user_id, provider_id)
        )
        """,
        [
            "date_cst",
            "user_id",
            "provider_id",
            "input_tokens",
            "output_tokens",
            "tool_steps",
        ],
    ),
    "feishu_event_dedup": (
        """
        CREATE TABLE feishu_event_dedup_new (
            user_id     TEXT NOT NULL DEFAULT 'usr_admin',
            event_id    TEXT NOT NULL,
            event_type  TEXT NOT NULL DEFAULT '',
            sender_id   TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL,
            PRIMARY KEY (user_id, event_id)
        )
        """,
        [
            "user_id",
            "event_id",
            "event_type",
            "sender_id",
            "created_at",
        ],
    ),
}

_MULTI_TENANT_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_lower ON users(LOWER(username))",
    "CREATE INDEX IF NOT EXISTS idx_llm_providers_user ON llm_providers(user_id, is_default, enabled)",
    "CREATE INDEX IF NOT EXISTS idx_llm_providers_share ON llm_providers(share_mode, enabled)",
    "CREATE INDEX IF NOT EXISTS idx_usage_log_user_time ON usage_log(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_spaces_user_status ON spaces(user_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_messages_user_scope_time ON messages(user_id, space_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_user_space ON artifacts(user_id, space_id)",
    "CREATE INDEX IF NOT EXISTS idx_reminders_user_due ON reminders(user_id, status, trigger_at)",
    "CREATE INDEX IF NOT EXISTS idx_tasks_user_created ON tasks(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tasks_user_root ON tasks(user_id, root_task_id)",
    "CREATE INDEX IF NOT EXISTS idx_approvals_user_status ON approvals(user_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_task_chain_grants_lookup ON task_chain_grants(user_id, chain_id, action_type)",
    "CREATE INDEX IF NOT EXISTS idx_space_action_grants_lookup ON space_action_grants(user_id, space_id, action_type)",
    "CREATE INDEX IF NOT EXISTS idx_progress_plans_user_space ON progress_plans(user_id, space_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_progress_lessons_user_space ON progress_lessons(user_id, space_id, scope)",
    "CREATE INDEX IF NOT EXISTS idx_credential_vault_user ON credential_vault(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_scheduled_jobs_user_due ON scheduled_jobs(user_id, enabled, next_run_at)",
    "CREATE INDEX IF NOT EXISTS idx_connectors_user_provider_status ON connectors(user_id, provider, status)",
    "CREATE INDEX IF NOT EXISTS idx_oauth_states_user_connector ON oauth_states(user_id, connector_id, used)",
    "CREATE INDEX IF NOT EXISTS idx_feishu_event_dedup_time ON feishu_event_dedup(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_feishu_event_dedup_user_time ON feishu_event_dedup(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tool_call_logs_time ON tool_call_logs(called_at)",
    "CREATE INDEX IF NOT EXISTS idx_tool_call_logs_user_time ON tool_call_logs(user_id, called_at)",
    "CREATE INDEX IF NOT EXISTS idx_tool_call_logs_missing_time ON tool_call_logs(is_missing, called_at)",
)


def new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:10]
    return f"{prefix}_{token}" if prefix else token


def _resolve_user_id(user_id: str | None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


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


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _pk_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    pk_rows = [
        (row["pk"], row["name"])
        for row in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        if row["pk"] > 0
    ]
    pk_rows.sort(key=lambda item: item[0])
    return [name for _, name in pk_rows]


def _has_exact_unique_index(conn: sqlite3.Connection, table: str, cols: list[str]) -> bool:
    for idx in conn.execute(f'PRAGMA index_list("{table}")').fetchall():
        if not idx["unique"]:
            continue
        idx_cols = [
            row["name"]
            for row in conn.execute(f'PRAGMA index_info("{idx["name"]}")').fetchall()
        ]
        if idx_cols == cols:
            return True
    return False


def _tables_needing_rebuild(conn: sqlite3.Connection) -> list[str]:
    to_rebuild: list[str] = []
    if _has_exact_unique_index(conn, "spaces", ["slug"]) or not _has_exact_unique_index(
        conn, "spaces", ["user_id", "slug"]
    ):
        to_rebuild.append("spaces")
    if _has_exact_unique_index(conn, "artifacts", ["rel_path"]) or not _has_exact_unique_index(
        conn, "artifacts", ["user_id", "rel_path"]
    ):
        to_rebuild.append("artifacts")
    if _pk_columns(conn, "token_usage_daily") != ["date_cst", "user_id", "provider_id"]:
        to_rebuild.append("token_usage_daily")
    if _pk_columns(conn, "feishu_event_dedup") != ["user_id", "event_id"]:
        to_rebuild.append("feishu_event_dedup")
    return to_rebuild


def _rebuild_table(conn: sqlite3.Connection, table: str) -> None:
    create_sql, target_cols = _REBUILD_DDL[table]
    existing_cols = _table_columns(conn, table)
    copy_cols = [c for c in target_cols if c in existing_cols]
    cols_csv = ", ".join(copy_cols)
    conn.execute(f'DROP TABLE IF EXISTS "{table}_new"')
    conn.execute(create_sql)
    conn.execute(
        f'INSERT INTO "{table}_new" ({cols_csv}) SELECT {cols_csv} FROM "{table}"'
    )
    conn.execute(f'DROP TABLE "{table}"')
    conn.execute(f'ALTER TABLE "{table}_new" RENAME TO "{table}"')


def _migrate_multi_tenant(conn: sqlite3.Connection) -> None:
    provider_cols = _table_columns(conn, "llm_providers")
    if "supports_vision" not in provider_cols:
        conn.execute("ALTER TABLE llm_providers ADD COLUMN supports_vision INTEGER DEFAULT NULL")
    if "share_mode" not in provider_cols:
        conn.execute("ALTER TABLE llm_providers ADD COLUMN share_mode TEXT NOT NULL DEFAULT 'none'")
    if "shared_user_ids_json" not in provider_cols:
        conn.execute("ALTER TABLE llm_providers ADD COLUMN shared_user_ids_json TEXT NOT NULL DEFAULT '[]'")

    user_cols = _table_columns(conn, "users")
    if "quota_cny" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN quota_cny REAL DEFAULT 3.0")
        conn.execute("UPDATE users SET quota_cny = NULL WHERE role = 'admin'")
    if "used_cny" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN used_cny REAL NOT NULL DEFAULT 0.0")
    if "quota_reset_at" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN quota_reset_at TEXT")
    if "access_expires_at" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN access_expires_at TEXT")

    invite_cols = _table_columns(conn, "invite_codes")
    if "access_days" not in invite_cols:
        conn.execute("ALTER TABLE invite_codes ADD COLUMN access_days INTEGER")

    task_cols = _table_columns(conn, "tasks")
    if "parent_task_id" not in task_cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN parent_task_id TEXT")
    if "root_task_id" not in task_cols:
        conn.execute("ALTER TABLE tasks ADD COLUMN root_task_id TEXT")

    for table in _TENANT_TABLES:
        if "user_id" not in _table_columns(conn, table):
            conn.execute(
                f"ALTER TABLE \"{table}\" ADD COLUMN user_id TEXT NOT NULL DEFAULT '{config.DEFAULT_ADMIN_USER_ID}'"
            )

    conn.commit()

    rebuild_targets = _tables_needing_rebuild(conn)
    if rebuild_targets:
        conn.execute("PRAGMA foreign_keys = OFF;")
        try:
            for table in rebuild_targets:
                _rebuild_table(conn, table)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON;")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"Foreign key check failed after migration: {fk_errors[:5]}")

    fts_cols = _table_columns(conn, "memory_fts")
    if "user_id" not in fts_cols:
        conn.execute("DROP TABLE IF EXISTS memory_fts")
        conn.execute(
            """
            CREATE VIRTUAL TABLE memory_fts USING fts5(
                user_id UNINDEXED,
                source_type UNINDEXED,
                source_id UNINDEXED,
                space_id UNINDEXED,
                title UNINDEXED,
                raw_body UNINDEXED,
                updated_at UNINDEXED,
                search_tokens,
                tokenize='unicode61'
            )
            """
        )

    for index_sql in _MULTI_TENANT_INDEX_SQL:
        conn.execute(index_sql)


def _seed_admin_user(conn: sqlite3.Connection, now: str) -> None:
    row = conn.execute(
        "SELECT value_text FROM system_settings WHERE key = 'admin_password_hash'"
    ).fetchone()
    admin_pw_hash = row["value_text"] if row else ""

    existing = conn.execute(
        "SELECT password_hash FROM users WHERE id = ?",
        (config.DEFAULT_ADMIN_USER_ID,),
    ).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO users
            (id, username, display_name, password_hash, role, enabled, quota_cny, used_cny, created_at, updated_at)
            VALUES (?, 'admin', '管理员', ?, 'admin', 1, NULL, 0.0, ?, ?)
            """,
            (config.DEFAULT_ADMIN_USER_ID, admin_pw_hash, now, now),
        )
    else:
        if admin_pw_hash and existing["password_hash"] != admin_pw_hash:
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (admin_pw_hash, now, config.DEFAULT_ADMIN_USER_ID),
            )
        conn.execute(
            "UPDATE users SET quota_cny = NULL WHERE id = ? AND quota_cny IS NOT NULL",
            (config.DEFAULT_ADMIN_USER_ID,),
        )
        conn.execute(
            "UPDATE users SET access_expires_at = NULL WHERE id = ? AND access_expires_at IS NOT NULL",
            (config.DEFAULT_ADMIN_USER_ID,),
        )


def init_db() -> None:
    config.ensure_data_dirs()
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.executescript(schema_sql)
        _migrate_multi_tenant(conn)
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO system_settings (key, value_text, updated_at)
                VALUES (?, ?, ?)
                """,
                (key, value, now),
            )
        # Upgrade untouched legacy default max_tool_steps (12 -> 30) for existing DBs
        conn.execute(
            "UPDATE system_settings SET value_text = '30', updated_at = ? WHERE key = 'max_tool_steps' AND value_text = '12'",
            (now,),
        )
        conn.execute(
            "UPDATE user_settings SET value_text = '30', updated_at = ? WHERE key = 'max_tool_steps' AND value_text = '12'",
            (now,),
        )
        _seed_admin_user(conn, now)
        for row in DEFAULT_PROVIDERS:
            conn.execute(
                """
                INSERT OR IGNORE INTO llm_providers
                (id, user_id, name, protocol, base_url, api_key_enc, fast_model, strong_model,
                 is_default, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row[0], config.DEFAULT_ADMIN_USER_ID, *row[1:], now, now),
            )


def get_setting(key: str, default: str = "", *, user_id: str | None = None) -> str:
    uid = _resolve_user_id(user_id)
    with get_conn() as conn:
        if uid == config.DEFAULT_ADMIN_USER_ID:
            row = conn.execute(
                "SELECT value_text FROM system_settings WHERE key = ?",
                (key,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT value_text FROM user_settings WHERE user_id = ? AND key = ?",
                (uid, key),
            ).fetchone()
    return row["value_text"] if row else default


def set_setting(key: str, value: str, *, user_id: str | None = None) -> None:
    uid = _resolve_user_id(user_id)
    now = config.now_cst_iso()
    with get_conn() as conn:
        if uid == config.DEFAULT_ADMIN_USER_ID:
            conn.execute(
                """
                INSERT INTO system_settings (key, value_text, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )
        else:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, key, value_text, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, key) DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                """,
                (uid, key, value, now),
            )


def get_all_settings(*, user_id: str | None = None) -> dict[str, str]:
    uid = _resolve_user_id(user_id)
    with get_conn() as conn:
        if uid == config.DEFAULT_ADMIN_USER_ID:
            rows = conn.execute("SELECT key, value_text FROM system_settings").fetchall()
        else:
            rows = conn.execute(
                "SELECT key, value_text FROM user_settings WHERE user_id = ?",
                (uid,),
            ).fetchall()
    return {row["key"]: row["value_text"] for row in rows}


def get_all_user_settings_for_key(key: str) -> list[tuple[str, str]]:
    """Return (user_id, value_text) across enabled admin and non-admin users for key."""
    results: list[tuple[str, str]] = []
    with get_conn() as conn:
        admin_row = conn.execute(
            """
            SELECT u.id AS user_id, s.value_text
            FROM system_settings s
            JOIN users u ON u.id = ?
            WHERE s.key = ? AND u.enabled = 1
            """,
            (config.DEFAULT_ADMIN_USER_ID, key),
        ).fetchone()
        if admin_row:
            results.append((admin_row["user_id"], admin_row["value_text"]))
        user_rows = conn.execute(
            """
            SELECT us.user_id, us.value_text
            FROM user_settings us
            JOIN users u ON u.id = us.user_id
            WHERE us.key = ? AND us.user_id != ? AND u.enabled = 1
            """,
            (key, config.DEFAULT_ADMIN_USER_ID),
        ).fetchall()
        for row in user_rows:
            results.append((row["user_id"], row["value_text"]))
    return results


def get_scope_key(space_id: str | None, *, user_id: str | None = None) -> str:
    uid = _resolve_user_id(user_id)
    if uid == config.DEFAULT_ADMIN_USER_ID:
        return f"space:{space_id}" if space_id else "main"
    return f"u:{uid}:space:{space_id}" if space_id else f"u:{uid}:main"


def provision_user_defaults(user_id: str) -> None:
    """Seed isolated settings, starter empty-key providers, and folders for a new user."""
    uid = config.validate_user_id(user_id)
    if uid == config.DEFAULT_ADMIN_USER_ID:
        config.ensure_user_dirs(uid)
        return

    now = config.now_cst_iso()
    uid_short = uid.removeprefix("usr_")[:16]
    with get_conn() as conn:
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO user_settings (user_id, key, value_text, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (uid, key, value, now),
            )
        for base_id, name, protocol, base_url, _api_key_enc, fast_model, strong_model, is_default, enabled in DEFAULT_PROVIDERS:
            suffix = base_id.removeprefix("prov_")
            prov_id = f"prov_{uid_short}_{suffix}"
            conn.execute(
                """
                INSERT OR IGNORE INTO llm_providers
                (id, user_id, name, protocol, base_url, api_key_enc, fast_model, strong_model,
                 is_default, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?)
                """,
                (prov_id, uid, name, protocol, base_url, fast_model, strong_model, is_default, enabled, now, now),
            )
    config.ensure_user_dirs(uid)
