from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ProtocolType = Literal["openai", "anthropic", "ollama"]
SearchProviderType = Literal["auto", "deepseek", "zhipu", "bocha", "tavily", "searxng"]
ShareModeType = Literal["none", "all", "selected"]


class LoginRequest(BaseModel):
    password: str = Field(..., min_length=1)
    username: str | None = Field(default=None, max_length=64)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)
    display_name: str = Field(default="", max_length=64)
    invite_code: str = Field(..., min_length=1, max_length=64)


class InviteCreateRequest(BaseModel):
    label: str = Field(default="", max_length=80)
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_days: int | None = Field(default=7, ge=1, le=365)
    access_days: int | None = Field(default=None, ge=1, le=3650)


class UserUpdateRequest(BaseModel):
    enabled: bool | None = None
    quota_cny: float | None = Field(default=None, ge=0.0, le=100_000.0)
    unlimited_quota: bool | None = None
    reset_usage: bool = False
    access_expires_at: str | None = Field(default=None, max_length=64)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6, max_length=128)


class ProviderCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    protocol: ProtocolType
    base_url: str = Field(..., min_length=1, max_length=300)
    api_key: str = ""
    fast_model: str = Field(..., min_length=1, max_length=120)
    strong_model: str = Field(..., min_length=1, max_length=120)
    is_default: bool = False
    enabled: bool = True
    supports_vision: bool | None = None
    share_mode: ShareModeType = "none"
    shared_user_ids: list[str] = Field(default_factory=list)


class ProviderUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    protocol: ProtocolType | None = None
    base_url: str | None = Field(default=None, min_length=1, max_length=300)
    api_key: str | None = None
    clear_api_key: bool = False
    fast_model: str | None = Field(default=None, min_length=1, max_length=120)
    strong_model: str | None = Field(default=None, min_length=1, max_length=120)
    is_default: bool | None = None
    enabled: bool | None = None
    supports_vision: bool | None = None
    share_mode: ShareModeType | None = None
    shared_user_ids: list[str] | None = None


class SettingsUpdateRequest(BaseModel):
    search_provider: SearchProviderType | None = None
    search_api_key: str | None = None
    clear_search_api_key: bool = False
    searxng_base_url: str | None = None
    shared_search_enabled: bool | None = None
    feishu_webhook_url: str | None = None
    feishu_secret: str | None = None
    clear_feishu_secret: bool = False
    bark_url: str | None = None
    clear_bark_url: bool = False
    sft_logging_enabled: bool | None = None
    sft_redact_pii: bool | None = None


class ProfileUpdateRequest(BaseModel):
    content: str


class ChatSendRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=20000)
    space_id: str | None = None
    attachment_ids: list[str] = Field(default_factory=list)
    provider_id: str | None = None


class SpaceCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = ""
    icon: str = "Sparkles"
    memory_md: str = ""


class SpacePromoteRequest(BaseModel):
    topic_hint: str = Field(..., min_length=1, max_length=500)
    suggested_name: str | None = Field(default=None, max_length=80)
    source_msg_id: str | None = None


class SpaceUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = None
    icon: str | None = None
    status: Literal["active", "archived"] | None = None
    board: dict[str, Any] | None = None
    memory_md: str | None = None


class ArtifactCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    content: str = ""
    summary: str = ""
    space_id: str | None = None
    source_type: Literal["agent_generated", "user_upload", "web_clip"] = "user_upload"


class ArtifactUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    content: str | None = None
    summary: str | None = None
    space_id: str | None = None
    move_to_main: bool = False


class ReminderCreateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    detail: str = ""
    trigger_at: str = Field(..., min_length=8)
    kind: Literal["once", "cron"] = "once"
    cron_expr: str | None = None
    space_id: str | None = None
    artifact_id: str | None = None
    channels: list[str] = Field(default_factory=lambda: ["feishu", "web"])


class ReminderUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    detail: str | None = None
    trigger_at: str | None = None
    kind: Literal["once", "cron"] | None = None
    cron_expr: str | None = None
    status: Literal["pending", "sent", "cancelled", "expired"] | None = None
    space_id: str | None = None


class ApprovalResolveRequest(BaseModel):
    decision: Literal["approve", "reject"]
    auto_resume: bool = True
    grant_scope: Literal["space", "task", "once"] = "space"
