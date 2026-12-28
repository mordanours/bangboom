from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app import config
from app.db.database import get_conn, new_id
from app.services.artifacts_store import move_artifact_to_space_tx
from app.services.llm_router import stream_turn
from app.services.space_app_store import build_default_space_app_html, save_space_app


def _slugify(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", (raw or "").strip().lower()).strip("-")
    if not cleaned:
        cleaned = f"space-{new_id('')[:6]}"
    return cleaned[:48].strip("-")


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _ensure_unique_slug(conn, base_slug: str, user_id: str | None = None) -> str:
    uid = _resolve_uid(user_id)
    slug = _slugify(base_slug)
    candidate = slug
    counter = 1
    while conn.execute(
        "SELECT 1 FROM spaces WHERE user_id = ? AND slug = ?",
        (uid, candidate),
    ).fetchone():
        candidate = f"{slug}-{counter}"
        counter += 1
    return candidate


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    candidate = fenced.group(1) if fenced else raw
    try:
        obj = json.loads(candidate)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                obj = json.loads(match.group(0))
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def _heuristic_plan(
    *,
    topic_hint: str,
    suggested_name: str | None,
    recent_messages: list[dict[str, Any]],
    main_artifacts: list[dict[str, Any]],
    main_reminders: list[dict[str, Any]],
) -> dict[str, Any]:
    tokens = [tok.lower() for tok in re.split(r"[\s,，。；;、/]+", topic_hint) if len(tok.strip()) >= 2]
    if not tokens:
        tokens = [topic_hint.strip().lower()]

    def _matches(text: str) -> bool:
        low = text.lower()
        return any(tok in low for tok in tokens)

    matched_arts = [a["id"] for a in main_artifacts if _matches(f"{a['title']} {a['summary']}")]
    matched_rems = [r["id"] for r in main_reminders if _matches(f"{r['title']} {r['detail']}")]
    matched_msgs = [m for m in recent_messages if _matches(m["content"])] or recent_messages[-5:]

    name = (suggested_name or topic_hint).strip()[:28] or "新专题空间"
    bullets = [
        f"- ({m['role']}) {m['content'].replace(chr(10), ' ')[:120]}"
        for m in matched_msgs[-6:]
    ]
    memory_md = (
        f"# {name}\n\n"
        f"> 创建时间：{config.now_cst_iso()}\n"
        f"> 派生主题：{topic_hint}\n\n"
        f"## 从主对话同步的背景要点\n"
        + ("\n".join(bullets) if bullets else "- 暂无历史讨论要点")
        + "\n"
    )
    return {
        "name": name,
        "slug_en": _slugify(name),
        "icon": "Sparkles",
        "description": f"围绕「{topic_hint[:80]}」派生的专属工作空间",
        "memory_md": memory_md,
        "checklist": [
            {"id": new_id("chk"), "text": f"梳理「{name}」的核心目标与待办", "done": False},
            {"id": new_id("chk"), "text": "补充参考资料或上传相关文档", "done": False},
            {"id": new_id("chk"), "text": "设定下一个关键复盘提醒时间", "done": False},
        ],
        "key_facts": [topic_hint[:140]],
        "matched_artifact_ids": matched_arts,
        "matched_reminder_ids": matched_rems,
        "synced_message_count": len(matched_msgs),
        "app_html": "",
    }


async def promote_from_main_thread(
    *,
    topic_hint: str,
    suggested_name: str | None = None,
    source_msg_id: str | None = None,
    provider_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        return await _promote_from_main_thread_scoped(
            topic_hint=topic_hint,
            suggested_name=suggested_name,
            source_msg_id=source_msg_id,
            provider_id=provider_id,
            transport=transport,
            uid=uid,
        )


async def _promote_from_main_thread_scoped(
    *,
    topic_hint: str,
    suggested_name: str | None,
    source_msg_id: str | None,
    provider_id: str | None,
    transport: httpx.AsyncBaseTransport | None,
    uid: str,
) -> dict[str, Any]:
    paths = config.ensure_user_dirs(uid)
    with get_conn() as conn:
        msg_rows = conn.execute(
            """
            SELECT id, role, content, created_at
            FROM messages
            WHERE space_id IS NULL AND user_id = ? AND role IN ('user', 'assistant')
            ORDER BY created_at DESC
            LIMIT 40
            """,
            (uid,),
        ).fetchall()
        art_rows = conn.execute(
            """
            SELECT id, title, summary, rel_path
            FROM artifacts
            WHERE space_id IS NULL AND user_id = ?
            ORDER BY updated_at DESC
            LIMIT 20
            """,
            (uid,),
        ).fetchall()
        rem_rows = conn.execute(
            """
            SELECT id, title, detail, trigger_at
            FROM reminders
            WHERE space_id IS NULL AND user_id = ? AND status = 'pending'
            ORDER BY trigger_at ASC
            LIMIT 20
            """,
            (uid,),
        ).fetchall()

    recent_messages = [dict(r) for r in reversed(msg_rows)]
    main_artifacts = [dict(r) for r in art_rows]
    main_reminders = [dict(r) for r in rem_rows]
    valid_art_ids = {a["id"] for a in main_artifacts}
    valid_rem_ids = {r["id"] for r in main_reminders}

    plan: dict[str, Any] | None = None
    msg_digest = "\n".join(
        f"[{m['role']}] {m['content'][:260]}" for m in recent_messages
    )
    art_digest = "\n".join(
        f"- id={a['id']} | title={a['title']} | summary={a['summary'][:100]}" for a in main_artifacts
    )
    rem_digest = "\n".join(
        f"- id={r['id']} | title={r['title']} | trigger={r['trigger_at']} | detail={r['detail'][:80]}"
        for r in main_reminders
    )

    llm_prompt = [
        {
            "role": "system",
            "content": (
                "你是 BangBoom 的空间派生引擎（Context Promoter）。"
                "请从用户主对话记录、主云盘文档、待触发提醒中，仅筛选与用户目标主题强相关的内容，"
                "并严格输出一个 JSON 对象（不要加额外说明）：\n"
                "{\n"
                '  "name": "简短中文空间名（2-12字）",\n'
                '  "slug_en": "ascii-kebab-case-slug",\n'
                '  "icon": "Sparkles | BookOpen | FlaskConical | Target | Briefcase | Calendar | Heart | Code2",\n'
                '  "description": "一句话说明该空间职责（注入主对话索引）",\n'
                '  "memory_md": "Markdown 格式的空间初始记忆（浓缩主对话中已确认的结论、需求、背景与链接）",\n'
                '  "checklist": ["下一步动作1", "下一步动作2", "下一步动作3"],\n'
                '  "key_facts": ["关键约束或结论1", "关键约束或结论2"],\n'
                '  "matched_artifact_ids": ["仅填下方候选列表中强相关的 artifact id"],\n'
                '  "matched_reminder_ids": ["仅填下方候选列表中强相关的 reminder id"],\n'
                '  "synced_message_count": 5,\n'
                '  "app_html": "可选：完整的单页交互式 HTML 微应用（#faf9f5 暖象牙纸面、#f5f4ed 燕麦卡、#141413 墨黑字、#dedcd1 细线风格，读取 window.__MUSE_SPACE_DATA__ 并调用 window.MuseSpace 联动）；留空则自动生成默认空间微应用"\n'
                "}"
            ),
        },
        {
            "role": "user",
            "content": (
                f"目标主题：{topic_hint}\n"
                f"用户建议空间名：{suggested_name or '（由你拟定）'}\n\n"
                f"## 主对话最近记录\n{msg_digest or '（空）'}\n\n"
                f"## 候选主云盘文档\n{art_digest or '（空）'}\n\n"
                f"## 候选待触发提醒\n{rem_digest or '（空）'}"
            ),
        },
    ]

    try:
        resp = await stream_turn(
            messages=llm_prompt,
            tier="strong",
            provider_id=provider_id,
            temperature=0.2,
            transport=transport,
        )
        parsed = _extract_json_object(resp.content)
        if parsed and parsed.get("name"):
            raw_checklist = parsed.get("checklist") or []
            checklist = []
            for item in raw_checklist[:8]:
                if isinstance(item, dict) and item.get("text"):
                    checklist.append({"id": new_id("chk"), "text": str(item["text"]), "done": bool(item.get("done"))})
                elif isinstance(item, str) and item.strip():
                    checklist.append({"id": new_id("chk"), "text": item.strip(), "done": False})
            plan = {
                "name": str(suggested_name or parsed["name"]).strip()[:40],
                "slug_en": _slugify(str(parsed.get("slug_en") or parsed["name"])),
                "icon": str(parsed.get("icon") or "Sparkles"),
                "description": str(parsed.get("description") or topic_hint)[:200],
                "memory_md": str(parsed.get("memory_md") or f"# {parsed['name']}\n\n{topic_hint}"),
                "checklist": checklist,
                "key_facts": [str(f) for f in (parsed.get("key_facts") or [])[:6] if str(f).strip()],
                "matched_artifact_ids": [aid for aid in (parsed.get("matched_artifact_ids") or []) if aid in valid_art_ids],
                "matched_reminder_ids": [rid for rid in (parsed.get("matched_reminder_ids") or []) if rid in valid_rem_ids],
                "synced_message_count": int(parsed.get("synced_message_count") or min(len(recent_messages), 8)),
                "app_html": str(parsed.get("app_html") or "").strip(),
            }
    except Exception:
        plan = None

    if plan is None:
        plan = _heuristic_plan(
            topic_hint=topic_hint,
            suggested_name=suggested_name,
            recent_messages=recent_messages,
            main_artifacts=main_artifacts,
            main_reminders=main_reminders,
        )

    now = config.now_cst_iso()
    space_id = new_id("spc")
    board = {
        "checklist": plan["checklist"],
        "key_facts": plan["key_facts"],
    }

    moved_artifacts: list[dict[str, Any]] = []
    moved_reminders: list[dict[str, Any]] = []

    with get_conn() as conn:
        slug = _ensure_unique_slug(conn, plan["slug_en"], user_id=uid)
        spaces_root = paths["spaces_files_dir"].resolve()
        space_dir = (spaces_root / slug).resolve()
        space_dir.relative_to(spaces_root)
        (space_dir / "artifacts").mkdir(parents=True, exist_ok=True)
        (space_dir / "memory.md").write_text(plan["memory_md"], encoding="utf-8")

        conn.execute(
            """
            INSERT INTO spaces
            (id, user_id, slug, name, icon, description, board_json, status, source_msg_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                space_id,
                uid,
                slug,
                plan["name"],
                plan["icon"],
                plan["description"],
                json.dumps(board, ensure_ascii=False),
                source_msg_id,
                now,
                now,
            ),
        )

        for art_id in plan["matched_artifact_ids"]:
            moved = move_artifact_to_space_tx(conn, art_id, space_id, user_id=uid)
            if moved:
                moved_artifacts.append(moved)

        for rem_id in plan["matched_reminder_ids"]:
            conn.execute(
                "UPDATE reminders SET space_id = ? WHERE id = ? AND user_id = ?",
                (space_id, rem_id, uid),
            )
            r = conn.execute(
                "SELECT * FROM reminders WHERE id = ? AND user_id = ?",
                (rem_id, uid),
            ).fetchone()
            if r:
                moved_reminders.append(dict(r))

        summary_card_payload = {
            "card_type": "space_created",
            "space_id": space_id,
            "slug": slug,
            "name": plan["name"],
            "icon": plan["icon"],
            "description": plan["description"],
            "synced_messages": plan["synced_message_count"],
            "synced_artifacts": len(moved_artifacts),
            "synced_reminders": len(moved_reminders),
        }

        conn.execute(
            """
            INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, NULL, 'system_card', ?, ?, ?)
            """,
            (
                new_id("msg"),
                uid,
                None,
                f"已从主对话派生专属空间【{plan['name']}】，同步了 {plan['synced_message_count']} 条讨论要点、{len(moved_artifacts)} 份文档、{len(moved_reminders)} 条提醒。",
                json.dumps([summary_card_payload], ensure_ascii=False),
                now,
            ),
        )

        conn.execute(
            """
            INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, NULL, 'system_card', ?, ?, ?)
            """,
            (
                new_id("msg"),
                uid,
                space_id,
                f"空间【{plan['name']}】已就绪，已自动同步主对话相关上下文、{len(moved_artifacts)} 份文档与 {len(moved_reminders)} 条提醒。",
                json.dumps([summary_card_payload], ensure_ascii=False),
                now,
            ),
        )

        space_row = conn.execute(
            "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()

    space_payload = {**dict(space_row), "board": board, "memory_md": plan["memory_md"]}
    custom_html = (plan.get("app_html") or "").strip()
    is_valid_html = (
        len(custom_html) >= 40
        and "<" in custom_html
        and ">" in custom_html
        and any(tag in custom_html.lower() for tag in ("<!doctype", "<html", "<body", "<div", "<main"))
    )
    initial_html = (
        custom_html
        if is_valid_html
        else build_default_space_app_html(space_payload, moved_artifacts, moved_reminders)
    )
    save_space_app(space_id, initial_html, user_id=uid)

    return {
        "space": space_payload,
        "synced_messages": plan["synced_message_count"],
        "synced_artifacts": moved_artifacts,
        "synced_reminders": moved_reminders,
        "card": summary_card_payload,
        "has_app": True,
    }
