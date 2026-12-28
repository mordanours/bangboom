from __future__ import annotations

import socket
import sys
import types

import httpx
import pytest

from app.services import web_research
from app.services.web_research import (
    SSRFBlockedError,
    validate_public_http_url,
    web_fetch,
    web_search,
)


def _mock_public_dns(monkeypatch) -> None:
    def fake_getaddrinfo(host: str, port: int, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


async def test_web_fetch_gbk_chinese_decoding(monkeypatch):
    _mock_public_dns(monkeypatch)
    html = (
        "<html><head><meta http-equiv='Content-Type' content='text/html; charset=gb2312'>"
        "<title>中文GBK页面</title></head>"
        "<body><main><h1>世界模型研究</h1><p>这是一段使用 GBK/GB2312 编码的中文正文，确保不会出现乱码。</p></main></body></html>"
    )
    payload = html.encode("gbk")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-language"].startswith("zh-CN")
        assert "application/json" in request.headers["accept"]
        assert "text/markdown" in request.headers["accept"]
        return httpx.Response(200, headers={"content-type": "text/html"}, content=payload)

    res = await web_fetch("https://example.com/gbk", transport=httpx.MockTransport(handler))
    assert res["ok"] is True
    assert res["page_kind"] == "html"
    assert res["title"] == "中文GBK页面"
    assert "世界模型研究" in res["content"]
    assert "确保不会出现乱码" in res["content"]
    assert "\ufffd" not in res["content"]
    assert res["bytes_read"] == len(payload)
    assert res["status_code"] == 200
    assert res["offset"] == 0
    assert res["truncated"] is False


async def test_web_fetch_gbk_mislabelled_latin1_header(monkeypatch):
    _mock_public_dns(monkeypatch)
    html = (
        "<html><head><meta charset='gbk'><title>旧站标题</title></head>"
        "<body><p>政府公告：请保持原有编码解析逻辑。</p></body></html>"
    )
    payload = html.encode("gbk")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=iso-8859-1"}, content=payload)

    res = await web_fetch("https://example.com/legacy", transport=httpx.MockTransport(handler))
    assert res["ok"] is True
    assert res["title"] == "旧站标题"
    assert "政府公告" in res["content"]
    assert "\ufffd" not in res["content"]


async def test_web_fetch_main_extraction_preserves_form_and_links(monkeypatch):
    _mock_public_dns(monkeypatch)
    extra_links = "\n".join(
        f'<a href="/docs/item-{i}">文档条目 {i}</a>' for i in range(1, 21)
    )
    html = f"""
    <html>
      <head><title>主内容测试</title></head>
      <body>
        <nav><a href="/nav-only">顶部导航噪音</a></nav>
        <main>
          <h1>核心文章标题</h1>
          <p>{'这里是核心研究正文，内容足够长以便优先选取 main 节点进行正文提取。' * 6}</p>
          <form><p>表单里的关键提示文字必须保留下来。</p></form>
          <a href="https://other.example.org/paper">外部论文</a>
          <a href="javascript:void(0)">忽略JS链接</a>
          <a href="mailto:test@example.com">忽略邮箱</a>
          <a href="#top">忽略锚点</a>
          {extra_links}
        </main>
        <footer><p>页脚版权噪音</p></footer>
      </body>
    </html>
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=html.encode("utf-8"))

    res = await web_fetch("https://example.com/article/1", include_links=True, transport=httpx.MockTransport(handler))
    assert res["ok"] is True
    assert res["page_kind"] == "html"
    assert "核心研究正文" in res["content"]
    assert "表单里的关键提示文字必须保留下来" in res["content"]
    assert "顶部导航噪音" not in res["content"]
    assert "页脚版权噪音" not in res["content"]

    assert len(res["links"]) == 15
    urls = [item["url"] for item in res["links"]]
    assert "https://other.example.org/paper" in urls
    assert "https://example.com/docs/item-1" in urls
    assert all(u.startswith(("http://", "https://")) for u in urls)
    assert all("nav-only" not in u for u in urls)

    res_no_links = await web_fetch(
        "https://example.com/article/1",
        include_links=False,
        transport=httpx.MockTransport(handler),
    )
    assert res_no_links["links"] == []


async def test_web_fetch_offset_pagination_and_clamping(monkeypatch):
    _mock_public_dns(monkeypatch)
    body_text = "".join(f"LINE-{i:04d} 内容片段\n" for i in range(1, 140))

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, content=body_text.encode("utf-8"))

    page1 = await web_fetch("https://example.com/long.txt", max_chars=100, offset=-5, transport=httpx.MockTransport(handler))
    # max_chars clamped to >= 500, offset clamped to >= 0
    assert page1["ok"] is True
    assert page1["page_kind"] == "text"
    assert page1["offset"] == 0
    assert len(page1["content"]) == 500
    assert page1["total_chars"] == len(body_text)
    assert page1["truncated"] is True
    assert "offset=500" in page1["hint"]

    page2 = await web_fetch("https://example.com/long.txt", max_chars=500, offset=500, transport=httpx.MockTransport(handler))
    assert page2["ok"] is True
    assert page2["offset"] == 500
    assert page1["content"] + page2["content"] == body_text[:1000]

    page_end = await web_fetch(
        "https://example.com/long.txt",
        max_chars=500,
        offset=len(body_text) + 100,
        transport=httpx.MockTransport(handler),
    )
    assert page_end["ok"] is True
    assert page_end["content"] == ""
    assert page_end["truncated"] is False


async def test_web_fetch_needs_js_spa_shell(monkeypatch):
    _mock_public_dns(monkeypatch)
    html = """
    <html>
      <head>
        <title>动态单页应用</title>
        <meta name="description" content="这是一个依赖客户端 JS 渲染的研究平台简介。">
        <meta property="og:description" content="OpenGraph 摘要信息">
      </head>
      <body>
        <div id="root"></div>
        <noscript>You need to enable JavaScript to run this app.</noscript>
        <script id="__NEXT_DATA__" type="application/json">{"props":{}}</script>
      </body>
    </html>
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=html.encode("utf-8"))

    res = await web_fetch("https://example.com/spa", transport=httpx.MockTransport(handler))
    assert res["ok"] is True
    assert res["page_kind"] == "needs_js"
    assert res["title"] == "动态单页应用"
    assert "依赖客户端 JS 渲染的研究平台简介" in res["content"]
    assert "OpenGraph 摘要信息" in res["content"]
    assert "pc_open_browser_auth" in res["hint"]


async def test_web_fetch_binary_and_pdf_avoid_mojibake(monkeypatch):
    _mock_public_dns(monkeypatch)

    # Force pypdf unavailable to verify clean binary_or_pdf fallback without mojibake
    monkeypatch.setitem(sys.modules, "pypdf", None)
    fake_pdf = b"%PDF-1.7\n\x80\xff\xfe\x00binary-pdf-bytes"

    def pdf_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=fake_pdf)

    res_pdf = await web_fetch("https://example.com/paper.pdf", transport=httpx.MockTransport(pdf_handler))
    assert res_pdf["ok"] is False
    assert res_pdf["page_kind"] == "binary_or_pdf"
    assert res_pdf["content"] == ""
    assert "pypdf" in res_pdf["hint"]

    # Fake pypdf present -> extracts cleanly as page_kind="pdf"
    fake_pypdf = types.ModuleType("pypdf")

    class _FakePage:
        def extract_text(self) -> str:
            return "PDF 论文正文内容"

    class _FakeReader:
        is_encrypted = False
        metadata = types.SimpleNamespace(title="测试论文")
        pages = [_FakePage()]

        def __init__(self, _stream):
            pass

    fake_pypdf.PdfReader = _FakeReader
    monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf)
    res_pdf_ok = await web_fetch("https://example.com/paper.pdf", transport=httpx.MockTransport(pdf_handler))
    assert res_pdf_ok["ok"] is True
    assert res_pdf_ok["page_kind"] == "pdf"
    assert res_pdf_ok["title"] == "测试论文"
    assert "PDF 论文正文内容" in res_pdf_ok["content"]

    # Other binary MIME types (image / octet-stream)
    def bin_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/octet-stream"},
            content=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe",
        )

    res_bin = await web_fetch("https://example.com/file.bin", transport=httpx.MockTransport(bin_handler))
    assert res_bin["ok"] is False
    assert res_bin["page_kind"] == "binary_or_pdf"
    assert res_bin["content"] == ""
    assert "二进制" in res_bin["hint"] or "非文本" in res_bin["hint"]


async def test_web_fetch_auth_or_blocked_http_and_captcha(monkeypatch):
    _mock_public_dns(monkeypatch)

    for status in (401, 403, 429):
        def status_handler(_request: httpx.Request, code=status) -> httpx.Response:
            return httpx.Response(code, headers={"content-type": "text/html"}, content=b"<html><body>denied</body></html>")

        res = await web_fetch(f"https://example.com/s/{status}", transport=httpx.MockTransport(status_handler))
        assert res["ok"] is False
        assert res["page_kind"] == "auth_or_blocked"
        assert res["status_code"] == status
        assert res["content"] == ""
        if status in (401, 403):
            assert "pc_open_browser_auth" in res["hint"]

    captcha_html = """
    <html><head><title>Just a moment...</title></head>
    <body><div class="cf-turnstile" data-sitekey="abc"></div><p>Verify you are human</p></body></html>
    """
    ddg_html = """
    <html><head><title>DuckDuckGo</title></head>
    <body><div class="anomaly-modal">Unfortunately, bots use DuckDuckGo too.</div></body></html>
    """

    def cap_handler(request: httpx.Request) -> httpx.Response:
        if "ddg" in request.url.path:
            return httpx.Response(202, headers={"content-type": "text/html"}, content=ddg_html.encode("utf-8"))
        return httpx.Response(200, headers={"content-type": "text/html"}, content=captcha_html.encode("utf-8"))

    res_cf = await web_fetch("https://example.com/cf", transport=httpx.MockTransport(cap_handler))
    assert res_cf["ok"] is False
    assert res_cf["page_kind"] == "auth_or_blocked"
    assert "pc_open_browser_auth" in res_cf["hint"]

    res_ddg = await web_fetch("https://example.com/ddg", transport=httpx.MockTransport(cap_handler))
    assert res_ddg["ok"] is False
    assert res_ddg["page_kind"] == "auth_or_blocked"


async def test_web_fetch_ssrf_and_timeout(monkeypatch):
    _mock_public_dns(monkeypatch)
    with pytest.raises(SSRFBlockedError):
        validate_public_http_url("http://127.0.0.1/secret")
    with pytest.raises(SSRFBlockedError):
        await web_fetch("http://127.0.0.1/secret")

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    res = await web_fetch("https://example.com/slow", transport=httpx.MockTransport(timeout_handler))
    assert res["ok"] is False
    assert res["page_kind"] == "timeout"
    assert res["hint"]


async def test_web_search_fallback_hints_and_clean_errors(monkeypatch):
    _mock_public_dns(monkeypatch)
    state = {"search_provider": "tavily", "search_api_key_enc": "", "searxng_base_url": ""}
    monkeypatch.setattr(web_research, "get_setting", lambda k, default="": state.get(k, default))
    monkeypatch.setattr(web_research, "decrypt_secret", lambda v: v)

    # Unconfigured Tavily
    r_tav = await web_search("world model")
    assert r_tav["ok"] is False
    assert r_tav["configured"] is False
    assert "web_fetch" in r_tav["message"]
    assert "web_fetch" in r_tav["fallback_hint"]

    # Unconfigured SearXNG
    state["search_provider"] = "searxng"
    r_sx = await web_search("world model")
    assert r_sx["ok"] is False
    assert r_sx["configured"] is False
    assert "web_fetch" in r_sx["message"]
    assert "web_fetch" in r_sx["fallback_hint"]

    # Unconfigured unknown provider
    state["search_provider"] = "mystery"
    r_unk = await web_search("world model")
    assert r_unk["ok"] is False
    assert r_unk["configured"] is False
    assert "web_fetch" in r_unk["message"]
    assert "web_fetch" in r_unk["fallback_hint"]

    # Unconfigured Bocha
    state["search_provider"] = "bocha"
    r_bo = await web_search("world model")
    assert r_bo["ok"] is False
    assert r_bo["configured"] is False
    assert "web_fetch" in r_bo["message"]
    assert "web_fetch" in r_bo["fallback_hint"]

    # Configured Tavily HTTP 500 -> dict error (no crash)
    state["search_provider"] = "tavily"
    state["search_api_key_enc"] = "tvly-test-key"
    r_tav_err = await web_search(
        "world model",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="boom")),
    )
    assert r_tav_err["ok"] is False
    assert r_tav_err["configured"] is True
    assert r_tav_err["provider"] == "tavily"
    assert r_tav_err["results"] == []
    assert "500" in r_tav_err["error"]
    assert "web_fetch" in r_tav_err["fallback_hint"]

    # Configured SearXNG httpx.HTTPError -> dict error (no crash)
    state["search_provider"] = "searxng"
    state["searxng_base_url"] = "https://search.example.com"

    def fail_handler(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    r_sx_err = await web_search("world model", transport=httpx.MockTransport(fail_handler))
    assert r_sx_err["ok"] is False
    assert r_sx_err["configured"] is True
    assert r_sx_err["provider"] == "searxng"
    assert r_sx_err["results"] == []
    assert "connection refused" in r_sx_err["error"]
    assert "web_fetch" in r_sx_err["fallback_hint"]

    # DeepSeek Search API reuses BYOK prov_deepseek key even if a leftover non-DeepSeek key exists
    state["search_provider"] = "deepseek"
    state["search_api_key_enc"] = "sk-leftover-bocha-key"
    monkeypatch.setattr(web_research, "_load_fallback_deepseek_key", lambda: "sk-deepseek-byok")
    seen_auth = []

    def ds_handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        body = {
            "type": "text",
            "results": [
                {
                    "title": "DeepSeek Docs",
                    "site_name": "DeepSeek",
                    "date": "2026-11-13T00:00:00+08:00",
                    "url": "https://api-docs.deepseek.com/",
                    "summary": "Official API search guide",
                }
            ],
        }
        return httpx.Response(200, json=body)

    r_ds = await web_search("DeepSeek API", transport=httpx.MockTransport(ds_handler))
    assert r_ds["ok"] is True
    assert r_ds["provider"] == "deepseek"
    assert seen_auth == ["Bearer sk-deepseek-byok"]
    assert r_ds["results"][0]["title"] == "DeepSeek Docs"
    assert r_ds["results"][0]["site"] == "DeepSeek"
    assert r_ds["results"][0]["snippet"] == "Official API search guide"
    assert r_ds["results"][0]["date"] == "2026-11-13T00:00:00+08:00"


async def test_web_search_auto_routing_and_zhipu(monkeypatch):
    import json

    _mock_public_dns(monkeypatch)
    state = {"search_provider": "auto", "search_api_key_enc": "sk-leftover-untagged", "searxng_base_url": ""}
    active_holder: dict[str, dict | None] = {"provider": None}
    monkeypatch.setattr(web_research, "get_setting", lambda k, default="": state.get(k, default))
    monkeypatch.setattr(web_research, "decrypt_secret", lambda v: v)
    monkeypatch.setattr(web_research, "_load_default_llm_provider", lambda: active_holder["provider"])
    monkeypatch.setattr(web_research, "_load_user_deepseek_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(web_research, "_load_admin_deepseek_provider", lambda *_a, **_k: None)
    monkeypatch.setattr(web_research, "_load_fallback_deepseek_key", lambda: "sk-should-not-borrow")
    monkeypatch.setattr(web_research, "_load_fallback_zhipu_key", lambda: "zp-manual-byok")

    called_urls: list[str] = []

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        return httpx.Response(500, text="must not call network")

    # 1. Auto + Ollama (no SearXNG): must NOT borrow prov_deepseek or untagged search_api_key_enc
    active_holder["provider"] = {
        "id": "prov_ollama",
        "name": "Local Ollama (qwen3.5:4b)",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "api_key": "",
    }
    r_ollama = await web_search("latest ai", transport=httpx.MockTransport(fail_if_called))
    assert r_ollama["ok"] is False
    assert r_ollama["configured"] is False
    assert r_ollama["provider"] == "auto"
    assert "不会自动借用其他模型 API Key" in r_ollama["message"]
    assert "web_fetch" in r_ollama["fallback_hint"]
    assert called_urls == []

    # 2. Auto + relay URL spoofing api.deepseek.com in query string: must NOT route to DeepSeek
    active_holder["provider"] = {
        "id": "prov_relay",
        "name": "Third-party Relay",
        "protocol": "openai",
        "base_url": "https://relay.example.com/v1?ref=api.deepseek.com",
        "api_key": "sk-relay",
    }
    r_spoof = await web_search("latest ai", transport=httpx.MockTransport(fail_if_called))
    assert r_spoof["ok"] is False
    assert r_spoof["provider"] == "auto"
    assert called_urls == []

    # 3. Auto + DeepSeek default provider without key: must NOT borrow _load_fallback_deepseek_key or search_api_key_enc
    active_holder["provider"] = {
        "id": "prov_deepseek",
        "name": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
    }
    r_ds_nokey = await web_search("latest ai", transport=httpx.MockTransport(fail_if_called))
    assert r_ds_nokey["ok"] is False
    assert r_ds_nokey["configured"] is False
    assert r_ds_nokey["provider"] == "deepseek"
    assert r_ds_nokey["routed_from"] == "auto"
    assert called_urls == []

    # 4. Auto + DeepSeek default provider with key: routes directly using active key
    active_holder["provider"]["api_key"] = "sk-active-ds"
    seen_ds_auth: list[str | None] = []

    def ds_ok(request: httpx.Request) -> httpx.Response:
        seen_ds_auth.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"results": [{"title": "DS Hit", "url": "https://deepseek.com", "summary": "ok"}]})

    r_ds_auto = await web_search("deepseek", transport=httpx.MockTransport(ds_ok))
    assert r_ds_auto["ok"] is True
    assert r_ds_auto["provider"] == "deepseek"
    assert r_ds_auto["routed_from"] == "auto"
    assert seen_ds_auth == ["Bearer sk-active-ds"]

    # 5. Auto + Zhipu BigModel default provider: calls /api/paas/v4/web_search with search_std
    active_holder["provider"] = {
        "id": "prov_zhipu",
        "name": "Zhipu GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "zp-active-key",
    }
    seen_zp: list[tuple[str | None, dict]] = []

    def zp_ok(request: httpx.Request) -> httpx.Response:
        seen_zp.append((request.headers.get("Authorization"), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(
            200,
            json={
                "search_result": [
                    {
                        "title": "Zhipu Docs",
                        "link": "https://open.bigmodel.cn/dev/api",
                        "content": "BigModel Web Search",
                        "media": "BigModel",
                        "publish_date": "2026-11-20",
                    }
                ]
            },
        )

    r_zp_auto = await web_search("智谱搜索", max_results=3, transport=httpx.MockTransport(zp_ok))
    assert r_zp_auto["ok"] is True
    assert r_zp_auto["provider"] == "zhipu"
    assert r_zp_auto["routed_from"] == "auto"
    assert seen_zp == [
        (
            "Bearer zp-active-key",
            {"search_query": "智谱搜索", "search_engine": "search_std", "count": 3},
        )
    ]
    assert r_zp_auto["results"][0] == {
        "title": "Zhipu Docs",
        "url": "https://open.bigmodel.cn/dev/api",
        "snippet": "BigModel Web Search",
        "site": "BigModel",
        "date": "2026-11-20",
    }

    # 6. Auto + Ollama with explicit SearXNG URL: uses SearXNG
    active_holder["provider"] = {
        "id": "prov_ollama",
        "name": "Local Ollama",
        "protocol": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "api_key": "",
    }
    state["searxng_base_url"] = "https://search.example.com"
    r_sx_auto = await web_search(
        "world model",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"results": [{"title": "SX", "url": "https://example.org", "content": "hi"}]})
        ),
    )
    assert r_sx_auto["ok"] is True
    assert r_sx_auto["provider"] == "searxng"
    assert r_sx_auto["routed_from"] == "auto"

    # 7. Manual zhipu mode uses fallback zhipu BYOK key & returns clean error dict on HTTP 500
    state["search_provider"] = "zhipu"
    seen_manual_zp: list[str | None] = []

    def zp_err(request: httpx.Request) -> httpx.Response:
        seen_manual_zp.append(request.headers.get("Authorization"))
        return httpx.Response(500, text="server error")

    r_zp_err = await web_search("智谱搜索", transport=httpx.MockTransport(zp_err))
    assert r_zp_err["ok"] is False
    assert r_zp_err["configured"] is True
    assert r_zp_err["provider"] == "zhipu"
    assert "500" in r_zp_err["error"]
    assert seen_manual_zp == ["Bearer zp-manual-byok"]
