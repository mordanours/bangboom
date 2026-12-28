from __future__ import annotations

import base64
import importlib.util
import json
import logging
import struct
import sys
from pathlib import Path
from typing import Any

import pytest

from app.services import pc_bridge, site_skills
from app.services.tools import TOOL_SPECS, ToolExecContext, execute_tool, scrub_sensitive_data

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPANION_PATH = REPO_ROOT / "pc_companion" / "companion.py"


def _load_companion_module():
    mod_name = "pc_companion_phase_c2_mod"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, COMPANION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_minimal_jpeg(width: int = 640, height: int = 360, extra_bytes: int = 0) -> bytes:
    """Create a tiny synthetic JPEG byte stream containing a valid SOF0 width/height header."""
    # SOI + SOF0 marker (length 11: precision=8, height, width, components=1, comp_id/samp/qt) + padding + EOI
    sof0_payload = struct.pack(">BHHBBBB", 8, height, width, 1, 1, 0x11, 0)
    sof0_seg = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    body = b"\xff\xd8" + sof0_seg + (b"\x00" * extra_bytes) + b"\xff\xd9"
    return body


@pytest.fixture()
def companion_mod():
    return _load_companion_module()


# ---------------------------------------------------------------------------
# 1. Site skills loading, domain suffix matching, and bad card skipping
# ---------------------------------------------------------------------------


def test_site_skills_default_cards_load_and_match(monkeypatch):
    monkeypatch.delenv("SITE_SKILLS_DIR", raising=False)

    skills = site_skills.list_skills()
    names = {s["name"] for s in skills}
    assert "generic-ecommerce-compare" in names
    assert "generic-saas-settings" in names
    for item in skills:
        assert "body" not in item

    ecom = site_skills.get_skill("generic-ecommerce-compare")
    assert ecom is not None
    assert "L2" in ecom["body"]
    assert "jd.com" in ecom["domains"]

    saas = site_skills.get_skill("generic-saas-settings")
    assert saas is not None
    assert "github.com" in saas["domains"]
    assert site_skills.get_skill("does-not-exist") is None

    # Domain suffix matching (exact + subdomain, never partial-label spoof)
    m_jd = site_skills.match_skills("https://item.jd.com/100012345.html?ref=1")
    assert [m["name"] for m in m_jd] == ["generic-ecommerce-compare"]

    m_gh = site_skills.match_skills("https://github.com/org/repo/settings/actions")
    assert [m["name"] for m in m_gh] == ["generic-saas-settings"]

    assert site_skills.match_skills("https://eviljd.com/item/1") == []
    assert site_skills.match_skills("https://notgithub.com/settings") == []
    assert site_skills.match_skills("") == []


def test_site_skills_custom_dir_missing_and_bad_cards_skipped(tmp_path: Path, monkeypatch, caplog):
    # Missing directory -> empty list without raising
    missing_dir = tmp_path / "does_not_exist"
    monkeypatch.setenv("SITE_SKILLS_DIR", str(missing_dir))
    assert site_skills.list_skills() == []
    assert site_skills.match_skills("https://shop.example.com") == []
    assert site_skills.get_skill("anything") is None

    # Populate directory with valid + invalid cards
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    monkeypatch.setenv("SITE_SKILLS_DIR", str(skills_dir))

    (skills_dir / "01-valid-block.md").write_text(
        """---
name: alpha-shop
domains:
  - example.com
  - "*.shop.org"
description: Alpha shop comparison steps
---
# Steps
1. Check specs.
""",
        encoding="utf-8",
    )
    (skills_dir / "02-valid-inline.md").write_text(
        """---
name: beta-admin
domains: [console.test.dev, "admin.example.com"]
description: "Beta admin lookup"
---
1. Open Settings.
""",
        encoding="utf-8",
    )
    # Bad cards that must be skipped with warning
    (skills_dir / "03-no-frontmatter.md").write_text("# Just markdown without frontmatter\n", encoding="utf-8")
    (skills_dir / "04-unclosed-fm.md").write_text("---\nname: broken\ndomains: [a.com]\n", encoding="utf-8")
    (skills_dir / "05-empty-domains.md").write_text(
        "---\nname: no-domains\ndomains: []\ndescription: Empty domains\n---\nbody\n",
        encoding="utf-8",
    )
    (skills_dir / "06-missing-desc.md").write_text(
        "---\nname: no-desc\ndomains: [a.com]\n---\nbody\n",
        encoding="utf-8",
    )
    (skills_dir / "07-bad-domain.md").write_text(
        "---\nname: bad-domain\ndomains: [https://bad.com/path]\ndescription: invalid\n---\nbody\n",
        encoding="utf-8",
    )
    (skills_dir / "08-duplicate-name.md").write_text(
        "---\nname: alpha-shop\ndomains: [dup.com]\ndescription: duplicate\n---\nbody\n",
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING):
        loaded = site_skills.list_skills()

    assert [s["name"] for s in loaded] == ["alpha-shop", "beta-admin"]
    assert any("Skipping invalid site skill card" in r.message for r in caplog.records)
    assert any("Skipping duplicate site skill name" in r.message for r in caplog.records)

    # Match both exact and subdomain; subdomain admin.example.com matches both cards
    matched_both = site_skills.match_skills("https://admin.example.com/settings")
    assert [m["name"] for m in matched_both] == ["alpha-shop", "beta-admin"]
    assert [m["name"] for m in site_skills.match_skills("sub.shop.org")] == ["alpha-shop"]
    assert site_skills.match_skills("notexample.com") == []


# ---------------------------------------------------------------------------
# 2. Backend pc_browser_snapshot tool, parameter forwarding, scrubbing, skills
# ---------------------------------------------------------------------------


def test_pc_browser_snapshot_tool_spec_and_scrub_exemption():
    spec = next(t for t in TOOL_SPECS if t.name == "pc_browser_snapshot")
    props = spec.parameters["properties"]
    assert props["include_screenshot"]["type"] == "boolean"
    assert props["include_screenshot"]["default"] is False
    assert props["screenshot_quality"]["type"] == "integer"
    assert "screenshot" in spec.description or "截图" in spec.description

    # scrub_sensitive_data must NOT mangle screenshot.data_b64, while still scrubbing everything else
    tricky_b64 = "sk-1234567890abcdef123456+Bearer abcdefghijk+token=shouldstay+ghp_1234567890abcdef1234"
    payload = {
        "ok": True,
        "text": "Authorization: Bearer real_secret_token_99999 and sk-secretkey1234567890",
        "data_b64": "sk-topLevelMustStillBeScrubbed123456",
        "screenshot": {
            "mime": "image/jpeg",
            "data_b64": tricky_b64,
            "bytes": 12345,
            "width": 1280,
            "height": 720,
            "api_key": "must_be_masked",
        },
    }
    cleaned = scrub_sensitive_data(payload)
    assert cleaned["screenshot"]["data_b64"] == tricky_b64
    assert cleaned["screenshot"]["api_key"] == "***"
    assert "real_secret_token_99999" not in cleaned["text"]
    assert "sk-secretkey1234567890" not in cleaned["text"]
    assert "sk-topLevelMustStillBeScrubbed123456" not in cleaned["data_b64"]


async def test_pc_browser_snapshot_forwards_screenshot_params_and_preserves_fields(monkeypatch):
    monkeypatch.delenv("SITE_SKILLS_DIR", raising=False)
    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    fake_b64 = base64.b64encode(_make_minimal_jpeg(800, 600)).decode("ascii")

    async def fake_rpc(method: str, params: dict[str, Any] | None = None, **_kwargs):
        p = dict(params or {})
        rpc_calls.append((method, p))
        if p.get("include_screenshot"):
            return {
                "ok": True,
                "url": "https://item.jd.com/1000123.html",
                "title": "商品详情",
                "text": "价格 299 元 Authorization: Bearer leaked_token_xyz123",
                "elements": [{"ref": "e1", "tag": "button", "role": "button", "label": "加入购物车"}],
                "needs_human_takeover": False,
                "takeover_active": False,
                "screenshot": {
                    "mime": "image/jpeg",
                    "data_b64": fake_b64,
                    "bytes": len(base64.b64decode(fake_b64)),
                    "width": 800,
                    "height": 600,
                },
            }
        return {
            "ok": True,
            "url": "https://example.org/plain",
            "title": "Plain",
            "text": "Hello",
            "elements": [],
            "needs_human_takeover": False,
            "takeover_active": False,
        }

    monkeypatch.setattr(pc_bridge, "call_pc_rpc", fake_rpc)
    ctx = ToolExecContext(task_id="tsk_c2_snap")

    # 1. Forward include_screenshot=True & clamped screenshot_quality
    res = await execute_tool(
        "pc_browser_snapshot",
        {"max_chars": 4000, "include_screenshot": True, "screenshot_quality": 95},
        ctx,
    )
    assert rpc_calls[-1] == (
        "browser_snapshot",
        {"max_chars": 4000, "include_screenshot": True, "screenshot_quality": 80},
    )
    assert res["ok"] is True
    assert res["screenshot"]["data_b64"] == fake_b64
    assert res["screenshot"]["mime"] == "image/jpeg"
    assert "leaked_token_xyz123" not in json.dumps(res, ensure_ascii=False)
    # matched_skills attached with name + description only (no full body)
    assert len(res["matched_skills"]) == 1
    assert res["matched_skills"][0]["name"] == "generic-ecommerce-compare"
    assert set(res["matched_skills"][0].keys()) == {"name", "description"}

    # 2. Invalid include_screenshot / screenshot_quality fall back safely
    res_plain = await execute_tool(
        "pc_browser_snapshot",
        {"include_screenshot": "not-a-bool", "screenshot_quality": "bad"},
        ctx,
    )
    assert rpc_calls[-1] == (
        "browser_snapshot",
        {"max_chars": 6000, "include_screenshot": False, "screenshot_quality": 55},
    )
    assert res_plain["ok"] is True
    assert res_plain["matched_skills"] == []


async def test_pc_browser_snapshot_preserves_skip_reason_and_survives_skill_error(monkeypatch):
    async def fake_rpc(method: str, params: dict[str, Any] | None = None, **_kwargs):
        return {
            "ok": True,
            "url": "https://github.com/login",
            "title": "Sign in",
            "text": "Please sign in",
            "elements": [],
            "needs_human_takeover": True,
            "takeover_reason": "检测到登录墙或密码输入页面，请在本地隔离浏览器窗口中手动登录。",
            "takeover_active": True,
            "screenshot_skipped_reason": "takeover_active",
        }

    monkeypatch.setattr(pc_bridge, "call_pc_rpc", fake_rpc)
    monkeypatch.setattr(site_skills, "match_skills", lambda _url: (_ for _ in ()).throw(RuntimeError("boom")))

    ctx = ToolExecContext(task_id="tsk_c2_skip")
    res = await execute_tool("pc_browser_snapshot", {"include_screenshot": True}, ctx)
    assert res["ok"] is True
    assert res["screenshot_skipped_reason"] == "takeover_active"
    assert "screenshot" not in res
    assert res["needs_human_takeover"] is True
    assert "guidance" in res
    assert res["matched_skills"] == []


# ---------------------------------------------------------------------------
# 3. Companion pure helpers & mocked snapshot flow (no real browser)
# ---------------------------------------------------------------------------


def test_companion_screenshot_pure_helpers(companion_mod):
    assert companion_mod.parse_include_screenshot(True) is True
    assert companion_mod.parse_include_screenshot(False) is False
    assert companion_mod.parse_include_screenshot(None) is False
    assert companion_mod.parse_include_screenshot("true") is False
    assert companion_mod.parse_include_screenshot(1) is False

    assert companion_mod.clamp_screenshot_quality(None) == 55
    assert companion_mod.clamp_screenshot_quality(10) == 30
    assert companion_mod.clamp_screenshot_quality(30) == 30
    assert companion_mod.clamp_screenshot_quality(62) == 62
    assert companion_mod.clamp_screenshot_quality(100) == 80
    assert companion_mod.clamp_screenshot_quality("bad") == 55
    assert companion_mod.clamp_screenshot_quality(True) == 55
    assert companion_mod.clamp_screenshot_quality(44.5) == 55
    assert companion_mod.clamp_screenshot_quality(44.0) == 44

    assert companion_mod.compute_retry_screenshot_quality(80) == 35
    assert companion_mod.compute_retry_screenshot_quality(55) == 35
    assert companion_mod.compute_retry_screenshot_quality(40) == 30
    assert companion_mod.compute_retry_screenshot_quality(30) is None

    # Skip decision rules
    assert companion_mod.decide_screenshot_skip_reason(takeover_active=True) == "takeover_active"
    assert (
        companion_mod.decide_screenshot_skip_reason(
            takeover_active=False,
            url="https://example.com/login",
            has_password_input=True,
        )
        or ""
    ).startswith("human_takeover_gate:")
    assert (
        companion_mod.decide_screenshot_skip_reason(
            takeover_active=False,
            has_captcha_frame=True,
        )
        or ""
    ).startswith("human_takeover_gate:")
    assert (
        companion_mod.decide_screenshot_skip_reason(
            takeover_active=False,
            url="https://shop.example.com/checkout",
            title="Order Summary",
            text="Total $99",
        )
        or ""
    ).startswith("sensitive_page:")
    assert (
        companion_mod.decide_screenshot_skip_reason(
            takeover_active=False,
            url="https://shop.example.com/cart",
            elements=[{"input_type": "text", "autocomplete": "cc-number"}],
        )
        or ""
    ).startswith("sensitive_page:")
    assert (
        companion_mod.decide_screenshot_skip_reason(
            takeover_active=False,
            url="https://docs.example.com/overview",
            title="Overview",
            text="Public documentation",
        )
        is None
    )

    # JPEG dimension parser
    jpeg = _make_minimal_jpeg(1024, 576)
    assert companion_mod.extract_jpeg_dimensions(jpeg) == (1024, 576)
    assert companion_mod.extract_jpeg_dimensions(b"not-a-jpeg") is None


class _FakePage:
    def __init__(
        self,
        *,
        eval_payload: dict[str, Any],
        screenshot_responses: list[bytes],
        support_mask: bool = True,
        viewport_size: dict[str, int] | None = None,
    ) -> None:
        self.eval_payload = eval_payload
        self.screenshot_responses = list(screenshot_responses)
        self.support_mask = support_mask
        self.viewport_size = viewport_size
        self.screenshot_calls: list[dict[str, Any]] = []
        self.locator_calls: list[str] = []
        self.eval_calls: list[tuple[str, Any]] = []

    def is_closed(self) -> bool:
        return False

    def locator(self, selector: str) -> dict[str, str]:
        self.locator_calls.append(selector)
        return {"locator": selector}

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        self.eval_calls.append((script, arg))
        if isinstance(arg, int):
            return dict(self.eval_payload)
        return True

    async def screenshot(self, **kwargs: Any) -> bytes:
        self.screenshot_calls.append(dict(kwargs))
        if "mask" in kwargs and not self.support_mask:
            raise TypeError("screenshot() got an unexpected keyword argument 'mask'")
        if len(self.screenshot_responses) > 1:
            return self.screenshot_responses.pop(0)
        return self.screenshot_responses[0]


async def test_companion_snapshot_masking_retry_too_large_and_security_skips(
    companion_mod, tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(companion_mod, "is_playwright_available", lambda: True)

    def _make_mgr(fake_page: _FakePage):
        mgr = companion_mod.IsolatedBrowserManager(tmp_path / "iso-profile")
        monkeypatch.setattr(mgr, "_get_active_page", lambda: fake_page)
        return mgr

    normal_payload = {
        "url": "https://shop.example.com/product/42",
        "title": "Wireless Mouse",
        "text": "Price 199 CNY",
        "elements": [{"ref": "e1", "tag": "button", "role": "button", "label": "对比规格"}],
        "has_captcha_frame": False,
        "has_password_input": False,
        "viewport_width": 1280,
        "viewport_height": 720,
    }

    # 1. include_screenshot=False -> does not call screenshot
    page_no_shot = _FakePage(eval_payload=normal_payload, screenshot_responses=[_make_minimal_jpeg(640, 360)])
    res_dom = await _make_mgr(page_no_shot).snapshot(max_chars=2000, include_screenshot=False)
    assert res_dom["ok"] is True
    assert page_no_shot.screenshot_calls == []
    assert "screenshot" not in res_dom
    assert "screenshot_skipped_reason" not in res_dom

    # 2. include_screenshot=True with Playwright mask parameter
    small_jpeg = _make_minimal_jpeg(800, 450)
    page_masked = _FakePage(eval_payload=normal_payload, screenshot_responses=[small_jpeg], support_mask=True)
    res_vis = await _make_mgr(page_masked).snapshot(include_screenshot=True, screenshot_quality=60)
    assert res_vis["ok"] is True
    assert "screenshot_skipped_reason" not in res_vis
    assert res_vis["screenshot"]["mime"] == "image/jpeg"
    assert res_vis["screenshot"]["bytes"] == len(small_jpeg)
    assert res_vis["screenshot"]["width"] == 800
    assert res_vis["screenshot"]["height"] == 450
    assert base64.b64decode(res_vis["screenshot"]["data_b64"]) == small_jpeg
    assert len(page_masked.screenshot_calls) == 1
    call0 = page_masked.screenshot_calls[0]
    assert call0["type"] == "jpeg"
    assert call0["quality"] == 60
    assert call0["full_page"] is False
    assert "mask" in call0 and len(call0["mask"]) == 1
    assert 'input[type="password" i]' in page_masked.locator_calls[0]

    # 3. Fallback CSS masking when mask parameter is unsupported (inject + restore in finally)
    page_css = _FakePage(eval_payload=normal_payload, screenshot_responses=[small_jpeg], support_mask=False)
    res_css = await _make_mgr(page_css).snapshot(include_screenshot=True, screenshot_quality=55)
    assert res_css["ok"] is True
    assert res_css["screenshot"]["bytes"] == len(small_jpeg)
    # 1st eval: snapshot extract; 2nd eval: inject style; 3rd eval: remove style
    assert len(page_css.eval_calls) == 3
    assert "visibility: hidden" in page_css.eval_calls[1][0]
    assert page_css.eval_calls[2][1] == companion_mod._SENSITIVE_MASK_STYLE_ID

    # 4. Size limit (>600KB) -> retries once at lower quality and succeeds
    oversized = _make_minimal_jpeg(1280, 720, extra_bytes=650 * 1024)
    fitted = _make_minimal_jpeg(1280, 720, extra_bytes=10 * 1024)
    page_retry = _FakePage(eval_payload=normal_payload, screenshot_responses=[oversized, fitted])
    res_retry = await _make_mgr(page_retry).snapshot(include_screenshot=True, screenshot_quality=75)
    assert res_retry["ok"] is True
    assert res_retry["screenshot"]["bytes"] == len(fitted)
    assert [c["quality"] for c in page_retry.screenshot_calls] == [75, 35]

    # 5. Still >600KB after retry -> skips with screenshot_skipped_reason="too_large"
    page_too_big = _FakePage(eval_payload=normal_payload, screenshot_responses=[oversized, oversized])
    res_big = await _make_mgr(page_too_big).snapshot(include_screenshot=True, screenshot_quality=55)
    assert res_big["ok"] is True
    assert "screenshot" not in res_big
    assert res_big["screenshot_skipped_reason"] == "too_large"
    assert [c["quality"] for c in page_too_big.screenshot_calls] == [55, 35]

    # 6. Hard security skip: takeover_active=True NEVER calls page.screenshot
    page_takeover = _FakePage(eval_payload=normal_payload, screenshot_responses=[small_jpeg])
    mgr_to = _make_mgr(page_takeover)
    mgr_to.takeover("pause")
    res_to = await mgr_to.snapshot(include_screenshot=True)
    assert res_to["ok"] is True
    assert res_to["screenshot_skipped_reason"] == "takeover_active"
    assert "screenshot" not in res_to
    assert page_takeover.screenshot_calls == []

    # 7. Hard security skip: password/login/captcha gate NEVER calls page.screenshot
    login_payload = {
        **normal_payload,
        "url": "https://example.com/login",
        "title": "Sign in",
        "has_password_input": True,
    }
    page_login = _FakePage(eval_payload=login_payload, screenshot_responses=[small_jpeg])
    res_login = await _make_mgr(page_login).snapshot(include_screenshot=True)
    assert res_login["ok"] is True
    assert res_login["needs_human_takeover"] is True
    assert res_login["screenshot_skipped_reason"].startswith("human_takeover_gate:")
    assert "screenshot" not in res_login
    assert page_login.screenshot_calls == []

    # 8. handle_browser_snapshot validates illegal params and forwards to manager
    cfg = companion_mod.CompanionConfig(
        server_url="ws://127.0.0.1:8000/api/bridge/ws",
        token="tok",
        ollama_url="http://127.0.0.1:11434",
        workspace=tmp_path,
        device_name="test-pc",
        allow_shell=False,
        allow_browser=True,
        browser_profile_dir=tmp_path / "iso-profile",
    )
    page_rpc = _FakePage(eval_payload=normal_payload, screenshot_responses=[small_jpeg])
    mgr_rpc = companion_mod.get_browser_manager(cfg)
    monkeypatch.setattr(mgr_rpc, "_get_active_page", lambda: page_rpc)

    rpc_res = await companion_mod.handle_browser_snapshot(
        cfg,
        {"max_chars": 3000, "include_screenshot": True, "screenshot_quality": 10},
    )
    assert rpc_res["ok"] is True
    assert rpc_res["screenshot"]["bytes"] == len(small_jpeg)
    assert page_rpc.screenshot_calls[-1]["quality"] == 30

    rpc_bad = await companion_mod.handle_browser_snapshot(
        cfg,
        {"include_screenshot": "yes", "screenshot_quality": "invalid"},
    )
    assert rpc_bad["ok"] is True
    assert "screenshot" not in rpc_bad
    assert len(page_rpc.screenshot_calls) == 1
