PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id                TEXT PRIMARY KEY,
    username          TEXT NOT NULL UNIQUE,
    display_name      TEXT NOT NULL DEFAULT '',
    password_hash     TEXT NOT NULL DEFAULT '',
    role              TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('admin', 'user')),
    enabled           INTEGER NOT NULL DEFAULT 1,
    quota_cny         REAL DEFAULT 3.0,
    used_cny          REAL NOT NULL DEFAULT 0.0,
    quota_reset_at    TEXT,
    access_expires_at TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    last_login_at     TEXT
);

CREATE TABLE IF NOT EXISTS invite_codes (
    id          TEXT PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL DEFAULT '',
    created_by  TEXT REFERENCES users(id) ON DELETE SET NULL,
    max_uses    INTEGER NOT NULL DEFAULT 1,
    used_count  INTEGER NOT NULL DEFAULT 0,
    expires_at  TEXT,
    access_days INTEGER,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id     TEXT NOT NULL,
    key         TEXT NOT NULL,
    value_text  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS system_settings (
    key         TEXT PRIMARY KEY,
    value_text  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_providers (
    id                   TEXT PRIMARY KEY,
    user_id              TEXT NOT NULL DEFAULT 'usr_admin',
    name                 TEXT NOT NULL,
    protocol             TEXT NOT NULL CHECK(protocol IN ('openai', 'anthropic', 'ollama')),
    base_url             TEXT NOT NULL,
    api_key_enc          TEXT NOT NULL DEFAULT '',
    fast_model           TEXT NOT NULL,
    strong_model         TEXT NOT NULL,
    is_default           INTEGER NOT NULL DEFAULT 0,
    enabled              INTEGER NOT NULL DEFAULT 1,
    supports_vision      INTEGER DEFAULT NULL,
    share_mode           TEXT NOT NULL DEFAULT 'none' CHECK(share_mode IN ('none', 'all', 'selected')),
    shared_user_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spaces (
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
);

CREATE TABLE IF NOT EXISTS messages (
    id                TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL DEFAULT 'usr_admin',
    space_id          TEXT REFERENCES spaces(id) ON DELETE CASCADE,
    task_id           TEXT,
    role              TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system_card')),
    content           TEXT NOT NULL,
    attachments_json  TEXT NOT NULL DEFAULT '[]',
    model_used        TEXT,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_scope_time ON messages(space_id, created_at);

CREATE TABLE IF NOT EXISTS conversation_summaries (
    scope_key               TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL DEFAULT 'usr_admin',
    summary_text            TEXT NOT NULL,
    last_summarized_msg_id  TEXT NOT NULL,
    message_count_covered   INTEGER NOT NULL DEFAULT 0,
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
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
);

CREATE TABLE IF NOT EXISTS reminders (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL DEFAULT 'usr_admin',
    space_id           TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    artifact_id        TEXT REFERENCES artifacts(id) ON DELETE SET NULL,
    title              TEXT NOT NULL,
    detail             TEXT NOT NULL DEFAULT '',
    kind               TEXT NOT NULL DEFAULT 'once' CHECK(kind IN ('once', 'cron')),
    trigger_at         TEXT NOT NULL,
    cron_expr          TEXT,
    channels_json      TEXT NOT NULL DEFAULT '["feishu", "web"]',
    status             TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'sent', 'failed', 'cancelled', 'expired')),
    retry_count        INTEGER NOT NULL DEFAULT 0,
    last_triggered_at  TEXT,
    last_error         TEXT,
    created_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(status, trigger_at);

CREATE TABLE IF NOT EXISTS tasks (
    id             TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL DEFAULT 'usr_admin',
    space_id       TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    parent_task_id TEXT,
    root_task_id   TEXT,
    title          TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK(kind IN ('chat_agent', 'space_promote', 'scheduled_job')),
    status         TEXT NOT NULL CHECK(status IN ('running', 'waiting_approval', 'succeeded', 'failed', 'cancelled')),
    steps_json     TEXT NOT NULL DEFAULT '[]',
    error_text     TEXT,
    token_total    INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    finished_at    TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT 'usr_admin',
    task_id      TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    space_id     TEXT,
    action_type  TEXT NOT NULL,
    risk_reason  TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected', 'expired')),
    created_at   TEXT NOT NULL,
    resolved_at  TEXT
);

CREATE TABLE IF NOT EXISTS task_chain_grants (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL DEFAULT 'usr_admin',
    chain_id           TEXT NOT NULL,
    action_type        TEXT NOT NULL,
    source_approval_id TEXT,
    created_at         TEXT NOT NULL,
    UNIQUE(user_id, chain_id, action_type)
);

CREATE INDEX IF NOT EXISTS idx_task_chain_grants_lookup ON task_chain_grants(user_id, chain_id, action_type);

CREATE TABLE IF NOT EXISTS space_action_grants (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL DEFAULT 'usr_admin',
    space_id           TEXT NOT NULL DEFAULT '',
    action_type        TEXT NOT NULL,
    source_approval_id TEXT,
    granted_at         TEXT NOT NULL,
    expires_at         TEXT,
    UNIQUE(user_id, space_id, action_type)
);

CREATE INDEX IF NOT EXISTS idx_space_action_grants_lookup ON space_action_grants(user_id, space_id, action_type);

CREATE TABLE IF NOT EXISTS token_usage_daily (
    date_cst       TEXT NOT NULL,
    user_id        TEXT NOT NULL DEFAULT 'usr_admin',
    provider_id    TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    tool_steps     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (date_cst, user_id, provider_id)
);

CREATE TABLE IF NOT EXISTS usage_log (
    id                      TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL,
    provider_id             TEXT NOT NULL DEFAULT '',
    is_shared               INTEGER NOT NULL DEFAULT 0,
    model                   TEXT NOT NULL,
    pricing_tier            TEXT NOT NULL DEFAULT 'flash',
    fallback_used           INTEGER NOT NULL DEFAULT 0,
    is_peak                 INTEGER NOT NULL DEFAULT 0,
    prompt_tokens           INTEGER NOT NULL DEFAULT 0,
    prompt_cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens       INTEGER NOT NULL DEFAULT 0,
    tokens                  INTEGER NOT NULL DEFAULT 0,
    cost_usd                REAL NOT NULL DEFAULT 0.0,
    cost_cny                REAL NOT NULL DEFAULT 0.0,
    created_at              TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_log_user_time ON usage_log(user_id, created_at);

CREATE TABLE IF NOT EXISTS progress_plans (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL DEFAULT 'usr_admin',
    space_id     TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    task_id      TEXT,
    title        TEXT NOT NULL,
    goal         TEXT NOT NULL DEFAULT '',
    steps_json   TEXT NOT NULL DEFAULT '[]',
    status       TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived')),
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    finished_at  TEXT
);

CREATE TABLE IF NOT EXISTS progress_lessons (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'usr_admin',
    space_id    TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    task_title  TEXT NOT NULL DEFAULT '',
    step_title  TEXT NOT NULL DEFAULT '',
    mistake     TEXT NOT NULL,
    rule        TEXT NOT NULL,
    scope       TEXT NOT NULL DEFAULT 'project' CHECK(scope IN ('project', 'global')),
    resolved    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS credential_vault (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL DEFAULT 'usr_admin',
    label         TEXT NOT NULL,
    domain        TEXT NOT NULL DEFAULT '',
    username_enc  TEXT NOT NULL DEFAULT '',
    secret_enc    TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    space_id      TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_jobs (
    id                    TEXT PRIMARY KEY,
    user_id               TEXT NOT NULL DEFAULT 'usr_admin',
    space_id              TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    name                  TEXT NOT NULL,
    prompt                TEXT NOT NULL,
    cron_expr             TEXT NOT NULL,
    next_run_at           TEXT NOT NULL,
    enabled               INTEGER NOT NULL DEFAULT 1,
    notify_channels_json  TEXT NOT NULL DEFAULT '["feishu", "bark", "web"]',
    notify_on_change_only INTEGER NOT NULL DEFAULT 0,
    max_tokens_per_run    INTEGER NOT NULL DEFAULT 20000,
    max_steps             INTEGER NOT NULL DEFAULT 6,
    last_run_at           TEXT,
    last_status           TEXT,
    last_summary          TEXT,
    last_error            TEXT,
    last_result_hash      TEXT,
    last_task_id          TEXT,
    last_tokens           INTEGER NOT NULL DEFAULT 0,
    run_count             INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_jobs_due ON scheduled_jobs(enabled, next_run_at);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    user_id UNINDEXED,
    source_type UNINDEXED,
    source_id UNINDEXED,
    space_id UNINDEXED,
    title UNINDEXED,
    raw_body UNINDEXED,
    updated_at UNINDEXED,
    search_tokens,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS connectors (
    id                 TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL DEFAULT 'usr_admin',
    provider           TEXT NOT NULL,
    label              TEXT NOT NULL,
    auth_kind          TEXT NOT NULL CHECK(auth_kind IN ('oauth2_pkce', 'api_token')),
    base_url           TEXT NOT NULL DEFAULT '',
    access_token_enc   TEXT NOT NULL DEFAULT '',
    refresh_token_enc  TEXT NOT NULL DEFAULT '',
    client_id          TEXT NOT NULL DEFAULT '',
    client_secret_enc  TEXT NOT NULL DEFAULT '',
    token_expires_at   TEXT,
    scopes_json        TEXT NOT NULL DEFAULT '[]',
    status             TEXT NOT NULL DEFAULT 'pending_oauth' CHECK(status IN ('connected', 'expired', 'revoked', 'pending_oauth')),
    account_meta_json  TEXT NOT NULL DEFAULT '{}',
    space_id           TEXT REFERENCES spaces(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_connectors_provider_status ON connectors(provider, status);

CREATE TABLE IF NOT EXISTS oauth_states (
    state              TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL DEFAULT 'usr_admin',
    connector_id       TEXT NOT NULL REFERENCES connectors(id) ON DELETE CASCADE,
    provider           TEXT NOT NULL,
    code_verifier_enc  TEXT NOT NULL,
    redirect_uri       TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT NOT NULL,
    used               INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_oauth_states_connector ON oauth_states(connector_id, used);

CREATE TABLE IF NOT EXISTS feishu_event_dedup (
    user_id     TEXT NOT NULL DEFAULT 'usr_admin',
    event_id    TEXT NOT NULL,
    event_type  TEXT NOT NULL DEFAULT '',
    sender_id   TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_feishu_event_dedup_time ON feishu_event_dedup(created_at);

CREATE TABLE IF NOT EXISTS tool_call_logs (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'usr_admin',
    tool_name   TEXT NOT NULL,
    success     INTEGER NOT NULL DEFAULT 1,
    is_missing  INTEGER NOT NULL DEFAULT 0,
    error_text  TEXT NOT NULL DEFAULT '',
    task_id     TEXT,
    space_id    TEXT,
    called_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tool_call_logs_time ON tool_call_logs(called_at);
CREATE INDEX IF NOT EXISTS idx_tool_call_logs_user_time ON tool_call_logs(user_id, called_at);
CREATE INDEX IF NOT EXISTS idx_tool_call_logs_missing_time ON tool_call_logs(is_missing, called_at);
