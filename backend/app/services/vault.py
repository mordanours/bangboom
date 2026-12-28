from __future__ import annotations

from typing import Any

from app import config
from app.db.database import get_conn, new_id
from app.services.security import decrypt_secret, encrypt_secret, mask_secret


def _serialize_masked(row: dict[str, Any]) -> dict[str, Any]:
    username_plain = decrypt_secret(row.get("username_enc", ""))
    secret_plain = decrypt_secret(row.get("secret_enc", ""))
    return {
        "id": row["id"],
        "label": row["label"],
        "domain": row.get("domain", ""),
        "username_masked": mask_secret(username_plain),
        "has_secret": bool(secret_plain),
        "secret_masked": mask_secret(secret_plain),
        "notes": row.get("notes", ""),
        "space_id": row.get("space_id"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def list_vault_credentials_masked(
    space_id: str | None = None,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """List current user's credential vault entries with username and secret strictly masked."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if space_id is not None:
            rows = conn.execute(
                """
                SELECT * FROM credential_vault
                WHERE user_id = ? AND space_id = ?
                ORDER BY updated_at DESC, created_at DESC
                """,
                (uid, space_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM credential_vault
                WHERE user_id = ?
                ORDER BY updated_at DESC, created_at DESC
                """,
                (uid,),
            ).fetchall()
    return [_serialize_masked(dict(r)) for r in rows]


def get_vault_credential_masked(
    cred_id: str,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Return a single masked credential entry owned by current user, or None if not found."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        ).fetchone()
    return _serialize_masked(dict(row)) if row else None


def create_vault_credential(
    *,
    label: str,
    domain: str = "",
    username: str = "",
    secret: str = "",
    notes: str = "",
    space_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Encrypt and store a new credential entry, returning only masked fields."""
    uid = _resolve_uid(user_id)
    clean_label = (label or "").strip()
    if not clean_label:
        raise ValueError("凭据名称（label）不能为空")

    target_space = (space_id or "").strip() or None
    if target_space == "main":
        target_space = None

    now = config.now_cst_iso()
    cred_id = new_id("cred")
    clean_username = (username or "").strip()
    username_enc = encrypt_secret(clean_username) if clean_username else ""
    secret_enc = encrypt_secret(secret) if secret else ""

    with get_conn() as conn:
        if target_space is not None:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (target_space, uid),
            ).fetchone()
            if not exists:
                raise LookupError(f"目标空间不存在: {target_space}")

        conn.execute(
            """
            INSERT INTO credential_vault
            (id, user_id, label, domain, username_enc, secret_enc, notes, space_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cred_id,
                uid,
                clean_label,
                (domain or "").strip(),
                username_enc,
                secret_enc,
                (notes or "").strip(),
                target_space,
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        ).fetchone()
    return _serialize_masked(dict(row))


def delete_vault_credential(
    cred_id: str,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Delete a credential entry owned by current user, returning None if it does not exist."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        ).fetchone()
        if not existing:
            return None
        conn.execute(
            "DELETE FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        )
    return {"ok": True, "deleted_id": cred_id}


def get_vault_credential_plain(
    cred_id: str,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Decrypt and return plaintext credential fields ONLY for Sentinel-approved execution."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        ).fetchone()
    if not row:
        return None
    data = dict(row)
    return {
        "id": data["id"],
        "label": data["label"],
        "domain": data.get("domain", ""),
        "username": decrypt_secret(data.get("username_enc", "")),
        "secret": decrypt_secret(data.get("secret_enc", "")),
        "notes": data.get("notes", ""),
        "space_id": data.get("space_id"),
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }
