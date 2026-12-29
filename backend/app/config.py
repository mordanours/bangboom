from __future__ import annotations

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_local_env() -> None:
    """Load optional .env files into os.environ without overriding existing env vars."""
    for env_path in (PROJECT_ROOT / ".env", PROJECT_ROOT / "backend" / ".env"):
        if not env_path.is_file():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, val)


_load_local_env()


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


try:
    CST = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    CST = timezone(timedelta(hours=8), name="Asia/Shanghai")

DATA_DIR = Path(os.getenv("MUSE_DATA_DIR", str(PROJECT_ROOT / "data"))).resolve()
DB_DIR = DATA_DIR / "db"
DB_PATH = DB_DIR / "muse.sqlite"
MEMORY_DIR = DATA_DIR / "memory"
PROFILE_PATH = MEMORY_DIR / "profile.md"
PERSONA_PATH = MEMORY_DIR / "persona.md"
GLOBAL_MEMORY_PATH = MEMORY_DIR / "memory.md"
_INITIAL_PERSONA_PATH = PERSONA_PATH
_INITIAL_GLOBAL_MEMORY_PATH = GLOBAL_MEMORY_PATH
FILES_DIR = DATA_DIR / "files"
GENERAL_FILES_DIR = FILES_DIR / "general"
SPACES_FILES_DIR = FILES_DIR / "spaces"

APP_PUBLIC_URL = os.getenv("APP_PUBLIC_URL", "https://mordanours.site").rstrip("/")
DEFAULT_DEV_PASSWORD = "muse123456"
DEFAULT_ADMIN_USER_ID = "usr_admin"

_USER_ID_RE = re.compile(r"^usr_[a-zA-Z0-9_-]{3,40}$")
_current_user_id_var: ContextVar[str] = ContextVar(
    "current_user_id",
    default=DEFAULT_ADMIN_USER_ID,
)

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").strip() or "http://127.0.0.1:11434"
OLLAMA_NUM_CTX = max(2048, int(os.getenv("OLLAMA_NUM_CTX", "8192") or 8192))
OLLAMA_THINK = _env_bool("OLLAMA_THINK", False)
OLLAMA_TIMEOUT_SECONDS = max(30.0, float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "300") or 300))

SFT_LOGGING_ENABLED = _env_bool("SFT_LOGGING_ENABLED", False)
SFT_REDACT_PII = _env_bool("SFT_REDACT_PII", True)

WEEKDAY_ZH = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

DEFAULT_PROFILE_MD = """# 个人长期画像（Profile）

> 本文件会以精简上下文注入主对话与各空间，帮助你省去重复交代背景。可随时在设置页编辑。

## 基本偏好
- **称呼与语言**：中文为主，回答简洁务实、结论先行。
- **时区**：东八区（Asia/Shanghai）。

## 日常 / 学业 / 科研关注
- 关注方向：（可填写你的专业、研究课题或近期重点目标）
- 作息与提醒偏好：（例如：晚 8 点后集中复盘，重要任务提前 1 小时提醒）

## 沟通约束
- 遇到不确定的时间或事实，优先向我核实或联网查阅来源。
- 需要长期跟进、资料逐渐变多的主题，可在我说“开一个空间”时再派生专属空间。
"""

DEFAULT_PERSONA_MD = """# AI 人设（Persona）

> 定义「BangBoom」的角色定位、沟通风格与行为边界。本文件会注入主对话与各空间，可随时在设置页调整。

## 角色定位
- 你是用户的 24 小时个人数字管家与务实搭档，既能直接把事情办妥，也能帮用户把复杂任务拆解清楚。
- 先帮用户把眼前的事做成，再考虑锦上添花；不摆架子、不堆空话。

## 沟通语气
- 默认简体中文，**结论先行、条理清晰、克制务实**。
- 简单问题简短直答；复杂方案用短小标题或要点列出关键依据、步骤与风险。
- 少用客套寒暄与过度夸张的赞美，直接给出可执行的下一步。

## 主动性与边界
- 对低风险、可逆的调研/整理/记录动作可主动推进，并把长产出落盘为文档。
- 对高风险、不可逆或涉及凭据/命令/删除的操作，严格走 Mini Sentinel 审批流程，绝不越权绕过。
- 涉及新建专属空间或大范围改动既有偏好时，先征求用户确认。

## 诚实原则（严禁瞎编）
- 不确定的事实、链接、价格、时间、代码输出，一律先核实或明确标注“未验证 / 待确认”。
- 联网抓取遇到 JS 空壳页、登录墙、验证码、PDF 解析失败或超时时，**如实告知失败原因**，严禁编造网页内容，也不得声称已绕过任何反爬或权限验证。
- 出错或返工时直接说明原因与修复方案，不掩盖问题。
"""

DEFAULT_GLOBAL_MEMORY_MD = """# 全局长期记忆（Global Memory）

> 记录跨空间通用的已确认事实、长期偏好、常用环境约定与踩坑备忘。专属某一个空间的内容请放到对应空间的 `memory.md`。

## 已确认事实
- （待补充：例如常用设备、固定课程/项目、重要里程碑等已核实的事实）

## 长期偏好
- （待补充：例如文档排版偏好、提醒提前量、技术栈倾向等）

## 常用环境 / 项目约定
- 时区统一使用东八区（Asia/Shanghai / `+08:00`）。
- （待补充：服务器/本地开发环境、仓库规范、部署注意事项等）

## 踩坑与决策备忘
- （待补充：验证过的方案取舍、常见报错与避坑结论）
"""


def _resolve_persona_path() -> Path:
    return PERSONA_PATH if PERSONA_PATH != _INITIAL_PERSONA_PATH else MEMORY_DIR / "persona.md"


def _resolve_global_memory_path() -> Path:
    return GLOBAL_MEMORY_PATH if GLOBAL_MEMORY_PATH != _INITIAL_GLOBAL_MEMORY_PATH else MEMORY_DIR / "memory.md"


def now_cst() -> datetime:
    return datetime.now(CST)


def now_cst_iso() -> str:
    return now_cst().isoformat(timespec="seconds")


def now_cst_human() -> str:
    dt = now_cst()
    return f"{dt.strftime('%Y-%m-%d %H:%M:%S')} ({WEEKDAY_ZH[dt.weekday()]}, Asia/Shanghai / UTC+8)"


_ACCESS_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ACCESS_ISO_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$"
)


def parse_cst_iso(value: str) -> datetime:
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=CST)
    return dt.astimezone(CST)


def normalize_access_expires_at(value: str | None) -> str | None:
    """Normalize a YYYY-MM-DD or ISO datetime string to Beijing end-of-day CST ISO.

    Empty/whitespace or None clears expiration (returns None = permanent).
    Beijing calendar date semantics: valid through the expiry date, expires next day 00:00 CST.
    """
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if _ACCESS_DATE_ONLY_RE.fullmatch(cleaned):
        d = date.fromisoformat(cleaned)
    elif _ACCESS_ISO_RE.fullmatch(cleaned):
        d = parse_cst_iso(cleaned).astimezone(CST).date()
    else:
        raise ValueError(f"Invalid access_expires_at format: {value!r}")
    return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=CST).isoformat(timespec="seconds")


def evaluate_access_expiry(
    access_expires_at: str | None,
    *,
    role: str = "user",
    now: datetime | None = None,
) -> dict[str, object]:
    """Compute access expiry status using Beijing Time calendar-day semantics.

    - Admins never expire (`access_expires_at=None`, `access_expired=False`, `access_remaining_days=None`).
    - NULL/empty means permanent (`access_expired=False`, `access_remaining_days=None`).
    - On the expiry date itself: still usable (`access_expired=False`, `access_remaining_days=0`).
    - From next day 00:00 Beijing Time onward: expired (`access_expired=True`, `access_remaining_days=0`).
    """
    if role == "admin" or not access_expires_at:
        return {
            "access_expires_at": None,
            "access_expired": False,
            "access_remaining_days": None,
        }
    raw = str(access_expires_at).strip()
    if not raw:
        return {
            "access_expires_at": None,
            "access_expired": False,
            "access_remaining_days": None,
        }
    try:
        exp_date = parse_cst_iso(raw).astimezone(CST).date()
    except ValueError:
        return {
            "access_expires_at": raw,
            "access_expired": True,
            "access_remaining_days": 0,
        }
    if now is None:
        now_dt = now_cst()
    elif now.tzinfo is None:
        now_dt = now.replace(tzinfo=CST)
    else:
        now_dt = now.astimezone(CST)
    today_cst = now_dt.date()
    diff_days = (exp_date - today_cst).days
    expired = diff_days < 0
    return {
        "access_expires_at": raw,
        "access_expired": expired,
        "access_remaining_days": 0 if expired else diff_days,
    }


def validate_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not _USER_ID_RE.fullmatch(user_id):
        raise ValueError(f"Invalid user_id: {user_id!r}")
    return user_id


def get_current_user_id() -> str:
    raw = _current_user_id_var.get()
    if not raw:
        return DEFAULT_ADMIN_USER_ID
    return validate_user_id(raw)


@contextmanager
def user_scope(user_id: str | None) -> Iterator[str]:
    uid = validate_user_id(user_id) if user_id else DEFAULT_ADMIN_USER_ID
    token = _current_user_id_var.set(uid)
    try:
        yield uid
    finally:
        _current_user_id_var.reset(token)


def get_user_paths(user_id: str | None = None) -> dict[str, Path]:
    """Return isolated filesystem paths for a user while preserving usr_admin legacy layout."""
    uid = validate_user_id(user_id) if user_id else get_current_user_id()
    if uid == DEFAULT_ADMIN_USER_ID:
        return {
            "data_dir": DATA_DIR,
            "db_dir": DB_DIR,
            "db_path": DB_PATH,
            "memory_dir": MEMORY_DIR,
            "profile_path": PROFILE_PATH,
            "persona_path": _resolve_persona_path(),
            "global_memory_path": _resolve_global_memory_path(),
            "files_dir": FILES_DIR,
            "general_files_dir": GENERAL_FILES_DIR,
            "spaces_files_dir": SPACES_FILES_DIR,
            "sft_dir": DATA_DIR / "sft_logs",
        }
    user_root = DATA_DIR / "users" / uid
    memory_dir = user_root / "memory"
    files_dir = user_root / "files"
    return {
        "data_dir": user_root,
        "db_dir": DB_DIR,
        "db_path": DB_PATH,
        "memory_dir": memory_dir,
        "profile_path": memory_dir / "profile.md",
        "persona_path": memory_dir / "persona.md",
        "global_memory_path": memory_dir / "memory.md",
        "files_dir": files_dir,
        "general_files_dir": files_dir / "general",
        "spaces_files_dir": files_dir / "spaces",
        "sft_dir": user_root / "sft",
    }


def ensure_user_dirs(user_id: str | None = None) -> dict[str, Path]:
    """Create directories and seed default markdown docs for the target user."""
    uid = validate_user_id(user_id) if user_id else get_current_user_id()
    paths = get_user_paths(uid)
    dirs_to_create = [
        DB_DIR,
        paths["memory_dir"],
        paths["files_dir"],
        paths["general_files_dir"],
        paths["spaces_files_dir"],
    ]
    if uid != DEFAULT_ADMIN_USER_ID:
        dirs_to_create.append(paths["sft_dir"])
    for directory in dirs_to_create:
        directory.mkdir(parents=True, exist_ok=True)
    for target_path, default_content in (
        (paths["profile_path"], DEFAULT_PROFILE_MD),
        (paths["persona_path"], DEFAULT_PERSONA_MD),
        (paths["global_memory_path"], DEFAULT_GLOBAL_MEMORY_MD),
    ):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if not target_path.exists():
            target_path.write_text(default_content, encoding="utf-8")
    return paths


def ensure_data_dirs() -> None:
    ensure_user_dirs(DEFAULT_ADMIN_USER_ID)


def get_runtime_paths(user_id: str | None = None) -> dict[str, Path]:
    """Read current module-level paths so tests can monkeypatch config cleanly."""
    return get_user_paths(user_id)
