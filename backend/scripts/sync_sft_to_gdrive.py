#!/usr/bin/env python3
"""Automatically pull/export Mini-Muse SFT JSONL datasets and sync to Google Drive for Colab.

Supports two data sources:
  1. --source api   : Pull deduplicated JSONL from a running Mini-Muse backend
                      (e.g. https://mordanours.site or http://127.0.0.1:8000).
  2. --source local : Export directly from local data/sft_logs/*.jsonl.

Supports three upload modes:
  1. --uploader gdrive : Uses `gdrive` CLI (works seamlessly inside Antigravity / /schedule).
  2. --uploader rclone : Uses `rclone copyto` (works on any Windows/Linux shell or cron).
  3. --skip-upload     : Only export/save locally (e.g. into Google Drive for Desktop folder).

Examples:
    # Pull from cloud server and sync both OpenAI + ShareGPT datasets into Drive folder MiniMuse-SFT
    python backend/scripts/sync_sft_to_gdrive.py --source api --server-url https://mordanours.site --password <ADMIN_PW>

    # Export from local data/sft_logs and sync to Google Drive
    python backend/scripts/sync_sft_to_gdrive.py --source local --formats openai sharegpt

    # Dry run (export locally without touching Google Drive)
    python backend/scripts/sync_sft_to_gdrive.py --source local --skip-upload
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import config  # noqa: E402
from app.services.sft_logger import export_sft_records, get_sft_logs_dir  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _count_nonempty_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())


def _run_gdrive(args: list[str], *, retries: int = 3) -> str:
    """Run bare `gdrive` CLI with gentle retry on transient Drive rate limits."""
    cmd = ["gdrive", *args]
    last_err = ""
    for attempt in range(1, retries + 1):
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode == 0:
            return proc.stdout.strip()
        last_err = (proc.stderr or proc.stdout or "").strip()
        if "rateLimitExceeded" in last_err or "429" in last_err or "Quota exceeded" in last_err:
            if attempt < retries:
                time.sleep(2.5 * attempt)
                continue
        raise RuntimeError(f"gdrive 命令失败 ({' '.join(cmd)}): {last_err}")
    raise RuntimeError(f"gdrive 达到最大重试次数 ({' '.join(cmd)}): {last_err}")


def _extract_id(raw_json_or_text: str) -> str | None:
    text = raw_json_or_text.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and parsed.get("id"):
            return str(parsed["id"])
        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) and parsed[0].get("id"):
            return str(parsed[0]["id"])
    except json.JSONDecodeError:
        pass
    return None


def _ensure_gdrive_folder(folder_name: str, folder_id: str | None = None) -> str:
    if folder_id:
        return folder_id.strip()
    raw = _run_gdrive(["readonly", "search", "--name-exact", folder_name, "--json"])
    try:
        items = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        items = []
    for item in items:
        if (
            isinstance(item, dict)
            and item.get("name") == folder_name
            and item.get("mimeType") == "application/vnd.google-apps.folder"
            and not item.get("trashed")
        ):
            return str(item["id"])
    created_raw = _run_gdrive(["mutate", "mkdir", folder_name, "--json"])
    new_fid = _extract_id(created_raw)
    if not new_fid:
        raise RuntimeError(f"创建 Google Drive 目录 {folder_name} 失败，返回: {created_raw}")
    return new_fid


def _find_file_in_gdrive_folder(folder_id: str, filename: str) -> str | None:
    raw = _run_gdrive(
        ["readonly", "search", "--parent-id", folder_id, "--name-exact", filename, "--json"]
    )
    try:
        items = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        items = []
    for item in items:
        if isinstance(item, dict) and item.get("name") == filename and not item.get("trashed"):
            return str(item["id"])
    return None


def _upload_via_gdrive(local_file: Path, folder_id: str, mime_type: str) -> tuple[str, str]:
    existing_id = _find_file_in_gdrive_folder(folder_id, local_file.name)
    if existing_id:
        _run_gdrive(["mutate", "update", existing_id, str(local_file), "--mime-type", mime_type, "--json"])
        return "updated", existing_id
    out = _run_gdrive(
        [
            "mutate",
            "upload",
            str(local_file),
            "--parent",
            folder_id,
            "--mime-type",
            mime_type,
            "--json",
        ]
    )
    fid = _extract_id(out) or ""
    return "uploaded", fid


def _upload_via_rclone(local_file: Path, rclone_remote: str, folder_name: str) -> tuple[str, str]:
    remote = rclone_remote.rstrip(":")
    dest = f"{remote}:{folder_name.strip('/')}/{local_file.name}"
    proc = subprocess.run(
        ["rclone", "copyto", str(local_file), dest],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"rclone 同步失败 ({dest}): {(proc.stderr or proc.stdout).strip()}")
    return "rclone_synced", dest


def _fetch_from_api(
    *,
    server_url: str,
    token: str | None,
    password: str | None,
    fmt: str,
    only_succeeded: bool,
    only_with_tools: bool,
    include_reasoning: bool,
) -> str:
    base = server_url.strip().rstrip("/")
    with httpx.Client(timeout=120.0) as client:
        auth_token = (token or "").strip()
        if not auth_token:
            if not password:
                raise ValueError("使用 --source api 时请提供 --token / MUSE_SYNC_TOKEN 或 --password / MUSE_SYNC_PASSWORD")
            login_resp = client.post(f"{base}/api/auth/login", json={"password": password})
            if login_resp.status_code != 200:
                raise RuntimeError(f"登录 Mini-Muse 失败 (HTTP {login_resp.status_code}): {login_resp.text[:300]}")
            auth_token = str(login_resp.json().get("access_token") or "")

        params = {
            "format": fmt,
            "only_succeeded": str(only_succeeded).lower(),
            "only_with_tools": str(only_with_tools).lower(),
            "include_reasoning": str(include_reasoning).lower(),
        }
        exp_resp = client.get(
            f"{base}/api/settings/sft-export",
            params=params,
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        if exp_resp.status_code != 200:
            raise RuntimeError(f"拉取 SFT 导出失败 (HTTP {exp_resp.status_code}): {exp_resp.text[:300]}")
        return exp_resp.text


def _export_from_local(
    *,
    logs_dir: Path,
    fmt: str,
    only_succeeded: bool,
    only_with_tools: bool,
    include_reasoning: bool,
    exclude_models: set[str] | None,
) -> str:
    rows = export_sft_records(
        logs_dir=logs_dir,
        fmt=fmt,
        only_succeeded=only_succeeded,
        only_with_tools=only_with_tools,
        include_reasoning=include_reasoning,
        exclude_models=exclude_models,
        dedup=True,
    )
    if not rows:
        return ""
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"


def _load_sync_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="自动拉取/导出 Mini-Muse SFT 数据集并增量同步至 Google Drive（供 Colab 训练直接读取）"
    )
    parser.add_argument(
        "--source",
        choices=("api", "local"),
        default="api" if os.getenv("MUSE_SYNC_SERVER_URL") else "local",
        help="数据来源：api（从线上/本地 Mini-Muse API 拉取）或 local（直接读取本地 data/sft_logs）",
    )
    parser.add_argument(
        "--server-url",
        default=os.getenv("MUSE_SYNC_SERVER_URL", config.APP_PUBLIC_URL),
        help="Mini-Muse 服务地址（默认读取 MUSE_SYNC_SERVER_URL 或 APP_PUBLIC_URL）",
    )
    parser.add_argument("--token", default=os.getenv("MUSE_SYNC_TOKEN", ""), help="可选 JWT Token")
    parser.add_argument(
        "--password",
        default=os.getenv("MUSE_SYNC_PASSWORD", ""),
        help="管理员口令（未提供 --token 时用于登录换取临时 JWT）",
    )
    parser.add_argument("--logs-dir", type=Path, default=None, help="本地 sft_logs 目录（--source local）")
    parser.add_argument(
        "--formats",
        nargs="+",
        choices=("openai", "sharegpt"),
        default=["openai", "sharegpt"],
        help="同步导出的格式列表（默认同时导出 openai 与 sharegpt）",
    )
    parser.add_argument("--include-failed", action="store_true", help="包含失败/待审批轨迹")
    parser.add_argument("--only-with-tools", action="store_true", help="仅导出含工具调用的轨迹")
    parser.add_argument("--include-reasoning", action="store_true", help="保留思考过程")
    parser.add_argument(
        "--exclude-model",
        action="append",
        default=[],
        help="仅 --source local 生效：排除指定弱模型（可多次传入）",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=config.DATA_DIR / "sft_exports",
        help="本地导出缓存目录（默认 data/sft_exports）",
    )
    parser.add_argument(
        "--uploader",
        choices=("gdrive", "rclone"),
        default="gdrive",
        help="云盘上传后端：gdrive（Antigravity 内置已授权 CLI）或 rclone（独立本机定时任务）",
    )
    parser.add_argument(
        "--drive-folder",
        default=os.getenv("MUSE_GDRIVE_FOLDER", "MiniMuse-SFT"),
        help="Google Drive 目标目录名（默认 MiniMuse-SFT）",
    )
    parser.add_argument(
        "--drive-folder-id",
        default=os.getenv("MUSE_GDRIVE_FOLDER_ID", ""),
        help="可选：直接指定 Google Drive 文件夹 ID 以省去目录查询",
    )
    parser.add_argument(
        "--rclone-remote",
        default=os.getenv("MUSE_RCLONE_REMOTE", "gdrive"),
        help="使用 --uploader rclone 时的远端名称（默认 gdrive）",
    )
    parser.add_argument("--upload-empty", action="store_true", help="即使 0 条记录也强制上传（默认跳过以免覆盖已有数据集）")
    parser.add_argument("--force", action="store_true", help="忽略哈希去重状态，强制重新上传")
    parser.add_argument("--skip-upload", action="store_true", help="仅导出到本地目录，不上传云盘")

    args = parser.parse_args()
    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    state_path = out_dir / ".sync_state.json"
    sync_state = _load_sync_state(state_path)
    hashes: dict[str, str] = dict(sync_state.get("hashes") or {})

    logs_dir = args.logs_dir.resolve() if args.logs_dir else get_sft_logs_dir()
    exclude_models = set(args.exclude_model) if args.exclude_model else None

    if not args.skip_upload:
        if args.uploader == "gdrive" and not shutil.which("gdrive"):
            print("错误：当前终端 PATH 中未找到 `gdrive` CLI。请在 Antigravity 环境运行，或改用 --uploader rclone / --skip-upload。", file=sys.stderr)
            return 2
        if args.uploader == "rclone" and not shutil.which("rclone"):
            print("错误：当前终端 PATH 中未找到 `rclone`。请先安装并执行 `rclone config`，或改用 --uploader gdrive。", file=sys.stderr)
            return 2

    folder_id = args.drive_folder_id.strip() or None
    manifest_files: list[dict[str, Any]] = []
    any_uploaded = False

    for fmt in args.formats:
        if args.source == "api":
            content = _fetch_from_api(
                server_url=args.server_url,
                token=args.token,
                password=args.password,
                fmt=fmt,
                only_succeeded=not args.include_failed,
                only_with_tools=args.only_with_tools,
                include_reasoning=args.include_reasoning,
            )
        else:
            content = _export_from_local(
                logs_dir=logs_dir,
                fmt=fmt,
                only_succeeded=not args.include_failed,
                only_with_tools=args.only_with_tools,
                include_reasoning=args.include_reasoning,
                exclude_models=exclude_models,
            )

        filename = f"mini-muse-sft-{fmt}.jsonl"
        local_path = out_dir / filename
        raw_bytes = content.encode("utf-8")
        local_path.write_bytes(raw_bytes)
        count = _count_nonempty_lines(content)
        digest = _sha256_bytes(raw_bytes)

        entry: dict[str, Any] = {
            "format": fmt,
            "filename": filename,
            "local_path": str(local_path),
            "records": count,
            "bytes": len(raw_bytes),
            "sha256": digest,
            "upload_status": "skipped_local_only" if args.skip_upload else "pending",
        }

        if not args.skip_upload:
            if count == 0 and not args.upload_empty:
                entry["upload_status"] = "skipped_empty"
            elif not args.force and hashes.get(filename) == digest:
                entry["upload_status"] = "unchanged"
            else:
                if args.uploader == "gdrive":
                    if not folder_id:
                        folder_id = _ensure_gdrive_folder(args.drive_folder)
                    action, fid = _upload_via_gdrive(local_path, folder_id, "application/x-ndjson")
                    entry["upload_status"] = action
                    entry["drive_file_id"] = fid
                else:
                    action, dest = _upload_via_rclone(local_path, args.rclone_remote, args.drive_folder)
                    entry["upload_status"] = action
                    entry["remote_dest"] = dest
                hashes[filename] = digest
                any_uploaded = True

        manifest_files.append(entry)

    manifest = {
        "synced_at": config.now_cst_iso(),
        "source": args.source,
        "server_url": args.server_url if args.source == "api" else None,
        "drive_folder": args.drive_folder,
        "drive_folder_id": folder_id,
        "colab_mount_hint": f"/content/drive/MyDrive/{args.drive_folder}/mini-muse-sft-openai.jsonl",
        "files": manifest_files,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not args.skip_upload and any_uploaded:
        if args.uploader == "gdrive" and folder_id:
            _upload_via_gdrive(manifest_path, folder_id, "application/json")
        elif args.uploader == "rclone":
            _upload_via_rclone(manifest_path, args.rclone_remote, args.drive_folder)

    state_path.write_text(
        json.dumps({"updated_at": config.now_cst_iso(), "drive_folder_id": folder_id, "hashes": hashes}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
