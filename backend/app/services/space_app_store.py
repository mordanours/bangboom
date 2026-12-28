from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app import config
from app.db.database import get_conn
from app.services.space_app_verifier import verify_space_app_html

_MAX_APP_HTML_BYTES = 1_000_000


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _safe_slug(slug: str) -> str:
    cleaned = (slug or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"非法空间标识: {slug}")
    return cleaned


def get_space_app_path(slug: str, user_id: str | None = None) -> Path:
    """Return the path to the current user's spaces/<slug>/app.html."""
    uid = _resolve_uid(user_id)
    safe = _safe_slug(slug)
    root = config.get_user_paths(uid)["spaces_files_dir"].resolve()
    candidate = (root / safe / "app.html").resolve()
    candidate.relative_to(root)
    return candidate


def _load_space_row(space_id: str, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()
    if not row:
        raise FileNotFoundError(f"空间不存在: {space_id}")
    return dict(row)


def get_space_app(space_id: str, user_id: str | None = None) -> dict[str, Any]:
    """Load the saved micro-app HTML for a Space."""
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    app_path = get_space_app_path(space["slug"], user_id=uid)
    if not app_path.exists():
        return {"space_id": space_id, "has_app": False, "html": ""}
    html = app_path.read_text(encoding="utf-8")
    return {
        "space_id": space_id,
        "has_app": bool(html.strip()),
        "html": html,
    }


def save_space_app(
    space_id: str,
    html: str,
    *,
    verify: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Persist custom micro-app HTML to the current user's spaces/<slug>/app.html.

    When verify=True (used by LLM tool calls), refuses to overwrite the existing file
    if sandboxed pre-save verification reports errors.
    """
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    content = html if isinstance(html, str) else str(html)
    if len(content.encode("utf-8")) > _MAX_APP_HTML_BYTES:
        raise ValueError("微应用 HTML 体积超过 1MB 上限")

    app_path = get_space_app_path(space["slug"], user_id=uid)
    verification = verify_space_app_html(content)
    if verify and not verification["ok"]:
        return {
            "ok": False,
            "space_id": space_id,
            "has_app": app_path.exists(),
            "verification_failed": True,
            "verification": verification,
            "errors": verification["errors"],
            "warnings": verification["warnings"],
            "hint": "落盘前沙箱试运行未通过，原 app.html 未被覆盖。请根据 errors 精准修复（大文件优先使用 patch_space_app 局部替换，避免整页重写引入新 Bug）。",
        }

    app_path.parent.mkdir(parents=True, exist_ok=True)
    app_path.write_text(content, encoding="utf-8")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, space_id, uid),
        )

    result: dict[str, Any] = {
        "ok": True,
        "space_id": space_id,
        "has_app": bool(content.strip()),
    }
    if verify:
        result["verification"] = verification
    return result


def patch_space_app(
    space_id: str,
    edits: list[dict[str, str]],
    *,
    verify: bool = True,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Apply exact targeted search/replace patches to an existing Space app.html atomically."""
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    app_path = get_space_app_path(space["slug"], user_id=uid)
    if not app_path.exists():
        raise FileNotFoundError("当前空间尚无 app.html，请先调用 save_space_app 创建基础页面")
    if not isinstance(edits, list) or len(edits) == 0:
        raise ValueError("edits 必须为非空数组，每项包含 target 与 replacement")

    original = app_path.read_text(encoding="utf-8")
    updated = original
    applied = 0
    for idx, item in enumerate(edits, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 条 edit 必须是对象（包含 target 与 replacement）")
        target = str(item.get("target") or "")
        replacement = str(item.get("replacement") if item.get("replacement") is not None else "")
        if not target:
            raise ValueError(f"第 {idx} 条 edit 的 target 不能为空")
        count = updated.count(target)
        if count == 0:
            snippet = target.replace("\n", "\\n")[:120]
            raise ValueError(f"第 {idx} 条 edit 未在 app.html 中找到精确匹配的 target：{snippet}")
        updated = updated.replace(target, replacement)
        applied += count

    if len(updated.encode("utf-8")) > _MAX_APP_HTML_BYTES:
        raise ValueError("修补后的 app.html 体积超过 1MB 上限")

    verification = verify_space_app_html(updated)
    if verify and not verification["ok"]:
        return {
            "ok": False,
            "space_id": space_id,
            "has_app": True,
            "verification_failed": True,
            "verification": verification,
            "errors": verification["errors"],
            "warnings": verification["warnings"],
            "hint": "局部 patch 后的沙箱试运行未通过，原 app.html 未被修改。请检查 errors 并继续用 patch_space_app 修复。",
        }

    app_path.write_text(updated, encoding="utf-8")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, space_id, uid),
        )

    return {
        "ok": True,
        "space_id": space_id,
        "has_app": bool(updated.strip()),
        "applied_edits": len(edits),
        "replacements": applied,
        "verification": verification,
    }


def _normalize_board(space: dict[str, Any]) -> dict[str, Any]:
    board = space.get("board")
    if isinstance(board, dict):
        return board
    raw = space.get("board_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def build_default_space_app_html(
    space: dict[str, Any],
    artifacts: list[dict[str, Any]] | None = None,
    reminders: list[dict[str, Any]] | None = None,
) -> str:
    """Generate an Anthropic-editorial interactive Space micro-app HTML page."""
    board = _normalize_board(space)
    fallback_payload = {
        "space": {
            "id": space.get("id", ""),
            "slug": space.get("slug", ""),
            "name": space.get("name", "专题空间"),
            "icon": space.get("icon", "Sparkles"),
            "description": space.get("description", ""),
            "board": {
                "checklist": board.get("checklist") or [],
                "key_facts": board.get("key_facts") or [],
                "app_state": board.get("app_state") or {},
            },
        },
        "artifacts": [
            {
                "id": a.get("id", ""),
                "title": a.get("title", "未命名文档"),
                "summary": a.get("summary", ""),
                "mime_type": a.get("mime_type", "text/markdown"),
                "updated_at": a.get("updated_at", ""),
            }
            for a in (artifacts or [])
        ],
        "reminders": [
            {
                "id": r.get("id", ""),
                "title": r.get("title", "提醒"),
                "detail": r.get("detail", ""),
                "trigger_at": r.get("trigger_at", ""),
                "status": r.get("status", "pending"),
            }
            for r in (reminders or [])
        ],
    }
    safe_json = json.dumps(fallback_payload, ensure_ascii=False).replace("</", "<\\/")
    page_title = str(space.get("name") or "BangBoom Space").replace("<", "&lt;").replace(">", "&gt;")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title} · Space Micro-App</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;500&family=Source+Serif+4:ital,wght@0,400;0,500;1,400&display=swap" rel="stylesheet" />
  <style>
    :root {{
      --canvas: #faf9f5;
      --oat: #f5f4ed;
      --oat-strong: #e8e6dc;
      --ink: #141413;
      --charcoal: #30302e;
      --muted: #5e5d59;
      --subtle: #87867f;
      --hairline: #dedcd1;
      --hairline-strong: #c2c0b6;
      --sans: "Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      --serif: "Source Serif 4", "Noto Serif SC", Georgia, serif;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, monospace;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: var(--canvas);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 15px;
      line-height: 1.55;
      -webkit-font-smoothing: antialiased;
    }}
    .shell {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 28px 24px 48px;
    }}
    .index-bar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--hairline);
      font-family: var(--mono);
      font-size: 11px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--subtle);
    }}
    .index-counts {{
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      color: var(--ink);
    }}
    .index-counts span b {{ font-weight: 500; }}
    .hero {{
      padding: 28px 0 24px;
      border-bottom: 1px solid var(--hairline);
    }}
    .hero-statement {{
      margin: 0;
      font-size: clamp(24px, 3.4vw, 34px);
      line-height: 1.28;
      letter-spacing: -0.015em;
    }}
    .hero-lead {{
      font-family: var(--sans);
      font-weight: 700;
      color: var(--ink);
    }}
    .hero-desc {{
      font-family: var(--serif);
      font-weight: 400;
      color: var(--charcoal);
    }}
    .prompt-strip {{
      margin-top: 20px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .prompt-form {{
      display: flex;
      gap: 8px;
      align-items: center;
    }}
    .prompt-input {{
      flex: 1;
      height: 36px;
      padding: 0 14px;
      background: var(--oat);
      border: 1px solid var(--hairline);
      border-radius: 8px;
      color: var(--ink);
      font-family: var(--sans);
      font-size: 14px;
      outline: none;
    }}
    .prompt-input:focus {{ border-color: var(--hairline-strong); }}
    .btn-primary {{
      height: 36px;
      padding: 0 18px;
      background: var(--ink);
      color: var(--canvas);
      border: 1px solid var(--ink);
      border-radius: 10px;
      font-family: var(--sans);
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }}
    .btn-primary:hover {{ background: var(--charcoal); }}
    .pill-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .nav-pill {{
      height: 28px;
      padding: 0 13px;
      background: var(--oat);
      color: var(--charcoal);
      border: 1px solid var(--oat-strong);
      border-radius: 9999px;
      font-family: var(--sans);
      font-size: 13px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}
    .nav-pill:hover {{ background: var(--oat-strong); }}
    .grid {{
      display: grid;
      grid-template-columns: 1.15fr 0.85fr;
      gap: 28px;
      margin-top: 28px;
    }}
    @media (max-width: 820px) {{
      .grid {{ grid-template-columns: 1fr; }}
      .shell {{ padding: 20px 16px 36px; }}
    }}
    .section {{
      background: var(--oat);
      border: 1px solid var(--hairline);
      border-radius: 12px;
      padding: 20px 22px;
      margin-bottom: 20px;
    }}
    .section-flat {{
      padding: 4px 0 20px;
    }}
    .section-head {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--hairline);
      margin-bottom: 12px;
    }}
    .section-title {{
      margin: 0;
      font-size: 16px;
      font-weight: 700;
      color: var(--ink);
    }}
    .mono-tag {{
      font-family: var(--mono);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--subtle);
    }}
    .rule-list {{
      list-style: none;
      margin: 0;
      padding: 0;
    }}
    .rule-item {{
      border-bottom: 1px solid var(--hairline);
      padding: 10px 2px;
    }}
    .rule-item:last-child {{ border-bottom: none; }}
    .check-row {{
      display: flex;
      align-items: flex-start;
      gap: 10px;
      cursor: pointer;
    }}
    .check-box {{
      width: 16px;
      height: 16px;
      margin-top: 3px;
      border-radius: 4px;
      border: 1px solid var(--hairline-strong);
      background: var(--canvas);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      font-size: 11px;
      color: var(--canvas);
    }}
    .check-box.done {{
      background: var(--ink);
      border-color: var(--ink);
    }}
    .check-text {{
      font-size: 14px;
      color: var(--ink);
    }}
    .check-text.done {{
      color: var(--subtle);
      text-decoration: line-through;
    }}
    .add-row {{
      display: flex;
      gap: 8px;
      margin-top: 12px;
      padding-top: 12px;
      border-top: 1px solid var(--hairline);
    }}
    .small-input {{
      flex: 1;
      height: 30px;
      padding: 0 10px;
      border-radius: 8px;
      border: 1px solid var(--hairline);
      background: var(--canvas);
      color: var(--ink);
      font-size: 13px;
      outline: none;
    }}
    .btn-small {{
      height: 30px;
      padding: 0 12px;
      border-radius: 8px;
      border: 1px solid var(--hairline);
      background: var(--oat-strong);
      color: var(--charcoal);
      font-size: 13px;
      cursor: pointer;
    }}
    .btn-small:hover {{ background: var(--hairline); }}
    .fact-text {{
      font-family: var(--serif);
      font-size: 15px;
      color: var(--charcoal);
      margin: 0;
    }}
    .artifact-btn {{
      width: 100%;
      text-align: left;
      background: transparent;
      border: none;
      padding: 0;
      cursor: pointer;
      color: inherit;
      font-family: inherit;
    }}
    .artifact-btn:hover .artifact-title {{ text-decoration: underline; }}
    .artifact-title {{
      font-size: 14px;
      font-weight: 600;
      color: var(--ink);
      display: flex;
      justify-content: space-between;
      gap: 8px;
    }}
    .artifact-summary {{
      margin-top: 3px;
      font-size: 13px;
      color: var(--muted);
    }}
    .reminder-meta {{
      font-family: var(--mono);
      font-size: 11px;
      color: var(--subtle);
      margin-top: 3px;
    }}
    .scratchpad {{
      width: 100%;
      min-height: 92px;
      padding: 10px 12px;
      background: var(--canvas);
      border: 1px solid var(--hairline);
      border-radius: 8px;
      color: var(--ink);
      font-family: var(--serif);
      font-size: 14px;
      line-height: 1.55;
      resize: vertical;
      outline: none;
    }}
    .scratchpad:focus {{ border-color: var(--hairline-strong); }}
    .status-note {{
      font-family: var(--mono);
      font-size: 11px;
      color: var(--subtle);
      margin-top: 6px;
    }}
    .empty {{
      color: var(--subtle);
      font-size: 13px;
      padding: 8px 0;
      margin: 0;
    }}
  </style>
</head>
<body>
  <main class="shell">
    <header class="index-bar">
      <span>MINI-MUSE · SPACE WORKBENCH</span>
      <div class="index-counts" id="index-counts"></div>
    </header>

    <section class="hero">
      <h1 class="hero-statement">
        <span class="hero-lead" id="space-name"></span>
        <span class="hero-desc" id="space-desc"></span>
      </h1>
      <div class="prompt-strip">
        <form class="prompt-form" id="prompt-form">
          <input class="prompt-input" id="prompt-input" type="text" placeholder="向本空间 AI 助手下达指令，或要求重写本空间微应用..." />
          <button class="btn-primary" type="submit">发送指令</button>
        </form>
        <div class="pill-row">
          <button class="nav-pill" type="button" data-prompt="请基于当前空间记忆、文档和清单，帮我梳理下一步最优先的 3 项行动。">梳理下一步 →</button>
          <button class="nav-pill" type="button" data-prompt="请汇总本空间已有文档与进展，生成一份阶段性研究简报。">生成阶段简报 →</button>
          <button class="nav-pill" type="button" data-prompt="请为当前空间定制升级一个更贴合本主题的交互式 HTML 微应用（app.html），保留 window.MuseSpace 联动能力。">定制专属微应用 →</button>
        </div>
      </div>
    </section>

    <div class="grid">
      <div>
        <section class="section">
          <div class="section-head">
            <h2 class="section-title">行动清单</h2>
            <span class="mono-tag" id="checklist-ratio">0 / 0</span>
          </div>
          <ul class="rule-list" id="checklist-list"></ul>
          <form class="add-row" id="add-checklist-form">
            <input class="small-input" id="new-checklist-input" type="text" placeholder="新增一条空间待办..." />
            <button class="btn-small" type="submit">添加</button>
          </form>
        </section>

        <section class="section">
          <div class="section-head">
            <h2 class="section-title">空间随手记</h2>
            <span class="mono-tag">APP STATE</span>
          </div>
          <textarea class="scratchpad" id="scratchpad" placeholder="记录临时想法、参数或草稿（自动保存至空间状态）..."></textarea>
          <div class="status-note" id="scratchpad-status">READY</div>
        </section>
      </div>

      <div>
        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">关键结论</h2>
            <span class="mono-tag" id="facts-count">0 FACTS</span>
          </div>
          <ul class="rule-list" id="facts-list"></ul>
        </section>

        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">空间文档</h2>
            <span class="mono-tag" id="artifacts-count">0 FILES</span>
          </div>
          <ul class="rule-list" id="artifacts-list"></ul>
        </section>

        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">定时提醒</h2>
            <span class="mono-tag" id="reminders-count">0 ITEMS</span>
          </div>
          <ul class="rule-list" id="reminders-list"></ul>
        </section>
      </div>
    </div>
  </main>

  <script>
    (function () {{
      const FALLBACK_DATA = {safe_json};

      function getNormalizedData(incoming) {{
        const raw = incoming || window.__MUSE_SPACE_DATA__ || FALLBACK_DATA;
        const space = raw.space || raw || {{}};
        const board = space.board || raw.board || {{}};
        const checklist = Array.isArray(raw.checklist)
          ? raw.checklist
          : (Array.isArray(board.checklist) ? board.checklist : []);
        const keyFacts = Array.isArray(raw.key_facts)
          ? raw.key_facts
          : (Array.isArray(board.key_facts) ? board.key_facts : []);
        const appState = raw.app_state || board.app_state || {{}};
        const artifacts = Array.isArray(raw.artifacts)
          ? raw.artifacts
          : (Array.isArray(space.artifacts) ? space.artifacts : []);
        const reminders = Array.isArray(raw.reminders)
          ? raw.reminders
          : (Array.isArray(space.reminders) ? space.reminders : []);
        return {{ space, checklist, keyFacts, appState, artifacts, reminders }};
      }}

      let state = getNormalizedData();

      function esc(str) {{
        return String(str == null ? "" : str)
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");
      }}

      function bridge() {{
        return window.MuseSpace || null;
      }}

      function render() {{
        const name = state.space.name || "专题空间";
        const desc = state.space.description || "围绕该主题沉淀文档、清单、记忆与专属交互工具。";
        document.getElementById("space-name").textContent = name + " ";
        document.getElementById("space-desc").textContent = "— " + desc;

        const doneCount = state.checklist.filter((c) => !!c.done).length;
        const totalChecklist = state.checklist.length;
        const pendingRems = state.reminders.filter((r) => r.status === "pending").length;

        document.getElementById("index-counts").innerHTML =
          "<span><b>" + totalChecklist + "</b> TASKS</span>" +
          "<span><b>" + state.artifacts.length + "</b> ARTIFACTS</span>" +
          "<span><b>" + pendingRems + "</b> REMINDERS</span>";

        document.getElementById("checklist-ratio").textContent = doneCount + " / " + totalChecklist;
        const clEl = document.getElementById("checklist-list");
        if (totalChecklist === 0) {{
          clEl.innerHTML = '<li class="empty">暂无待办项，可在下方新增或让 AI 生成。</li>';
        }} else {{
          clEl.innerHTML = state.checklist.map((item) => {{
            const done = !!item.done;
            return '<li class="rule-item">' +
              '<div class="check-row" data-check-id="' + esc(item.id) + '">' +
              '<span class="check-box ' + (done ? 'done' : '') + '">' + (done ? '✓' : '') + '</span>' +
              '<span class="check-text ' + (done ? 'done' : '') + '">' + esc(item.text) + '</span>' +
              '</div></li>';
          }}).join("");
        }}

        document.getElementById("facts-count").textContent = state.keyFacts.length + " FACTS";
        const factsEl = document.getElementById("facts-list");
        factsEl.innerHTML = state.keyFacts.length
          ? state.keyFacts.map((f) => '<li class="rule-item"><p class="fact-text">' + esc(f) + '</p></li>').join("")
          : '<li class="empty">暂无已固化的关键结论。</li>';

        document.getElementById("artifacts-count").textContent = state.artifacts.length + " FILES";
        const artEl = document.getElementById("artifacts-list");
        artEl.innerHTML = state.artifacts.length
          ? state.artifacts.map((a) =>
              '<li class="rule-item"><button class="artifact-btn" type="button" data-artifact-id="' + esc(a.id) + '">' +
              '<div class="artifact-title"><span>' + esc(a.title) + '</span><span class="mono-tag">OPEN →</span></div>' +
              (a.summary ? '<div class="artifact-summary">' + esc(a.summary) + '</div>' : '') +
              '</button></li>'
            ).join("")
          : '<li class="empty">本空间暂未关联云盘文档。</li>';

        document.getElementById("reminders-count").textContent = state.reminders.length + " ITEMS";
        const remEl = document.getElementById("reminders-list");
        remEl.innerHTML = state.reminders.length
          ? state.reminders.map((r) =>
              '<li class="rule-item">' +
              '<div class="artifact-title"><span>' + esc(r.title) + '</span><span class="mono-tag">' + esc((r.status || 'pending').toUpperCase()) + '</span></div>' +
              '<div class="reminder-meta">' + esc(r.trigger_at || '') + '</div>' +
              '</li>'
            ).join("")
          : '<li class="empty">暂无定时提醒。</li>';

        const pad = document.getElementById("scratchpad");
        if (document.activeElement !== pad) {{
          pad.value = typeof state.appState.scratchpad === "string" ? state.appState.scratchpad : "";
        }}
      }}

      document.getElementById("checklist-list").addEventListener("click", function (ev) {{
        const row = ev.target.closest("[data-check-id]");
        if (!row) return;
        const id = row.getAttribute("data-check-id");
        state.checklist = state.checklist.map((item) =>
          String(item.id) === String(id) ? Object.assign({{}}, item, {{ done: !item.done }}) : item
        );
        render();
        const api = bridge();
        if (api && typeof api.toggleChecklist === "function") {{
          api.toggleChecklist(id);
        }}
      }});

      document.getElementById("add-checklist-form").addEventListener("submit", function (ev) {{
        ev.preventDefault();
        const input = document.getElementById("new-checklist-input");
        const text = (input.value || "").trim();
        if (!text) return;
        input.value = "";
        state.checklist = state.checklist.concat([{{ id: "local_" + Date.now(), text: text, done: false }}]);
        render();
        const api = bridge();
        if (api && typeof api.addChecklist === "function") {{
          api.addChecklist(text);
        }}
      }});

      document.getElementById("artifacts-list").addEventListener("click", function (ev) {{
        const btn = ev.target.closest("[data-artifact-id]");
        if (!btn) return;
        const id = btn.getAttribute("data-artifact-id");
        const api = bridge();
        if (api && typeof api.openArtifact === "function") {{
          api.openArtifact(id);
        }}
      }});

      document.getElementById("prompt-form").addEventListener("submit", function (ev) {{
        ev.preventDefault();
        const input = document.getElementById("prompt-input");
        const prompt = (input.value || "").trim();
        if (!prompt) return;
        input.value = "";
        const api = bridge();
        if (api && typeof api.sendPromptToSpace === "function") {{
          api.sendPromptToSpace(prompt);
        }}
      }});

      document.querySelectorAll("[data-prompt]").forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          const prompt = btn.getAttribute("data-prompt");
          const api = bridge();
          if (prompt && api && typeof api.sendPromptToSpace === "function") {{
            api.sendPromptToSpace(prompt);
          }}
        }});
      }});

      let padTimer = null;
      const padEl = document.getElementById("scratchpad");
      const padStatus = document.getElementById("scratchpad-status");
      padEl.addEventListener("input", function () {{
        const value = padEl.value;
        state.appState = Object.assign({{}}, state.appState, {{ scratchpad: value }});
        padStatus.textContent = "SAVING...";
        clearTimeout(padTimer);
        padTimer = setTimeout(function () {{
          const api = bridge();
          if (api && typeof api.saveAppState === "function") {{
            api.saveAppState("scratchpad", value);
            padStatus.textContent = "SYNCED";
          }} else {{
            padStatus.textContent = "LOCAL";
          }}
        }}, 450);
      }});

      window.addEventListener("message", function (ev) {{
        const msg = ev && ev.data;
        if (msg && msg.type === "muse:space_data" && msg.payload) {{
          state = getNormalizedData(msg.payload);
          render();
        }}
      }});

      render();
    }})();
  </script>
</body>
</html>
"""
