from __future__ import annotations

import argparse
import asyncio
import base64
import importlib.util
import json
import logging
import os
import platform
import re
import signal
import socket
import struct
import sys
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

try:
    import websockets
    from websockets.exceptions import ConnectionClosed
except ImportError:  # pragma: no cover - allows importing pure helpers without websockets installed
    websockets = None  # type: ignore[assignment]

    class ConnectionClosed(Exception):  # type: ignore[no-redef]
        pass

DEFAULT_SERVER_URL = "wss://mordanours.site/api/bridge/ws"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_BROWSER_PROFILE_DIR = Path.home() / ".mini-muse" / "browser-profile"
MAX_OUTPUT_CHARS = 64_000
MAX_SNAPSHOT_ELEMENTS = 60
SNAPSHOT_MIN_CHARS = 500
SNAPSHOT_MAX_CHARS = 12_000
SCREENSHOT_DEFAULT_QUALITY = 55
SCREENSHOT_MIN_QUALITY = 30
SCREENSHOT_MAX_QUALITY = 80
SCREENSHOT_MAX_BYTES = 600 * 1024
BROWSER_ACTIONS = frozenset({"click", "fill", "select", "scroll", "back", "navigate"})

_SENSITIVE_FIELD_KEYS_TO_DROP = frozenset(
    {"cookie", "cookies", "set-cookie", "authorization", "storagestate", "storage_state"}
)
_SENSITIVE_AUTOCOMPLETE_TOKENS = frozenset(
    {
        "current-password",
        "new-password",
        "one-time-code",
        "cc-number",
        "cc-csc",
        "cc-exp",
        "cc-exp-month",
        "cc-exp-year",
    }
)
_SENSITIVE_MASK_SELECTORS: tuple[str, ...] = (
    'input[type="password" i]',
    'input[autocomplete~="current-password" i]',
    'input[autocomplete~="new-password" i]',
    'input[autocomplete~="one-time-code" i]',
    'input[autocomplete~="cc-number" i]',
    'input[autocomplete~="cc-csc" i]',
    'input[autocomplete~="cc-exp" i]',
    'input[autocomplete~="cc-exp-month" i]',
    'input[autocomplete~="cc-exp-year" i]',
    'textarea[autocomplete~="current-password" i]',
    'textarea[autocomplete~="new-password" i]',
    'textarea[autocomplete~="one-time-code" i]',
)
_SENSITIVE_MASK_CSS_SELECTOR = ", ".join(_SENSITIVE_MASK_SELECTORS)
_SENSITIVE_MASK_STYLE_ID = "__muse_sensitive_mask_style__"

_DAILY_BROWSER_PROFILE_MARKERS: tuple[str, ...] = (
    "/google/chrome/user data",
    "/google/chrome beta/user data",
    "/google/chrome canary/user data",
    "/microsoft/edge/user data",
    "/bravesoftware/brave-browser/user data",
    "/chromium/user data",
    "/library/application support/google/chrome",
    "/library/application support/microsoft edge",
    "/library/application support/bravesoftware/brave-browser",
    "/library/application support/chromium",
    "/.config/google-chrome",
    "/.config/microsoft-edge",
    "/.config/chromium",
    "/.config/bravesoftware/brave-browser",
    "/.mozilla/firefox",
    "/mozilla/firefox/profiles",
    "/appdata/roaming/mozilla/firefox/profiles",
    "/library/application support/firefox/profiles",
    "/library/safari",
)

_SENSITIVE_TARGET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "password",
        re.compile(
            r"(?:(?<![a-z])(?:password|passwd|pwd|passcode)(?![a-z])|密码)",
            re.IGNORECASE,
        ),
    ),
    (
        "otp",
        re.compile(
            r"(?:(?<![a-z])(?:otp|totp|2fa|mfa|pin)(?![a-z])|验证码|动态码|校验码|双重验证|二次验证)",
            re.IGNORECASE,
        ),
    ),
    (
        "payment",
        re.compile(
            r"(?:(?<![a-z])(?:payment|pay|checkout|billing|credit[\s_-]?card|card[\s_-]?number|cardnumber|cvv|cvc|transfer|buy\s+now|purchase)(?![a-z])|支付|付款|结算|银行卡|卡号|转账|立即购买)",
            re.IGNORECASE,
        ),
    ),
    (
        "order_submit",
        re.compile(
            r"(?:(?<![a-z])(?:place\s+order|submit\s+order|confirm\s+order)(?![a-z])|提交订单|下单|确认下单)",
            re.IGNORECASE,
        ),
    ),
    (
        "delete",
        re.compile(
            r"(?:(?<![a-z])(?:delete|remove\s+account|close\s+account)(?![a-z])|删除|注销)",
            re.IGNORECASE,
        ),
    ),
)

_SENSITIVE_URL_PATH_RE = re.compile(
    r"/(?:checkout|pay|payment|billing|order/submit|orders/confirm|delete|account/delete)(?:/|$|\?)",
    re.IGNORECASE,
)

_CAPTCHA_URL_RE = re.compile(
    r"(?:cdn-cgi/challenge|cf-chl|challenges\.cloudflare\.com|recaptcha|hcaptcha|geetest|arkoselabs|funcaptcha|/captcha(?:/|$|\?)|[?&]captcha=)",
    re.IGNORECASE,
)
_CAPTCHA_TEXT_RE = re.compile(
    r"(?:just a moment|checking your browser|verify you are human|are you a robot|not a robot|cloudflare turnstile|\bturnstile\b|\brecaptcha\b|\bhcaptcha\b|\bgeetest\b|\bcaptcha\b|人机验证|安全验证|滑动验证|拖动滑块|按住滑块|点击完成验证|图形验证码|请完成验证)",
    re.IGNORECASE,
)
_TWO_FA_URL_RE = re.compile(r"/(?:2fa|mfa|two-factor|otp|verify-code)(?:/|$|\?)", re.IGNORECASE)
_TWO_FA_TEXT_RE = re.compile(
    r"(?:two-factor authentication|two-step verification|\b2fa\b|\bmfa\b|one-time passcode|enter verification code|输入验证码|请输入短信验证码|短信验证码|双重验证|二次验证)",
    re.IGNORECASE,
)
_QR_TEXT_RE = re.compile(
    r"(?:扫码登录|请使用手机扫码|扫描二维码登录|qr\s+code\s+login|scan\s+qr)",
    re.IGNORECASE,
)
_LOGIN_URL_RE = re.compile(
    r"/(?:login|signin|sign-in|auth/login|accounts/login|sso/login|passport(?:/login)?)(?:/|$|\?)",
    re.IGNORECASE,
)
_LOGIN_TITLE_RE = re.compile(
    r"(?:\bsign\s+in\b|\blog\s+in\b|\blogin\b|账号登录|用户登录|请先登录|登录)",
    re.IGNORECASE,
)
_LOGIN_TEXT_RE = re.compile(
    r"(?:sign\s+in\s+to\s+continue|log\s+in\s+to\s+continue|please\s+sign\s+in|please\s+log\s+in|请登录后继续|请先登录|登录后查看|登录后继续)",
    re.IGNORECASE,
)

_INLINE_SECRET_RES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization\s*:\s*)(?:(?:bearer|basic|token|digest)\s+)?[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:set-)?cookie\s*:\s*)[^\r\n]+"), r"\1[REDACTED]"),
    (
        re.compile(r"(?i)\b(password|passwd|pwd|otp|cvv|cvc|token|api[_-]?key)(\s*[:=]\s*)([^\s,;\"']+)"),
        r"\1\2[REDACTED]",
    ),
    (
        re.compile(r"(密码|验证码|动态码|校验码)(\s*[:：=]\s*)([^\s,;，；\"']+)"),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"(?<!\d)(?:\d{4}[\s-]){3}\d{1,7}(?!\d)"), "[REDACTED]"),
)

_SNAPSHOT_EXTRACT_JS = """
(maxElements) => {
  const CAPTCHA_FRAME_RE = /recaptcha|hcaptcha|turnstile|challenges\\.cloudflare\\.com|geetest|arkoselabs|funcaptcha/i;
  const SENSITIVE_ATTR_RE = /password|passwd|pwd|otp|totp|one-time-code|cc-number|cc-csc|cc-exp|card[-_\\s]?number|cvv|cvc|验证码|动态码|密码|银行卡|卡号/i;

  document.querySelectorAll('[data-muse-ref]').forEach((el) => {
    el.removeAttribute('data-muse-ref');
  });

  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  let hasCaptchaFrame = false;
  document.querySelectorAll('iframe[src]').forEach((frame) => {
    if (CAPTCHA_FRAME_RE.test(frame.getAttribute('src') || '')) {
      hasCaptchaFrame = true;
    }
  });

  let hasPasswordInput = false;
  document.querySelectorAll('input[type="password"]').forEach((inp) => {
    if (isVisible(inp)) hasPasswordInput = true;
  });

  const getLabel = (el) => {
    const aria = (el.getAttribute('aria-label') || '').trim();
    if (aria) return aria;
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl && lbl.innerText) return lbl.innerText.trim();
    }
    const parentLabel = el.closest('label');
    if (parentLabel && parentLabel.innerText) return parentLabel.innerText.trim();
    const ph = (el.getAttribute('placeholder') || '').trim();
    if (ph) return ph;
    const title = (el.getAttribute('title') || '').trim();
    if (title) return title;
    const text = (el.innerText || '').trim().replace(/\\s+/g, ' ');
    if (text) return text.slice(0, 120);
    return (el.getAttribute('name') || '').trim();
  };

  const selector = [
    'a[href]',
    'button',
    'input',
    'select',
    'textarea',
    '[role="button"]',
    '[role="link"]',
    '[role="textbox"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="combobox"]',
    '[role="tab"]',
  ].join(',');

  const elements = [];
  let idx = 0;
  for (const el of document.querySelectorAll(selector)) {
    if (elements.length >= maxElements) break;
    const tag = (el.tagName || '').toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    if (inputType === 'hidden') continue;
    if (!isVisible(el)) continue;

    idx += 1;
    const ref = `e${idx}`;
    el.setAttribute('data-muse-ref', ref);

    const role = (el.getAttribute('role') || (
      tag === 'a' ? 'link' :
      tag === 'button' ? 'button' :
      tag === 'select' ? 'combobox' :
      tag === 'textarea' ? 'textbox' :
      tag === 'input' ? (inputType === 'submit' || inputType === 'button' ? 'button' : 'textbox') :
      tag
    )).toLowerCase();

    const name = (el.getAttribute('name') || '').trim().slice(0, 120);
    const autocomplete = (el.getAttribute('autocomplete') || '').trim().toLowerCase().slice(0, 80);
    const label = getLabel(el).slice(0, 160);
    const text = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 120);
    const isSensitive = (
      inputType === 'password' ||
      SENSITIVE_ATTR_RE.test(autocomplete) ||
      SENSITIVE_ATTR_RE.test(name) ||
      SENSITIVE_ATTR_RE.test(label)
    );

    const item = {
      ref,
      tag,
      role,
      label,
      name,
      autocomplete,
      text,
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
    };
    if (inputType) item.input_type = inputType;
    if (isSensitive && (tag === 'input' || tag === 'textarea') && el.value) {
      item.value = '[REDACTED]';
    }
    elements.push(item);
  }

  return {
    url: String(window.location.href || ''),
    title: String(document.title || ''),
    text: String((document.body && document.body.innerText) || '').slice(0, 20000),
    elements,
    has_captcha_frame: hasCaptchaFrame,
    has_password_input: hasPasswordInput,
    viewport_width: Number(window.innerWidth || 0),
    viewport_height: Number(window.innerHeight || 0),
  };
}
"""

_INJECT_MASK_CSS_JS = """
({ styleId, selector }) => {
  let styleEl = document.getElementById(styleId);
  if (!styleEl) {
    styleEl = document.createElement('style');
    styleEl.id = styleId;
    (document.head || document.documentElement).appendChild(styleEl);
  }
  styleEl.textContent = `${selector} { visibility: hidden !important; }`;
  return true;
}
"""

_REMOVE_MASK_CSS_JS = """
(styleId) => {
  const styleEl = document.getElementById(styleId);
  if (styleEl && styleEl.parentNode) {
    styleEl.parentNode.removeChild(styleEl);
  }
  return true;
}
"""

_ELEMENT_META_JS = """
(el) => {
  const tag = (el.tagName || '').toLowerCase();
  const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
  const aria = (el.getAttribute('aria-label') || '').trim();
  const ph = (el.getAttribute('placeholder') || '').trim();
  let lblText = '';
  if (el.id) {
    const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (lbl && lbl.innerText) lblText = lbl.innerText.trim();
  }
  const parentLabel = el.closest('label');
  if (!lblText && parentLabel && parentLabel.innerText) lblText = parentLabel.innerText.trim();
  return {
    tag,
    input_type: inputType,
    name: (el.getAttribute('name') || '').trim().slice(0, 120),
    autocomplete: (el.getAttribute('autocomplete') || '').trim().toLowerCase().slice(0, 80),
    label: (aria || lblText || ph || el.getAttribute('title') || el.innerText || '').trim().slice(0, 160),
    text: (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 120),
  };
}
"""

_PAGE_GATE_PROBE_JS = """
() => {
  const CAPTCHA_FRAME_RE = /recaptcha|hcaptcha|turnstile|challenges\\.cloudflare\\.com|geetest|arkoselabs|funcaptcha/i;
  let hasCaptchaFrame = false;
  document.querySelectorAll('iframe[src]').forEach((frame) => {
    if (CAPTCHA_FRAME_RE.test(frame.getAttribute('src') || '')) {
      hasCaptchaFrame = true;
    }
  });
  let hasPasswordInput = false;
  document.querySelectorAll('input[type="password"]').forEach((inp) => {
    const style = window.getComputedStyle(inp);
    const rect = inp.getBoundingClientRect();
    if (style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0) {
      hasPasswordInput = true;
    }
  });
  return { has_captcha_frame: hasCaptchaFrame, has_password_input: hasPasswordInput };
}
"""

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("pc_companion")


def is_default_daily_browser_profile(path: Path) -> bool:
    normalized = str(path.expanduser().resolve()).replace("\\", "/").lower()
    if any(marker in normalized for marker in _DAILY_BROWSER_PROFILE_MARKERS):
        return True
    return False


def resolve_isolated_profile_dir(raw_path: str | Path | None = None) -> Path:
    candidate = Path(str(raw_path).strip()) if raw_path and str(raw_path).strip() else DEFAULT_BROWSER_PROFILE_DIR
    resolved = candidate.expanduser().resolve()
    if is_default_daily_browser_profile(resolved):
        raise ValueError(
            f"出于安全隔离要求，禁止挂载日常默认浏览器配置目录：{resolved}。"
            f"请使用独立目录（默认 {DEFAULT_BROWSER_PROFILE_DIR}）。"
        )
    return resolved


def validate_http_url(raw_url: str | None) -> str:
    url = str(raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("仅允许打开有效的 http:// 或 https:// 网址")
    return url


def clamp_max_chars(value: Any, default: int = 4000) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    return max(SNAPSHOT_MIN_CHARS, min(SNAPSHOT_MAX_CHARS, parsed))


def parse_include_screenshot(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    return default


def clamp_screenshot_quality(value: Any, default: int = SCREENSHOT_DEFAULT_QUALITY) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, float):
        if not value.is_integer():
            return default
        parsed = int(value)
    else:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
    return max(SCREENSHOT_MIN_QUALITY, min(SCREENSHOT_MAX_QUALITY, parsed))


def compute_retry_screenshot_quality(quality: int) -> int | None:
    clamped = clamp_screenshot_quality(quality)
    if clamped <= SCREENSHOT_MIN_QUALITY:
        return None
    return max(SCREENSHOT_MIN_QUALITY, min(clamped - 15, 35))


def extract_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Parse width and height from JPEG SOF markers without external dependencies."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    idx = 2
    length = len(data)
    while idx < length:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < length and data[idx] == 0xFF:
            idx += 1
        if idx >= length:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > length:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > length:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if idx + 7 <= length:
                height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                if width > 0 and height > 0:
                    return int(width), int(height)
            break
        idx += seg_len
    return None


def decide_screenshot_skip_reason(
    *,
    takeover_active: bool,
    gate_reason: str | None = None,
    url: str = "",
    title: str = "",
    text: str = "",
    has_password_input: bool = False,
    has_captcha_frame: bool = False,
    elements: list[dict[str, Any]] | None = None,
) -> str | None:
    """Decide whether screenshot capture must be skipped for security/privacy."""
    if takeover_active:
        return "takeover_active"
    effective_gate = gate_reason
    if effective_gate is None:
        effective_gate = detect_human_takeover_gate(
            url=url,
            title=title,
            text=text,
            has_password_input=has_password_input,
            has_captcha_frame=has_captcha_frame,
        )
    if effective_gate:
        return f"human_takeover_gate: {effective_gate}"
    payment_url_reason = classify_sensitive_target(action="navigate", url=url)
    if payment_url_reason:
        return f"sensitive_page: {payment_url_reason}"
    for elem in elements or ():
        if not isinstance(elem, dict):
            continue
        if str(elem.get("input_type") or "").strip().lower() == "password":
            return "sensitive_page: password_input"
        ac_tokens = {tok.strip().lower() for tok in str(elem.get("autocomplete") or "").split() if tok.strip()}
        matched_ac = ac_tokens & _SENSITIVE_AUTOCOMPLETE_TOKENS
        if matched_ac:
            return f"sensitive_page: autocomplete={sorted(matched_ac)[0]}"
    return None


def sanitize_error_message(message: str) -> str:
    cleaned = str(message or "")
    for pattern, repl in _INLINE_SECRET_RES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned[:1000]


def classify_sensitive_target(
    label: str = "",
    name: str = "",
    input_type: str = "",
    text: str = "",
    autocomplete: str = "",
    action: str = "",
    url: str = "",
) -> str | None:
    """Heuristically classify sensitive browser targets requiring human approval."""
    itype = str(input_type or "").strip().lower()
    if itype == "password":
        return "password: input[type=password]"

    ac_tokens = {tok.strip().lower() for tok in str(autocomplete or "").split() if tok.strip()}
    matched_ac = ac_tokens & _SENSITIVE_AUTOCOMPLETE_TOKENS
    if matched_ac:
        token = sorted(matched_ac)[0]
        if "password" in token:
            return f"password: autocomplete={token}"
        if token == "one-time-code":
            return f"otp: autocomplete={token}"
        return f"payment: autocomplete={token}"

    haystack = " ".join(
        part.strip()
        for part in (str(label or ""), str(name or ""), str(text or ""))
        if part and str(part).strip()
    )
    if haystack:
        for category, pattern in _SENSITIVE_TARGET_RULES:
            match = pattern.search(haystack)
            if match:
                return f"{category}: {match.group(0)}"

    if str(action or "").strip().lower() == "navigate" and url:
        parsed = urlparse(str(url))
        path_and_query = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
        match = _SENSITIVE_URL_PATH_RE.search(path_and_query)
        if match:
            return f"payment: {match.group(0).strip('/')}"

    return None


def detect_human_takeover_gate(
    url: str = "",
    title: str = "",
    text: str = "",
    *,
    has_password_input: bool = False,
    has_captcha_frame: bool = False,
) -> str | None:
    """Detect CAPTCHA/Turnstile/slider, 2FA, QR login, or login walls honestly."""
    url_s = str(url or "")
    title_s = str(title or "")
    text_s = str(text or "")
    combined_title_text = f"{title_s}\n{text_s}"

    if has_captcha_frame or _CAPTCHA_URL_RE.search(url_s) or _CAPTCHA_TEXT_RE.search(combined_title_text):
        return "检测到人机验证（CAPTCHA / Turnstile / 滑块），请在本地隔离浏览器窗口中手动完成。"
    if _TWO_FA_URL_RE.search(url_s) or _TWO_FA_TEXT_RE.search(combined_title_text):
        return "检测到二次验证（2FA / 短信验证码），请在本地隔离浏览器窗口中手动完成。"
    if _QR_TEXT_RE.search(combined_title_text):
        return "检测到扫码登录页面，请在本地隔离浏览器窗口中手动扫码完成。"
    if (
        has_password_input
        or _LOGIN_URL_RE.search(url_s)
        or _LOGIN_TITLE_RE.search(title_s)
        or _LOGIN_TEXT_RE.search(text_s)
    ):
        return "检测到登录墙或密码输入页面，请在本地隔离浏览器窗口中手动登录。"
    return None


def _is_redactable_field(elem: dict[str, Any]) -> bool:
    input_type = str(elem.get("input_type") or "").strip().lower()
    if input_type == "password":
        return True
    reason = classify_sensitive_target(
        label=str(elem.get("label") or ""),
        name=str(elem.get("name") or ""),
        input_type=input_type,
        autocomplete=str(elem.get("autocomplete") or ""),
    )
    if reason is None:
        return False
    category = reason.split(":", 1)[0]
    return category in {"password", "otp", "payment"}


def redact_sensitive_fields(
    elements: list[dict[str, Any]],
    text: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Redact password/OTP/credit-card element values and obvious inline secrets."""
    sanitized_elements: list[dict[str, Any]] = []
    for raw in elements:
        if not isinstance(raw, dict):
            continue
        item = {
            k: v
            for k, v in raw.items()
            if str(k).strip().lower() not in _SENSITIVE_FIELD_KEYS_TO_DROP
        }
        if _is_redactable_field(item) and "value" in item and item["value"] not in (None, ""):
            item["value"] = "[REDACTED]"
        sanitized_elements.append(item)

    sanitized_text = str(text or "")
    for pattern, repl in _INLINE_SECRET_RES:
        sanitized_text = pattern.sub(repl, sanitized_text)
    return sanitized_elements, sanitized_text


def is_playwright_available() -> bool:
    try:
        return importlib.util.find_spec("playwright.async_api") is not None
    except (ImportError, ValueError):
        return False


class IsolatedBrowserManager:
    """Manages a dedicated persistent Playwright browser context (no daily profile, no 0.0.0.0 CDP)."""

    def __init__(self, profile_dir: Path) -> None:
        self.profile_dir = resolve_isolated_profile_dir(profile_dir)
        self.takeover_active: bool = False
        self._lock = asyncio.Lock()
        self._playwright: Any = None
        self._context: Any = None
        self._active_page: Any = None
        self._ref_map: dict[str, dict[str, Any]] = {}

    def _live_pages(self) -> list[Any]:
        if self._context is None:
            return []
        try:
            return [p for p in self._context.pages if not p.is_closed()]
        except Exception:
            self._context = None
            self._active_page = None
            return []

    def _get_active_page(self) -> Any:
        pages = self._live_pages()
        if not pages:
            self._active_page = None
            return None
        if self._active_page in pages and not self._active_page.is_closed():
            return self._active_page
        self._active_page = pages[-1]
        return self._active_page

    async def _ensure_context(self) -> Any:
        if self._context is not None:
            try:
                _ = self._context.pages
                return self._context
            except Exception:
                self._context = None
                self._active_page = None

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()

        # Playwright connects to Chromium over an internal stdio pipe by default:
        # no remote debugging port is bound to 0.0.0.0 or exposed on the LAN.
        self._context = await self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=False,
        )
        return self._context

    async def _ensure_page(self) -> Any:
        ctx = await self._ensure_context()
        page = self._get_active_page()
        if page is None:
            page = await ctx.new_page()
            self._active_page = page
        return page

    async def _safe_page_info(self, page: Any) -> tuple[str, str]:
        if page is None:
            return "", ""
        try:
            url = str(page.url or "")
        except Exception:
            url = ""
        try:
            title = str(await page.title() or "")
        except Exception:
            title = ""
        return url, title

    async def close(self) -> None:
        async with self._lock:
            ctx = self._context
            pw = self._playwright
            self._context = None
            self._active_page = None
            self._playwright = None
            self._ref_map.clear()
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass
            if pw is not None:
                try:
                    await pw.stop()
                except Exception:
                    pass

    async def open_url(self, url: str) -> dict[str, Any]:
        target_url = validate_http_url(url)
        async with self._lock:
            if not is_playwright_available():
                opened = await asyncio.to_thread(webbrowser.open, target_url)
                return {
                    "opened": bool(opened),
                    "url": target_url,
                    "isolated": False,
                    "mode": "system_fallback",
                    "title": "",
                    "message": "未安装 Playwright（.[browser]），已回退至系统默认浏览器打开（非隔离模式）。",
                }
            try:
                page = await self._ensure_page()
            except Exception as exc:
                logger.warning("Playwright launch failed, falling back to system browser: %s", exc)
                opened = await asyncio.to_thread(webbrowser.open, target_url)
                return {
                    "opened": bool(opened),
                    "url": target_url,
                    "isolated": False,
                    "mode": "system_fallback",
                    "title": "",
                    "message": (
                        f"隔离浏览器启动失败（{sanitize_error_message(str(exc))}），已回退至系统默认浏览器打开。"
                        "如需完整隔离模式，请运行：playwright install chromium"
                    ),
                }

            await page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)
            self._ref_map.clear()
            final_url, title = await self._safe_page_info(page)
            return {
                "opened": True,
                "url": final_url or target_url,
                "isolated": True,
                "mode": "playwright",
                "title": title,
            }

    async def status(self, *, allow_browser: bool) -> dict[str, Any]:
        if not allow_browser:
            return {
                "available": False,
                "mode": "disabled",
                "profile_dir": str(self.profile_dir),
                "takeover_active": False,
                "tabs": [],
                "active_url": "",
                "active_title": "",
            }
        async with self._lock:
            if not is_playwright_available():
                return {
                    "available": True,
                    "mode": "system_fallback",
                    "profile_dir": str(self.profile_dir),
                    "takeover_active": self.takeover_active,
                    "tabs": [],
                    "active_url": "",
                    "active_title": "",
                }

            tabs: list[dict[str, Any]] = []
            pages = self._live_pages()
            for idx, page in enumerate(pages):
                url, title = await self._safe_page_info(page)
                tabs.append({"index": idx, "url": url, "title": title})
            active_page = self._get_active_page()
            active_url, active_title = await self._safe_page_info(active_page)
            return {
                "available": True,
                "mode": "playwright",
                "profile_dir": str(self.profile_dir),
                "takeover_active": self.takeover_active,
                "tabs": tabs,
                "active_url": active_url,
                "active_title": active_title,
            }

    async def _capture_masked_jpeg(self, page: Any, quality: int) -> bytes:
        mask_locators: list[Any] = []
        if hasattr(page, "locator"):
            try:
                loc = page.locator(_SENSITIVE_MASK_CSS_SELECTOR)
                if loc is not None:
                    mask_locators = [loc]
            except Exception:
                mask_locators = []

        if mask_locators:
            try:
                return bytes(
                    await page.screenshot(
                        type="jpeg",
                        quality=quality,
                        full_page=False,
                        mask=mask_locators,
                    )
                )
            except TypeError:
                pass
            except Exception as exc:
                if "mask" not in str(exc).lower():
                    raise

        await page.evaluate(
            _INJECT_MASK_CSS_JS,
            {"styleId": _SENSITIVE_MASK_STYLE_ID, "selector": _SENSITIVE_MASK_CSS_SELECTOR},
        )
        try:
            return bytes(
                await page.screenshot(
                    type="jpeg",
                    quality=quality,
                    full_page=False,
                )
            )
        finally:
            try:
                await page.evaluate(_REMOVE_MASK_CSS_JS, _SENSITIVE_MASK_STYLE_ID)
            except Exception:
                pass

    async def snapshot(
        self,
        max_chars: Any = None,
        include_screenshot: Any = False,
        screenshot_quality: Any = SCREENSHOT_DEFAULT_QUALITY,
    ) -> dict[str, Any]:
        limit = clamp_max_chars(max_chars)
        want_screenshot = parse_include_screenshot(include_screenshot, default=False)
        quality = clamp_screenshot_quality(screenshot_quality, default=SCREENSHOT_DEFAULT_QUALITY)
        async with self._lock:
            if not is_playwright_available():
                res_unavailable: dict[str, Any] = {
                    "ok": False,
                    "url": "",
                    "title": "",
                    "text": "",
                    "elements": [],
                    "needs_human_takeover": False,
                    "takeover_active": self.takeover_active,
                    "message": "未安装 Playwright（.[browser]），system_fallback 模式不支持网页快照。",
                }
                if want_screenshot:
                    res_unavailable["screenshot_skipped_reason"] = "playwright_unavailable"
                return res_unavailable
            page = self._get_active_page()
            if page is None:
                res_no_page: dict[str, Any] = {
                    "ok": False,
                    "url": "",
                    "title": "",
                    "text": "",
                    "elements": [],
                    "needs_human_takeover": False,
                    "takeover_active": self.takeover_active,
                    "message": "当前没有活动的隔离浏览器标签页，请先调用 browser_open_url。",
                }
                if want_screenshot:
                    res_no_page["screenshot_skipped_reason"] = "no_active_page"
                return res_no_page

            raw = await page.evaluate(_SNAPSHOT_EXTRACT_JS, MAX_SNAPSHOT_ELEMENTS)
            url = str(raw.get("url") or "")
            title = str(raw.get("title") or "")
            raw_text = str(raw.get("text") or "")
            raw_elements = raw.get("elements") if isinstance(raw.get("elements"), list) else []
            has_captcha_frame = bool(raw.get("has_captcha_frame"))
            has_password_input = bool(raw.get("has_password_input"))

            sanitized_elements, sanitized_text = redact_sensitive_fields(raw_elements, raw_text)
            if len(sanitized_text) > limit:
                sanitized_text = sanitized_text[:limit] + "\n...[已截断]"

            self._ref_map.clear()
            public_elements: list[dict[str, Any]] = []
            for elem in sanitized_elements[:MAX_SNAPSHOT_ELEMENTS]:
                ref = str(elem.get("ref") or "").strip()
                if not ref:
                    continue
                self._ref_map[ref] = {
                    "selector": f'[data-muse-ref="{ref}"]',
                    "tag": str(elem.get("tag") or ""),
                    "role": str(elem.get("role") or ""),
                    "label": str(elem.get("label") or ""),
                    "name": str(elem.get("name") or ""),
                    "input_type": str(elem.get("input_type") or ""),
                    "autocomplete": str(elem.get("autocomplete") or ""),
                    "text": str(elem.get("text") or ""),
                    "disabled": bool(elem.get("disabled")),
                    "url": url,
                }
                pub: dict[str, Any] = {
                    "ref": ref,
                    "tag": str(elem.get("tag") or ""),
                    "role": str(elem.get("role") or ""),
                    "label": str(elem.get("label") or ""),
                }
                if elem.get("input_type"):
                    pub["input_type"] = str(elem["input_type"])
                if elem.get("disabled"):
                    pub["disabled"] = True
                if elem.get("value") == "[REDACTED]":
                    pub["value"] = "[REDACTED]"
                public_elements.append(pub)

            gate_reason = detect_human_takeover_gate(
                url=url,
                title=title,
                text=sanitized_text,
                has_password_input=has_password_input,
                has_captcha_frame=has_captcha_frame,
            )
            result: dict[str, Any] = {
                "ok": True,
                "url": url,
                "title": title,
                "text": sanitized_text,
                "elements": public_elements,
                "needs_human_takeover": bool(gate_reason),
                "takeover_active": self.takeover_active,
            }
            if gate_reason:
                result["takeover_reason"] = gate_reason

            if want_screenshot:
                skip_reason = decide_screenshot_skip_reason(
                    takeover_active=self.takeover_active,
                    gate_reason=gate_reason,
                    url=url,
                    title=title,
                    text=sanitized_text,
                    has_password_input=has_password_input,
                    has_captcha_frame=has_captcha_frame,
                    elements=sanitized_elements,
                )
                if skip_reason:
                    result["screenshot_skipped_reason"] = skip_reason
                else:
                    try:
                        img_bytes = await self._capture_masked_jpeg(page, quality)
                        if len(img_bytes) > SCREENSHOT_MAX_BYTES:
                            retry_q = compute_retry_screenshot_quality(quality)
                            if retry_q is not None:
                                img_bytes = await self._capture_masked_jpeg(page, retry_q)
                        if len(img_bytes) > SCREENSHOT_MAX_BYTES:
                            result["screenshot_skipped_reason"] = "too_large"
                        else:
                            shot: dict[str, Any] = {
                                "mime": "image/jpeg",
                                "data_b64": base64.b64encode(img_bytes).decode("ascii"),
                                "bytes": len(img_bytes),
                            }
                            dims = extract_jpeg_dimensions(img_bytes)
                            if dims is None:
                                vp = getattr(page, "viewport_size", None)
                                if isinstance(vp, dict):
                                    vw, vh = vp.get("width"), vp.get("height")
                                    if isinstance(vw, int) and isinstance(vh, int) and vw > 0 and vh > 0:
                                        dims = (vw, vh)
                            if dims is None:
                                raw_vw = raw.get("viewport_width")
                                raw_vh = raw.get("viewport_height")
                                if (
                                    isinstance(raw_vw, int)
                                    and isinstance(raw_vh, int)
                                    and raw_vw > 0
                                    and raw_vh > 0
                                ):
                                    dims = (raw_vw, raw_vh)
                            if dims is not None:
                                shot["width"] = dims[0]
                                shot["height"] = dims[1]
                            result["screenshot"] = shot
                    except Exception as exc:
                        result["screenshot_skipped_reason"] = (
                            f"capture_error: {sanitize_error_message(str(exc))[:160]}"
                        )
            return result

    async def act(self, params: dict[str, Any]) -> dict[str, Any]:
        action = str(params.get("action") or "").strip().lower()
        if action not in BROWSER_ACTIONS:
            raise ValueError(f"不支持的 browser_act action: {action or '(空)'}")

        async with self._lock:
            active_page = self._get_active_page()
            active_url, active_title = await self._safe_page_info(active_page)

            if self.takeover_active:
                return {
                    "ok": False,
                    "action": action,
                    "url": active_url,
                    "title": active_title,
                    "message": "当前处于人工接管模式（takeover_active=true），已拒绝所有自动化操作。请在手动完成后调用 browser_takeover(mode='resume')。",
                    "needs_human_takeover": True,
                    "takeover_active": True,
                }

            ref = str(params.get("ref") or "").strip()
            approved = params.get("approved") is True
            target_url = validate_http_url(params.get("url")) if action == "navigate" else ""
            ref_meta = self._ref_map.get(ref) if ref else None
            target_label = str(params.get("target_label") or "").strip()

            combined_label = " ".join(
                p for p in (ref_meta.get("label", "") if ref_meta else "", target_label) if p
            )
            sensitive_reason = classify_sensitive_target(
                label=combined_label,
                name=ref_meta.get("name", "") if ref_meta else "",
                input_type=ref_meta.get("input_type", "") if ref_meta else "",
                text=ref_meta.get("text", "") if ref_meta else "",
                autocomplete=ref_meta.get("autocomplete", "") if ref_meta else "",
                action=action,
                url=target_url,
            )
            if sensitive_reason and not approved:
                return {
                    "ok": False,
                    "action": action,
                    "url": active_url,
                    "title": active_title,
                    "message": f"检测到敏感目标（{sensitive_reason}），必须经人工审批（approved=true）后才允许执行。",
                    "requires_approval": True,
                    "sensitivity_reason": sensitive_reason,
                }

            if not is_playwright_available():
                return {
                    "ok": False,
                    "action": action,
                    "url": active_url,
                    "title": active_title,
                    "message": "未安装 Playwright（.[browser]），system_fallback 模式不支持 browser_act。",
                }

            if action == "navigate":
                page = await self._ensure_page()
                await page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)
                self._ref_map.clear()
                message = f"已导航至 {target_url}"
            else:
                if active_page is None:
                    return {
                        "ok": False,
                        "action": action,
                        "url": "",
                        "title": "",
                        "message": "当前没有活动的隔离浏览器标签页，请先调用 browser_open_url。",
                    }
                page = active_page
                if action == "scroll":
                    direction = str(params.get("direction") or "down").strip().lower()
                    delta = -650 if direction == "up" else 650
                    await page.evaluate("(dy) => window.scrollBy(0, dy)", delta)
                    message = f"已向{'上' if delta < 0 else '下'}滚动页面。"
                elif action == "back":
                    await page.go_back(wait_until="domcontentloaded", timeout=10_000)
                    self._ref_map.clear()
                    message = "已返回上一页。"
                else:
                    if not ref:
                        raise ValueError(f"browser_act {action} 缺少 ref 参数")
                    if ref_meta is None:
                        return {
                            "ok": False,
                            "action": action,
                            "url": active_url,
                            "title": active_title,
                            "message": f"元素引用 {ref} 不存在或已过期，请重新调用 browser_snapshot。",
                        }
                    locator = page.locator(ref_meta["selector"]).first
                    if await locator.count() == 0:
                        return {
                            "ok": False,
                            "action": action,
                            "url": active_url,
                            "title": active_title,
                            "message": f"页面上已找不到元素 {ref}，请重新调用 browser_snapshot。",
                        }

                    live_meta = await locator.evaluate(_ELEMENT_META_JS)
                    live_combined_label = " ".join(
                        p for p in (str(live_meta.get("label") or ""), target_label) if p
                    )
                    live_reason = classify_sensitive_target(
                        label=live_combined_label,
                        name=str(live_meta.get("name") or ""),
                        input_type=str(live_meta.get("input_type") or ""),
                        text=str(live_meta.get("text") or ""),
                        autocomplete=str(live_meta.get("autocomplete") or ""),
                        action=action,
                    )
                    if live_reason and not approved:
                        return {
                            "ok": False,
                            "action": action,
                            "url": active_url,
                            "title": active_title,
                            "message": f"检测到敏感目标（{live_reason}），必须经人工审批（approved=true）后才允许执行。",
                            "requires_approval": True,
                            "sensitivity_reason": live_reason,
                        }

                    if action == "click":
                        await locator.click(timeout=10_000)
                        try:
                            await page.wait_for_load_state("domcontentloaded", timeout=5_000)
                        except Exception:
                            pass
                        message = f"已点击元素 {ref}。"
                    elif action == "fill":
                        raw_value = params.get("value")
                        await locator.fill("" if raw_value is None else str(raw_value), timeout=10_000)
                        if live_reason or sensitive_reason:
                            message = f"已在元素 {ref} 完成输入（敏感字段内容已脱敏）。"
                        else:
                            message = f"已在元素 {ref} 完成输入。"
                    elif action == "select":
                        if params.get("value") is None:
                            raise ValueError("browser_act select 缺少 value 参数")
                        await locator.select_option(str(params.get("value")), timeout=10_000)
                        message = f"已在元素 {ref} 完成选项切换。"
                    else:
                        raise ValueError(f"不支持的 browser_act action: {action}")

            new_url, new_title = await self._safe_page_info(page)
            if action == "click" and new_url != active_url:
                self._ref_map.clear()

            has_captcha_frame = False
            has_password_input = False
            try:
                probe = await page.evaluate(_PAGE_GATE_PROBE_JS)
                has_captcha_frame = bool(probe.get("has_captcha_frame"))
                has_password_input = bool(probe.get("has_password_input"))
            except Exception:
                pass
            gate_reason = detect_human_takeover_gate(
                url=new_url,
                title=new_title,
                text="",
                has_password_input=has_password_input,
                has_captcha_frame=has_captcha_frame,
            )

            result: dict[str, Any] = {
                "ok": True,
                "action": action,
                "url": new_url,
                "title": new_title,
                "message": message,
            }
            if gate_reason:
                result["needs_human_takeover"] = True
                result["takeover_reason"] = gate_reason
            return result

    def takeover(self, mode: str) -> dict[str, Any]:
        normalized = str(mode or "").strip().lower()
        if normalized not in {"pause", "resume"}:
            raise ValueError("browser_takeover 的 mode 仅支持 'pause' 或 'resume'")
        self.takeover_active = normalized == "pause"
        return {
            "ok": True,
            "takeover_active": self.takeover_active,
            "message": (
                "已进入人工接管模式：自动化操作已暂停，请在本地隔离浏览器窗口中手动完成操作。"
                if self.takeover_active
                else "已恢复自动化控制：可以继续执行快照与受控操作。"
            ),
        }


@dataclass
class CompanionConfig:
    server_url: str
    token: str
    ollama_url: str
    workspace: Path
    device_name: str
    allow_shell: bool
    allow_browser: bool
    heartbeat_interval: float = 20.0
    browser_profile_dir: Path = field(default_factory=lambda: DEFAULT_BROWSER_PROFILE_DIR)
    _browser: IsolatedBrowserManager | None = field(default=None, init=False, repr=False)

    @property
    def os_label(self) -> str:
        return f"{platform.system()} {platform.release()}".strip()

    @property
    def capabilities(self) -> list[str]:
        caps = ["ollama_chat"]
        if self.allow_shell:
            caps.append("run_command")
        if self.allow_browser:
            caps.extend(
                [
                    "open_browser_url",
                    "browser_isolated",
                    "browser_snapshot",
                    "browser_act",
                    "browser_takeover",
                ]
            )
        return caps


def get_browser_manager(cfg: CompanionConfig) -> IsolatedBrowserManager:
    if cfg._browser is None:
        cfg._browser = IsolatedBrowserManager(cfg.browser_profile_dir)
    return cfg._browser


def normalize_server_ws_url(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if url.startswith("https://"):
        url = "wss://" + url[len("https://") :]
    elif url.startswith("http://"):
        url = "ws://" + url[len("http://") :]
    parsed = urlparse(url)
    if not parsed.path or parsed.path == "/":
        return f"{url}/api/bridge/ws"
    return url


def normalize_ollama_base(raw_url: str) -> str:
    url = raw_url.strip().rstrip("/")
    if url.endswith("/api/chat"):
        url = url[: -len("/api/chat")]
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    return url.rstrip("/")


def resolve_sandboxed_cwd(workspace_root: Path, requested_cwd: str | None) -> Path:
    root = workspace_root.resolve()
    if not requested_cwd:
        return root
    raw_path = Path(str(requested_cwd).strip())
    target = raw_path.resolve() if raw_path.is_absolute() else (root / raw_path).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"工作目录越界：仅允许在工作区 {root} 内执行命令")
    if not target.exists() or not target.is_dir():
        raise ValueError(f"工作目录不存在: {target}")
    return target


def _resolve_target_ollama_url(default_base: str, override: Any) -> str:
    if not override or not isinstance(override, str):
        return default_base
    candidate = normalize_ollama_base(override)
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        return default_base
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("出于安全限制，ollama_url 仅允许指向本机回环地址")
    return candidate


async def handle_ollama_chat(
    cfg: CompanionConfig,
    req_id: str,
    params: dict[str, Any],
    send_json: Any,
) -> dict[str, Any]:
    target_base = _resolve_target_ollama_url(cfg.ollama_url, params.get("ollama_url"))
    endpoint = f"{target_base}/api/chat"
    model = str(params.get("model") or "").strip()
    if not model:
        raise ValueError("ollama_chat 缺少 model 参数")

    payload: dict[str, Any] = {
        "model": model,
        "messages": params.get("messages") or [],
        "stream": bool(params.get("stream", True)),
    }
    if "think" in params:
        payload["think"] = params["think"]
    if params.get("options"):
        payload["options"] = params["options"]
    if params.get("tools"):
        payload["tools"] = params["tools"]

    content_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    input_tokens = 0
    output_tokens = 0

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=30.0, read=None, write=60.0, pool=30.0)
        ) as client:
            if payload["stream"]:
                async with client.stream("POST", endpoint, json=payload) as resp:
                    if resp.status_code >= 400:
                        err_body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                        raise RuntimeError(f"本地 Ollama 返回 HTTP {resp.status_code}: {err_body}")
                    async for line in resp.aiter_lines():
                        raw = line.strip()
                        if not raw:
                            continue
                        try:
                            chunk = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        msg = chunk.get("message") or {}
                        t_delta = msg.get("thinking")
                        if t_delta:
                            thinking_parts.append(str(t_delta))
                            await send_json(
                                {
                                    "type": "rpc_stream",
                                    "id": req_id,
                                    "chunk": {"thinking": str(t_delta)},
                                }
                            )
                        delta = msg.get("content")
                        if delta:
                            content_parts.append(delta)
                            await send_json(
                                {
                                    "type": "rpc_stream",
                                    "id": req_id,
                                    "chunk": {"delta": delta},
                                }
                            )
                        for tc in msg.get("tool_calls") or []:
                            tool_calls.append(tc)
                        if chunk.get("prompt_eval_count"):
                            input_tokens = max(input_tokens, int(chunk["prompt_eval_count"]))
                        if chunk.get("eval_count"):
                            output_tokens = max(output_tokens, int(chunk["eval_count"]))
            else:
                resp = await client.post(endpoint, json=payload)
                if resp.status_code >= 400:
                    raise RuntimeError(f"本地 Ollama 返回 HTTP {resp.status_code}: {resp.text[:500]}")
                data = resp.json()
                msg = data.get("message") or {}
                if msg.get("content"):
                    content_parts.append(str(msg["content"]))
                tool_calls.extend(msg.get("tool_calls") or [])
                input_tokens = int(data.get("prompt_eval_count") or 0)
                output_tokens = int(data.get("eval_count") or 0)
    except httpx.ConnectError as exc:
        raise RuntimeError(
            f"无法连接本地 Ollama ({endpoint})，请确认 Ollama 服务已在本机启动。"
        ) from exc

    return {
        "content": "".join(content_parts),
        "thinking": "".join(thinking_parts),
        "tool_calls": tool_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model": model,
    }


async def handle_open_browser_url(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_browser:
        raise PermissionError("PC Companion 未开启 --allow-browser 权限，已拒绝打开浏览器")
    url = validate_http_url(params.get("url"))
    opened = await asyncio.to_thread(webbrowser.open, url)
    return {"opened": bool(opened), "url": url}


async def handle_browser_open_url(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_browser:
        raise PermissionError("PC Companion 未开启 --allow-browser 权限，已拒绝打开浏览器")
    url = validate_http_url(params.get("url"))
    return await get_browser_manager(cfg).open_url(url)


async def handle_browser_status(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    _ = params
    return await get_browser_manager(cfg).status(allow_browser=cfg.allow_browser)


async def handle_browser_snapshot(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_browser:
        raise PermissionError("PC Companion 未开启 --allow-browser 权限，已拒绝读取网页快照")
    include_screenshot = parse_include_screenshot(params.get("include_screenshot"), default=False)
    screenshot_quality = clamp_screenshot_quality(
        params.get("screenshot_quality"),
        default=SCREENSHOT_DEFAULT_QUALITY,
    )
    return await get_browser_manager(cfg).snapshot(
        max_chars=params.get("max_chars"),
        include_screenshot=include_screenshot,
        screenshot_quality=screenshot_quality,
    )


async def handle_browser_act(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_browser:
        raise PermissionError("PC Companion 未开启 --allow-browser 权限，已拒绝执行浏览器操作")
    return await get_browser_manager(cfg).act(params)


async def handle_browser_takeover(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_browser:
        raise PermissionError("PC Companion 未开启 --allow-browser 权限，已拒绝切换人工接管状态")
    return get_browser_manager(cfg).takeover(str(params.get("mode") or ""))


def _decode_output(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    if len(text) > MAX_OUTPUT_CHARS:
        return text[:MAX_OUTPUT_CHARS] + "\n...[输出过长已截断]"
    return text


async def handle_run_command(cfg: CompanionConfig, params: dict[str, Any]) -> dict[str, Any]:
    if not cfg.allow_shell:
        raise PermissionError("PC Companion 未开启 --allow-shell 权限，已拒绝执行本地命令")
    command = str(params.get("command") or "").strip()
    if not command:
        raise ValueError("run_command 缺少 command 参数")

    cwd = resolve_sandboxed_cwd(cfg.workspace, params.get("cwd"))
    timeout = min(max(float(params.get("timeout") or 60.0), 1.0), 300.0)

    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError as exc:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise TimeoutError(f"命令执行超时（>{timeout:g}s）") from exc

    return {
        "returncode": proc.returncode,
        "stdout": _decode_output(stdout_b),
        "stderr": _decode_output(stderr_b),
        "cwd": str(cwd),
    }


async def dispatch_rpc(
    cfg: CompanionConfig,
    req_id: str,
    method: str,
    params: dict[str, Any],
    send_json: Any,
) -> None:
    try:
        if method == "ollama_chat":
            result = await handle_ollama_chat(cfg, req_id, params, send_json)
        elif method == "open_browser_url":
            result = await handle_open_browser_url(cfg, params)
        elif method == "browser_open_url":
            result = await handle_browser_open_url(cfg, params)
        elif method == "browser_status":
            result = await handle_browser_status(cfg, params)
        elif method == "browser_snapshot":
            result = await handle_browser_snapshot(cfg, params)
        elif method == "browser_act":
            result = await handle_browser_act(cfg, params)
        elif method == "browser_takeover":
            result = await handle_browser_takeover(cfg, params)
        elif method == "run_command":
            result = await handle_run_command(cfg, params)
        else:
            raise ValueError(f"不支持的 RPC 方法: {method}")
        await send_json({"type": "rpc_response", "id": req_id, "ok": True, "result": result})
    except Exception as exc:
        safe_err = sanitize_error_message(str(exc))
        logger.warning("RPC %s (%s) failed: %s", method, req_id, safe_err)
        await send_json({"type": "rpc_response", "id": req_id, "ok": False, "error": safe_err})


async def run_session(cfg: CompanionConfig, stop_event: asyncio.Event) -> None:
    if websockets is None:
        raise RuntimeError("缺少依赖 websockets，请安装 pc_companion 依赖（pip install -e pc_companion）")
    logger.info("Connecting to %s as '%s' (%s)...", cfg.server_url, cfg.device_name, cfg.os_label)
    async with websockets.connect(
        cfg.server_url,
        ping_interval=None,
        max_size=16 * 1024 * 1024,
    ) as ws:
        send_lock = asyncio.Lock()

        async def send_json(data: dict[str, Any]) -> None:
            async with send_lock:
                await ws.send(json.dumps(data, ensure_ascii=False))

        await send_json(
            {
                "type": "auth",
                "token": cfg.token,
                "device_name": cfg.device_name,
                "os": cfg.os_label,
                "capabilities": cfg.capabilities,
            }
        )

        auth_raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
        auth_reply = json.loads(auth_raw)
        if auth_reply.get("type") != "auth_ok":
            raise PermissionError(auth_reply.get("detail") or "Bridge 认证失败")

        browser_mode = (
            "disabled"
            if not cfg.allow_browser
            else ("playwright" if is_playwright_available() else "system_fallback")
        )
        logger.info(
            "Connected! session=%s capabilities=%s workspace=%s browser_mode=%s profile_dir=%s",
            auth_reply.get("session_id"),
            cfg.capabilities,
            cfg.workspace,
            browser_mode,
            cfg.browser_profile_dir if cfg.allow_browser else "(disabled)",
        )

        active_tasks: set[asyncio.Task[Any]] = set()

        async def heartbeat_loop() -> None:
            while not stop_event.is_set():
                await asyncio.sleep(cfg.heartbeat_interval)
                await send_json({"type": "ping"})

        hb_task = asyncio.create_task(heartbeat_loop())
        try:
            while not stop_event.is_set():
                recv_task = asyncio.create_task(ws.recv())
                stop_task = asyncio.create_task(stop_event.wait())
                done, pending = await asyncio.wait(
                    {recv_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if stop_task in done:
                    break

                raw_msg = recv_task.result()
                try:
                    msg = json.loads(raw_msg)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue

                mtype = str(msg.get("type") or "").strip().lower()
                if mtype == "ping":
                    await send_json({"type": "pong"})
                elif mtype == "pong":
                    continue
                elif mtype == "rpc_request":
                    req_id = str(msg.get("id") or "").strip()
                    method = str(msg.get("method") or "").strip()
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    if req_id and method:
                        t = asyncio.create_task(dispatch_rpc(cfg, req_id, method, params, send_json))
                        active_tasks.add(t)
                        t.add_done_callback(active_tasks.discard)
        finally:
            hb_task.cancel()
            for t in list(active_tasks):
                t.cancel()
            await asyncio.gather(hb_task, *active_tasks, return_exceptions=True)


async def run_forever(cfg: CompanionConfig) -> int:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    backoff = 2.0
    try:
        while not stop_event.is_set():
            try:
                await run_session(cfg, stop_event)
                backoff = 2.0
            except PermissionError as exc:
                logger.error("Authentication rejected: %s", exc)
                return 2
            except ConnectionClosed as exc:
                code = getattr(getattr(exc, "rcvd", None), "code", getattr(exc, "code", None))
                if code == 4001:
                    logger.error("Token 无效或已过期（WS 4001），请在 BangBoom 设置页重新生成 Token 后重试。")
                    return 2
                logger.warning("WebSocket disconnected (code=%s), reconnecting in %.0fs...", code, backoff)
            except Exception as exc:
                logger.warning("Connection error: %s. Reconnecting in %.0fs...", exc, backoff)

            if stop_event.is_set():
                break
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                backoff = min(backoff * 1.8, 30.0)
    finally:
        if cfg._browser is not None:
            await cfg._browser.close()

    logger.info("PC Companion stopped.")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="BangBoom PC Companion 个人电脑联动守护进程",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("MUSE_BRIDGE_TOKEN", ""),
        help="BangBoom 设置页生成的配对 Token（也可用环境变量 MUSE_BRIDGE_TOKEN）",
    )
    parser.add_argument(
        "--server",
        default=os.getenv("MUSE_BRIDGE_SERVER", DEFAULT_SERVER_URL),
        help=f"后端 WebSocket 地址（默认 {DEFAULT_SERVER_URL}，本地开发可用 ws://127.0.0.1:8000/api/bridge/ws）",
    )
    parser.add_argument(
        "--ollama-url",
        default=os.getenv("MUSE_OLLAMA_URL", DEFAULT_OLLAMA_URL),
        help=f"本机 Ollama 地址（默认 {DEFAULT_OLLAMA_URL}）",
    )
    parser.add_argument(
        "--workspace",
        default=os.getenv("MUSE_WORKSPACE", str(Path.cwd())),
        help="受控工作区根目录（run_command 仅允许在此目录及子目录内执行，默认当前目录）",
    )
    parser.add_argument(
        "--device-name",
        default=os.getenv("MUSE_DEVICE_NAME", socket.gethostname()),
        help="显示在 BangBoom 设置页的设备名称",
    )
    parser.add_argument(
        "--browser-profile-dir",
        default=os.getenv("MUSE_BROWSER_PROFILE_DIR", str(DEFAULT_BROWSER_PROFILE_DIR)),
        help=f"隔离浏览器独立 Profile 目录（严禁指向日常默认 Chrome/Edge，默认 {DEFAULT_BROWSER_PROFILE_DIR}）",
    )
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="允许云端经 Sentinel L2 审批后在 --workspace 内执行本地命令",
    )
    parser.add_argument(
        "--allow-browser",
        action="store_true",
        help="允许云端调用 Tier-2 隔离浏览器（快照、受控操作、人工接管）与打开 http/https 网址",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=float,
        default=20.0,
        help="心跳保活间隔秒数（默认 20）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.token.strip():
        parser.error("必须提供 --token（或设置环境变量 MUSE_BRIDGE_TOKEN）")

    workspace = Path(args.workspace).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        browser_profile_dir = resolve_isolated_profile_dir(args.browser_profile_dir)
    except ValueError as exc:
        parser.error(str(exc))

    cfg = CompanionConfig(
        server_url=normalize_server_ws_url(args.server),
        token=args.token.strip(),
        ollama_url=normalize_ollama_base(args.ollama_url),
        workspace=workspace,
        device_name=args.device_name.strip() or socket.gethostname(),
        allow_shell=bool(args.allow_shell),
        allow_browser=bool(args.allow_browser),
        heartbeat_interval=max(5.0, float(args.heartbeat_interval)),
        browser_profile_dir=browser_profile_dir,
    )
    try:
        return asyncio.run(run_forever(cfg))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
