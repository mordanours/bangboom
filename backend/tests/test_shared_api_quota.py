from __future__ import annotations

import logging
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

# Allow running directly with `python3 -m unittest` from repo root or backend/.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config  # noqa: E402
from app.db import database  # noqa: E402
from app.services.quota_pricing import (  # noqa: E402
    BEIJING_TZ,
    CACHE_HIT_INPUT_MULTIPLIER,
    DEFAULT_USER_QUOTA_CNY,
    USD_TO_CNY_RATE,
    calculate_cost,
    is_peak_time,
    resolve_model_pricing,
)


class TestQuotaPricing(unittest.TestCase):
    """Unit tests for DeepSeek V4.1 Flash / V4 Pro peak & off-peak CNY billing."""

    def test_constants_match_spec(self) -> None:
        self.assertAlmostEqual(USD_TO_CNY_RATE, 7.2)
        self.assertAlmostEqual(DEFAULT_USER_QUOTA_CNY, 3.0)

    def test_peak_and_off_peak_windows_beijing_time(self) -> None:
        # 2026-12-28 is a Monday; 2026-12-26 is Saturday; 2026-12-27 is Sunday.
        cases = [
            # Workday boundaries
            (datetime(2026, 12, 28, 8, 59, 59, tzinfo=BEIJING_TZ), False),
            (datetime(2026, 12, 28, 9, 0, 0, tzinfo=BEIJING_TZ), True),
            (datetime(2026, 12, 28, 11, 59, 59, tzinfo=BEIJING_TZ), True),
            (datetime(2026, 12, 28, 12, 0, 0, tzinfo=BEIJING_TZ), False),
            (datetime(2026, 12, 28, 13, 59, 59, tzinfo=BEIJING_TZ), False),
            (datetime(2026, 12, 28, 14, 0, 0, tzinfo=BEIJING_TZ), True),
            (datetime(2026, 12, 28, 17, 59, 59, tzinfo=BEIJING_TZ), True),
            (datetime(2026, 12, 28, 18, 0, 0, tzinfo=BEIJING_TZ), False),
            (datetime(2026, 12, 28, 23, 30, 0, tzinfo=BEIJING_TZ), False),
            # Friday peak
            (datetime(2026, 12, 25, 10, 30, 0, tzinfo=BEIJING_TZ), True),
            # Weekend always off-peak
            (datetime(2026, 12, 26, 10, 0, 0, tzinfo=BEIJING_TZ), False),
            (datetime(2026, 12, 27, 15, 0, 0, tzinfo=BEIJING_TZ), False),
            # UTC conversion: UTC 02:00 Mon == Beijing 10:00 Mon (peak)
            (datetime(2026, 12, 28, 2, 0, 0, tzinfo=timezone.utc), True),
            # UTC 10:00 Mon == Beijing 18:00 Mon (off-peak)
            (datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc), False),
            # Naive datetime treated as Beijing Time
            (datetime(2026, 12, 28, 15, 0, 0), True),
            (datetime(2026, 12, 28, 13, 0, 0), False),
        ]
        for dt, expected in cases:
            with self.subTest(dt=dt.isoformat()):
                self.assertEqual(is_peak_time(dt), expected)

    def test_flash_peak_pricing(self) -> None:
        peak_dt = datetime(2026, 12, 28, 10, 0, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek-v4.1-flash",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            at=peak_dt,
        )
        self.assertEqual(res.pricing_tier, "flash")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.is_peak)
        self.assertAlmostEqual(res.input_rate_usd_per_m, 0.30, places=6)
        self.assertAlmostEqual(res.output_rate_usd_per_m, 1.20, places=6)
        self.assertAlmostEqual(res.cost_usd, 1.50, places=6)
        self.assertAlmostEqual(res.cost_cny, 1.50 * 7.2, places=6)  # 10.80 CNY

    def test_flash_off_peak_half_price(self) -> None:
        off_peak_dt = datetime(2026, 12, 28, 20, 0, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek-flash",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            at=off_peak_dt,
        )
        self.assertEqual(res.pricing_tier, "flash")
        self.assertFalse(res.fallback_used)
        self.assertFalse(res.is_peak)
        self.assertAlmostEqual(res.input_rate_usd_per_m, 0.15, places=6)
        self.assertAlmostEqual(res.output_rate_usd_per_m, 0.60, places=6)
        self.assertAlmostEqual(res.cost_usd, 0.75, places=6)
        self.assertAlmostEqual(res.cost_cny, 5.40, places=6)

    def test_pro_peak_pricing(self) -> None:
        peak_dt = datetime(2026, 12, 28, 15, 30, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek-v4-pro",
            prompt_tokens=1_000_000,
            completion_tokens=1_000_000,
            at=peak_dt,
        )
        self.assertEqual(res.pricing_tier, "pro")
        self.assertFalse(res.fallback_used)
        self.assertTrue(res.is_peak)
        self.assertAlmostEqual(res.input_rate_usd_per_m, 1.32, places=6)
        self.assertAlmostEqual(res.output_rate_usd_per_m, 3.96, places=6)
        self.assertAlmostEqual(res.cost_usd, 5.28, places=6)
        self.assertAlmostEqual(res.cost_cny, 5.28 * 7.2, places=6)  # 38.016 CNY

    def test_pro_off_peak_half_price_weekend(self) -> None:
        weekend_dt = datetime(2026, 12, 26, 10, 0, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek/deepseek-v4.1-pro",
            prompt_tokens=500_000,
            completion_tokens=250_000,
            at=weekend_dt,
        )
        self.assertEqual(res.pricing_tier, "pro")
        self.assertFalse(res.fallback_used)
        self.assertFalse(res.is_peak)
        expected_usd = (500_000 * 0.66 + 250_000 * 1.98) / 1_000_000
        self.assertAlmostEqual(res.cost_usd, expected_usd, places=8)
        self.assertAlmostEqual(res.cost_cny, expected_usd * 7.2, places=8)

    def test_cache_hit_input_pricing(self) -> None:
        peak_dt = datetime(2026, 12, 28, 10, 0, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek-v4.1-flash",
            prompt_tokens=1_000_000,
            completion_tokens=0,
            cached_input_tokens=800_000,
            at=peak_dt,
        )
        self.assertEqual(res.cached_input_tokens, 800_000)
        self.assertEqual(res.uncached_input_tokens, 200_000)
        expected_usd = (200_000 * 0.30 + 800_000 * 0.30 * CACHE_HIT_INPUT_MULTIPLIER) / 1_000_000
        self.assertAlmostEqual(res.cost_usd, expected_usd, places=8)
        self.assertAlmostEqual(res.cost_cny, expected_usd * 7.2, places=8)

        # Cached tokens exceeding prompt tokens are safely clamped.
        clamped = calculate_cost(
            model="deepseek-v4.1-flash",
            prompt_tokens=100,
            completion_tokens=0,
            cached_input_tokens=500,
            at=peak_dt,
        )
        self.assertEqual(clamped.cached_input_tokens, 100)
        self.assertEqual(clamped.uncached_input_tokens, 0)

    def test_unknown_model_falls_back_to_flash_and_logs(self) -> None:
        peak_dt = datetime(2026, 12, 28, 9, 30, 0, tzinfo=BEIJING_TZ)
        with self.assertLogs("mini-muse.quota_pricing", level=logging.WARNING) as cm:
            pricing, fallback = resolve_model_pricing("some-custom-model-v9")
            self.assertEqual(pricing.tier, "flash")
            self.assertTrue(fallback)

            res = calculate_cost(
                model="some-custom-model-v9",
                prompt_tokens=1_000_000,
                completion_tokens=0,
                at=peak_dt,
            )
            self.assertEqual(res.pricing_tier, "flash")
            self.assertTrue(res.fallback_used)
            self.assertAlmostEqual(res.cost_usd, 0.30, places=6)
            self.assertAlmostEqual(res.cost_cny, 2.16, places=6)
        self.assertTrue(any("some-custom-model-v9" in msg for msg in cm.output))

    def test_custom_exchange_rate_and_negative_clamping(self) -> None:
        peak_dt = datetime(2026, 12, 28, 10, 0, 0, tzinfo=BEIJING_TZ)
        res = calculate_cost(
            model="deepseek-v4.1-flash",
            prompt_tokens=-50,
            completion_tokens=1_000_000,
            at=peak_dt,
            usd_to_cny_rate=7.5,
        )
        self.assertEqual(res.prompt_tokens, 0)
        self.assertEqual(res.total_tokens, 1_000_000)
        self.assertAlmostEqual(res.cost_usd, 1.20, places=6)
        self.assertAlmostEqual(res.cost_cny, 9.00, places=6)


class TestDatabaseQuotaMigration(unittest.TestCase):
    """Verify schema initialization and legacy migration for sharing & quota columns."""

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

    def test_fresh_init_db_has_quota_and_sharing_schema(self) -> None:
        database.init_db()
        with database.get_conn() as conn:
            admin = conn.execute(
                "SELECT id, role, quota_cny, used_cny FROM users WHERE id = ?",
                (config.DEFAULT_ADMIN_USER_ID,),
            ).fetchone()
            self.assertIsNotNone(admin)
            self.assertEqual(admin["role"], "admin")
            self.assertIsNone(admin["quota_cny"])
            self.assertEqual(float(admin["used_cny"]), 0.0)

            prov_cols = {r["name"] for r in conn.execute("PRAGMA table_info(llm_providers)").fetchall()}
            self.assertIn("share_mode", prov_cols)
            self.assertIn("shared_user_ids_json", prov_cols)

            usage_cols = {r["name"] for r in conn.execute("PRAGMA table_info(usage_log)").fetchall()}
            for col in ("user_id", "model", "tokens", "cost_cny", "created_at", "prompt_cache_hit_tokens"):
                self.assertIn(col, usage_cols)

    def test_legacy_db_migration_preserves_users_and_defaults_quota(self) -> None:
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
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_login_at TEXT
            );
            INSERT INTO users (id, username, display_name, password_hash, role, enabled, created_at, updated_at)
            VALUES ('usr_admin', 'admin', '管理员', '', 'admin', 1, '{now}', '{now}');
            INSERT INTO users (id, username, display_name, password_hash, role, enabled, created_at, updated_at)
            VALUES ('usr_friend1', 'alice', 'Alice', 'hash', 'user', 1, '{now}', '{now}');
            """
        )
        conn.commit()
        conn.close()

        database.init_db()
        with database.get_conn() as conn2:
            admin = conn2.execute("SELECT quota_cny, used_cny FROM users WHERE id = 'usr_admin'").fetchone()
            alice = conn2.execute("SELECT quota_cny, used_cny FROM users WHERE id = 'usr_friend1'").fetchone()
            self.assertIsNone(admin["quota_cny"])
            self.assertAlmostEqual(float(alice["quota_cny"]), 3.0)
            self.assertAlmostEqual(float(alice["used_cny"]), 0.0)


class TestSharedProviderAndQuotaFlow(unittest.TestCase):
    """End-to-end DB tests for shared provider fallback, priority, key safety, and quota gating."""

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

        # Import llm_router cleanly; stub optional runtime deps only if absent in host Python.
        import importlib
        import types

        self._injected_modules: list[str] = []
        if "httpx" not in sys.modules:
            try:
                importlib.import_module("httpx")
            except ModuleNotFoundError:
                httpx_stub = types.ModuleType("httpx")
                httpx_stub.AsyncBaseTransport = object
                httpx_stub.Timeout = lambda *a, **k: None
                sys.modules["httpx"] = httpx_stub
                self._injected_modules.append("httpx")

        if "app.services.pc_bridge" not in sys.modules:
            try:
                importlib.import_module("app.services.pc_bridge")
            except ModuleNotFoundError:
                pc_stub = types.ModuleType("app.services.pc_bridge")
                pc_stub.get_bridge_status = lambda: {"connected": False}
                pc_stub.BridgeOfflineError = RuntimeError
                pc_stub.BridgeRPCError = RuntimeError
                sys.modules["app.services.pc_bridge"] = pc_stub
                self._injected_modules.append("app.services.pc_bridge")

        if "app.services.security" not in sys.modules:
            try:
                importlib.import_module("app.services.security")
            except ModuleNotFoundError:
                sec_stub = types.ModuleType("app.services.security")
                sec_stub.encrypt_secret = lambda s: f"enc:{s}" if s else ""
                sec_stub.decrypt_secret = lambda s: s[4:] if s.startswith("enc:") else s
                sys.modules["app.services.security"] = sec_stub
                self._injected_modules.append("app.services.security")

        self.llm_router = importlib.import_module("app.services.llm_router")
        self.sec = importlib.import_module("app.services.security")

    def tearDown(self) -> None:
        if self._injected_modules:
            sys.modules.pop("app.services.llm_router", None)
        for mod_name in self._injected_modules:
            sys.modules.pop(mod_name, None)
        for attr, val in self._orig_paths.items():
            setattr(config, attr, val)
        self._tmpdir.cleanup()

    def _create_friend(self, uid: str, username: str, quota_cny: float | None = 3.0) -> None:
        now = config.now_cst_iso()
        with database.get_conn() as conn:
            conn.execute(
                """
                INSERT INTO users
                (id, username, display_name, password_hash, role, enabled, quota_cny, used_cny, created_at, updated_at)
                VALUES (?, ?, ?, 'hash', 'user', 1, ?, 0.0, ?, ?)
                """,
                (uid, username, username.title(), quota_cny, now, now),
            )
        database.provision_user_defaults(uid)

    def test_shared_fallback_selected_priority_own_priority_and_no_key_leak(self) -> None:
        self._create_friend("usr_alice01", "alice")
        self._create_friend("usr_bob0002", "bob")
        secret_key = "sk-david-super-secret-key-99999"
        enc_key = self.sec.encrypt_secret(secret_key)

        with database.get_conn() as conn:
            conn.execute(
                """
                UPDATE llm_providers
                SET api_key_enc = ?, share_mode = 'selected', shared_user_ids_json = '["usr_alice01"]'
                WHERE id = 'prov_deepseek' AND user_id = 'usr_admin'
                """,
                (enc_key,),
            )

        # Alice gets the shared provider; Bob does not.
        alice_prov = self.llm_router.load_provider(None, user_id="usr_alice01")
        self.assertTrue(alice_prov["is_shared"])
        self.assertEqual(alice_prov["api_key"], secret_key)

        bob_prov = self.llm_router.load_provider(None, user_id="usr_bob0002")
        self.assertFalse(bob_prov["is_shared"])
        self.assertEqual(bob_prov["api_key"], "")

        # Public info for frontend NEVER leaks any key material.
        public_info = self.llm_router.get_shared_provider_public_info(user_id="usr_alice01")
        self.assertTrue(public_info["available"])
        self.assertTrue(public_info["using_shared"])
        serialized_public = str(public_info)
        self.assertNotIn(secret_key, serialized_public)
        self.assertNotIn("api_key", serialized_public)

        # Switch sharing to 'all' -> Bob now gets shared provider too.
        with database.get_conn() as conn:
            conn.execute(
                "UPDATE llm_providers SET share_mode = 'all' WHERE id = 'prov_deepseek'"
            )
        bob_prov2 = self.llm_router.load_provider(None, user_id="usr_bob0002")
        self.assertTrue(bob_prov2["is_shared"])

        # Alice adds her own API key -> own config takes priority over shared!
        alice_own_key = "sk-alice-own-key-12345"
        with database.get_conn() as conn:
            conn.execute(
                "UPDATE llm_providers SET api_key_enc = ? WHERE user_id = 'usr_alice01' AND is_default = 1",
                (self.sec.encrypt_secret(alice_own_key),),
            )
        alice_prov2 = self.llm_router.load_provider(None, user_id="usr_alice01")
        self.assertFalse(alice_prov2["is_shared"])
        self.assertEqual(alice_prov2["api_key"], alice_own_key)
        self.assertFalse(self.llm_router.get_shared_provider_public_info("usr_alice01")["using_shared"])

    def test_quota_deduction_single_overdraft_block_and_admin_unlimited(self) -> None:
        self._create_friend("usr_charlie", "charlie", quota_cny=3.0)

        # Under quota -> check passes.
        self.llm_router.check_user_quota(user_id="usr_charlie")

        # Simulate a large call that pushes used_cny over ¥3.00 (single-call overdraft allowed).
        breakdown = self.llm_router.record_usage_log(
            user_id="usr_charlie",
            provider_id="prov_deepseek",
            model="deepseek-v4-pro",
            prompt_tokens=200_000,
            completion_tokens=200_000,
            is_shared=True,
            deduct_quota=True,
        )
        self.assertGreater(breakdown.cost_cny, 3.0)

        status = self.llm_router.get_user_quota_status(user_id="usr_charlie")
        self.assertTrue(status["exceeded"])
        self.assertEqual(status["remaining_cny"], 0.0)
        self.assertEqual(status["total_calls"], 1)

        # Next call is blocked before invocation with friendly Chinese message.
        with self.assertRaises(self.llm_router.QuotaExceededError) as ctx:
            self.llm_router.check_user_quota(user_id="usr_charlie")
        self.assertIn("额度已用完", str(ctx.exception))
        self.assertIn("联系管理员", str(ctx.exception))

        # Admin is always unlimited even after recording usage.
        self.llm_router.record_usage_log(
            user_id=config.DEFAULT_ADMIN_USER_ID,
            provider_id="prov_deepseek",
            model="deepseek-v4-pro",
            prompt_tokens=500_000,
            completion_tokens=500_000,
            is_shared=False,
            deduct_quota=True,
        )
        admin_status = self.llm_router.get_user_quota_status(user_id=config.DEFAULT_ADMIN_USER_ID)
        self.assertTrue(admin_status["unlimited"])
        self.assertFalse(admin_status["exceeded"])
        self.llm_router.check_user_quota(user_id=config.DEFAULT_ADMIN_USER_ID)


if __name__ == "__main__":
    unittest.main()
