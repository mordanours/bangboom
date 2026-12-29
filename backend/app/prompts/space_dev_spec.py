from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_COMPACT_SPEC_PATH = Path(__file__).resolve().parent / "space_dev_spec_compact.md"

_APP_STRONG_KEYWORDS = (
    "save_space_app",
    "patch_space_app",
    "inject_artifact_into_space_app",
    "read_space_app",
    "app.html",
    "微应用",
    "交互式页面",
    "交互空间",
    "单文件html",
    "单文件 html",
    "专属页面",
    "空间页面",
    "空间应用",
    "微看板",
    "交互看板",
)

_APP_ACTION_KEYWORDS = (
    "生成",
    "设计",
    "制作",
    "创建",
    "改版",
    "重写",
    "构建",
    "开发",
    "修改",
    "优化",
    "升级",
    "修复",
    "调整",
    "定制",
    "美化",
    "重构",
    "重做",
    "完善",
    "改造",
    "改成",
    "改一下",
    "改矮",
    "改小",
    "做一个",
    "做个",
    "写一个",
    "写个",
    "新增",
)

_APP_TARGET_KEYWORDS = (
    "html",
    "网页",
    "页面",
    "前端",
    "追踪器",
    "仪表盘",
    "小工具",
    "刷题工具",
    "复习页",
)

_IN_SPACE_UI_KEYWORDS = (
    "排版",
    "样式",
    "按钮",
    "横滚",
    "横向溢出",
    "首屏",
    "白屏",
    "导航栏",
    "顶栏",
    "css",
    "布局",
)

# Ultra-compact summary for Ollama lean mode (keeps total lean system prompt safely < 1200 chars).
_LEAN_OLLAMA_SPEC_SUMMARY = (
    "## 视觉与工程硬性规范\n"
    "- 首屏零阻塞：核心内联 `<style>` 置顶（先于任何外部资源），禁阻塞外部 CSS，CDN 多源竞速+3 秒降级，静态骨架直写 HTML，按视图懒渲染缓存，所有 `<svg>`/`<img>` 必写 HTML `width`/`height`，整文件 <1MB。\n"
    "- 移动端排版与禁横向溢出：头部总高 ≤20% 屏高，标题+状态一行小字，搜索收图标，导航页签合并，首屏直达正文；全局 `box-sizing:border-box`、`html,body{overflow-x:hidden;max-width:100%}`、代码块/表格/公式各自内部横滚。\n"
    "- 暖纸编辑部风与按钮：底色 `#faf9f5`、卡片 `#f5f4ed`、主字 `#141413`、次字 `#5e5d59`、细线 `#dedcd1`、强调 `#cc785c`、衬线标题、无渐变大阴影、全简体中文；沙箱禁引 `/oil-texture.jpg`，主按钮用 CSS 近似油画质感（`#f6e2b3` 底/`#5c3a10` 字/`#d99a2b` 边+`0 3px 0 #d99a2b` 底边），次按钮暖奶油（`#fdf3d8` 底/`#e3c078` 边）。\n"
    "- 沙箱与协议：`<head>` 末内嵌合法 `muse-space-manifest`（`mini-muse-space-v1`）；禁 `alert/confirm/prompt`；`const SDATA = window.__MUSE_SPACE_DATA__ || {};`；`localStorage` 必包 `try/catch`，保存同步判空调用 `window.MuseSpace?.saveAppState(state)`；完整闭合 `</html>`。"
)


@lru_cache(maxsize=1)
def get_space_dev_spec_compact() -> str:
    """Load the cached compact BangBoom Space micro-app development spec."""
    return _COMPACT_SPEC_PATH.read_text(encoding="utf-8").strip()


def get_space_dev_spec_lean() -> str:
    """Return the ultra-compact spec summary tailored for Ollama lean mode."""
    return _LEAN_OLLAMA_SPEC_SUMMARY


def is_space_app_intent(user_text: str, *, in_space: bool = False) -> bool:
    """Detect whether the user message intends to generate or modify a Space micro-app (app.html)."""
    t = (user_text or "").strip().lower()
    if not t:
        return False
    if any(k in t for k in _APP_STRONG_KEYWORDS):
        return True
    has_action = any(a in t for a in _APP_ACTION_KEYWORDS)
    if not has_action:
        return False
    if any(g in t for g in _APP_TARGET_KEYWORDS):
        return True
    if in_space and any(u in t for u in _IN_SPACE_UI_KEYWORDS):
        return True
    return False
