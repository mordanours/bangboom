from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app import config
from app.db.database import get_conn, new_id
from app.services.artifacts_store import create_markdown_artifact, resolve_safe_path
from app.services.context_builder import get_space_memory_path
from app.services.promoter import _ensure_unique_slug, _slugify
from app.services.space_app_store import (
    build_default_space_app_html,
    get_space_app,
    save_space_app,
)

SPACE_PACKAGE_SCHEMA_VERSION = "mini-muse-space-v1"
ALLOWED_ICONS = {
    "Sparkles",
    "BookOpen",
    "FlaskConical",
    "Target",
    "Briefcase",
    "Calendar",
    "Heart",
    "Code2",
}
_MAX_PACKAGE_BYTES = 1_500_000
_MAX_APP_HTML_BYTES = 1_000_000

_MANIFEST_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bid\s*=\s*["']muse-space-manifest["'][^>]*>([\s\S]*?)</script>""",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title[^>]*>([\s\S]*?)</title>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```([a-zA-Z0-9_-]*)\s*\n([\s\S]*?)```", re.MULTILINE)


def build_external_ai_prompt_template(requirement_hint: str = "") -> str:
    req = requirement_hint.strip() or "【在这里写下你想要的空间主题、核心功能、固定栏目和预置示例数据】"
    return f"""请你为我设计并生成一个可直接导入「BangBoom」的专属交互空间。
请严格输出 **一个完整的、自包含的单文件 HTML（不要拆成多个文件，不要省略代码，不要依赖需要编译的 React/Vue 脚手架）**，并遵守以下规范：

### 1. 必须内嵌空间元数据块
在 `<head>` 末尾加入如下 `<script type="application/json" id="muse-space-manifest">` 标签（必须是合法严格 JSON，不能含注释或尾逗号）：
{{
  "schema_version": "{SPACE_PACKAGE_SCHEMA_VERSION}",
  "name": "简短中文空间名（2-14字）",
  "slug": "ascii-kebab-case-slug",
  "icon": "Sparkles | BookOpen | FlaskConical | Target | Briefcase | Calendar | Heart | Code2 选其一",
  "description": "一句话说明空间用途",
  "key_facts": ["核心约束或预设规则1", "核心约束或预设规则2"],
  "checklist": ["初始待办1", "初始待办2", "初始待办3"],
  "memory_md": "# 空间名\\n\\n用 Markdown 简要写明背景与使用约定",
  "artifacts": [
    {{ "title": "可选配套参考文档标题", "summary": "一句话摘要", "content": "完整 Markdown 正文" }}
  ],
  "reminders": []
}}

### 2. 视觉与排版规范（极简暖纸编辑部风）
- 配色固定：页面底色 `#faf9f5`、卡片背景 `#f5f4ed`、主文字 `#141413`、次级文字 `#5e5d59`、弱提示 `#87867f`、分割细线 `#dedcd1`。
- 禁止炫酷渐变、霓虹色、大投影；依靠留白、1px 细线与清晰层级排版；支持手机端与桌面端自适应。
- 所有交互与文本使用简体中文。

### 3. 数据联动与状态持久化规范
- 页面运行在 `<iframe sandbox="allow-scripts">` 中，且需要同时支持在电脑浏览器直接双击预览：
  - 读取上下文时兼容：`const SDATA = window.__MUSE_SPACE_DATA__ || {{}};`
  - 优先从 `SDATA.app_state` 恢复状态（若为空对象 `{{}}` 则跳过并回退 `try {{ localStorage }} catch(e) {{}}`）。
  - 保存状态时做判空调用：
    `if (window.MuseSpace && typeof window.MuseSpace.saveAppState === 'function') {{ window.MuseSpace.saveAppState(stateSnapshot); }}`
    同时 `try {{ localStorage.setItem(KEY, JSON.stringify(stateSnapshot)); }} catch(e) {{}}`。
  - 如页面提供待办勾选/添加或文档打开按钮，分别判空调用 `window.MuseSpace.toggleChecklist(id)`、`window.MuseSpace.addChecklist(text)`、`window.MuseSpace.openArtifact(id)`。
- 禁止使用 `alert()` / `confirm()` / `prompt()`（请用页内轻提示或二次点击确认）。

### 4. 我的需求
{req}
"""


def _unwrap_fenced_payload(raw_text: str) -> str:
    """Handle raw chat replies from Doubao/DeepSeek/Kimi wrapped in markdown code fences."""
    stripped = raw_text.strip()
    if not stripped:
        return ""
    if stripped.startswith("{") or stripped.startswith("<!DOCTYPE") or stripped.startswith("<html"):
        return stripped

    best_html = ""
    best_json = ""
    for lang, body in _CODE_FENCE_RE.findall(stripped):
        lang_l = lang.strip().lower()
        code = body.strip()
        if not code:
            continue
        if lang_l in {"html", "htm"} or "<html" in code.lower() or "<!doctype" in code.lower():
            if len(code) > len(best_html):
                best_html = code
        elif lang_l == "json" or (code.startswith("{") and code.endswith("}")):
            if len(code) > len(best_json):
                best_json = code

    if best_html:
        return best_html
    if best_json:
        return best_json

    # Fallback: extract from first <!DOCTYPE or <html to last </html>
    lower = stripped.lower()
    html_start = lower.find("<!doctype")
    if html_start < 0:
        html_start = lower.find("<html")
    if html_start >= 0:
        html_end = lower.rfind("</html>")
        if html_end > html_start:
            return stripped[html_start : html_end + len("</html>")].strip()
        return stripped[html_start:].strip()

    return stripped


def _normalize_checklist(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items[:50]:
        if isinstance(item, str) and item.strip():
            out.append({"id": new_id("chk"), "text": item.strip()[:240], "done": False})
        elif isinstance(item, dict):
            text = str(item.get("text") or item.get("title") or "").strip()
            if not text:
                continue
            cid = str(item.get("id") or "").strip() or new_id("chk")
            out.append({"id": cid[:40], "text": text[:240], "done": bool(item.get("done"))})
    return out


def _normalize_key_facts(raw_items: Any) -> list[str]:
    if not isinstance(raw_items, list):
        return []
    return [str(x).strip()[:240] for x in raw_items[:20] if str(x).strip()]


def _normalize_artifacts(raw_items: Any) -> list[dict[str, str]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw_items[:20]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        content = str(item.get("content") or item.get("content_md") or "").strip()
        if not title or not content:
            continue
        summary = str(item.get("summary") or "").strip()[:200]
        out.append({"title": title, "summary": summary, "content": content})
    return out


def _normalize_reminders(raw_items: Any, warnings: list[str]) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_items[:20]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:120]
        trigger_raw = str(item.get("trigger_at") or "").strip()
        if not title or not trigger_raw:
            continue
        try:
            parsed_dt = config.parse_cst_iso(trigger_raw)
        except Exception:
            warnings.append(f"已跳过无法解析时间的提醒「{title}」({trigger_raw})")
            continue
        kind = "cron" if str(item.get("kind") or "").strip().lower() == "cron" else "once"
        cron_expr = str(item.get("cron_expr") or "").strip() or None
        if kind == "cron" and not cron_expr:
            kind = "once"
        out.append(
            {
                "title": title,
                "detail": str(item.get("detail") or "").strip()[:500],
                "trigger_at": parsed_dt.isoformat(timespec="seconds"),
                "kind": kind,
                "cron_expr": cron_expr,
            }
        )
    return out


def _infer_name_from_html_or_filename(html: str, filename: str | None) -> str:
    m = _TITLE_RE.search(html)
    if m:
        title = re.sub(r"\s+", " ", m.group(1)).strip()
        if title:
            return title[:40]
    if filename:
        stem = Path(filename).stem
        stem = re.sub(r"\.muse-space$", "", stem, flags=re.IGNORECASE).strip("_- ")
        if stem:
            return stem[:40]
    return "导入的外部空间"


def parse_space_package(
    raw_content: str,
    *,
    filename: str | None = None,
    override_name: str | None = None,
) -> dict[str, Any]:
    """Parse an HTML (with or without embedded manifest) or JSON space package."""
    if not raw_content or not raw_content.strip():
        raise ValueError("导入内容不能为空")
    if len(raw_content.encode("utf-8")) > _MAX_PACKAGE_BYTES:
        raise ValueError("导入包体积超过 1.5MB 上限")

    cleaned = _unwrap_fenced_payload(raw_content)
    warnings: list[str] = []
    manifest: dict[str, Any] = {}
    app_html = ""
    imported_format = "html_plain"

    # Case 1: Pure JSON package
    if cleaned.startswith("{"):
        try:
            parsed_json = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 空间包解析失败：{exc.msg}（第 {exc.lineno} 行）") from exc
        if not isinstance(parsed_json, dict):
            raise ValueError("JSON 空间包顶层必须是对象")
        manifest = parsed_json
        app_html = str(parsed_json.get("app_html") or parsed_json.get("html") or "").strip()
        imported_format = "json_package"
    else:
        # Case 2: HTML document (optionally with embedded <script id="muse-space-manifest">)
        if "<" not in cleaned or ">" not in cleaned:
            raise ValueError("未检测到有效的 HTML 代码或 JSON 空间包")
        app_html = cleaned
        m = _MANIFEST_SCRIPT_RE.search(cleaned)
        if m:
            raw_manifest = m.group(1).strip()
            try:
                parsed_manifest = json.loads(raw_manifest)
                if isinstance(parsed_manifest, dict):
                    manifest = parsed_manifest
                    imported_format = "html_manifest"
                else:
                    warnings.append("内嵌 muse-space-manifest 不是 JSON 对象，已按纯 HTML 导入")
            except json.JSONDecodeError as exc:
                warnings.append(f"内嵌 muse-space-manifest JSON 语法有误（{exc.msg}），已按纯 HTML 导入")

    if app_html and len(app_html.encode("utf-8")) > _MAX_APP_HTML_BYTES:
        raise ValueError("空间微应用 app.html 体积超过 1MB 上限")

    name = (
        (override_name or "").strip()
        or str(manifest.get("name") or "").strip()
        or _infer_name_from_html_or_filename(app_html, filename)
    )[:40]
    slug_hint = str(manifest.get("slug") or manifest.get("slug_en") or name).strip()
    icon = str(manifest.get("icon") or "Sparkles").strip()
    if icon not in ALLOWED_ICONS:
        icon = "Sparkles"
    description = str(manifest.get("description") or "").strip()[:200]
    if not description:
        description = f"通过外部 AI 零 API 导入的专属空间「{name}」"

    board_raw = manifest.get("board") if isinstance(manifest.get("board"), dict) else {}
    checklist = _normalize_checklist(manifest.get("checklist") if "checklist" in manifest else board_raw.get("checklist"))
    key_facts = _normalize_key_facts(manifest.get("key_facts") if "key_facts" in manifest else board_raw.get("key_facts"))
    raw_app_state = manifest.get("app_state") if isinstance(manifest.get("app_state"), dict) else board_raw.get("app_state")
    app_state = dict(raw_app_state) if isinstance(raw_app_state, dict) else {}

    memory_md = str(manifest.get("memory_md") or "").strip()
    if not memory_md:
        memory_md = f"# {name}\n\n{description}\n"
        if key_facts:
            memory_md += "\n## 关键约定\n" + "\n".join(f"- {f}" for f in key_facts) + "\n"

    artifacts = _normalize_artifacts(manifest.get("artifacts"))
    reminders = _normalize_reminders(manifest.get("reminders"), warnings)

    return {
        "imported_format": imported_format,
        "name": name,
        "slug_hint": _slugify(slug_hint),
        "icon": icon,
        "description": description,
        "checklist": checklist,
        "key_facts": key_facts,
        "app_state": app_state,
        "memory_md": memory_md,
        "artifacts": artifacts,
        "reminders": reminders,
        "app_html": app_html,
        "warnings": warnings,
    }


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def import_space_package(
    *,
    raw_content: str,
    filename: str | None = None,
    override_name: str | None = None,
    target_space_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Create a new Space (or update an existing Space) from a parsed external AI package."""
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        return _import_space_package_scoped(
            raw_content=raw_content,
            filename=filename,
            override_name=override_name,
            target_space_id=target_space_id,
            uid=uid,
        )


def _import_space_package_scoped(
    *,
    raw_content: str,
    filename: str | None,
    override_name: str | None,
    target_space_id: str | None,
    uid: str,
) -> dict[str, Any]:
    paths = config.ensure_user_dirs(uid)
    pkg = parse_space_package(raw_content, filename=filename, override_name=override_name)
    now = config.now_cst_iso()
    mode = "updated" if target_space_id else "created"

    with get_conn() as conn:
        if target_space_id:
            existing = conn.execute(
                "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
                (target_space_id, uid),
            ).fetchone()
            if not existing:
                raise FileNotFoundError(f"目标空间不存在: {target_space_id}")
            cur = dict(existing)
            space_id = target_space_id
            slug = cur["slug"]
            cur_board = json.loads(cur.get("board_json") or "{}")
            if not isinstance(cur_board, dict):
                cur_board = {}
            merged_board = dict(cur_board)
            if pkg["checklist"]:
                merged_board["checklist"] = pkg["checklist"]
            if pkg["key_facts"]:
                merged_board["key_facts"] = pkg["key_facts"]
            if pkg["app_state"]:
                old_state = merged_board.get("app_state") if isinstance(merged_board.get("app_state"), dict) else {}
                merged_board["app_state"] = {**old_state, **pkg["app_state"]}
            final_name = (override_name or "").strip() or (
                pkg["name"] if pkg["imported_format"] != "html_plain" else cur["name"]
            )
            final_desc = pkg["description"] if pkg["imported_format"] != "html_plain" else cur["description"]
            conn.execute(
                """
                UPDATE spaces
                SET name = ?, description = ?, icon = ?, board_json = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    final_name[:40],
                    final_desc[:200],
                    pkg["icon"] if pkg["imported_format"] != "html_plain" else cur["icon"],
                    json.dumps(merged_board, ensure_ascii=False),
                    now,
                    space_id,
                    uid,
                ),
            )
            if pkg["imported_format"] != "html_plain":
                mem_path = get_space_memory_path(slug, user_id=uid)
                mem_path.parent.mkdir(parents=True, exist_ok=True)
                mem_path.write_text(pkg["memory_md"], encoding="utf-8")
        else:
            space_id = new_id("spc")
            slug = _ensure_unique_slug(conn, pkg["slug_hint"], user_id=uid)
            spaces_root = paths["spaces_files_dir"].resolve()
            space_dir = (spaces_root / slug).resolve()
            space_dir.relative_to(spaces_root)
            (space_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            (space_dir / "memory.md").write_text(pkg["memory_md"], encoding="utf-8")
            board: dict[str, Any] = {
                "checklist": pkg["checklist"],
                "key_facts": pkg["key_facts"],
            }
            if pkg["app_state"]:
                board["app_state"] = pkg["app_state"]
            conn.execute(
                """
                INSERT INTO spaces (id, user_id, slug, name, icon, description, board_json, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    space_id,
                    uid,
                    slug,
                    pkg["name"],
                    pkg["icon"],
                    pkg["description"],
                    json.dumps(board, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    created_artifacts = 0
    for art in pkg["artifacts"]:
        create_markdown_artifact(
            title=art["title"],
            content_md=art["content"],
            summary=art["summary"],
            space_id=space_id,
            source_type="user_upload",
            user_id=uid,
        )
        created_artifacts += 1

    created_reminders = 0
    if pkg["reminders"]:
        with get_conn() as conn:
            for rem in pkg["reminders"]:
                conn.execute(
                    """
                    INSERT INTO reminders
                    (id, user_id, space_id, title, detail, kind, trigger_at, cron_expr, channels_json, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, '["feishu", "web"]', 'pending', ?)
                    """,
                    (
                        new_id("rem"),
                        uid,
                        space_id,
                        rem["title"],
                        rem["detail"],
                        rem["kind"],
                        rem["trigger_at"],
                        rem["cron_expr"],
                        now,
                    ),
                )
                created_reminders += 1

    # Persist app.html (or auto-generate default editorial micro-app for JSON packages without app_html)
    app_html = pkg["app_html"]
    if not app_html and mode == "created":
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            arts = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM artifacts WHERE space_id = ? AND user_id = ?",
                    (space_id, uid),
                ).fetchall()
            ]
            rems = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM reminders WHERE space_id = ? AND user_id = ?",
                    (space_id, uid),
                ).fetchall()
            ]
        app_html = build_default_space_app_html(dict(row), artifacts=arts, reminders=rems)

    has_app = False
    if app_html:
        res_app = save_space_app(space_id, app_html, user_id=uid)
        has_app = bool(res_app.get("has_app"))
    else:
        has_app = bool(get_space_app(space_id, user_id=uid).get("has_app"))

    # Add a clean system welcome note inside newly created space thread
    if mode == "created":
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, user_id, space_id, role, content, attachments_json, created_at)
                VALUES (?, ?, ?, 'system_card', ?, '[]', ?)
                """,
                (
                    new_id("msg"),
                    uid,
                    space_id,
                    f"已通过零 API 空间包导入【{pkg['name']}】（{created_artifacts} 份文档 · {created_reminders} 条提醒）。",
                    now,
                ),
            )

    return {
        "space_id": space_id,
        "mode": mode,
        "imported_format": pkg["imported_format"],
        "created_artifacts": created_artifacts,
        "created_reminders": created_reminders,
        "has_app": has_app,
        "warnings": pkg["warnings"],
    }


def _inject_manifest_into_html(html: str, manifest: dict[str, Any]) -> str:
    safe_json = (
        json.dumps(manifest, ensure_ascii=False, indent=2)
        .replace("</script", "<\\/script")
        .replace("<!--", "<\\!--")
    )
    script_block = f'<script type="application/json" id="muse-space-manifest">\n{safe_json}\n</script>'
    if _MANIFEST_SCRIPT_RE.search(html):
        return _MANIFEST_SCRIPT_RE.sub(lambda _m: script_block, html, count=1)
    head_close = re.search(r"</head>", html, flags=re.IGNORECASE)
    if head_close:
        return html[: head_close.start()] + script_block + "\n" + html[head_close.start() :]
    return script_block + "\n" + html


def export_space_package(
    space_id: str,
    fmt: str = "html",
    user_id: str | None = None,
) -> tuple[str, str, str]:
    """Export an existing Space as a portable HTML (with embedded manifest) or JSON package.

    Returns (filename, media_type, content_text).
    """
    uid = _resolve_uid(user_id)
    norm_fmt = (fmt or "html").strip().lower()
    if norm_fmt not in {"html", "json"}:
        raise ValueError("format 仅支持 html 或 json")

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()
        if not row:
            raise FileNotFoundError(f"空间不存在: {space_id}")
        space = dict(row)
        art_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM artifacts WHERE space_id = ? AND user_id = ? ORDER BY updated_at DESC",
                (space_id, uid),
            ).fetchall()
        ]
        rem_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM reminders WHERE space_id = ? AND user_id = ? AND status = 'pending' ORDER BY trigger_at ASC",
                (space_id, uid),
            ).fetchall()
        ]

    board = json.loads(space.get("board_json") or "{}")
    if not isinstance(board, dict):
        board = {}
    mem_path = get_space_memory_path(space["slug"], user_id=uid)
    memory_md = mem_path.read_text(encoding="utf-8") if mem_path.exists() else ""

    exported_artifacts: list[dict[str, str]] = []
    for a in art_rows:
        try:
            abs_p = resolve_safe_path(a["rel_path"], user_id=uid)
            if abs_p.exists() and str(a.get("mime_type") or "").startswith("text/"):
                content_text = abs_p.read_text(encoding="utf-8", errors="replace")
                exported_artifacts.append(
                    {
                        "title": a["title"],
                        "summary": a.get("summary") or "",
                        "content": content_text,
                    }
                )
        except Exception:
            continue

    exported_reminders = [
        {
            "title": r["title"],
            "detail": r.get("detail") or "",
            "trigger_at": r["trigger_at"],
            "kind": r.get("kind") or "once",
            **({"cron_expr": r["cron_expr"]} if r.get("cron_expr") else {}),
        }
        for r in rem_rows
    ]

    app_info = get_space_app(space_id, user_id=uid)
    app_html = app_info.get("html") or ""
    if not app_html.strip():
        app_html = build_default_space_app_html(space, artifacts=art_rows, reminders=rem_rows)

    manifest: dict[str, Any] = {
        "schema_version": SPACE_PACKAGE_SCHEMA_VERSION,
        "name": space["name"],
        "slug": space["slug"],
        "icon": space.get("icon") or "Sparkles",
        "description": space.get("description") or "",
        "key_facts": board.get("key_facts") or [],
        "checklist": board.get("checklist") or [],
        "app_state": board.get("app_state") or {},
        "memory_md": memory_md,
        "artifacts": exported_artifacts,
        "reminders": exported_reminders,
    }

    slug = space["slug"]
    if norm_fmt == "json":
        full_pkg = {**manifest, "app_html": app_html}
        return (
            f"{slug}.muse-space.json",
            "application/json; charset=utf-8",
            json.dumps(full_pkg, ensure_ascii=False, indent=2) + "\n",
        )

    portable_html = _inject_manifest_into_html(app_html, manifest)
    return (
        f"{slug}.muse-space.html",
        "text/html; charset=utf-8",
        portable_html,
    )
