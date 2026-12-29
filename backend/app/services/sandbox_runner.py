from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from app import config
from app.db.database import get_conn, new_id
from app.services.artifacts_store import (
    UnsafePathError,
    resolve_safe_path,
    sanitize_filename,
    save_file_artifact,
)

_DEFAULT_TIMEOUT_SEC = 20
_MAX_TIMEOUT_SEC = 60
_MAX_OUTPUT_CHARS = 20000
_MAX_CODE_CHARS = 100_000
_MAX_STAGED_FILES = 50
_MAX_SINGLE_STAGED_BYTES = 50 * 1024 * 1024
_MAX_TOTAL_STAGED_BYTES = 100 * 1024 * 1024
_MAX_OUT_FILES = 20
_MAX_SINGLE_OUT_BYTES = 20 * 1024 * 1024
_MAX_TOTAL_OUT_BYTES = 50 * 1024 * 1024
_OUT_SKIP_NAMES = frozenset({".DS_Store", "Thumbs.db"})
_OUT_SKIP_DIRS = frozenset({"__pycache__", ".git"})

_ART_ID_SAFE_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_EXT_SAFE_RE = re.compile(r"^\.[a-zA-Z0-9]{1,16}$")
_ROOT_SCAN_PATTERNS = (
    re.compile(r"""glob\.(?:i?glob)\(\s*[rRuUbBfF]*['"]/\*\*"""),
    re.compile(r"""os\.walk\(\s*[rRuUbBfF]*['"]/['"]\s*[\),]"""),
    re.compile(r"""Path\(\s*[rRuUbBfF]*['"]/['"]\s*\)\s*\.\s*rglob\("""),
)

_SENSITIVE_ENV_EXACT = {
    "JWT_SECRET",
    "FERNET_KEY",
    "ADMIN_PASSWORD",
    "INVITE_CODE",
    "MUSE_DATA_DIR",
    "DATABASE_URL",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "BOCHA_API_KEY",
    "TAVILY_API_KEY",
    "FEISHU_SECRET",
    "FEISHU_WEBHOOK_URL",
    "BARK_URL",
}

_SENSITIVE_ENV_SUBSTRINGS = (
    "SECRET",
    "KEY",
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "WEBHOOK",
    "AUTH",
)


def _sanitize_task_id(task_id: str | None) -> str:
    raw = (task_id or "").strip()
    if not raw:
        return new_id("sbx")
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_")
    return cleaned[:48] or new_id("sbx")


def _build_safe_env(work_dir: Path) -> dict[str, str]:
    safe: dict[str, str] = {}
    passthrough = {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
    }
    for k, v in os.environ.items():
        upper = k.upper()
        if upper in _SENSITIVE_ENV_EXACT:
            continue
        if any(sub in upper for sub in _SENSITIVE_ENV_SUBSTRINGS):
            continue
        if upper in passthrough:
            safe[k] = v

    safe["HOME"] = str(work_dir)
    safe["TMP"] = str(work_dir)
    safe["TEMP"] = str(work_dir)
    safe["TMPDIR"] = str(work_dir)
    safe["PYTHONIOENCODING"] = "utf-8"
    safe["PYTHONUTF8"] = "1"
    safe["PYTHONDONTWRITEBYTECODE"] = "1"
    safe["MPLBACKEND"] = "Agg"
    return safe


def _truncate_output(
    raw: bytes,
    limit: int = _MAX_OUTPUT_CHARS,
    *,
    stream_name: str = "stdout",
) -> tuple[str, bool]:
    text = raw.decode("utf-8", errors="replace")
    if len(text) <= limit:
        return text, False
    omitted = len(text) - limit
    if stream_name == "stdout":
        notice = (
            f"\n...(stdout 输出过长已截断，上限 {limit} 字符，已省略后续 {omitted} 字符。"
            "请勿通过 stdout 分段打印全文！请将大体积结果直接写入 `./out/<文件名>`，"
            "执行结束后系统会自动保存为当前空间云盘文档并在 saved_artifacts 返回 artifact_id。)"
        )
    else:
        notice = f"\n...({stream_name} 输出过长已截断，上限 {limit} 字符，已省略后续 {omitted} 字符)"
    return text[:limit] + notice, True


def _posix_resource_limiter(timeout_sec: int):
    def _apply() -> None:
        try:
            import resource

            cpu_limit = max(2, timeout_sec + 5)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
            # Cap virtual memory at 1 GiB so a runaway script cannot OOM a 3.6 GiB host.
            mem_bytes = 1024 * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        except Exception:
            pass

    return _apply


def get_playwright_status() -> dict[str, Any]:
    """Return availability details for Playwright on the cloud host."""
    spec = importlib.util.find_spec("playwright")
    if spec is None:
        return {"available": False, "reason": "playwright 未安装"}

    browser_bins = (
        shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("google-chrome")
    )
    if browser_bins:
        return {"available": True, "browser_path": browser_bins}

    env_browsers = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    candidates: list[Path] = []
    if env_browsers and env_browsers != "0":
        candidates.append(Path(env_browsers))
    candidates.append(Path.home() / ".cache" / "ms-playwright")
    if os.name == "nt":
        local_app = os.getenv("LOCALAPPDATA", "").strip()
        if local_app:
            candidates.append(Path(local_app) / "ms-playwright")

    for base in candidates:
        if base.exists() and any(base.glob("chromium*")):
            return {"available": True, "browsers_dir": str(base)}

    return {"available": False, "reason": "已安装 playwright 但未检测到 Chromium 浏览器"}


def check_playwright_available() -> bool:
    """Return True if Playwright and a Chromium binary are available on this host."""
    return bool(get_playwright_status().get("available"))


def _detect_root_scan(code: str) -> bool:
    """Detect unmistakable full-disk root scans that always time out in the sandbox."""
    return any(pat.search(code) for pat in _ROOT_SCAN_PATTERNS)


def _rmtree_force(path: Path) -> None:
    """Remove work_dir even when staged ./files/ entries are chmod read-only."""
    if not path.exists():
        return
    if os.name == "posix":
        for root, dirs, files in os.walk(path, topdown=True):
            try:
                os.chmod(root, 0o700)
            except OSError:
                pass
            for d in dirs:
                try:
                    os.chmod(os.path.join(root, d), 0o700)
                except OSError:
                    pass
            for f in files:
                try:
                    os.chmod(os.path.join(root, f), 0o600)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)


def _stage_user_artifacts(
    work_dir: Path,
    *,
    user_id: str | None = None,
    space_id: str | None = None,
) -> list[dict[str, Any]]:
    """Copy the current user's own artifacts read-only into work_dir/files/ with manifest.json.

    Strict security invariants:
    - Only queries rows with `user_id = uid` (never touches another tenant's files).
    - Every source file is resolved via `resolve_safe_path` and symlink-rejected.
    - Every destination file is copied (never hardlinked/symlinked to data/files/) and chmod 0o444.
    - Directories are chmod 0o555 on POSIX so non-root sandbox scripts cannot mutate `./files/`.
    """
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    norm_space = (space_id or "").strip() or None
    if norm_space == "main":
        norm_space = None

    work_resolved = work_dir.resolve()
    files_dir = (work_resolved / "files").resolve()
    files_dir.relative_to(work_resolved)
    files_dir.mkdir(parents=True, exist_ok=True)
    by_id_dir = (files_dir / "by_id").resolve()
    by_id_dir.relative_to(files_dir)
    by_id_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    try:
        with get_conn() as conn:
            if norm_space:
                fetched = conn.execute(
                    """
                    SELECT id, space_id, title, rel_path, mime_type, size_bytes
                    FROM artifacts
                    WHERE user_id = ?
                    ORDER BY CASE
                        WHEN space_id = ? THEN 0
                        WHEN space_id IS NULL THEN 1
                        ELSE 2
                    END, updated_at DESC
                    LIMIT ?
                    """,
                    (uid, norm_space, _MAX_STAGED_FILES),
                ).fetchall()
            else:
                fetched = conn.execute(
                    """
                    SELECT id, space_id, title, rel_path, mime_type, size_bytes
                    FROM artifacts
                    WHERE user_id = ?
                    ORDER BY CASE WHEN space_id IS NULL THEN 0 ELSE 1 END, updated_at DESC
                    LIMIT ?
                    """,
                    (uid, _MAX_STAGED_FILES),
                ).fetchall()
            rows = [dict(r) for r in fetched]
    except Exception:
        rows = []

    user_files_root = config.get_user_paths(uid)["files_dir"].resolve()
    manifest: list[dict[str, Any]] = []
    used_names: set[str] = {"manifest.json", "by_id"}
    total_bytes = 0

    for rec in rows:
        art_id = str(rec.get("id") or "").strip()
        rel_path = str(rec.get("rel_path") or "").strip()
        if not art_id or not _ART_ID_SAFE_RE.fullmatch(art_id) or not rel_path:
            continue
        try:
            src = resolve_safe_path(rel_path, user_id=uid)
        except UnsafePathError:
            continue

        # Reject symlinks and verify resolved path remains strictly inside user_files_root.
        raw_candidate = user_files_root / rel_path
        if raw_candidate.is_symlink() or src.is_symlink():
            continue
        try:
            src.resolve().relative_to(user_files_root)
        except ValueError:
            continue
        if not src.exists() or not src.is_file():
            continue

        try:
            st_size = src.stat().st_size
        except OSError:
            continue
        if st_size > _MAX_SINGLE_STAGED_BYTES or total_bytes + st_size > _MAX_TOTAL_STAGED_BYTES:
            continue

        raw_name = Path(rel_path.replace("\\", "/")).name
        safe_name = sanitize_filename(raw_name, default_ext="")
        if not safe_name or safe_name in {".", ".."}:
            safe_name = art_id
        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix
        candidate_name = safe_name
        if candidate_name.lower() in used_names:
            candidate_name = f"{stem[:80]}_{art_id[:12]}{suffix}"
        counter = 1
        while candidate_name.lower() in used_names:
            candidate_name = f"{stem[:72]}_{art_id[:12]}_{counter}{suffix}"
            counter += 1

        dst = (files_dir / candidate_name).resolve()
        try:
            dst.relative_to(files_dir)
        except ValueError:
            continue

        try:
            shutil.copyfile(src, dst)
            if os.name == "posix":
                os.chmod(dst, 0o444)
        except OSError:
            continue

        used_names.add(candidate_name.lower())
        total_bytes += st_size

        clean_ext = suffix.lower() if _EXT_SAFE_RE.fullmatch(suffix.lower()) else ""
        id_filename = f"{art_id}{clean_ext}"
        id_dst = (by_id_dir / id_filename).resolve()
        id_rel_path: str | None = None
        try:
            id_dst.relative_to(by_id_dir)
            if not id_dst.exists():
                try:
                    os.link(dst, id_dst)
                except OSError:
                    shutil.copyfile(dst, id_dst)
                    if os.name == "posix":
                        os.chmod(id_dst, 0o444)
            id_rel_path = f"./files/by_id/{id_filename}"
        except (ValueError, OSError):
            id_rel_path = None

        entry: dict[str, Any] = {
            "artifact_id": art_id,
            "title": str(rec.get("title") or "").strip(),
            "filename": candidate_name,
            "path": f"./files/{candidate_name}",
            "mime_type": str(rec.get("mime_type") or ""),
            "size_bytes": int(st_size),
            "space_id": rec.get("space_id"),
        }
        if id_rel_path:
            entry["id_path"] = id_rel_path
        manifest.append(entry)

    manifest_path = (files_dir / "manifest.json").resolve()
    manifest_path.relative_to(files_dir)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(manifest_path, 0o444)
            os.chmod(by_id_dir, 0o555)
            os.chmod(files_dir, 0o555)
        except OSError:
            pass
    return manifest


def _collect_out_artifacts(
    work_dir: Path,
    *,
    user_id: str | None = None,
    space_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Persist files written into work_dir/out/ as artifacts in the current user/space."""
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    norm_space = (space_id or "").strip() or None
    if norm_space == "main":
        norm_space = None

    work_resolved = work_dir.resolve()
    out_dir = (work_resolved / "out").resolve()
    try:
        out_dir.relative_to(work_resolved)
    except ValueError:
        return [], []
    if not out_dir.exists() or not out_dir.is_dir() or out_dir.is_symlink():
        return [], []

    candidates: list[tuple[str, Path]] = []
    for root, dirs, files in os.walk(out_dir, followlinks=False):
        root_path = Path(root)
        if root_path.is_symlink():
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in _OUT_SKIP_DIRS and not (root_path / d).is_symlink())
        for fname in sorted(files):
            if fname in _OUT_SKIP_NAMES or fname.endswith(".pyc"):
                continue
            fpath = root_path / fname
            if fpath.is_symlink():
                continue
            try:
                resolved = fpath.resolve()
                resolved.relative_to(out_dir)
            except (OSError, ValueError):
                continue
            if not resolved.is_file():
                continue
            rel_posix = resolved.relative_to(out_dir).as_posix()
            candidates.append((rel_posix, resolved))

    saved: list[dict[str, Any]] = []
    warnings: list[str] = []
    total_bytes = 0

    for rel_posix, fpath in candidates:
        if len(saved) >= _MAX_OUT_FILES:
            warnings.append(f"./out/ 文件数量超过上限 {_MAX_OUT_FILES}，已跳过剩余文件")
            break
        try:
            st_size = fpath.stat().st_size
        except OSError:
            continue
        if st_size > _MAX_SINGLE_OUT_BYTES:
            warnings.append(f"跳过超大输出文件 ./out/{rel_posix}（{st_size} 字节，单文件上限 20MB）")
            continue
        if total_bytes + st_size > _MAX_TOTAL_OUT_BYTES:
            warnings.append(f"跳过 ./out/{rel_posix}（本轮输出总大小超过 50MB 上限）")
            continue
        try:
            raw_bytes = fpath.read_bytes()
        except OSError:
            continue

        flat_name = rel_posix.replace("/", "_") if "/" in rel_posix else Path(rel_posix).name
        title = Path(rel_posix).stem if "/" not in rel_posix else rel_posix
        try:
            rec = save_file_artifact(
                filename=flat_name,
                data=raw_bytes,
                space_id=norm_space,
                title=title,
                source_type="agent_generated",
                user_id=uid,
            )
        except Exception as exc:
            warnings.append(f"保存 ./out/{rel_posix} 失败：{exc}")
            continue

        total_bytes += len(raw_bytes)
        saved.append(
            {
                "artifact_id": str(rec["id"]),
                "title": str(rec["title"]),
                "filename": Path(str(rec["rel_path"]).replace("\\", "/")).name,
                "out_path": f"./out/{rel_posix}",
                "size_bytes": int(rec["size_bytes"]),
                "mime_type": str(rec.get("mime_type") or ""),
                "space_id": rec.get("space_id"),
                "summary": str(rec.get("summary") or ""),
            }
        )

    return saved, warnings


async def run_cloud_sandbox(
    code: str,
    language: str = "python",
    timeout_sec: int = _DEFAULT_TIMEOUT_SEC,
    task_id: str | None = None,
    *,
    user_id: str | None = None,
    space_id: str | None = None,
    mount_artifacts: bool = True,
    save_outputs: bool = True,
) -> dict[str, Any]:
    """Execute Python code in an isolated directory under DATA_DIR/sandbox_tmp/<task_id>."""
    lang = (language or "python").strip().lower()
    if lang == "py":
        lang = "python"
    if lang != "python":
        return {
            "ok": False,
            "task_id": _sanitize_task_id(task_id),
            "language": language,
            "exit_code": -1,
            "stdout": "",
            "stderr": "",
            "timed_out": False,
            "duration_ms": 0,
            "saved_artifacts": [],
            "error": f"云端轻量沙盒暂仅支持 Python，不支持语言: {language}",
        }

    if not code or not code.strip():
        return {
            "ok": False,
            "task_id": _sanitize_task_id(task_id),
            "language": "python",
            "exit_code": -1,
            "stdout": "",
            "stderr": "",
            "timed_out": False,
            "duration_ms": 0,
            "saved_artifacts": [],
            "error": "执行代码不能为空",
        }

    if len(code) > _MAX_CODE_CHARS:
        return {
            "ok": False,
            "task_id": _sanitize_task_id(task_id),
            "language": "python",
            "exit_code": -1,
            "stdout": "",
            "stderr": "",
            "timed_out": False,
            "duration_ms": 0,
            "saved_artifacts": [],
            "error": "代码长度超过 100KB 限制",
        }

    timeout = max(1, min(int(timeout_sec or _DEFAULT_TIMEOUT_SEC), _MAX_TIMEOUT_SEC))
    run_id = _sanitize_task_id(task_id)
    sandbox_root = (config.DATA_DIR / "sandbox_tmp").resolve()
    sandbox_root.mkdir(parents=True, exist_ok=True)
    work_dir = (sandbox_root / run_id).resolve()
    if work_dir.exists():
        run_id = f"{run_id[:36]}_{new_id('r')[-8:]}"
        work_dir = (sandbox_root / run_id).resolve()
    work_dir.relative_to(sandbox_root)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir = (work_dir / "out").resolve()
    out_dir.relative_to(work_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    timed_out = False
    exit_code = -1
    stdout_bytes = b""
    stderr_bytes = b""
    mounted_files: list[dict[str, Any]] = []
    saved_artifacts: list[dict[str, Any]] = []
    out_warnings: list[str] = []

    try:
        if mount_artifacts:
            mounted_files = _stage_user_artifacts(work_dir, user_id=user_id, space_id=space_id)

        if _detect_root_scan(code):
            return {
                "ok": False,
                "task_id": run_id,
                "language": "python",
                "exit_code": -2,
                "stdout": "",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "timed_out": False,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "mounted_files_count": len(mounted_files),
                "saved_artifacts": [],
                "error": (
                    "安全与性能拦截：禁止全盘扫描根目录（如 glob('/**') / os.walk('/') / Path('/').rglob）。"
                    "当前用户文档已只读挂载在 ./files/ 下（完整索引见 ./files/manifest.json），"
                    "请直接读取 ./files/ 中的文件（或 ./files/by_id/<artifact_id><后缀>）。"
                ),
            }

        script_path = work_dir / "main.py"
        script_path.write_text(code, encoding="utf-8")
        safe_env = _build_safe_env(work_dir)

        kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "env": safe_env,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "posix":
            kwargs["preexec_fn"] = _posix_resource_limiter(timeout)

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(script_path),
            **kwargs,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            exit_code = int(proc.returncode or 0)
        except asyncio.TimeoutError:
            timed_out = True
            proc.kill()
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            except Exception:
                pass
            exit_code = -9

        if save_outputs and (not timed_out) and exit_code == 0:
            saved_artifacts, out_warnings = _collect_out_artifacts(
                work_dir,
                user_id=user_id,
                space_id=space_id,
            )
    finally:
        _rmtree_force(work_dir)

    duration_ms = int((time.monotonic() - started) * 1000)
    stdout_text, stdout_trunc = _truncate_output(stdout_bytes, stream_name="stdout")
    stderr_text, stderr_trunc = _truncate_output(stderr_bytes, stream_name="stderr")

    result: dict[str, Any] = {
        "ok": (not timed_out) and exit_code == 0,
        "task_id": run_id,
        "language": "python",
        "exit_code": exit_code,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "stdout_truncated": stdout_trunc,
        "stderr_truncated": stderr_trunc,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "mounted_files_count": len(mounted_files),
        "saved_artifacts": saved_artifacts,
    }
    if stdout_trunc:
        result["truncation_hint"] = (
            "stdout 输出过长已截断。请勿通过 stdout 输出全文或循环分段打印，"
            "请直接将大体积结果写入 `./out/<文件名>`，系统会自动保存为当前空间云盘文档并在 saved_artifacts 返回 artifact_id。"
        )
    if out_warnings:
        result["out_warnings"] = out_warnings
    if timed_out:
        result["error"] = f"沙盒执行超时（限制 {timeout} 秒）"
    return result
