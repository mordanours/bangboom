from __future__ import annotations

import asyncio
import importlib
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config  # noqa: E402
from app.db import database  # noqa: E402


def _install_optional_stubs() -> list[str]:
    """Install minimal stubs for optional third-party deps only if missing in host Python."""
    injected: list[str] = []

    def _missing(mod_name: str) -> bool:
        if mod_name in sys.modules:
            return False
        try:
            importlib.import_module(mod_name)
            return False
        except ModuleNotFoundError:
            return True

    if _missing("pydantic"):
        pyd_stub = types.ModuleType("pydantic")

        class _FieldInfo:
            def __init__(self, default: Any = None, default_factory: Any = None, **kwargs: Any) -> None:
                self.default = default
                self.default_factory = default_factory
                self.kwargs = kwargs

        def _Field(default: Any = ..., *, default_factory: Any = None, **kwargs: Any) -> Any:
            return _FieldInfo(default=default, default_factory=default_factory, **kwargs)

        class _BaseModel:
            def __init__(self, **kwargs: Any) -> None:
                self.model_fields_set: set[str] = set(kwargs.keys())
                annotations: dict[str, Any] = {}
                for cls in reversed(type(self).__mro__):
                    annotations.update(getattr(cls, "__annotations__", {}))
                for field_name in annotations:
                    if field_name in kwargs:
                        setattr(self, field_name, kwargs[field_name])
                        continue
                    default = getattr(type(self), field_name, None)
                    if isinstance(default, _FieldInfo):
                        if default.default_factory is not None:
                            setattr(self, field_name, default.default_factory())
                        elif default.default is not ...:
                            setattr(self, field_name, default.default)
                        else:
                            setattr(self, field_name, None)
                    else:
                        setattr(self, field_name, default)

        pyd_stub.BaseModel = _BaseModel  # type: ignore[attr-defined]
        pyd_stub.Field = _Field  # type: ignore[attr-defined]
        sys.modules["pydantic"] = pyd_stub
        injected.append("pydantic")

    if _missing("fastapi"):
        fa_stub = types.ModuleType("fastapi")
        fa_sec_stub = types.ModuleType("fastapi.security")

        class _HTTPException(Exception):
            def __init__(self, status_code: int, detail: Any = None) -> None:
                super().__init__(str(detail))
                self.status_code = status_code
                self.detail = detail

        class _APIRouter:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def _deco(self, *args: Any, **kwargs: Any):
                def _wrap(fn):
                    return fn

                return _wrap

            get = post = put = patch = delete = _deco

        class _Status:
            HTTP_400_BAD_REQUEST = 400
            HTTP_401_UNAUTHORIZED = 401
            HTTP_402_PAYMENT_REQUIRED = 402
            HTTP_403_FORBIDDEN = 403
            HTTP_404_NOT_FOUND = 404
            HTTP_409_CONFLICT = 409
            HTTP_429_TOO_MANY_REQUESTS = 429
            HTTP_500_INTERNAL_SERVER_ERROR = 500

        fa_stub.APIRouter = _APIRouter  # type: ignore[attr-defined]
        fa_stub.Depends = lambda dep=None: dep  # type: ignore[attr-defined]
        fa_stub.HTTPException = _HTTPException  # type: ignore[attr-defined]
        fa_stub.Query = lambda default=None, **kw: default  # type: ignore[attr-defined]
        fa_stub.Request = object  # type: ignore[attr-defined]
        fa_stub.WebSocket = object  # type: ignore[attr-defined]
        fa_stub.WebSocketDisconnect = Exception  # type: ignore[attr-defined]
        fa_stub.status = _Status  # type: ignore[attr-defined]

        fa_sec_stub.HTTPAuthorizationCredentials = object  # type: ignore[attr-defined]
        fa_sec_stub.HTTPBearer = lambda **kw: object()  # type: ignore[attr-defined]

        sys.modules["fastapi"] = fa_stub
        sys.modules["fastapi.security"] = fa_sec_stub
        injected.extend(["fastapi", "fastapi.security"])

    if _missing("httpx"):
        httpx_stub = types.ModuleType("httpx")
        httpx_stub.AsyncBaseTransport = object  # type: ignore[attr-defined]
        httpx_stub.Timeout = lambda *a, **k: None  # type: ignore[attr-defined]
        sys.modules["httpx"] = httpx_stub
        injected.append("httpx")

    if _missing("jwt"):
        jwt_stub = types.ModuleType("jwt")

        class _PyJWTError(Exception):
            pass

        jwt_stub.PyJWTError = _PyJWTError  # type: ignore[attr-defined]
        jwt_stub.encode = lambda payload, secret, algorithm="HS256": "stub-token"  # type: ignore[attr-defined]
        jwt_stub.decode = lambda token, secret, algorithms=None: {}  # type: ignore[attr-defined]
        sys.modules["jwt"] = jwt_stub
        injected.append("jwt")

    if _missing("cryptography"):
        crypto_stub = types.ModuleType("cryptography")
        fernet_stub = types.ModuleType("cryptography.fernet")

        class _InvalidToken(Exception):
            pass

        class _Fernet:
            def __init__(self, key: bytes) -> None:
                self._key = key

            @staticmethod
            def generate_key() -> bytes:
                return b"stub-fernet-key"

            def encrypt(self, data: bytes) -> bytes:
                return b"enc:" + data

            def decrypt(self, token: bytes) -> bytes:
                if token.startswith(b"enc:"):
                    return token[4:]
                raise _InvalidToken()

        fernet_stub.Fernet = _Fernet  # type: ignore[attr-defined]
        fernet_stub.InvalidToken = _InvalidToken  # type: ignore[attr-defined]
        sys.modules["cryptography"] = crypto_stub
        sys.modules["cryptography.fernet"] = fernet_stub
        injected.extend(["cryptography", "cryptography.fernet"])

    if "fastapi" in injected and "app.services.pc_bridge" not in sys.modules:
        pc_stub = types.ModuleType("app.services.pc_bridge")
        pc_stub.get_bridge_status = lambda **kw: {"connected": False}  # type: ignore[attr-defined]
        pc_stub.BridgeOfflineError = RuntimeError  # type: ignore[attr-defined]
        pc_stub.BridgeRPCError = RuntimeError  # type: ignore[attr-defined]

        async def _disconnect_active_session(*, user_id: str | None = None) -> None:
            return None

        pc_stub.disconnect_active_session = _disconnect_active_session  # type: ignore[attr-defined]
        sys.modules["app.services.pc_bridge"] = pc_stub
        injected.append("app.services.pc_bridge")

    return injected


class TestAccessExpiryHelpersAndMigration(unittest.TestCase):
    """Verify CST date normalization, boundary evaluation, and legacy DB migration."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        data_dir = Path(self._tmpdir.name) / "data"
        self._orig_paths = {
            "DATA_DIR": config.DATA_DIR,
            "DB_DIR": config.DB_DIR,
            "DB_PATH": config.DB_PATH,
            "MEMORY_DIR": config.MEMORY_DIR,
            "PROFILE_PATH": config.PROFILE_PATH,
            "PERSONA_PATH": config.PERSONA_PATH,
            "GLOBAL_MEMORY_PATH": config.GLOBAL_MEMORY_PATH,
            "FILES_DIR": config.FILES_DIR,
            "GENERAL_FILES_DIR": config.GENERAL_FILES_DIR,
            "SPACES_FILES_DIR": config.SPACES_FILES_DIR,
        }
        config.DATA_DIR = data_dir
        config.DB_DIR = data_dir / "db"
        config.DB_PATH = data_dir / "db" / "muse.sqlite"
        config.MEMORY_DIR = data_dir / "memory"
        config.PROFILE_PATH = data_dir / "memory" / "profile.md"
        config.PERSONA_PATH = data_dir / "memory" / "persona.md"
        config.GLOBAL_MEMORY_PATH = data_dir / "memory" / "memory.md"
        config.FILES_DIR = data_dir / "files"
        config.GENERAL_FILES_DIR = data_dir / "files" / "general"
        config.SPACES_FILES_DIR = data_dir / "files" / "spaces"

    def tearDown(self) -> None:
        for attr, val in self._orig_paths.items():
            setattr(config, attr, val)
        self._tmpdir.cleanup()

    def test_normalize_access_expires_at(self) -> None:
        self.assertIsNone(config.normalize_access_expires_at(None))
        self.assertIsNone(config.normalize_access_expires_at(""))
        self.assertIsNone(config.normalize_access_expires_at("   "))
        self.assertEqual(
            config.normalize_access_expires_at("2026-12-31"),
            "2026-12-31T23:59:59+08:00",
        )
        self.assertEqual(
            config.normalize_access_expires_at("2026-12-31T10:15:00+08:00"),
            "2026-12-31T23:59:59+08:00",
        )
        # UTC 2026-12-31T16:30:00Z is 2027-01-01 00:30:00 Beijing Time
        self.assertEqual(
            config.normalize_access_expires_at("2026-12-31T16:30:00Z"),
            "2027-01-01T23:59:59+08:00",
        )
        for bad in ("2026-02-30", "2026-13-01", "not-a-date", "20261231"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    config.normalize_access_expires_at(bad)

    def test_beijing_day_boundary_semantics(self) -> None:
        exp = config.normalize_access_expires_at("2026-12-29")
        assert exp is not None

        # Same day 23:59:59.999999 CST -> still valid (remaining_days = 0)
        end_of_day = datetime(2026, 12, 29, 23, 59, 59, 999999, tzinfo=config.CST)
        res_same_day = config.evaluate_access_expiry(exp, role="user", now=end_of_day)
        self.assertFalse(res_same_day["access_expired"])
        self.assertEqual(res_same_day["access_remaining_days"], 0)

        # Next day 00:00:00 CST -> expired
        next_day_midnight = datetime(2026, 12, 30, 0, 0, 0, tzinfo=config.CST)
        res_next_day = config.evaluate_access_expiry(exp, role="user", now=next_day_midnight)
        self.assertTrue(res_next_day["access_expired"])
        self.assertEqual(res_next_day["access_remaining_days"], 0)

        # UTC equivalent of 2026-12-30 00:00:00 CST is 2026-12-29 16:00:00 UTC -> expired
        utc_midnight_cst = datetime(2026, 12, 29, 16, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(config.evaluate_access_expiry(exp, role="user", now=utc_midnight_cst)["access_expired"])
        # 1 second before (2026-12-29 15:59:59 UTC == 2026-12-29 23:59:59 CST) -> still valid
        utc_before = datetime(2026, 12, 29, 15, 59, 59, tzinfo=timezone.utc)
        self.assertFalse(config.evaluate_access_expiry(exp, role="user", now=utc_before)["access_expired"])

        # Future date (7 days later)
        earlier = datetime(2026, 12, 22, 12, 0, 0, tzinfo=config.CST)
        res_future = config.evaluate_access_expiry(exp, role="user", now=earlier)
        self.assertFalse(res_future["access_expired"])
        self.assertEqual(res_future["access_remaining_days"], 7)

        # Admin never expires even if given a past date
        res_admin = config.evaluate_access_expiry(exp, role="admin", now=next_day_midnight)
        self.assertIsNone(res_admin["access_expires_at"])
        self.assertFalse(res_admin["access_expired"])
        self.assertIsNone(res_admin["access_remaining_days"])

    def test_legacy_db_migration_adds_nullable_access_expires_at(self) -> None:
        config.DB_DIR.mkdir(parents=True, exist_ok=True)
        now = config.now_cst_iso()
        conn = sqlite3.connect(config.DB_PATH)
        conn.executescript(
            f"""
            CREATE TABLE users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'user',
                enabled INTEGER NOT NULL DEFAULT 1,
                quota_cny REAL DEFAULT 3.0,
                used_cny REAL NOT NULL DEFAULT 0.0,
                quota_reset_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_login_at TEXT
            );
            CREATE TABLE invite_codes (
                id TEXT PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL DEFAULT '',
                created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
                max_uses INTEGER NOT NULL DEFAULT 1,
                used_count INTEGER NOT NULL DEFAULT 0,
                expires_at TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            INSERT INTO users (id, username, display_name, password_hash, role, enabled, quota_cny, used_cny, created_at, updated_at)
            VALUES ('usr_admin', 'admin', '管理员', '', 'admin', 1, NULL, 0.0, '{now}', '{now}');
            INSERT INTO users (id, username, display_name, password_hash, role, enabled, quota_cny, used_cny, created_at, updated_at)
            VALUES ('usr_legacy1', 'bob', 'Bob', 'hash', 'user', 1, 3.0, 0.0, '{now}', '{now}');
            INSERT INTO invite_codes (id, code, label, created_by, max_uses, used_count, expires_at, enabled, created_at)
            VALUES ('inv_legacy1', 'BB-LEGA-CY01', '存量码', 'usr_admin', 5, 0, '2027-01-15T12:00:00+08:00', 1, '{now}');
            """
        )
        conn.commit()
        conn.close()

        database.init_db()
        with database.get_conn() as conn2:
            user_cols = {r["name"] for r in conn2.execute("PRAGMA table_info(users)").fetchall()}
            self.assertIn("access_expires_at", user_cols)
            invite_cols = {r["name"] for r in conn2.execute("PRAGMA table_info(invite_codes)").fetchall()}
            self.assertIn("access_days", invite_cols)
            bob = conn2.execute(
                "SELECT access_expires_at, enabled FROM users WHERE id = 'usr_legacy1'"
            ).fetchone()
            self.assertIsNone(bob["access_expires_at"])
            self.assertEqual(bob["enabled"], 1)
            inv = conn2.execute(
                "SELECT access_days, expires_at FROM invite_codes WHERE id = 'inv_legacy1'"
            ).fetchone()
            self.assertIsNone(inv["access_days"])
            self.assertEqual(inv["expires_at"], "2027-01-15T12:00:00+08:00")


class TestMemberAccessExpiryAPIAndGating(unittest.TestCase):
    """End-to-end tests for update_user fields_set, admin protection, /me, and shared-quota gating."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        data_dir = Path(self._tmpdir.name) / "data"
        self._orig_paths = {
            "DATA_DIR": config.DATA_DIR,
            "DB_DIR": config.DB_DIR,
            "DB_PATH": config.DB_PATH,
            "MEMORY_DIR": config.MEMORY_DIR,
            "PROFILE_PATH": config.PROFILE_PATH,
            "PERSONA_PATH": config.PERSONA_PATH,
            "GLOBAL_MEMORY_PATH": config.GLOBAL_MEMORY_PATH,
            "FILES_DIR": config.FILES_DIR,
            "GENERAL_FILES_DIR": config.GENERAL_FILES_DIR,
            "SPACES_FILES_DIR": config.SPACES_FILES_DIR,
        }
        config.DATA_DIR = data_dir
        config.DB_DIR = data_dir / "db"
        config.DB_PATH = data_dir / "db" / "muse.sqlite"
        config.MEMORY_DIR = data_dir / "memory"
        config.PROFILE_PATH = data_dir / "memory" / "profile.md"
        config.PERSONA_PATH = data_dir / "memory" / "persona.md"
        config.GLOBAL_MEMORY_PATH = data_dir / "memory" / "memory.md"
        config.FILES_DIR = data_dir / "files"
        config.GENERAL_FILES_DIR = data_dir / "files" / "general"
        config.SPACES_FILES_DIR = data_dir / "files" / "spaces"
        database.init_db()

        self._injected = _install_optional_stubs()
        self.fastapi = importlib.import_module("fastapi")
        self.schemas = importlib.import_module("app.models.schemas")
        self.llm_router = importlib.import_module("app.services.llm_router")
        self.sec = importlib.import_module("app.services.security")
        self.auth_router = importlib.import_module("app.routers.auth")

        self.admin_ctx = {
            "user_id": config.DEFAULT_ADMIN_USER_ID,
            "id": config.DEFAULT_ADMIN_USER_ID,
            "username": "admin",
            "display_name": "管理员",
            "role": "admin",
        }

    def tearDown(self) -> None:
        if self._injected:
            for mod_name in (
                "app.routers.auth",
                "app.models.schemas",
                "app.services.llm_router",
                "app.services.security",
            ):
                sys.modules.pop(mod_name, None)
            for mod_name in self._injected:
                sys.modules.pop(mod_name, None)
        for attr, val in self._orig_paths.items():
            setattr(config, attr, val)
        self._tmpdir.cleanup()

    def _create_member(
        self,
        uid: str,
        username: str,
        *,
        quota_cny: float | None = 3.0,
        access_expires_at: str | None = None,
    ) -> None:
        now = config.now_cst_iso()
        with database.get_conn() as conn:
            conn.execute(
                """
                INSERT INTO users
                (id, username, display_name, password_hash, role, enabled, quota_cny, used_cny,
                 access_expires_at, created_at, updated_at)
                VALUES (?, ?, ?, 'hash', 'user', 1, ?, 0.0, ?, ?, ?)
                """,
                (uid, username, username.title(), quota_cny, access_expires_at, now, now),
            )
        database.provision_user_defaults(uid)

    def _enable_shared_provider(self) -> None:
        with database.get_conn() as conn:
            conn.execute(
                """
                UPDATE llm_providers
                SET api_key_enc = ?, share_mode = 'all'
                WHERE id = 'prov_deepseek' AND user_id = 'usr_admin'
                """,
                (self.sec.encrypt_secret("sk-admin-shared-key"),),
            )

    def test_update_user_set_preserve_and_clear_with_fields_set(self) -> None:
        self._create_member("usr_alice01", "alice", quota_cny=3.0)
        today = config.now_cst().date()
        future_ymd = (today + timedelta(days=10)).isoformat()

        # 1. Set expiry date with YYYY-MM-DD -> normalized to CST end-of-day ISO
        res1 = asyncio.run(
            self.auth_router.update_user(
                "usr_alice01",
                self.schemas.UserUpdateRequest(access_expires_at=future_ymd),
                self.admin_ctx,
            )
        )
        self.assertEqual(res1["access_expires_at"], f"{future_ymd}T23:59:59+08:00")
        self.assertFalse(res1["access_expired"])
        self.assertEqual(res1["access_remaining_days"], 10)

        # 2. Update quota WITHOUT passing access_expires_at -> expiry MUST remain untouched
        res2 = asyncio.run(
            self.auth_router.update_user(
                "usr_alice01",
                self.schemas.UserUpdateRequest(quota_cny=15.0),
                self.admin_ctx,
            )
        )
        self.assertAlmostEqual(res2["quota_cny"], 15.0)
        self.assertEqual(res2["access_expires_at"], f"{future_ymd}T23:59:59+08:00")
        self.assertFalse(res2["access_expired"])

        # 3. Clear expiry by explicitly passing access_expires_at=None -> becomes NULL (permanent)
        res3 = asyncio.run(
            self.auth_router.update_user(
                "usr_alice01",
                self.schemas.UserUpdateRequest(access_expires_at=None),
                self.admin_ctx,
            )
        )
        self.assertIsNone(res3["access_expires_at"])
        self.assertFalse(res3["access_expired"])
        self.assertIsNone(res3["access_remaining_days"])

        # 4. Set again and clear with empty string ""
        asyncio.run(
            self.auth_router.update_user(
                "usr_alice01",
                self.schemas.UserUpdateRequest(access_expires_at=future_ymd),
                self.admin_ctx,
            )
        )
        res4 = asyncio.run(
            self.auth_router.update_user(
                "usr_alice01",
                self.schemas.UserUpdateRequest(access_expires_at=""),
                self.admin_ctx,
            )
        )
        self.assertIsNone(res4["access_expires_at"])
        self.assertFalse(res4["access_expired"])

        # 5. Invalid date raises HTTP 400
        with self.assertRaises(self.fastapi.HTTPException) as ctx:
            asyncio.run(
                self.auth_router.update_user(
                    "usr_alice01",
                    self.schemas.UserUpdateRequest(access_expires_at="2026-02-31"),
                    self.admin_ctx,
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("YYYY-MM-DD", str(ctx.exception.detail))

    def test_admin_cannot_have_expiry_set(self) -> None:
        future_ymd = (config.now_cst().date() + timedelta(days=5)).isoformat()
        with self.assertRaises(self.fastapi.HTTPException) as ctx:
            asyncio.run(
                self.auth_router.update_user(
                    config.DEFAULT_ADMIN_USER_ID,
                    self.schemas.UserUpdateRequest(access_expires_at=future_ymd),
                    self.admin_ctx,
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("管理员", str(ctx.exception.detail))

        # Updating admin without setting expiry still succeeds and stays permanent
        res = asyncio.run(
            self.auth_router.update_user(
                config.DEFAULT_ADMIN_USER_ID,
                self.schemas.UserUpdateRequest(enabled=True),
                self.admin_ctx,
            )
        )
        self.assertIsNone(res["access_expires_at"])
        self.assertFalse(res["access_expired"])

    def test_list_users_and_me_return_expiry_state(self) -> None:
        yesterday = (config.now_cst().date() - timedelta(days=1)).isoformat()
        exp_iso = config.normalize_access_expires_at(yesterday)
        self._create_member("usr_exp0001", "expired_user", access_expires_at=exp_iso)

        listed = asyncio.run(self.auth_router.list_users(self.admin_ctx))
        by_id = {u["id"]: u for u in listed["users"]}
        self.assertTrue(by_id["usr_exp0001"]["access_expired"])
        self.assertEqual(by_id["usr_exp0001"]["access_expires_at"], exp_iso)
        self.assertEqual(by_id["usr_exp0001"]["access_remaining_days"], 0)
        self.assertFalse(by_id[config.DEFAULT_ADMIN_USER_ID]["access_expired"])

        # /api/auth/me exposes expiry status without blocking login/session
        db_user = self.sec.get_user_by_id("usr_exp0001")
        assert db_user is not None
        me_res = asyncio.run(
            self.auth_router.me(
                {
                    "user_id": db_user["id"],
                    "id": db_user["id"],
                    "username": db_user["username"],
                    "display_name": db_user["display_name"],
                    "role": db_user["role"],
                    "access_expires_at": db_user["access_expires_at"],
                }
            )
        )
        self.assertTrue(me_res["access_expired"])
        self.assertEqual(me_res["access_expires_at"], exp_iso)
        self.assertEqual(me_res["access_remaining_days"], 0)

    def test_expired_blocks_shared_quota_even_when_unlimited_but_allows_own_key(self) -> None:
        self._enable_shared_provider()
        today = config.now_cst().date()
        yesterday_iso = config.normalize_access_expires_at((today - timedelta(days=1)).isoformat())
        today_iso = config.normalize_access_expires_at(today.isoformat())
        future_iso = config.normalize_access_expires_at((today + timedelta(days=7)).isoformat())

        # Expired user with normal quota
        self._create_member("usr_exp_std", "exp_std", quota_cny=10.0, access_expires_at=yesterday_iso)
        # Expired user with unlimited quota (NULL) -> MUST STILL BE BLOCKED on shared path
        self._create_member("usr_exp_unlim", "exp_unlim", quota_cny=None, access_expires_at=yesterday_iso)
        # Active user expiring today -> still allowed
        self._create_member("usr_today01", "today_ok", quota_cny=10.0, access_expires_at=today_iso)
        # Active user expiring in 7 days -> allowed
        self._create_member("usr_future1", "future_ok", quota_cny=10.0, access_expires_at=future_iso)
        # Permanent user -> allowed
        self._create_member("usr_perm001", "perm_ok", quota_cny=10.0, access_expires_at=None)

        for uid in ("usr_exp_std", "usr_exp_unlim"):
            with self.assertRaises(self.llm_router.AccountExpiredError) as ctx:
                self.llm_router.check_user_quota(user_id=uid)
            self.assertIsInstance(ctx.exception, self.llm_router.QuotaExceededError)
            self.assertEqual(str(ctx.exception), "账号已到期，请联系管理员续期")

        # Unexpired, permanent, and admin users pass
        for uid in ("usr_today01", "usr_future1", "usr_perm001", config.DEFAULT_ADMIN_USER_ID):
            self.llm_router.check_user_quota(user_id=uid)

        # Even if admin row was manually tampered with a past date, admin is still unaffected
        with database.get_conn() as conn:
            conn.execute(
                "UPDATE users SET access_expires_at = ? WHERE id = ?",
                (yesterday_iso, config.DEFAULT_ADMIN_USER_ID),
            )
        self.llm_router.check_user_quota(user_id=config.DEFAULT_ADMIN_USER_ID)

        # stream_turn blocks expired user on shared provider before making any adapter call
        called = {"adapter": False}

        class _FakeAdapter:
            async def stream_turn(self, **kwargs: Any):
                called["adapter"] = True
                return self.llm_router.LLMResponse(content="ok", model="deepseek-flash")

        fake_adapter = _FakeAdapter()
        fake_adapter.llm_router = self.llm_router  # type: ignore[attr-defined]
        orig_adapter = self.llm_router.ADAPTERS["openai"]
        self.llm_router.ADAPTERS["openai"] = fake_adapter
        try:
            with self.assertRaises(self.llm_router.AccountExpiredError) as ctx:
                asyncio.run(
                    self.llm_router.stream_turn(
                        messages=[{"role": "user", "content": "hi"}],
                        user_id="usr_exp_std",
                    )
                )
            self.assertEqual(str(ctx.exception), "账号已到期，请联系管理员续期")
            self.assertFalse(called["adapter"])

            # Once the expired user configures their OWN API key, shared quota path is not used -> NOT blocked
            with database.get_conn() as conn:
                conn.execute(
                    "UPDATE llm_providers SET api_key_enc = ? WHERE user_id = 'usr_exp_std' AND is_default = 1",
                    (self.sec.encrypt_secret("sk-user-own-key-123"),),
                )
            prov = self.llm_router.load_provider(None, user_id="usr_exp_std")
            self.assertFalse(prov["is_shared"])
            resp = asyncio.run(
                self.llm_router.stream_turn(
                    messages=[{"role": "user", "content": "hi"}],
                    user_id="usr_exp_std",
                )
            )
            self.assertTrue(called["adapter"])
            self.assertEqual(resp.content, "ok")
        finally:
            self.llm_router.ADAPTERS["openai"] = orig_adapter

    def test_invite_registration_auto_sets_access_expiry_three_modes_and_admin_override(self) -> None:
        self.sec.reset_rate_limiter()
        fake_req = types.SimpleNamespace(
            client=types.SimpleNamespace(host="127.0.0.1"),
            headers={},
        )
        today_cst = config.now_cst().date()

        # Mode 1: invite with explicit access_days (e.g. 14 days, expires_days=7)
        inv1 = asyncio.run(
            self.auth_router.create_invite(
                self.schemas.InviteCreateRequest(
                    label="试用14天",
                    max_uses=2,
                    expires_days=7,
                    access_days=14,
                ),
                self.admin_ctx,
            )
        )
        self.assertEqual(inv1["access_days"], 14)
        self.assertIsNotNone(inv1["expires_at"])

        reg1 = asyncio.run(
            self.auth_router.register(
                self.schemas.RegisterRequest(
                    username="user_days14",
                    password="password123",
                    display_name="Days14",
                    invite_code=inv1["code"],
                ),
                fake_req,
            )
        )
        expected_ymd1 = (today_cst + timedelta(days=14)).isoformat()
        expected_iso1 = f"{expected_ymd1}T23:59:59+08:00"
        self.assertEqual(reg1["user"]["access_expires_at"], expected_iso1)
        self.assertFalse(reg1["user"]["access_expired"])
        self.assertEqual(reg1["user"]["access_remaining_days"], 14)
        db_u1 = self.sec.get_user_by_id(reg1["user"]["id"])
        assert db_u1 is not None
        self.assertEqual(db_u1["access_expires_at"], expected_iso1)

        # Mode 2: legacy / unset access_days with expires_at set -> inherits expires_at Beijing date
        inv2 = asyncio.run(
            self.auth_router.create_invite(
                self.schemas.InviteCreateRequest(
                    label="存量继承截止日",
                    max_uses=2,
                    expires_days=5,
                    access_days=None,
                ),
                self.admin_ctx,
            )
        )
        self.assertIsNone(inv2["access_days"])
        self.assertIsNotNone(inv2["expires_at"])
        expected_iso2 = config.normalize_access_expires_at(inv2["expires_at"])

        reg2 = asyncio.run(
            self.auth_router.register(
                self.schemas.RegisterRequest(
                    username="user_inherit",
                    password="password123",
                    display_name="Inherit",
                    invite_code=inv2["code"],
                ),
                fake_req,
            )
        )
        self.assertEqual(reg2["user"]["access_expires_at"], expected_iso2)
        self.assertFalse(reg2["user"]["access_expired"])
        self.assertEqual(reg2["user"]["access_remaining_days"], 5)
        db_u2 = self.sec.get_user_by_id(reg2["user"]["id"])
        assert db_u2 is not None
        self.assertEqual(db_u2["access_expires_at"], expected_iso2)

        # Mode 3: both access_days and expires_at are NULL -> permanent
        inv3 = asyncio.run(
            self.auth_router.create_invite(
                self.schemas.InviteCreateRequest(
                    label="长期码",
                    max_uses=2,
                    expires_days=None,
                    access_days=None,
                ),
                self.admin_ctx,
            )
        )
        self.assertIsNone(inv3["expires_at"])
        self.assertIsNone(inv3["access_days"])

        reg3 = asyncio.run(
            self.auth_router.register(
                self.schemas.RegisterRequest(
                    username="user_forever",
                    password="password123",
                    display_name="Forever",
                    invite_code=inv3["code"],
                ),
                fake_req,
            )
        )
        self.assertIsNone(reg3["user"]["access_expires_at"])
        self.assertFalse(reg3["user"]["access_expired"])
        self.assertIsNone(reg3["user"]["access_remaining_days"])
        db_u3 = self.sec.get_user_by_id(reg3["user"]["id"])
        assert db_u3 is not None
        self.assertIsNone(db_u3["access_expires_at"])

        # list_invites exposes access_days for all created invites
        listed_invites = asyncio.run(self.auth_router.list_invites(self.admin_ctx))["invites"]
        by_code = {item["code"]: item for item in listed_invites}
        self.assertEqual(by_code[inv1["code"]]["access_days"], 14)
        self.assertIsNone(by_code[inv2["code"]]["access_days"])
        self.assertIsNone(by_code[inv3["code"]]["access_days"])

        # Admin subsequently modifies user_days14 expiry -> admin value stays authoritative
        override_ymd = (today_cst + timedelta(days=60)).isoformat()
        updated = asyncio.run(
            self.auth_router.update_user(
                reg1["user"]["id"],
                self.schemas.UserUpdateRequest(access_expires_at=override_ymd),
                self.admin_ctx,
            )
        )
        self.assertEqual(updated["access_expires_at"], f"{override_ymd}T23:59:59+08:00")
        self.assertEqual(updated["access_remaining_days"], 60)

        # Registering another user with the same invite code does not overwrite the first user's admin-edited expiry
        reg1b = asyncio.run(
            self.auth_router.register(
                self.schemas.RegisterRequest(
                    username="user_days14_b",
                    password="password123",
                    display_name="Days14B",
                    invite_code=inv1["code"],
                ),
                fake_req,
            )
        )
        self.assertEqual(reg1b["user"]["access_expires_at"], expected_iso1)
        db_u1_after = self.sec.get_user_by_id(reg1["user"]["id"])
        assert db_u1_after is not None
        self.assertEqual(db_u1_after["access_expires_at"], f"{override_ymd}T23:59:59+08:00")


if __name__ == "__main__":
    unittest.main()
