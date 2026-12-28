from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app import config

logger = logging.getLogger(__name__)

_DOMAIN_VALID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


def get_skills_dir() -> Path:
    """Resolve shared built-in read-only site skills directory (overrideable via SITE_SKILLS_DIR env var)."""
    raw = os.getenv("SITE_SKILLS_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return (config.PROJECT_ROOT / "data" / "skills").resolve()


def get_user_skills_dir(user_id: str | None = None) -> Path | None:
    """Resolve a non-admin user's isolated custom skills directory under get_user_paths(uid)."""
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    if uid == config.DEFAULT_ADMIN_USER_ID:
        return None
    user_dir = (config.get_user_paths(uid)["data_dir"] / "skills").resolve()
    shared_dir = get_skills_dir()
    if user_dir == shared_dir:
        return None
    return user_dir


def _unquote_scalar(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        return text[1:-1].strip()
    return text


def _split_inline_list(raw: str) -> list[str]:
    inner = raw.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        raise ValueError("invalid inline list syntax")
    body = inner[1:-1].strip()
    if not body:
        return []
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in body:
        if quote:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        else:
            if ch in {"'", '"'}:
                quote = ch
            elif ch == ",":
                items.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
    if quote is not None:
        raise ValueError("unclosed quote in inline list")
    items.append("".join(buf).strip())
    return [item for item in items if item]


def _normalize_domain_entry(raw: str) -> str:
    cleaned = _unquote_scalar(raw).strip().lower()
    if "://" in cleaned:
        raise ValueError(f"domain must not include URL scheme: {raw!r}")
    if cleaned.startswith("*."):
        cleaned = cleaned[2:]
    elif cleaned.startswith("."):
        cleaned = cleaned[1:]
    cleaned = cleaned.rstrip(".")
    if not cleaned or not _DOMAIN_VALID_RE.match(cleaned):
        raise ValueError(f"invalid domain entry: {raw!r}")
    return cleaned


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    normalized = text.lstrip("\ufeff")
    lines = normalized.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("missing opening '---' YAML frontmatter delimiter")

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() in {"---", "..."}:
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("missing closing '---' YAML frontmatter delimiter")

    fm_lines = lines[1:end_idx]
    body = "\n".join(lines[end_idx + 1 :]).strip()

    data: dict[str, Any] = {}
    current_list_key: str | None = None
    for raw_line in fm_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- "):
            if current_list_key is None:
                raise ValueError(f"list item without key: {raw_line!r}")
            item_val = _unquote_scalar(stripped[2:])
            data[current_list_key].append(item_val)
            continue
        if ":" not in raw_line:
            raise ValueError(f"malformed frontmatter line: {raw_line!r}")
        key, _, rest = raw_line.partition(":")
        key = key.strip()
        if not key or " " in key:
            raise ValueError(f"invalid frontmatter key: {key!r}")
        val = rest.strip()
        if not val:
            data[key] = []
            current_list_key = key
        elif val.startswith("["):
            data[key] = _split_inline_list(val)
            current_list_key = None
        else:
            data[key] = _unquote_scalar(val)
            current_list_key = None

    return data, body


def _parse_skill_file(path: Path) -> dict[str, Any]:
    raw_text = path.read_text(encoding="utf-8")
    fm, body = _parse_frontmatter(raw_text)

    raw_name = fm.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("frontmatter missing non-empty 'name'")
    name = raw_name.strip()

    raw_desc = fm.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        raise ValueError("frontmatter missing non-empty 'description'")
    description = raw_desc.strip()

    raw_domains = fm.get("domains")
    if not isinstance(raw_domains, list) or not raw_domains:
        raise ValueError("frontmatter 'domains' must be a non-empty list")

    domains: list[str] = []
    seen_domains: set[str] = set()
    for entry in raw_domains:
        if not isinstance(entry, str):
            raise ValueError(f"invalid domain value: {entry!r}")
        norm = _normalize_domain_entry(entry)
        if norm not in seen_domains:
            seen_domains.add(norm)
            domains.append(norm)

    return {
        "name": name,
        "domains": domains,
        "description": description,
        "body": body,
        "path": str(path),
    }


def _load_skills_from_dir(skills_dir: Path, seen_names: set[str]) -> list[dict[str, Any]]:
    if not skills_dir.exists() or not skills_dir.is_dir():
        return []
    base_dir = skills_dir.resolve()
    skills: list[dict[str, Any]] = []
    try:
        candidates = sorted(base_dir.glob("*.md"))
    except OSError as exc:
        logger.warning("Failed to list site skills directory %s: %s", base_dir, exc)
        return []

    for md_path in candidates:
        try:
            resolved = md_path.resolve()
        except OSError as exc:
            logger.warning("Skipping unresolvable site skill card %s: %s", md_path, exc)
            continue
        if not resolved.is_relative_to(base_dir):
            logger.warning("Blocked path traversal / symlink escape in site skill card %s", md_path)
            continue
        if not resolved.is_file():
            continue
        try:
            card = _parse_skill_file(resolved)
        except Exception as exc:
            logger.warning("Skipping invalid site skill card %s: %s", resolved, exc)
            continue
        if card["name"] in seen_names:
            logger.warning("Skipping duplicate site skill name '%s' in %s", card["name"], resolved)
            continue
        seen_names.add(card["name"])
        skills.append(card)
    return skills


def _load_all_skills(user_id: str | None = None) -> list[dict[str, Any]]:
    seen_names: set[str] = set()
    skills = _load_skills_from_dir(get_skills_dir(), seen_names)
    user_skills_dir = get_user_skills_dir(user_id)
    if user_skills_dir is not None:
        skills.extend(_load_skills_from_dir(user_skills_dir, seen_names))
    return skills


def _extract_hostname(url_or_domain: str) -> str:
    raw = str(url_or_domain or "").strip().lower()
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"https://{raw}"
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    return host


def _domain_matches(host: str, domain_suffix: str) -> bool:
    if not host or not domain_suffix:
        return False
    return host == domain_suffix or host.endswith(f".{domain_suffix}")


def list_skills(*, user_id: str | None = None) -> list[dict[str, Any]]:
    """Return metadata for all valid site skill cards visible to the user (without full markdown bodies)."""
    return [
        {
            "name": s["name"],
            "domains": list(s["domains"]),
            "description": s["description"],
        }
        for s in _load_all_skills(user_id=user_id)
    ]


def match_skills(url_or_domain: str, *, user_id: str | None = None) -> list[dict[str, Any]]:
    """Match site skill cards against a URL or hostname by domain suffix."""
    host = _extract_hostname(url_or_domain)
    if not host:
        return []
    matched: list[dict[str, Any]] = []
    for skill in _load_all_skills(user_id=user_id):
        if any(_domain_matches(host, dom) for dom in skill["domains"]):
            matched.append(
                {
                    "name": skill["name"],
                    "domains": list(skill["domains"]),
                    "description": skill["description"],
                }
            )
    return matched


def get_skill(name: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    """Return a single skill card including its markdown body, or None if not found."""
    target = str(name or "").strip()
    if not target:
        return None
    for skill in _load_all_skills(user_id=user_id):
        if skill["name"] == target:
            return {
                "name": skill["name"],
                "domains": list(skill["domains"]),
                "description": skill["description"],
                "body": skill["body"],
                "path": skill["path"],
            }
    return None
