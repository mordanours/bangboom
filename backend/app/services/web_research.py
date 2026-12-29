from __future__ import annotations

import asyncio
import io
import ipaddress
import logging
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup, Tag, UnicodeDammit

from app import config
from app.db.database import get_conn, get_setting
from app.services.llm_router import (
    AccountExpiredError,
    QuotaExceededError,
    check_user_quota,
    record_shared_search_usage,
)
from app.services.security import decrypt_secret

logger = logging.getLogger("mini-muse.web_research")

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("100.64.0.0/10"),      # CGNAT / Alibaba Cloud metadata 100.100.100.200
    ipaddress.ip_network("169.254.0.0/16"),     # Link-local / AWS/Azure metadata 169.254.169.254
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]

_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MiniMuseBot/1.0; +https://mordanours.site)",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.95,text/markdown;q=0.9,application/json;q=0.9,application/xml;q=0.8,*/*;q=0.5",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_SEARCH_FALLBACK_HINT = (
    "可直接粘贴目标网页链接让我用无需 API Key 的 web_fetch 阅读，"
    "或前往「系统设置 → 联网搜索」配置其他搜索源。"
)

_MAX_LINKS = 15
_MIN_MAX_CHARS = 500
_MAX_MAX_CHARS = 20000
_MAX_REDIRECTS = 5

_CHARSET_HEADER_RE = re.compile(r"charset\s*=\s*['\"]?([a-zA-Z0-9._-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset\s*=\s*['\"]?([a-zA-Z0-9._-]+)", re.IGNORECASE)
_META_CONTENT_CHARSET_RE = re.compile(
    rb"<meta[^>]+http-equiv\s*=\s*['\"]?content-type['\"]?[^>]*content\s*=\s*['\"][^'\"]*charset\s*=\s*([a-zA-Z0-9._-]+)",
    re.IGNORECASE,
)
_META_CONTENT_CHARSET_REV_RE = re.compile(
    rb"<meta[^>]+content\s*=\s*['\"][^'\"]*charset\s*=\s*([a-zA-Z0-9._-]+)[^>]*http-equiv\s*=\s*['\"]?content-type",
    re.IGNORECASE,
)

_BINARY_MIME_PREFIXES = ("image/", "audio/", "video/", "font/")
_BINARY_MIME_EXACT = {
    "application/octet-stream",
    "application/zip",
    "application/x-zip-compressed",
    "application/gzip",
    "application/x-gzip",
    "application/x-tar",
    "application/x-bzip2",
    "application/x-7z-compressed",
    "application/x-rar-compressed",
    "application/msword",
    "application/wasm",
    "application/x-executable",
    "application/x-protobuf",
}
_BINARY_MIME_SUBSTRINGS = (
    "application/vnd.ms-",
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
)

_BINARY_MAGIC_PREFIXES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"\x1f\x8b\x08",
    b"Rar!\x1a\x07",
    b"7z\xbc\xaf\x27\x1c",
    b"\x7fELF",
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
)

_STRONG_CAPTCHA_MARKERS = (
    "anomaly-modal",
    "cf-browser-verification",
    "challenge-form",
    "cf-challenge-running",
    "/cdn-cgi/challenge-platform",
    "px-captcha",
)

_CAPTCHA_WIDGET_RE = re.compile(r"\b(cf-turnstile|g-recaptcha|h-captcha|hcaptcha|anomaly-modal)\b", re.IGNORECASE)

_INTERSTITIAL_TEXT_PHRASES = (
    "just a moment",
    "attention required! | cloudflare",
    "verify you are human",
    "checking your browser",
    "unfortunately, bots use",
    "请完成安全验证",
    "请进行人机验证",
    "人机身份验证",
    "访问受限",
)

_LOGIN_TEXT_PHRASES = (
    "sign in",
    "log in",
    "login",
    "请先登录",
    "登录后查看",
    "账号登录",
    "密码登录",
)

_NOSCRIPT_JS_PHRASES = (
    "enable javascript",
    "need to enable javascript",
    "requires javascript",
    "javascript is required",
    "javascript is disabled",
    "turn on javascript",
    "启用 javascript",
    "开启 javascript",
    "需要 javascript",
    "浏览器不支持 javascript",
)

_SKIP_LINK_SCHEMES = ("javascript:", "mailto:", "tel:", "data:", "blob:")


class SSRFBlockedError(ValueError):
    """Raised when a URL resolves to a blocked private/internal/metadata IP."""


def _is_ip_blocked(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    for net in _BLOCKED_NETWORKS:
        if ip in net:
            return True
    return False


def _parse_and_check_url(url: str) -> tuple[str, str, int, bool]:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise SSRFBlockedError(f"仅允许 http/https 协议，已拒绝: {parsed.scheme or '空'}")
    hostname = parsed.hostname
    if not hostname:
        raise SSRFBlockedError("URL 缺少有效主机名")

    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return cleaned, hostname, port, False

    if _is_ip_blocked(hostname):
        raise SSRFBlockedError(f"出于安全（防 SSRF）已拦截内网或元数据地址: {hostname}")
    return cleaned, hostname, port, True


def _verify_resolved_infos(hostname: str, infos: list[Any]) -> None:
    if not infos:
        raise ValueError(f"域名 {hostname} 无可用解析记录")
    for info in infos:
        ip_str = info[4][0]
        if _is_ip_blocked(ip_str):
            raise SSRFBlockedError(f"出于安全（防 SSRF）已拦截解析到内网/元数据的地址: {hostname} ({ip_str})")


def validate_public_http_url(url: str) -> str:
    cleaned, hostname, port, is_literal_ip = _parse_and_check_url(url)
    if is_literal_ip:
        return cleaned
    try:
        infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析域名 {hostname}: {exc}") from exc
    _verify_resolved_infos(hostname, infos)
    return cleaned


async def validate_public_http_url_async(url: str) -> str:
    cleaned, hostname, port, is_literal_ip = _parse_and_check_url(url)
    if is_literal_ip:
        return cleaned
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"无法解析域名 {hostname}: {exc}") from exc
    _verify_resolved_infos(hostname, infos)
    return cleaned


def _normalize_charset(name: str | None) -> str | None:
    if not name:
        return None
    cleaned = name.strip().strip("'\"").lower()
    if not cleaned:
        return None
    if cleaned in {"gb2312", "gbk", "cp936", "ms936", "gb_2312-80", "csgb2312", "x-gbk"}:
        return "gb18030"
    if cleaned in {"utf8", "utf-8"}:
        return "utf-8"
    if cleaned in {"latin1", "latin-1", "iso8859-1", "iso-8859-1"}:
        return "iso-8859-1"
    return cleaned


def _detect_bom_encoding(body_bytes: bytes) -> str | None:
    if body_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if body_bytes.startswith(b"\xff\xfe\x00\x00"):
        return "utf-32-le"
    if body_bytes.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32-be"
    if body_bytes.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if body_bytes.startswith(b"\xfe\xff"):
        return "utf-16-be"
    return None


def _extract_meta_charsets(body_bytes: bytes) -> list[str]:
    head = body_bytes[:4096]
    found: list[str] = []
    for pattern in (_META_CHARSET_RE, _META_CONTENT_CHARSET_RE, _META_CONTENT_CHARSET_REV_RE):
        for match in pattern.findall(head):
            try:
                raw_name = match.decode("ascii", errors="ignore")
            except Exception:
                continue
            norm = _normalize_charset(raw_name)
            if norm and norm not in found:
                found.append(norm)
    return found


def _has_cjk_gbk_pairs(data: bytes) -> bool:
    sample = data[:16384]
    pairs = 0
    i = 0
    n = len(sample)
    while i < n - 1:
        b1 = sample[i]
        b2 = sample[i + 1]
        if 0x81 <= b1 <= 0xFE and 0x40 <= b2 <= 0xFE and b2 != 0x7F:
            pairs += 1
            if pairs >= 2:
                return True
            i += 2
        else:
            i += 1
    return False


def _decode_bytes(body_bytes: bytes, content_type: str, is_html_hint: bool) -> str:
    if not body_bytes:
        return ""

    bom_enc = _detect_bom_encoding(body_bytes)
    if bom_enc:
        try:
            return body_bytes.decode(bom_enc)
        except (LookupError, UnicodeDecodeError):
            pass

    header_match = _CHARSET_HEADER_RE.search(content_type or "")
    header_enc = _normalize_charset(header_match.group(1) if header_match else None)
    meta_encs = _extract_meta_charsets(body_bytes) if is_html_hint else []

    candidates: list[str] = []
    # Legacy servers often mislabel GBK/UTF-8 HTML as iso-8859-1; prefer meta charset over weak Latin-1 headers.
    if header_enc in {None, "iso-8859-1", "us-ascii", "ascii"} and meta_encs:
        candidates.extend(meta_encs)
        if header_enc and header_enc not in candidates:
            candidates.append(header_enc)
    else:
        if header_enc:
            candidates.append(header_enc)
        for enc in meta_encs:
            if enc not in candidates:
                candidates.append(enc)

    for enc in candidates:
        try:
            return body_bytes.decode(enc, errors="strict")
        except (LookupError, UnicodeDecodeError):
            continue

    dammit = UnicodeDammit(body_bytes, override_encodings=candidates or None, is_html=is_html_hint)
    dammit_enc = _normalize_charset(dammit.original_encoding)
    if dammit.unicode_markup and dammit_enc not in {None, "iso-8859-1", "windows-1252", "ascii"}:
        return dammit.unicode_markup

    # No reliable explicit charset matched (e.g. headerless GBK/UTF-8 bytes).
    if any(b >= 0x80 for b in body_bytes[:16384]):
        try:
            return body_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            if _has_cjk_gbk_pairs(body_bytes):
                try:
                    return body_bytes.decode("gb18030", errors="strict")
                except UnicodeDecodeError:
                    pass

    if dammit.unicode_markup:
        return dammit.unicode_markup
    return body_bytes.decode(candidates[0] if candidates else "utf-8", errors="replace")


def _mime_base(content_type: str) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _is_pdf_response(content_type: str, body_bytes: bytes) -> bool:
    mime = _mime_base(content_type)
    if mime == "application/pdf" or "application/pdf" in (content_type or "").lower():
        return True
    return body_bytes.lstrip()[:5] == b"%PDF-"


def _is_binary_response(content_type: str, body_bytes: bytes) -> bool:
    mime = _mime_base(content_type)
    if mime.startswith(_BINARY_MIME_PREFIXES) or mime in _BINARY_MIME_EXACT:
        return True
    if any(sub in mime for sub in _BINARY_MIME_SUBSTRINGS):
        return True
    if mime in {"", "application/binary"} or not (mime.startswith("text/") or "json" in mime or "xml" in mime or "html" in mime):
        for prefix in _BINARY_MAGIC_PREFIXES:
            if body_bytes.startswith(prefix):
                return True
        sample = body_bytes[:2048]
        if sample and (sample.count(b"\x00") / len(sample)) > 0.05:
            return True
    return False


def _is_html_response(content_type: str, body_bytes: bytes) -> bool:
    mime = _mime_base(content_type)
    if "html" in mime or "xhtml" in mime:
        return True
    if mime.startswith("text/") and mime != "text/plain":
        return False
    if "json" in mime or "xml" in mime:
        return False
    head = body_bytes[:1024].lstrip().lower()
    return any(tok in head for tok in (b"<!doctype html", b"<html", b"<head", b"<body"))


def _clean_node_text(node: Tag | BeautifulSoup, drop_chrome: bool = True) -> str:
    clone = BeautifulSoup(str(node), "html.parser")
    remove_tags = ["script", "style", "noscript", "svg", "template", "iframe"]
    if drop_chrome:
        remove_tags.extend(["nav", "footer", "aside"])
    for tag in clone(remove_tags):
        tag.decompose()
    raw_text = clone.get_text(separator="\n")
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw_text.splitlines()]
    return "\n".join(line for line in lines if len(line) > 1)


def _extract_links(
    primary_node: Tag | BeautifulSoup,
    fallback_node: Tag | BeautifulSoup | None,
    base_url: str,
    max_links: int = _MAX_LINKS,
) -> list[dict[str, str]]:
    seen_urls: set[str] = set()
    normalized_base = urlunparse(urlparse(base_url)._replace(fragment=""))
    links: list[dict[str, str]] = []

    def _collect_from(node: Tag | BeautifulSoup, skip_chrome: bool) -> None:
        if len(links) >= max_links:
            return
        clone = BeautifulSoup(str(node), "html.parser")
        remove_tags = ["script", "style", "noscript", "svg", "template", "iframe"]
        if skip_chrome:
            remove_tags.extend(["nav", "footer", "aside"])
        for tag in clone(remove_tags):
            tag.decompose()

        for anchor in clone.find_all("a", href=True):
            if len(links) >= max_links:
                return
            raw_href = str(anchor.get("href") or "").strip()
            if not raw_href or raw_href.startswith("#"):
                continue
            if raw_href.lower().startswith(_SKIP_LINK_SCHEMES):
                continue
            resolved = urljoin(base_url, raw_href)
            parsed = urlparse(resolved)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            canonical = urlunparse(parsed._replace(fragment=""))
            if canonical == normalized_base or canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            label = re.sub(r"\s+", " ", anchor.get_text(" ", strip=True)).strip()
            if not label:
                label = re.sub(r"\s+", " ", str(anchor.get("title") or "")).strip()
            if not label:
                label = canonical
            links.append({"text": label[:120], "url": canonical})

    _collect_from(primary_node, skip_chrome=True)
    if not links and fallback_node is not None and fallback_node is not primary_node:
        _collect_from(fallback_node, skip_chrome=False)
    return links


def _extract_meta_content(soup: BeautifulSoup) -> tuple[str, list[str]]:
    og_title = ""
    descriptions: list[str] = []
    seen: set[str] = set()
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or "").strip().lower()
        prop = str(meta.get("property") or "").strip().lower()
        content = re.sub(r"\s+", " ", str(meta.get("content") or "")).strip()
        if not content:
            continue
        if prop == "og:title" and not og_title:
            og_title = content
        if name in {"description", "twitter:description"} or prop in {"og:description"}:
            if content not in seen:
                seen.add(content)
                descriptions.append(content)
    return og_title, descriptions


def _select_content_node(soup: BeautifulSoup) -> tuple[Tag | BeautifulSoup, bool]:
    main_tag = soup.find("main")
    if isinstance(main_tag, Tag):
        main_text = _clean_node_text(main_tag, drop_chrome=True)
        if len(main_text) >= 150:
            return main_tag, True

    articles = [tag for tag in soup.find_all("article") if isinstance(tag, Tag)]
    if articles:
        scored = [(len(_clean_node_text(a, drop_chrome=True)), a) for a in articles]
        best_len, best_article = max(scored, key=lambda pair: pair[0])
        if best_len >= 150:
            return best_article, True

    body = soup.body if isinstance(soup.body, Tag) else soup
    return body, False


def _detect_captcha_or_login_wall(
    soup: BeautifulSoup,
    raw_html: str,
    title: str,
    extracted_text: str,
) -> bool:
    raw_lower = raw_html.lower()
    text_lower = f"{title}\n{extracted_text}".lower()
    text_len = len(extracted_text)

    if any(marker in raw_lower for marker in _STRONG_CAPTCHA_MARKERS):
        if text_len < 2000:
            return True

    if text_len < 1200 and _CAPTCHA_WIDGET_RE.search(raw_html):
        return True

    if text_len < 800 and any(phrase in text_lower for phrase in _INTERSTITIAL_TEXT_PHRASES):
        return True

    has_password_input = bool(soup.find("input", attrs={"type": re.compile(r"^password$", re.IGNORECASE)}))
    if has_password_input and text_len < 800 and any(phrase in text_lower for phrase in _LOGIN_TEXT_PHRASES):
        return True

    return False


def _detect_spa_shell(soup: BeautifulSoup, raw_html: str, extracted_text: str) -> bool:
    if len(extracted_text) >= 180:
        return False
    raw_lower = raw_html.lower()
    has_root_shell = bool(
        soup.find(id="root")
        or soup.find(id="app")
        or soup.find(id="__next")
        or soup.find(id="__nuxt")
    )
    has_spa_data = (
        "__next_data__" in raw_lower
        or "__nuxt__" in raw_lower
        or 'id="root"' in raw_lower
        or "id='root'" in raw_lower
        or 'id="app"' in raw_lower
        or "id='app'" in raw_lower
    )
    noscript_text = " ".join(tag.get_text(" ", strip=True) for tag in soup.find_all("noscript")).lower()
    has_noscript_js = any(phrase in noscript_text for phrase in _NOSCRIPT_JS_PHRASES)
    return has_root_shell or has_spa_data or has_noscript_js


def _paginate(text: str, offset: int, max_chars: int) -> tuple[str, int, int, bool]:
    total_chars = len(text)
    if offset >= total_chars:
        return "", total_chars, offset, False
    sliced = text[offset : offset + max_chars]
    truncated = (offset + len(sliced)) < total_chars
    return sliced, total_chars, offset, truncated


def _build_fetch_result(
    *,
    ok: bool,
    url: str,
    title: str = "",
    content: str = "",
    bytes_read: int = 0,
    status_code: int | None = None,
    content_type: str = "",
    total_chars: int = 0,
    offset: int = 0,
    truncated: bool = False,
    links: list[dict[str, str]] | None = None,
    page_kind: str = "html",
    hint: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok,
        "url": url,
        "title": title,
        "content": content,
        "bytes_read": bytes_read,
        "status_code": status_code,
        "content_type": content_type,
        "total_chars": total_chars,
        "offset": offset,
        "truncated": truncated,
        "links": links if links is not None else [],
        "page_kind": page_kind,
        "hint": hint,
    }


def _truncation_hint(offset: int, returned_len: int, total_chars: int) -> str:
    next_offset = offset + returned_len
    return f"内容较长，当前显示 {offset}-{next_offset} / {total_chars} 字符，可传入 offset={next_offset} 继续读取。"


def _try_extract_pdf(body_bytes: bytes) -> tuple[bool, str, str, str]:
    """Return (extracted_ok, title, text, hint)."""
    try:
        import pypdf  # type: ignore[import-not-found]
    except ImportError:
        return (
            False,
            "",
            "",
            "检测到 PDF 文档，但当前环境未安装 pypdf，无法提取纯文本（已避免输出乱码）。可下载到本地阅读或安装 pypdf 后重试。",
        )

    try:
        reader = pypdf.PdfReader(io.BytesIO(body_bytes))
        if getattr(reader, "is_encrypted", False):
            return False, "", "", "该 PDF 已加密，需要密码授权后才能读取，无法直接提取文本。"
        meta = getattr(reader, "metadata", None)
        title = str(getattr(meta, "title", "") or "").strip() if meta else ""
        pages_text = []
        for page in reader.pages:
            page_txt = (page.extract_text() or "").strip()
            if page_txt:
                pages_text.append(page_txt)
        full_text = "\n\n".join(pages_text).strip()
        if not full_text:
            return (
                True,
                title,
                "",
                "PDF 未提取到可选中文本，可能是扫描图片型 PDF；如需阅读请下载后本地查看或使用 OCR 工具。",
            )
        return True, title, full_text, ""
    except Exception as exc:
        return False, "", "", f"PDF 文本提取失败（{exc}），已避免输出乱码。"


async def _read_stream_bytes(resp: httpx.Response, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            remaining = max_bytes - (total - len(chunk))
            if remaining > 0:
                chunks.append(chunk[:remaining])
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _auth_blocked_hint(status_code: int) -> str:
    if status_code == 401:
        return "目标页面需要登录认证（HTTP 401），已停止抓取（不做任何绕过）。建议调用 pc_open_browser_auth 由用户在浏览器手动登录后查看。"
    if status_code == 429:
        return "请求触发目标站点限流（HTTP 429），请稍后重试或降低频率（不做任何绕过）。"
    return "目标站点拒绝访问或存在反爬/权限限制（HTTP 403），已停止抓取（不做任何绕过）。建议调用 pc_open_browser_auth 由用户在浏览器手动查看。"


async def web_fetch(
    url: str,
    max_chars: int = 8000,
    max_bytes: int = 2 * 1024 * 1024,
    offset: int = 0,
    include_links: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    safe_max_chars = max(_MIN_MAX_CHARS, min(int(max_chars if max_chars is not None else 8000), _MAX_MAX_CHARS))
    safe_offset = max(0, int(offset or 0))
    safe_max_bytes = max(1, int(max_bytes if max_bytes is not None else 2 * 1024 * 1024))

    # Keep SSRFBlockedError raised directly so security guards & tests stay strict.
    current_url = await validate_public_http_url_async(url)

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, transport=transport) as client:
            for _ in range(_MAX_REDIRECTS):
                async with client.stream("GET", current_url, headers=_DEFAULT_HEADERS) as resp:
                    status_code = resp.status_code
                    content_type = (resp.headers.get("content-type") or "").strip()

                    if status_code in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("Location")
                        if not location:
                            return _build_fetch_result(
                                ok=False,
                                url=current_url,
                                status_code=status_code,
                                content_type=content_type,
                                offset=safe_offset,
                                page_kind="error",
                                hint=f"重定向响应缺少 Location 头（HTTP {status_code}）。",
                            )
                        next_url = urljoin(current_url, location)
                        current_url = await validate_public_http_url_async(next_url)
                        continue

                    if status_code in {401, 403, 429}:
                        sample_bytes = await _read_stream_bytes(resp, min(safe_max_bytes, 64 * 1024))
                        return _build_fetch_result(
                            ok=False,
                            url=current_url,
                            bytes_read=len(sample_bytes),
                            status_code=status_code,
                            content_type=content_type,
                            offset=safe_offset,
                            page_kind="auth_or_blocked",
                            hint=_auth_blocked_hint(status_code),
                        )

                    if status_code >= 400:
                        return _build_fetch_result(
                            ok=False,
                            url=current_url,
                            status_code=status_code,
                            content_type=content_type,
                            offset=safe_offset,
                            page_kind="error",
                            hint=f"网页抓取失败：HTTP {status_code}（{current_url}）。",
                        )

                    body_bytes = await _read_stream_bytes(resp, safe_max_bytes)
                    bytes_read = len(body_bytes)

                    if _is_pdf_response(content_type, body_bytes):
                        pdf_ok, pdf_title, pdf_text, pdf_hint = _try_extract_pdf(body_bytes)
                        if not pdf_ok:
                            return _build_fetch_result(
                                ok=False,
                                url=current_url,
                                title=pdf_title,
                                bytes_read=bytes_read,
                                status_code=status_code,
                                content_type=content_type or "application/pdf",
                                offset=safe_offset,
                                page_kind="binary_or_pdf",
                                hint=pdf_hint,
                            )
                        page_content, total_chars, out_offset, truncated = _paginate(pdf_text, safe_offset, safe_max_chars)
                        hint = pdf_hint or (_truncation_hint(out_offset, len(page_content), total_chars) if truncated else "")
                        return _build_fetch_result(
                            ok=True,
                            url=current_url,
                            title=pdf_title,
                            content=page_content,
                            bytes_read=bytes_read,
                            status_code=status_code,
                            content_type=content_type or "application/pdf",
                            total_chars=total_chars,
                            offset=out_offset,
                            truncated=truncated,
                            links=[],
                            page_kind="pdf",
                            hint=hint,
                        )

                    if _is_binary_response(content_type, body_bytes):
                        mime_desc = _mime_base(content_type) or "binary"
                        return _build_fetch_result(
                            ok=False,
                            url=current_url,
                            bytes_read=bytes_read,
                            status_code=status_code,
                            content_type=content_type,
                            offset=safe_offset,
                            page_kind="binary_or_pdf",
                            hint=f"检测到非文本/二进制资源（{mime_desc}，{bytes_read} 字节），无法按网页文本解码（已避免输出乱码）。",
                        )

                    is_html = _is_html_response(content_type, body_bytes)
                    text_raw = _decode_bytes(body_bytes, content_type, is_html_hint=is_html)

                    if not is_html:
                        page_content, total_chars, out_offset, truncated = _paginate(text_raw, safe_offset, safe_max_chars)
                        hint = _truncation_hint(out_offset, len(page_content), total_chars) if truncated else ""
                        return _build_fetch_result(
                            ok=True,
                            url=current_url,
                            title="",
                            content=page_content,
                            bytes_read=bytes_read,
                            status_code=status_code,
                            content_type=content_type,
                            total_chars=total_chars,
                            offset=out_offset,
                            truncated=truncated,
                            links=[],
                            page_kind="text",
                            hint=hint,
                        )

                    soup = BeautifulSoup(text_raw, "html.parser")
                    title = soup.title.get_text(" ", strip=True) if soup.title else ""
                    og_title, meta_descriptions = _extract_meta_content(soup)
                    if not title and og_title:
                        title = og_title

                    node, picked_main = _select_content_node(soup)
                    cleaned = _clean_node_text(node, drop_chrome=True)
                    if not picked_main and not cleaned:
                        cleaned = _clean_node_text(soup.body if isinstance(soup.body, Tag) else soup, drop_chrome=False)

                    if _detect_captcha_or_login_wall(soup, text_raw, title, cleaned):
                        return _build_fetch_result(
                            ok=False,
                            url=current_url,
                            title=title,
                            bytes_read=bytes_read,
                            status_code=status_code,
                            content_type=content_type,
                            offset=safe_offset,
                            page_kind="auth_or_blocked",
                            hint=(
                                "检测到登录墙、验证码或反爬拦截页面（已遵循合规边界，不执行任何绕过）。"
                                "建议调用 pc_open_browser_auth 由用户在浏览器手动打开并完成验证/登录后查看。"
                            ),
                        )

                    if _detect_spa_shell(soup, text_raw, cleaned):
                        parts: list[str] = []
                        if title:
                            parts.append(title)
                        for desc in meta_descriptions:
                            if desc not in parts:
                                parts.append(desc)
                        if cleaned and cleaned not in parts:
                            parts.append(cleaned)
                        shell_content = "\n\n".join(parts).strip()
                        page_content, total_chars, out_offset, truncated = _paginate(
                            shell_content, safe_offset, safe_max_chars
                        )
                        links = _extract_links(node, soup, current_url, _MAX_LINKS) if include_links else []
                        return _build_fetch_result(
                            ok=True,
                            url=current_url,
                            title=title,
                            content=page_content,
                            bytes_read=bytes_read,
                            status_code=status_code,
                            content_type=content_type,
                            total_chars=total_chars,
                            offset=out_offset,
                            truncated=truncated,
                            links=links,
                            page_kind="needs_js",
                            hint=(
                                "检测到 SPA 前端 JS 渲染空壳，静态抓取仅获取到极少正文。"
                                "已返回标题与 meta 摘要；如需完整内容，请使用 JS 渲染方案或调用 pc_open_browser_auth 在浏览器中手动查看。"
                            ),
                        )

                    links = _extract_links(node, soup, current_url, _MAX_LINKS) if include_links else []
                    page_content, total_chars, out_offset, truncated = _paginate(cleaned, safe_offset, safe_max_chars)
                    hint = _truncation_hint(out_offset, len(page_content), total_chars) if truncated else ""
                    return _build_fetch_result(
                        ok=True,
                        url=current_url,
                        title=title,
                        content=page_content,
                        bytes_read=bytes_read,
                        status_code=status_code,
                        content_type=content_type,
                        total_chars=total_chars,
                        offset=out_offset,
                        truncated=truncated,
                        links=links,
                        page_kind="html",
                        hint=hint,
                    )

        return _build_fetch_result(
            ok=False,
            url=current_url,
            offset=safe_offset,
            page_kind="error",
            hint=f"重定向次数超过上限（{_MAX_REDIRECTS} 次）。",
        )
    except httpx.TimeoutException as exc:
        return _build_fetch_result(
            ok=False,
            url=current_url,
            offset=safe_offset,
            page_kind="timeout",
            hint=f"网页抓取超时（{exc}）。请稍后重试，或调用 pc_open_browser_auth 在浏览器中手动查看。",
        )
    except httpx.HTTPError as exc:
        return _build_fetch_result(
            ok=False,
            url=current_url,
            offset=safe_offset,
            page_kind="error",
            hint=f"网页抓取网络请求失败（{exc}）。",
        )


def _search_error_result(provider: str, error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "configured": True,
        "provider": provider,
        "results": [],
        "error": error,
        "fallback_hint": _SEARCH_FALLBACK_HINT,
    }


def _host_matches(base_url: str, domain: str) -> bool:
    host = (urlparse((base_url or "").strip()).hostname or "").lower().rstrip(".")
    domain_l = domain.lower().rstrip(".")
    return host == domain_l or host.endswith(f".{domain_l}")


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _load_default_llm_provider(user_id: str | None = None) -> dict[str, Any] | None:
    """Return the active user's default enabled LLM provider with its decrypted API key."""
    uid = _resolve_uid(user_id)
    try:
        with get_conn() as conn:
            row = conn.execute(
                """
                SELECT id, name, protocol, base_url, api_key_enc
                FROM llm_providers
                WHERE is_default = 1 AND enabled = 1 AND user_id = ?
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
        if not row:
            return None
        info = dict(row)
        info["api_key"] = decrypt_secret(info.get("api_key_enc") or "") if info.get("api_key_enc") else ""
        return info
    except Exception:
        return None


def _load_provider_key_by_host(
    domain: str,
    preferred_id: str = "",
    user_id: str | None = None,
) -> str:
    """Reuse an encrypted API key saved under the active user's BYOK providers matching a vendor host."""
    uid = _resolve_uid(user_id)
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, base_url, api_key_enc, is_default
                FROM llm_providers
                WHERE api_key_enc != '' AND user_id = ?
                ORDER BY CASE WHEN id = ? THEN 0 ELSE 1 END, is_default DESC
                """,
                (uid, preferred_id),
            ).fetchall()
        for row in rows:
            if row["id"] == preferred_id or _host_matches(row["base_url"] or "", domain):
                return decrypt_secret(row["api_key_enc"])
    except Exception:
        return ""
    return ""


def _load_fallback_deepseek_key(user_id: str | None = None) -> str:
    """Reuse the encrypted API key saved under the active user's DeepSeek BYOK provider."""
    return _load_provider_key_by_host("deepseek.com", preferred_id="prov_deepseek", user_id=user_id)


def _load_fallback_zhipu_key(user_id: str | None = None) -> str:
    """Reuse the encrypted API key saved under the active user's Zhipu BYOK provider."""
    return _load_provider_key_by_host("open.bigmodel.cn", preferred_id="prov_zhipu", user_id=user_id)


def _is_admin_user(user_id: str | None = None) -> bool:
    uid = _resolve_uid(user_id)
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if row:
            return row["role"] == "admin"
    except Exception:
        pass
    return uid == config.DEFAULT_ADMIN_USER_ID


def _is_shared_search_enabled() -> bool:
    try:
        raw = get_setting("shared_search_enabled", "false", user_id=config.DEFAULT_ADMIN_USER_ID)
    except TypeError:
        raw = get_setting("shared_search_enabled", "false")
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _load_user_deepseek_provider(user_id: str | None = None) -> dict[str, Any] | None:
    """Return a user's own DeepSeek provider (base_url matching deepseek.com, non-empty api_key_enc)."""
    uid = _resolve_uid(user_id)
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, base_url, api_key_enc, enabled, is_default
                FROM llm_providers
                WHERE user_id = ? AND api_key_enc != ''
                ORDER BY enabled DESC, is_default DESC, updated_at DESC
                """,
                (uid,),
            ).fetchall()
        for row in rows:
            if _host_matches(row["base_url"] or "", "deepseek.com"):
                key = (decrypt_secret(row["api_key_enc"]) or "").strip()
                if key:
                    return {
                        "id": row["id"],
                        "user_id": row["user_id"],
                        "api_key": key,
                    }
    except Exception:
        return None
    return None


def _load_admin_deepseek_provider() -> dict[str, Any] | None:
    """Return an enabled admin's DeepSeek provider (base_url matching deepseek.com, non-empty api_key_enc)."""
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT p.id, p.user_id, p.base_url, p.api_key_enc, p.enabled, p.is_default
                FROM llm_providers p
                JOIN users u ON u.id = p.user_id
                WHERE u.role = 'admin'
                  AND u.enabled = 1
                  AND p.api_key_enc != ''
                ORDER BY
                  CASE WHEN p.user_id = ? THEN 0 ELSE 1 END,
                  p.enabled DESC,
                  p.is_default DESC,
                  p.updated_at DESC
                """,
                (config.DEFAULT_ADMIN_USER_ID,),
            ).fetchall()
        for row in rows:
            if _host_matches(row["base_url"] or "", "deepseek.com"):
                key = (decrypt_secret(row["api_key_enc"]) or "").strip()
                if key:
                    return {
                        "id": row["id"],
                        "user_id": row["user_id"],
                        "api_key": key,
                    }
    except Exception:
        return None
    return None


async def web_search(
    query: str,
    max_results: int = 5,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        return await _web_search_scoped(query, max_results=max_results, transport=transport)


async def _web_search_scoped(
    query: str,
    max_results: int = 5,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    uid = config.get_current_user_id()
    is_admin = _is_admin_user(uid)
    configured_provider = (get_setting("search_provider", "auto") or "auto").lower().strip()
    api_key = decrypt_secret(get_setting("search_api_key_enc", ""))
    searxng_url = (get_setting("searxng_base_url", "") or "").strip().rstrip("/")
    count = max(1, min(int(max_results or 5), 10))

    auto_mode = configured_provider == "auto"
    provider = configured_provider
    auto_matched_key = ""

    def _try_resolve_shared_deepseek() -> dict[str, Any] | None:
        if is_admin or not _is_shared_search_enabled():
            return None
        return _load_admin_deepseek_provider()

    async def _execute_deepseek_search(
        *,
        ds_key: str,
        routed_from: str | None = None,
        shared_provider_id: str = "",
    ) -> dict[str, Any]:
        if routed_from == "shared":
            try:
                check_user_quota(user_id=uid)
            except AccountExpiredError as exc:
                msg = str(exc)
                logger.info("web_search blocked by account expiry user_id=%s routed_from=shared", uid)
                return {
                    "ok": False,
                    "configured": True,
                    "provider": "deepseek",
                    "routed_from": "shared",
                    "quota_exceeded": True,
                    "account_expired": True,
                    "results": [],
                    "error": msg,
                    "message": msg,
                    "fallback_hint": _SEARCH_FALLBACK_HINT,
                }
            except QuotaExceededError as exc:
                msg = f"共享搜索额度不足：{exc}"
                logger.info("web_search blocked by quota user_id=%s routed_from=shared", uid)
                return {
                    "ok": False,
                    "configured": True,
                    "provider": "deepseek",
                    "routed_from": "shared",
                    "quota_exceeded": True,
                    "results": [],
                    "error": msg,
                    "message": msg,
                    "fallback_hint": _SEARCH_FALLBACK_HINT,
                }

        try:
            async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
                resp = await client.post(
                    "https://api.deepseek.com/v1/tools/search",
                    headers={"Authorization": f"Bearer {ds_key}", "Content-Type": "application/json"},
                    json={"query": query, "count": count},
                )
            if resp.status_code >= 400:
                err = _search_error_result("deepseek", f"DeepSeek 搜索返回 HTTP {resp.status_code}: {resp.text[:300]}")
                if routed_from:
                    err["routed_from"] = routed_from
                return err
            data = resp.json()
        except httpx.HTTPError as exc:
            err = _search_error_result("deepseek", f"DeepSeek 搜索请求失败: {exc}")
            if routed_from:
                err["routed_from"] = routed_from
            return err
        except ValueError as exc:
            err = _search_error_result("deepseek", f"DeepSeek 搜索响应解析失败: {exc}")
            if routed_from:
                err["routed_from"] = routed_from
            return err

        results = [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("summary") or item.get("content") or item.get("snippet", ""),
                "site": item.get("site_name") or urlparse(item.get("url", "")).netloc,
                **({"date": item["date"]} if item.get("date") else {}),
            }
            for item in (data.get("results") or [])[:count]
            if isinstance(item, dict)
        ]

        if routed_from == "shared":
            breakdown = record_shared_search_usage(
                user_id=uid,
                provider_id=shared_provider_id,
                search_provider="deepseek",
                deduct_quota=True,
            )
            logger.info(
                "web_search succeeded user_id=%s provider=deepseek routed_from=shared cost_cny=%.4f results=%d",
                uid,
                breakdown.cost_cny,
                len(results),
            )
        elif routed_from:
            logger.info(
                "web_search succeeded user_id=%s provider=deepseek routed_from=%s results=%d",
                uid,
                routed_from,
                len(results),
            )

        payload: dict[str, Any] = {
            "ok": True,
            "configured": True,
            "provider": "deepseek",
            "query": query,
            "results": results,
        }
        if routed_from:
            payload["routed_from"] = routed_from
        return payload

    if auto_mode:
        active = _load_default_llm_provider()
        if active:
            active_base_url = active.get("base_url") or ""
            active_name = active.get("name") or active.get("id") or "当前模型"
            active_key = (active.get("api_key") or "").strip()
            if _host_matches(active_base_url, "deepseek.com"):
                provider = "deepseek"
                auto_matched_key = active_key
                if not auto_matched_key:
                    if is_admin:
                        own_ds = _load_user_deepseek_provider(uid)
                        if own_ds:
                            return await _execute_deepseek_search(
                                ds_key=own_ds["api_key"],
                                routed_from="auto",
                            )
                    else:
                        shared_ds = _try_resolve_shared_deepseek()
                        if shared_ds:
                            return await _execute_deepseek_search(
                                ds_key=shared_ds["api_key"],
                                routed_from="shared",
                                shared_provider_id=shared_ds["id"],
                            )
                    return {
                        "ok": False,
                        "configured": False,
                        "provider": "deepseek",
                        "routed_from": "auto",
                        "results": [],
                        "message": f"当前默认模型「{active_name}」尚未填写 DeepSeek API Key，无法自动使用 DeepSeek 搜索。",
                        "fallback_hint": _SEARCH_FALLBACK_HINT,
                    }
            elif _host_matches(active_base_url, "bigmodel.cn"):
                provider = "zhipu"
                auto_matched_key = active_key
                if not auto_matched_key:
                    shared_ds = _try_resolve_shared_deepseek()
                    if shared_ds:
                        return await _execute_deepseek_search(
                            ds_key=shared_ds["api_key"],
                            routed_from="shared",
                            shared_provider_id=shared_ds["id"],
                        )
                    return {
                        "ok": False,
                        "configured": False,
                        "provider": "zhipu",
                        "routed_from": "auto",
                        "results": [],
                        "message": f"当前默认模型「{active_name}」尚未填写智谱 API Key，无法自动使用智谱搜索。",
                        "fallback_hint": _SEARCH_FALLBACK_HINT,
                    }
            elif searxng_url:
                provider = "searxng"
            else:
                if is_admin:
                    own_ds = _load_user_deepseek_provider(uid)
                    if own_ds:
                        return await _execute_deepseek_search(
                            ds_key=own_ds["api_key"],
                            routed_from="auto",
                        )
                else:
                    shared_ds = _try_resolve_shared_deepseek()
                    if shared_ds:
                        return await _execute_deepseek_search(
                            ds_key=shared_ds["api_key"],
                            routed_from="shared",
                            shared_provider_id=shared_ds["id"],
                        )
                return {
                    "ok": False,
                    "configured": False,
                    "provider": "auto",
                    "results": [],
                    "message": (
                        f"当前默认模型「{active_name}」无内置独立搜索接口，且不会自动借用其他模型 API Key。"
                        "如需联网检索，请前往「系统设置 → 联网搜索」手动选择搜索源（如博查 / Tavily / SearXNG / DeepSeek / 智谱），"
                        "或直接粘贴网页链接让我用无需 API Key 的 web_fetch 阅读。"
                    ),
                    "fallback_hint": _SEARCH_FALLBACK_HINT,
                }
        elif searxng_url:
            provider = "searxng"
        else:
            if is_admin:
                own_ds = _load_user_deepseek_provider(uid)
                if own_ds:
                    return await _execute_deepseek_search(
                        ds_key=own_ds["api_key"],
                        routed_from="auto",
                    )
            else:
                shared_ds = _try_resolve_shared_deepseek()
                if shared_ds:
                    return await _execute_deepseek_search(
                        ds_key=shared_ds["api_key"],
                        routed_from="shared",
                        shared_provider_id=shared_ds["id"],
                    )
            return {
                "ok": False,
                "configured": False,
                "provider": "auto",
                "results": [],
                "message": (
                    "当前未检测到可用的默认模型服务商，且未配置 SearXNG。"
                    "请前往「系统设置 → 联网搜索」手动选择搜索源，或直接粘贴网页链接让我用无需 API Key 的 web_fetch 阅读。"
                ),
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }

    if provider == "deepseek":
        # In auto mode strictly reuse the active provider's own key; in manual mode prefer this user's DeepSeek key.
        ds_key = auto_matched_key if auto_mode else (_load_fallback_deepseek_key() or api_key)
        if not ds_key:
            shared_ds = _try_resolve_shared_deepseek()
            if shared_ds:
                return await _execute_deepseek_search(
                    ds_key=shared_ds["api_key"],
                    routed_from="shared",
                    shared_provider_id=shared_ds["id"],
                )
            return {
                "ok": False,
                "configured": False,
                "provider": "deepseek",
                "results": [],
                "message": "未找到可用的 DeepSeek API Key。请先在「系统设置 → BYOK 服务商」填写 DeepSeek Key，或在联网搜索框中单独填写。",
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }
        return await _execute_deepseek_search(
            ds_key=ds_key,
            routed_from="auto" if auto_mode else None,
        )

    if provider == "zhipu":
        zp_key = auto_matched_key if auto_mode else (_load_fallback_zhipu_key() or api_key)
        if not zp_key:
            shared_ds = _try_resolve_shared_deepseek()
            if shared_ds:
                return await _execute_deepseek_search(
                    ds_key=shared_ds["api_key"],
                    routed_from="shared",
                    shared_provider_id=shared_ds["id"],
                )
            return {
                "ok": False,
                "configured": False,
                "provider": "zhipu",
                "results": [],
                "message": "未找到可用的智谱 API Key。请先在「系统设置 → BYOK 服务商」填写智谱 Key，或在联网搜索框中单独填写。",
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
                resp = await client.post(
                    "https://open.bigmodel.cn/api/paas/v4/web_search",
                    headers={"Authorization": f"Bearer {zp_key}", "Content-Type": "application/json"},
                    json={"search_query": query, "search_engine": "search_std", "count": count},
                )
            if resp.status_code >= 400:
                return _search_error_result("zhipu", f"智谱搜索返回 HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        except httpx.HTTPError as exc:
            return _search_error_result("zhipu", f"智谱搜索请求失败: {exc}")
        except ValueError as exc:
            return _search_error_result("zhipu", f"智谱搜索响应解析失败: {exc}")

        raw_items = data.get("search_result") or data.get("search_results") or data.get("web_search") or []
        results = [
            {
                "title": item.get("title", ""),
                "url": item.get("link") or item.get("url", ""),
                "snippet": item.get("content") or item.get("summary") or item.get("snippet", ""),
                "site": item.get("media") or urlparse(item.get("link") or item.get("url", "")).netloc,
                **({"date": item["publish_date"]} if item.get("publish_date") else {}),
            }
            for item in raw_items[:count]
            if isinstance(item, dict)
        ]
        payload = {"ok": True, "configured": True, "provider": "zhipu", "query": query, "results": results}
        if auto_mode:
            payload["routed_from"] = "auto"
        return payload

    if provider == "bocha":
        if not api_key:
            shared_ds = _try_resolve_shared_deepseek()
            if shared_ds:
                return await _execute_deepseek_search(
                    ds_key=shared_ds["api_key"],
                    routed_from="shared",
                    shared_provider_id=shared_ds["id"],
                )
            return {
                "ok": False,
                "configured": False,
                "provider": "bocha",
                "results": [],
                "message": "尚未配置博查（Bocha）搜索 API Key，请前往「系统设置 → 联网搜索」填写，或直接粘贴网页链接让我用 web_fetch 阅读。",
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
                resp = await client.post(
                    "https://api.bochaai.com/v1/web-search",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={"query": query, "count": count, "summary": True},
                )
            if resp.status_code >= 400:
                return _search_error_result("bocha", f"Bocha 搜索返回 HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        except httpx.HTTPError as exc:
            return _search_error_result("bocha", f"Bocha 搜索请求失败: {exc}")
        except ValueError as exc:
            return _search_error_result("bocha", f"Bocha 搜索响应解析失败: {exc}")

        pages = (((data.get("data") or {}).get("webPages") or {}).get("value")) or []
        results = [
            {
                "title": item.get("name", ""),
                "url": item.get("url", ""),
                "snippet": item.get("summary") or item.get("snippet", ""),
                "site": item.get("siteName", ""),
            }
            for item in pages[:count]
        ]
        return {"ok": True, "configured": True, "provider": "bocha", "query": query, "results": results}

    if provider == "tavily":
        if not api_key:
            shared_ds = _try_resolve_shared_deepseek()
            if shared_ds:
                return await _execute_deepseek_search(
                    ds_key=shared_ds["api_key"],
                    routed_from="shared",
                    shared_provider_id=shared_ds["id"],
                )
            return {
                "ok": False,
                "configured": False,
                "provider": "tavily",
                "results": [],
                "message": "尚未配置 Tavily 搜索 API Key，请前往「系统设置 → 联网搜索」填写，或直接粘贴网页链接让我用 web_fetch 阅读。",
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={"api_key": api_key, "query": query, "max_results": count},
                )
            if resp.status_code >= 400:
                return _search_error_result("tavily", f"Tavily 搜索返回 HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        except httpx.HTTPError as exc:
            return _search_error_result("tavily", f"Tavily 搜索请求失败: {exc}")
        except ValueError as exc:
            return _search_error_result("tavily", f"Tavily 搜索响应解析失败: {exc}")

        results = [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content", ""),
                "site": urlparse(item.get("url", "")).netloc,
            }
            for item in (data.get("results") or [])[:count]
        ]
        return {"ok": True, "configured": True, "provider": "tavily", "query": query, "results": results}

    if provider == "searxng":
        if not searxng_url:
            shared_ds = _try_resolve_shared_deepseek()
            if shared_ds:
                return await _execute_deepseek_search(
                    ds_key=shared_ds["api_key"],
                    routed_from="shared",
                    shared_provider_id=shared_ds["id"],
                )
            return {
                "ok": False,
                "configured": False,
                "provider": "searxng",
                "results": [],
                "message": "尚未配置 SearXNG 实例地址，请前往「系统设置 → 联网搜索」填写，或直接粘贴网页链接让我用 web_fetch 阅读。",
                "fallback_hint": _SEARCH_FALLBACK_HINT,
            }
        await validate_public_http_url_async(searxng_url)
        try:
            async with httpx.AsyncClient(timeout=20.0, transport=transport) as client:
                resp = await client.get(f"{searxng_url}/search", params={"q": query, "format": "json"})
            if resp.status_code >= 400:
                return _search_error_result("searxng", f"SearXNG 搜索返回 HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        except httpx.HTTPError as exc:
            return _search_error_result("searxng", f"SearXNG 搜索请求失败: {exc}")
        except ValueError as exc:
            return _search_error_result("searxng", f"SearXNG 搜索响应解析失败: {exc}")

        results = [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content", ""),
                "site": urlparse(item.get("url", "")).netloc,
            }
            for item in (data.get("results") or [])[:count]
        ]
        payload = {"ok": True, "configured": True, "provider": "searxng", "query": query, "results": results}
        if auto_mode:
            payload["routed_from"] = "auto"
        return payload

    return {
        "ok": False,
        "configured": False,
        "provider": provider,
        "results": [],
        "message": f"未知搜索源类型: {provider}。请前往「系统设置 → 联网搜索」选择可用搜索源，或直接粘贴网页链接让我用 web_fetch 阅读。",
        "fallback_hint": _SEARCH_FALLBACK_HINT,
    }
