from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from app import config
from app.db.database import new_id

_DEFAULT_TIMEOUT_SEC = 20
_MAX_TIMEOUT_SEC = 30
_MAX_OUTPUT_CHARS = 8000
_MAX_CODE_CHARS = 100_000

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


def _truncate_output(raw: bytes, limit: int = _MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    text = raw.decode("utf-8", errors="replace")
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n...(输出过长已截断)", True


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


async def run_cloud_sandbox(
    code: str,
    language: str = "python",
    timeout_sec: int = _DEFAULT_TIMEOUT_SEC,
    task_id: str | None = None,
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
            "error": "代码长度超过 100KB 限制",
        }

    timeout = max(1, min(int(timeout_sec or _DEFAULT_TIMEOUT_SEC), _MAX_TIMEOUT_SEC))
    run_id = _sanitize_task_id(task_id)
    sandbox_root = (config.DATA_DIR / "sandbox_tmp").resolve()
    sandbox_root.mkdir(parents=True, exist_ok=True)
    work_dir = (sandbox_root / run_id).resolve()
    work_dir.relative_to(sandbox_root)
    work_dir.mkdir(parents=True, exist_ok=True)

    script_path = work_dir / "main.py"
    script_path.write_text(code, encoding="utf-8")
    safe_env = _build_safe_env(work_dir)

    started = time.monotonic()
    timed_out = False
    exit_code = -1
    stdout_bytes = b""
    stderr_bytes = b""

    try:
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
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    duration_ms = int((time.monotonic() - started) * 1000)
    stdout_text, stdout_trunc = _truncate_output(stdout_bytes)
    stderr_text, stderr_trunc = _truncate_output(stderr_bytes)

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
    }
    if timed_out:
        result["error"] = f"沙盒执行超时（限制 {timeout} 秒）"
    return result
