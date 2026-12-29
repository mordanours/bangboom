from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any

# Executed inside a restricted Node VM replicating `<iframe sandbox="allow-scripts">`
# (no allow-same-origin -> localStorage throws SecurityError; no allow-modals -> alert/confirm/prompt blocked).
_NODE_VERIFIER_SCRIPT = r"""
const fs = require('fs');
const vm = require('vm');

const html = fs.readFileSync(0, 'utf8');
const errors = [];
const warnings = [];

const lower = html.toLowerCase();
if (!html.trim()) {
  errors.push('HTML 内容为空');
}
if ((lower.includes('<!doctype') || lower.includes('<html')) && !lower.includes('</html>')) {
  errors.push('HTML 未完整闭合（缺少 </html>）');
}

// Collect declared HTML element ids so getElementById can track real nodes cleanly.
const declaredIds = new Set();
for (const m of html.matchAll(/\bid\s*=\s*["']([^"']+)["']/gi)) {
  declaredIds.add(m[1]);
}

function stripCommentsAndStrings(code) {
  let out = '';
  let i = 0;
  const n = code.length;
  while (i < n) {
    const ch = code[i];
    const next = code[i + 1];
    if (ch === '/' && next === '/') {
      while (i < n && code[i] !== '\n') i++;
      continue;
    }
    if (ch === '/' && next === '*') {
      i += 2;
      while (i + 1 < n && !(code[i] === '*' && code[i + 1] === '/')) i++;
      i += 2;
      continue;
    }
    if (ch === "'" || ch === '"') {
      const q = ch;
      i++;
      while (i < n) {
        if (code[i] === '\\') { i += 2; continue; }
        if (code[i] === q) { i++; break; }
        i++;
      }
      out += ' "" ';
      continue;
    }
    if (ch === '`') {
      i++;
      while (i < n) {
        if (code[i] === '\\') { i += 2; continue; }
        if (code[i] === '`') { i++; break; }
        i++;
      }
      out += ' "" ';
      continue;
    }
    out += ch;
    i++;
  }
  return out;
}

const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi;
let scriptIndex = 0;

// Shared browser-like sandboxed DOM stub & VM context across all inline <script> blocks
const makeEl = (tag) => {
  const el = {
    tagName: String(tag || 'DIV').toUpperCase(),
    innerHTML: '',
    textContent: '',
    innerText: '',
    value: '',
    checked: false,
    disabled: false,
    className: '',
    dataset: {},
    style: { setProperty(){}, removeProperty(){}, getPropertyValue(){ return ''; } },
    children: [],
    childNodes: [],
    parentNode: null,
    parentElement: null,
    classList: {
      _s: new Set(),
      add(...xs) { xs.forEach(x => this._s.add(x)); },
      remove(...xs) { xs.forEach(x => this._s.delete(x)); },
      toggle(x, force) {
        if (force === true) { this._s.add(x); return true; }
        if (force === false) { this._s.delete(x); return false; }
        if (this._s.has(x)) { this._s.delete(x); return false; }
        this._s.add(x); return true;
      },
      contains(x) { return this._s.has(x); },
    },
    setAttribute() {},
    getAttribute() { return null; },
    removeAttribute() {},
    hasAttribute() { return false; },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    appendChild(c) { this.children.push(c); this.childNodes.push(c); if (c && typeof c === 'object') { c.parentNode = this; c.parentElement = this; } return c; },
    removeChild(c) { return c; },
    insertBefore(c) { return c; },
    remove() {},
    focus() {},
    blur() {},
    click() {},
    select() {},
    scrollIntoView() {},
    getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; },
    querySelector() { return makeEl('div'); },
    querySelectorAll() { return []; },
    closest() { return null; },
    matches() { return false; },
    contains() { return false; },
    cloneNode() { return makeEl(tag); },
  };
  return el;
};

const elementsById = new Map();
const getById = (id) => {
  const key = String(id);
  if (!elementsById.has(key)) {
    elementsById.set(key, makeEl('div'));
  }
  return elementsById.get(key);
};

const domContentHandlers = [];
const loadHandlers = [];
const securityErr = (op) => {
  const e = new Error(`Failed to execute '${op}' on 'Storage': Access is denied for this document (sandbox="allow-scripts" blocks localStorage). Wrap in try/catch!`);
  e.name = 'SecurityError';
  return e;
};
const blockedStorage = {
  getItem() { throw securityErr('getItem'); },
  setItem() { throw securityErr('setItem'); },
  removeItem() { throw securityErr('removeItem'); },
  clear() { throw securityErr('clear'); },
  key() { throw securityErr('key'); },
  get length() { throw securityErr('length'); },
};

const doc = {
  readyState: 'loading',
  body: makeEl('body'),
  head: makeEl('head'),
  documentElement: makeEl('html'),
  activeElement: makeEl('body'),
  title: '',
  cookie: '',
  getElementById: getById,
  querySelector: () => makeEl('div'),
  querySelectorAll: () => [],
  getElementsByClassName: () => [],
  getElementsByTagName: () => [],
  createElement: (t) => makeEl(t),
  createElementNS: (_ns, t) => makeEl(t),
  createTextNode: (t) => ({ nodeType: 3, textContent: String(t || '') }),
  createDocumentFragment: () => makeEl('fragment'),
  addEventListener(ev, fn) {
    if (typeof fn !== 'function') return;
    if (ev === 'DOMContentLoaded') domContentHandlers.push(fn);
  },
  removeEventListener() {},
};

const win = {
  document: doc,
  localStorage: blockedStorage,
  sessionStorage: blockedStorage,
  __MUSE_SPACE_DATA__: {
    space: { id: 'spc_verify', slug: 'verify', name: '校验空间', description: '', updated_at: '2026-12-27T00:00:00+08:00' },
    checklist: [],
    key_facts: [],
    app_state: {},
    artifacts: [],
    reminders: [],
  },
  MuseSpace: {
    getData() { return win.__MUSE_SPACE_DATA__; },
    toggleChecklist() {},
    addChecklist() {},
    openArtifact() {},
    sendPromptToSpace() {},
    saveAppState() {},
  },
  location: { href: 'about:srcdoc', hash: '', search: '', pathname: '/', reload() {} },
  history: { pushState() {}, replaceState() {} },
  navigator: { userAgent: 'MiniMuseVerifier/1.0', clipboard: { writeText: () => Promise.resolve() } },
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  getComputedStyle: () => ({ getPropertyValue() { return ''; } }),
  requestAnimationFrame: () => 0,
  cancelAnimationFrame() {},
  scrollTo() {},
  scrollY: 0,
  innerWidth: 1280,
  innerHeight: 800,
  devicePixelRatio: 1,
  addEventListener(ev, fn) {
    if (typeof fn !== 'function') return;
    if (ev === 'load') loadHandlers.push(fn);
  },
  removeEventListener() {},
  postMessage() {},
  parent: null,
};
win.window = win;
win.self = win;
win.globalThis = win;
win.parent = win;

const sandbox = {
  window: win,
  self: win,
  globalThis: win,
  document: doc,
  localStorage: blockedStorage,
  sessionStorage: blockedStorage,
  location: win.location,
  history: win.history,
  navigator: win.navigator,
  MuseSpace: win.MuseSpace,
  matchMedia: win.matchMedia,
  getComputedStyle: win.getComputedStyle,
  requestAnimationFrame: win.requestAnimationFrame,
  cancelAnimationFrame: win.cancelAnimationFrame,
  setTimeout: () => 0,
  clearTimeout() {},
  setInterval: () => 0,
  clearInterval() {},
  console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
  fetch: () => Promise.reject(new Error('Network disabled in verifier')),
  alert: () => { errors.push('运行期触发了被沙箱拦截的 alert()'); },
  confirm: () => { errors.push('运行期触发了被沙箱拦截的 confirm()'); return false; },
  prompt: () => { errors.push('运行期触发了被沙箱拦截的 prompt()'); return null; },
  URLSearchParams,
  encodeURIComponent,
  decodeURIComponent,
  encodeURI,
  decodeURI,
  atob: (s) => Buffer.from(s, 'base64').toString('binary'),
  btoa: (s) => Buffer.from(s, 'binary').toString('base64'),
  structuredClone: (v) => JSON.parse(JSON.stringify(v)),
  Array, Object, String, Number, Boolean, Math, Date, JSON, RegExp, Map, Set,
  WeakMap, WeakSet, Symbol, Error, TypeError, RangeError, SyntaxError, ReferenceError,
  Promise, parseInt, parseFloat, isNaN, isFinite, NaN, Infinity, undefined,
};
const ctx = vm.createContext(sandbox);

for (const match of html.matchAll(scriptRe)) {
  const attrs = match[1] || '';
  const body = match[2] || '';
  if (/\bsrc\s*=/i.test(attrs)) continue;
  if (/type\s*=\s*["']application\/json["']/i.test(attrs)) {
    if (/id\s*=\s*["']muse-space-manifest["']/i.test(attrs)) {
      try {
        const parsed = JSON.parse(body);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          errors.push('内嵌 muse-space-manifest 必须是 JSON 对象');
        }
      } catch (e) {
        errors.push(`内嵌 muse-space-manifest JSON 解析失败: ${e.message}`);
      }
    }
    continue;
  }
  if (!body.trim()) continue;
  scriptIndex++;

  // Static check for sandbox-blocked modal calls outside strings and comments
  const scrubbed = stripCommentsAndStrings(body);
  for (const fn of ['alert', 'confirm', 'prompt']) {
    const fnRe = new RegExp(`(?<!\\.)\\b${fn}\\s*\\(`);
    if (fnRe.test(scrubbed)) {
      errors.push(`禁止在沙箱微应用中使用 ${fn}()（iframe sandbox="allow-scripts" 会直接拦截），请改用页内提示或二次点击确认`);
    }
  }

  // 1. Syntax check
  let compiled;
  try {
    compiled = new vm.Script(body, { filename: `app.html#script-${scriptIndex}` });
  } catch (e) {
    errors.push(`JS 语法错误 (${e.name}): ${e.message}`);
    continue;
  }

  // 2. Runtime execution in shared sandboxed DOM context
  try {
    compiled.runInContext(ctx, { timeout: 1500 });
  } catch (e) {
    const stackTop = String(e.stack || '').split('\n').slice(0, 2).join(' ').trim();
    errors.push(`JS 运行期崩溃 (${e.name || 'Error'}): ${e.message}${stackTop ? ' [' + stackTop + ']' : ''}`);
  }
}

if (scriptIndex > 0) {
  try {
    doc.readyState = 'interactive';
    for (const fn of domContentHandlers) fn({ type: 'DOMContentLoaded' });
    doc.readyState = 'complete';
    for (const fn of loadHandlers) fn({ type: 'load' });
  } catch (e) {
    const stackTop = String(e.stack || '').split('\n').slice(0, 2).join(' ').trim();
    errors.push(`JS 运行期崩溃 (${e.name || 'Error'}): ${e.message}${stackTop ? ' [' + stackTop + ']' : ''}`);
  }
}

process.stdout.write(JSON.stringify({
  ok: errors.length === 0,
  errors,
  warnings,
  declared_ids: declaredIds.size,
  scripts_checked: scriptIndex,
}));
"""

_FORBIDDEN_FALLBACK_RE = re.compile(r"(?<!\.)\b(alert|confirm|prompt)\s*\(")


def verify_space_app_html(html: str) -> dict[str, Any]:
    """Verify micro-app HTML in a sandboxed Node VM (simulating iframe sandbox='allow-scripts').

    Returns {ok, engine, errors, warnings}. Falls back to static checks when Node.js is absent.
    """
    content = html if isinstance(html, str) else str(html or "")
    node_bin = shutil.which("node")
    if not node_bin:
        errors: list[str] = []
        warnings: list[str] = ["后端环境未检测到 Node.js，已降级为静态基础校验"]
        lower = content.lower()
        if not content.strip():
            errors.append("HTML 内容为空")
        if ("<!doctype" in lower or "<html" in lower) and "</html>" not in lower:
            errors.append("HTML 未完整闭合（缺少 </html>）")
        for m in re.finditer(r"<script\b([^>]*)>([\s\S]*?)</script>", content, re.IGNORECASE):
            attrs = m.group(1) or ""
            body = m.group(2) or ""
            if "src=" in attrs.lower():
                continue
            if "application/json" in attrs.lower():
                if "muse-space-manifest" in attrs.lower():
                    try:
                        json.loads(body)
                    except json.JSONDecodeError as exc:
                        errors.append(f"内嵌 muse-space-manifest JSON 解析失败: {exc.msg}")
                continue
            hit = _FORBIDDEN_FALLBACK_RE.search(body)
            if hit:
                errors.append(f"禁止在沙箱微应用中使用 {hit.group(1)}()")
        return {
            "ok": len(errors) == 0,
            "engine": "static_only",
            "errors": errors,
            "warnings": warnings,
        }

    try:
        proc = subprocess.run(
            [node_bin, "-e", _NODE_VERIFIER_SCRIPT],
            input=content,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            detail = (proc.stderr or proc.stdout or "unknown verifier error").strip()[:300]
            return {
                "ok": True,
                "engine": "static_only",
                "errors": [],
                "warnings": [f"沙箱试运行器执行异常，已跳过拦截：{detail}"],
            }
        data = json.loads(proc.stdout)
        return {
            "ok": bool(data.get("ok")),
            "engine": "node_vm",
            "errors": list(data.get("errors") or [])[:12],
            "warnings": list(data.get("warnings") or [])[:12],
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "engine": "node_vm",
            "errors": ["JS 沙箱试运行超时（可能存在死循环或同步阻塞），已阻止落盘"],
            "warnings": [],
        }
    except Exception as exc:
        return {
            "ok": True,
            "engine": "static_only",
            "errors": [],
            "warnings": [f"沙箱试运行不可用：{exc}"],
        }


# ---------------------------------------------------------------------------
# Post-write lightweight static check (syntax + undefined function detection)
# ---------------------------------------------------------------------------

_SCRIPT_TAG_RE = re.compile(r"<script\b([^>]*)>([\s\S]*?)</script\s*>", re.IGNORECASE)
_SCRIPT_OPEN_RE = re.compile(r"<script\b([^>]*)>", re.IGNORECASE)
_SCRIPT_CLOSE_RE = re.compile(r"</script\s*>", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_SCRIPT_TYPE_RE = re.compile(r"\btype\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_NUMBER_RE = re.compile(r"(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?n?)")

_JS_EXECUTABLE_TYPES = frozenset(
    {
        "",
        "text/javascript",
        "application/javascript",
        "application/ecmascript",
        "text/ecmascript",
        "module",
    }
)

_MULTI_CHAR_PUNCTS = (
    ">>>",
    "===",
    "!==",
    "...",
    "=>",
    "?.",
    "++",
    "--",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "??",
    "**",
    "<<",
    ">>",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
)

_REGEX_PRECEDING_KEYWORDS = frozenset(
    {
        "return",
        "case",
        "throw",
        "in",
        "of",
        "instanceof",
        "typeof",
        "void",
        "delete",
        "new",
        "else",
        "do",
        "yield",
        "await",
        "export",
        "default",
    }
)

_CONTROL_FLOW_PAREN_KEYWORDS = frozenset({"if", "while", "for", "with"})

_JS_KEYWORDS = frozenset(
    {
        "break",
        "case",
        "catch",
        "class",
        "const",
        "continue",
        "debugger",
        "default",
        "delete",
        "do",
        "else",
        "enum",
        "export",
        "extends",
        "false",
        "finally",
        "for",
        "function",
        "if",
        "import",
        "in",
        "instanceof",
        "let",
        "new",
        "null",
        "of",
        "return",
        "static",
        "super",
        "switch",
        "this",
        "throw",
        "true",
        "try",
        "typeof",
        "undefined",
        "var",
        "void",
        "while",
        "with",
        "yield",
        "await",
        "async",
        "get",
        "set",
        "from",
        "as",
    }
)

_JS_BUILTIN_AND_GLOBAL_FUNCTIONS = frozenset(
    {
        # ECMAScript built-ins & constructors
        "eval",
        "isFinite",
        "isNaN",
        "parseFloat",
        "parseInt",
        "decodeURI",
        "decodeURIComponent",
        "encodeURI",
        "encodeURIComponent",
        "escape",
        "unescape",
        "Object",
        "Function",
        "Boolean",
        "Symbol",
        "Error",
        "EvalError",
        "RangeError",
        "ReferenceError",
        "SyntaxError",
        "TypeError",
        "URIError",
        "AggregateError",
        "Number",
        "BigInt",
        "Math",
        "Date",
        "String",
        "RegExp",
        "Array",
        "Int8Array",
        "Uint8Array",
        "Uint8ClampedArray",
        "Int16Array",
        "Uint16Array",
        "Int32Array",
        "Uint32Array",
        "Float32Array",
        "Float64Array",
        "BigInt64Array",
        "BigUint64Array",
        "Map",
        "Set",
        "WeakMap",
        "WeakSet",
        "ArrayBuffer",
        "SharedArrayBuffer",
        "DataView",
        "Promise",
        "Proxy",
        "Reflect",
        "JSON",
        "Intl",
        "structuredClone",
        "queueMicrotask",
        "atob",
        "btoa",
        # Browser / Window / DOM global functions
        "fetch",
        "alert",
        "confirm",
        "prompt",
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "requestAnimationFrame",
        "cancelAnimationFrame",
        "requestIdleCallback",
        "cancelIdleCallback",
        "getComputedStyle",
        "matchMedia",
        "scrollTo",
        "scrollBy",
        "scroll",
        "open",
        "close",
        "print",
        "focus",
        "blur",
        "stop",
        "find",
        "postMessage",
        "addEventListener",
        "removeEventListener",
        "dispatchEvent",
        "getSelection",
        "reportError",
        "createImageBitmap",
        "resizeTo",
        "resizeBy",
        "moveTo",
        "moveBy",
        "URL",
        "URLSearchParams",
        "Headers",
        "Request",
        "Response",
        "FormData",
        "Blob",
        "File",
        "FileReader",
        "AbortController",
        "AbortSignal",
        "Event",
        "CustomEvent",
        "MouseEvent",
        "KeyboardEvent",
        "PointerEvent",
        "TouchEvent",
        "InputEvent",
        "FocusEvent",
        "DOMParser",
        "XMLSerializer",
        "MutationObserver",
        "ResizeObserver",
        "IntersectionObserver",
        "PerformanceObserver",
        "Worker",
        "WebSocket",
        "EventSource",
        "Audio",
        "AudioContext",
        "webkitAudioContext",
        "Image",
        "Option",
        "TextEncoder",
        "TextDecoder",
        "Notification",
        "BroadcastChannel",
        "MessageChannel",
        "FileList",
        "XMLHttpRequest",
        "SpeechSynthesisUtterance",
        "CSS",
        "crypto",
        "performance",
        "navigator",
        "document",
        "window",
        "self",
        "globalThis",
        "localStorage",
        "sessionStorage",
        "location",
        "history",
        "console",
        # BangBoom / common micro-app & CDN global helpers
        "MuseSpace",
        "$",
        "jQuery",
        "_",
        "marked",
        "renderMathInElement",
        "katex",
        "hljs",
        "mermaid",
        "d3",
        "echarts",
        "Chart",
        "DOMPurify",
        "dayjs",
        "moment",
        "axios",
        "confetti",
        "lucide",
        "Papa",
        "XLSX",
        "Fuse",
        "Sortable",
        "Prism",
        "MathJax",
        "Vue",
        "React",
        "ReactDOM",
        "Alpine",
        "THREE",
        "QRCode",
        "html2canvas",
        "jspdf",
        "jsPDF",
    }
)

_MATCHING_BRACKET = {"(": ")", "[": "]", "{": "}"}
_NODE_SYNTAX_ONLY_SCRIPT = r"""
const fs = require('fs');
const vm = require('vm');
const html = fs.readFileSync(0, 'utf8');
const issues = [];
const scriptRe = /<script\b([^>]*)>([\s\S]*?)<\/script\s*>/gi;
let idx = 0;
for (const m of html.matchAll(scriptRe)) {
  const attrs = m[1] || '';
  const body = m[2] || '';
  if (/\bsrc\s*=/i.test(attrs)) continue;
  const tm = attrs.match(/\btype\s*=\s*["']([^"']+)["']/i);
  const t = tm ? tm[1].trim().toLowerCase() : '';
  if (t && !['text/javascript', 'application/javascript', 'application/ecmascript', 'text/ecmascript', 'module'].includes(t)) continue;
  if (!body.trim()) continue;
  idx++;
  try {
    new vm.Script(body, { filename: `app.html#script-${idx}` });
  } catch (e) {
    issues.push(`内联 script #${idx} JS 语法错误 (${e.name}): ${e.message}`);
  }
}
process.stdout.write(JSON.stringify({ ok: issues.length === 0, issues, scripts_checked: idx }));
"""


def _extract_inline_js_scripts(html: str) -> list[dict[str, Any]]:
    """Return executable inline <script> blocks with exact body start offset & 1-based start line."""
    scripts: list[dict[str, Any]] = []
    for match in _SCRIPT_TAG_RE.finditer(html):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        if re.search(r"\bsrc\s*=", attrs, re.IGNORECASE):
            continue
        type_m = _SCRIPT_TYPE_RE.search(attrs)
        script_type = type_m.group(1).strip().lower() if type_m else ""
        if script_type not in _JS_EXECUTABLE_TYPES:
            continue
        if not body.strip():
            continue
        body_start = match.start(2)
        start_line = html.count("\n", 0, body_start) + 1
        scripts.append(
            {
                "body": body,
                "start_offset": body_start,
                "end_offset": match.end(2),
                "start_line": start_line,
            }
        )
    return scripts


def _check_html_script_tag_balance(html: str) -> list[str]:
    """Check HTML closing tag and balanced <script>...</script> tags outside HTML comments."""
    issues: list[str] = []
    lower = html.lower()
    if not html.strip():
        return ["HTML 内容为空"]
    if ("<!doctype" in lower or "<html" in lower) and "</html>" not in lower:
        issues.append("HTML 未完整闭合（缺少 </html>）")

    stripped = _HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), html)
    pos = 0
    n = len(stripped)
    while pos < n:
        m_open = _SCRIPT_OPEN_RE.search(stripped, pos)
        if not m_open:
            break
        attrs = m_open.group(1) or ""
        if attrs.rstrip().endswith("/"):
            pos = m_open.end()
            continue
        m_close = _SCRIPT_CLOSE_RE.search(stripped, m_open.end())
        if not m_close:
            open_line = stripped.count("\n", 0, m_open.start()) + 1
            issues.append(f"存在未闭合的 <script> 标签（第 {open_line} 行缺少 </script>）")
            break
        pos = m_close.end()
    return issues


def _scan_js_script(
    code: str,
    *,
    base_offset: int = 0,
    base_line: int = 1,
) -> tuple[list[tuple[str, str, int, int]], list[str]]:
    """Lex a JS script into (kind, text, abs_offset, line) tokens and collect structural syntax issues.

    Handles // and /* */ comments, '...' and "..." strings, `...${expr}...` template literals
    (recursively tokenizing ${...} expressions), /regex/flags literals, and ()[]{} bracket balancing.
    """
    tokens: list[tuple[str, str, int, int]] = []
    syntax_issues: list[str] = []
    # Stack entries: (open_char, open_line, is_template_expr, is_control_flow_paren)
    bracket_stack: list[tuple[str, int, bool, bool]] = []
    # Track whether the most recent ')' closed an if/while/for/with condition
    last_paren_was_control_flow = False

    n = len(code)
    i = 0
    line = base_line

    def _can_start_regex() -> bool:
        if not tokens:
            return True
        prev_kind, prev_text, _, _ = tokens[-1]
        if prev_kind == "PUNCT":
            if prev_text == ")":
                return last_paren_was_control_flow
            return prev_text not in {"]", "}", "++", "--"}
        if prev_kind == "IDENT":
            return prev_text in _REGEX_PRECEDING_KEYWORDS
        return False

    def _scan_template_tail(start_pos: int, start_ln: int) -> tuple[int, int, bool]:
        """Scan template literal characters starting at start_pos until '`' or '${'.
        Returns (new_pos, new_line, entered_interpolation)."""
        j = start_pos
        ln = start_ln
        while j < n:
            c = code[j]
            if c == "\\":
                if j + 1 < n:
                    if code[j + 1] == "\n":
                        ln += 1
                    j += 2
                    continue
                j += 1
                break
            if c == "`":
                return j + 1, ln, False
            if c == "$" and j + 1 < n and code[j + 1] == "{":
                return j + 2, ln, True
            if c == "\n":
                ln += 1
            j += 1
        syntax_issues.append(f"未闭合的模板字符串（第 {start_ln} 行）")
        return n, ln, False

    while i < n:
        ch = code[i]
        # Whitespace
        if ch in " \t\r\f\v":
            i += 1
            continue
        if ch == "\n":
            line += 1
            i += 1
            continue

        # Comments
        if ch == "/" and i + 1 < n:
            nxt = code[i + 1]
            if nxt == "/":
                nl = code.find("\n", i + 2)
                if nl == -1:
                    break
                i = nl + 1
                line += 1
                continue
            if nxt == "*":
                end_c = code.find("*/", i + 2)
                if end_c == -1:
                    syntax_issues.append(f"未闭合的块注释 /*（第 {line} 行）")
                    break
                line += code.count("\n", i + 2, end_c)
                i = end_c + 2
                continue

        # Single / double quoted string literals
        if ch in ("'", '"'):
            quote = ch
            q_line = line
            q_start = i
            i += 1
            closed = False
            while i < n:
                c = code[i]
                if c == "\\":
                    if i + 1 < n:
                        if code[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    i += 1
                    break
                if c == quote:
                    i += 1
                    closed = True
                    break
                if c == "\n":
                    syntax_issues.append(f"未闭合的字符串字面量 {quote}（第 {q_line} 行）")
                    line += 1
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                syntax_issues.append(f"未闭合的字符串字面量 {quote}（第 {q_line} 行）")
            tokens.append(("STRING", quote, base_offset + q_start, q_line))
            last_paren_was_control_flow = False
            continue

        # Template literal start
        if ch == "`":
            t_start = i
            t_line = line
            i, line, entered_interp = _scan_template_tail(i + 1, line)
            if entered_interp:
                bracket_stack.append(("{", line, True, False))
                tokens.append(("PUNCT", "${", base_offset + i - 2, line))
            else:
                tokens.append(("STRING", "`", base_offset + t_start, t_line))
            last_paren_was_control_flow = False
            continue

        # Regex literal heuristic (rewinds cleanly to '/' division if newline encountered)
        if ch == "/" and _can_start_regex():
            j = i + 1
            in_class = False
            regex_ok = False
            while j < n:
                rc = code[j]
                if rc == "\\":
                    if j + 1 < n and code[j + 1] != "\n":
                        j += 2
                        continue
                    break
                if rc == "\n":
                    break
                if rc == "[" and not in_class:
                    in_class = True
                    j += 1
                    continue
                if rc == "]" and in_class:
                    in_class = False
                    j += 1
                    continue
                if rc == "/" and not in_class:
                    j += 1
                    while j < n and code[j].isalpha():
                        j += 1
                    regex_ok = True
                    break
                j += 1
            if regex_ok:
                tokens.append(("REGEX", "/", base_offset + i, line))
                i = j
                last_paren_was_control_flow = False
                continue

        # Identifiers / keywords
        if ch.isalpha() or ch in ("_", "$"):
            m_id = _IDENT_RE.match(code, i)
            ident = m_id.group(0) if m_id else ch
            tokens.append(("IDENT", ident, base_offset + i, line))
            i += len(ident)
            last_paren_was_control_flow = False
            continue

        # Numbers
        if ch.isdigit():
            m_num = _NUMBER_RE.match(code, i)
            num = m_num.group(0) if m_num else ch
            tokens.append(("NUMBER", num, base_offset + i, line))
            i += len(num)
            last_paren_was_control_flow = False
            continue

        # Opening brackets
        if ch in "([{":
            is_cf = (
                ch == "("
                and bool(tokens)
                and tokens[-1][0] == "IDENT"
                and tokens[-1][1] in _CONTROL_FLOW_PAREN_KEYWORDS
            )
            bracket_stack.append((ch, line, False, is_cf))
            tokens.append(("PUNCT", ch, base_offset + i, line))
            i += 1
            last_paren_was_control_flow = False
            continue

        # Closing brackets
        if ch in ")]}":
            if not bracket_stack:
                syntax_issues.append(f"多余的闭合符号 '{ch}'（第 {line} 行）")
                tokens.append(("PUNCT", ch, base_offset + i, line))
                i += 1
                last_paren_was_control_flow = False
                continue
            open_ch, open_ln, is_tpl_expr, is_cf_paren = bracket_stack[-1]
            if _MATCHING_BRACKET[open_ch] == ch:
                bracket_stack.pop()
                tokens.append(("PUNCT", ch, base_offset + i, line))
                i += 1
                last_paren_was_control_flow = is_cf_paren
                if ch == "}" and is_tpl_expr:
                    # Resume scanning outer template literal immediately after '}'
                    t_resume_line = line
                    i, line, entered_interp = _scan_template_tail(i, line)
                    if entered_interp:
                        bracket_stack.append(("{", line, True, False))
                        tokens.append(("PUNCT", "${", base_offset + i - 2, line))
                    else:
                        tokens.append(("STRING", "`", base_offset + max(0, i - 1), t_resume_line))
                continue
            else:
                syntax_issues.append(
                    f"括号不匹配：第 {open_ln} 行的 '{open_ch}' 遇到第 {line} 行的 '{ch}'"
                )
                tokens.append(("PUNCT", ch, base_offset + i, line))
                i += 1
                last_paren_was_control_flow = False
                continue

        # Multi-char punctuators
        matched_punct = ""
        for p in _MULTI_CHAR_PUNCTS:
            if code.startswith(p, i):
                matched_punct = p
                break
        if matched_punct:
            tokens.append(("PUNCT", matched_punct, base_offset + i, line))
            i += len(matched_punct)
            last_paren_was_control_flow = False
            continue

        # Single-char punctuator / other
        tokens.append(("PUNCT", ch, base_offset + i, line))
        i += 1
        last_paren_was_control_flow = False

    if bracket_stack:
        for open_ch, open_ln, is_tpl_expr, _ in bracket_stack[:3]:
            label = "${" if is_tpl_expr else open_ch
            syntax_issues.append(f"未闭合的 '{label}'（第 {open_ln} 行）")

    return tokens, syntax_issues[:8]


def _find_matching_paren(tokens: list[tuple[str, str, int, int]], open_idx: int) -> int:
    """Given index of '(' token, return index of matching ')' or -1."""
    depth = 0
    for idx in range(open_idx, len(tokens)):
        kind, text, _, _ = tokens[idx]
        if kind == "PUNCT":
            if text == "(":
                depth += 1
            elif text == ")":
                depth -= 1
                if depth == 0:
                    return idx
    return -1


def _extract_binding_identifiers(
    tokens: list[tuple[str, str, int, int]],
    start_idx: int,
    end_idx: int,
) -> set[str]:
    """Extract bound variable/parameter names from a JS binding pattern or parameter list slice.

    Handles plain identifiers, defaults (`a = expr`), rest (`...rest`),
    object destructuring (`{ a, b: c = 1 }`), and array destructuring (`[x, y = 2]`).
    """
    names: set[str] = set()
    i = start_idx

    def _skip_expr_value(idx: int, stop: int, stop_puncts: set[str]) -> int:
        depth = 0
        while idx < stop:
            k, t, _, _ = tokens[idx]
            if k == "PUNCT":
                if t in {"(", "[", "{", "${"}:
                    depth += 1
                elif t in {")", "]", "}"}:
                    if depth == 0 and t in stop_puncts:
                        return idx
                    depth = max(0, depth - 1)
                elif depth == 0 and t in stop_puncts:
                    return idx
            idx += 1
        return idx

    def _parse_pattern(idx: int, stop: int) -> int:
        if idx >= stop:
            return idx
        k, t, _, _ = tokens[idx]
        if k == "PUNCT" and t == "...":
            idx += 1
            if idx >= stop:
                return idx
            k, t, _, _ = tokens[idx]
        if k == "IDENT":
            if t not in _JS_KEYWORDS:
                names.add(t)
            idx += 1
        elif k == "PUNCT" and t == "{":
            idx += 1
            while idx < stop:
                tk, tt, _, _ = tokens[idx]
                if tk == "PUNCT" and tt == "}":
                    idx += 1
                    break
                if tk == "PUNCT" and tt == ",":
                    idx += 1
                    continue
                if tk == "PUNCT" and tt == "...":
                    idx = _parse_pattern(idx, stop)
                    continue
                if tk == "PUNCT" and tt == "[":
                    # Computed property name `[expr]: target`
                    idx = _skip_expr_value(idx + 1, stop, {"]"})
                    if idx < stop and tokens[idx][1] == "]":
                        idx += 1
                    if idx < stop and tokens[idx][0] == "PUNCT" and tokens[idx][1] == ":":
                        idx = _parse_pattern(idx + 1, stop)
                    continue
                if tk in {"IDENT", "STRING", "NUMBER"}:
                    # Either `{ prop: target }` or shorthand `{ prop }` / `{ prop = default }`
                    if idx + 1 < stop and tokens[idx + 1] == ("PUNCT", ":", tokens[idx + 1][2], tokens[idx + 1][3]):
                        idx = _parse_pattern(idx + 2, stop)
                    else:
                        if tk == "IDENT" and tt not in _JS_KEYWORDS:
                            names.add(tt)
                        idx += 1
                        if idx < stop and tokens[idx][0] == "PUNCT" and tokens[idx][1] == "=":
                            idx = _skip_expr_value(idx + 1, stop, {",", "}"})
                    continue
                idx += 1
        elif k == "PUNCT" and t == "[":
            idx += 1
            while idx < stop:
                tk, tt, _, _ = tokens[idx]
                if tk == "PUNCT" and tt == "]":
                    idx += 1
                    break
                if tk == "PUNCT" and tt == ",":
                    idx += 1
                    continue
                next_idx = _parse_pattern(idx, stop)
                idx = next_idx if next_idx > idx else idx + 1
        # Optional default value `= expr`
        if idx < stop and tokens[idx][0] == "PUNCT" and tokens[idx][1] == "=":
            idx = _skip_expr_value(idx + 1, stop, {",", ")", "]", "}"})
        return idx

    while i < end_idx:
        k, t, _, _ = tokens[i]
        if k == "PUNCT" and t == ",":
            i += 1
            continue
        next_i = _parse_pattern(i, end_idx)
        i = next_i if next_i > i else i + 1
    return names


def _collect_js_defined_and_guarded_names(
    all_script_tokens: list[list[tuple[str, str, int, int]]],
) -> tuple[set[str], set[str]]:
    """Collect all defined identifier bindings and typeof/window-guarded globals across all inline scripts."""
    defined: set[str] = set()
    guarded: set[str] = set()

    for tokens in all_script_tokens:
        n = len(tokens)
        i = 0
        while i < n:
            kind, text, _, _ = tokens[i]

            # 1. `function [*] [name] (params)`
            if kind == "IDENT" and text == "function":
                j = i + 1
                if j < n and tokens[j][0] == "PUNCT" and tokens[j][1] == "*":
                    j += 1
                if j < n and tokens[j][0] == "IDENT" and tokens[j][1] not in _JS_KEYWORDS:
                    defined.add(tokens[j][1])
                    j += 1
                if j < n and tokens[j][0] == "PUNCT" and tokens[j][1] == "(":
                    close_p = _find_matching_paren(tokens, j)
                    if close_p > j:
                        defined.update(_extract_binding_identifiers(tokens, j + 1, close_p))
                i += 1
                continue

            # 2. `class Name`
            if kind == "IDENT" and text == "class":
                if i + 1 < n and tokens[i + 1][0] == "IDENT" and tokens[i + 1][1] not in _JS_KEYWORDS:
                    defined.add(tokens[i + 1][1])
                i += 1
                continue

            # 3. `const` / `let` / `var` declarations (including destructuring & comma lists)
            if kind == "IDENT" and text in {"const", "let", "var"}:
                j = i + 1
                while j < n:
                    # Parse one binding pattern
                    p_start = j
                    # Find end of binding pattern (stop at `=`, `,`, `;`, `in`, `of`, `)`, `}`)
                    depth = 0
                    while j < n:
                        tk, tt, _, _ = tokens[j]
                        if tk == "PUNCT" and tt in {"(", "[", "{", "${"}:
                            depth += 1
                        elif tk == "PUNCT" and tt in {")", "]", "}"}:
                            if depth == 0:
                                break
                            depth -= 1
                        elif depth == 0 and (
                            (tk == "PUNCT" and tt in {"=", ",", ";"})
                            or (tk == "IDENT" and tt in {"in", "of"})
                        ):
                            break
                        j += 1
                    defined.update(_extract_binding_identifiers(tokens, p_start, j))
                    if j >= n:
                        break
                    tk, tt, _, _ = tokens[j]
                    if tk == "PUNCT" and tt == "=":
                        # Skip initializer expression until top-level `,` or `;` or closing `)`/`}`
                        j += 1
                        init_depth = 0
                        prev_ln = tokens[j - 1][3]
                        while j < n:
                            ik, it, _, iln = tokens[j]
                            if ik == "PUNCT" and it in {"(", "[", "{", "${"}:
                                init_depth += 1
                            elif ik == "PUNCT" and it in {")", "]", "}"}:
                                if init_depth == 0:
                                    break
                                init_depth -= 1
                            elif init_depth == 0:
                                if ik == "PUNCT" and it in {",", ";"}:
                                    break
                                # ASI heuristic: new statement keyword on a new line
                                if (
                                    iln > prev_ln
                                    and ik == "IDENT"
                                    and it in {"const", "let", "var", "function", "class", "if", "for", "while", "return", "switch", "try", "export", "import"}
                                ):
                                    break
                            prev_ln = iln
                            j += 1
                    if j < n and tokens[j][0] == "PUNCT" and tokens[j][1] == ",":
                        j += 1
                        continue
                    break
                i += 1
                continue

            # 4. `catch (err)`
            if kind == "IDENT" and text == "catch":
                if i + 1 < n and tokens[i + 1][0] == "PUNCT" and tokens[i + 1][1] == "(":
                    close_p = _find_matching_paren(tokens, i + 1)
                    if close_p > i + 1:
                        defined.update(_extract_binding_identifiers(tokens, i + 2, close_p))
                i += 1
                continue

            # 5. `import ...`
            if kind == "IDENT" and text == "import":
                j = i + 1
                while j < n:
                    tk, tt, _, _ = tokens[j]
                    if tk == "IDENT" and tt == "from":
                        break
                    if tk == "PUNCT" and tt == ";":
                        break
                    if tk == "IDENT" and tt == "as" and j + 1 < n and tokens[j + 1][0] == "IDENT":
                        defined.add(tokens[j + 1][1])
                        j += 2
                        continue
                    if tk == "IDENT" and tt not in _JS_KEYWORDS:
                        # Skip original name if followed by `as`
                        if not (j + 1 < n and tokens[j + 1][0] == "IDENT" and tokens[j + 1][1] == "as"):
                            defined.add(tt)
                    j += 1
                i += 1
                continue

            # 6. `typeof IDENT` feature-detection guard
            if kind == "IDENT" and text == "typeof":
                if i + 1 < n and tokens[i + 1][0] == "IDENT" and tokens[i + 1][1] not in _JS_KEYWORDS:
                    guarded.add(tokens[i + 1][1])
                i += 1
                continue

            # 7. `window.foo` / `globalThis.foo` / `self.foo` (assignment or guard)
            if kind == "IDENT" and text in {"window", "globalThis", "self"}:
                if (
                    i + 2 < n
                    and tokens[i + 1][0] == "PUNCT"
                    and tokens[i + 1][1] in {".", "?."}
                    and tokens[i + 2][0] == "IDENT"
                ):
                    prop_name = tokens[i + 2][1]
                    if i + 3 < n and tokens[i + 3][0] == "PUNCT" and tokens[i + 3][1] == "=":
                        defined.add(prop_name)
                    else:
                        guarded.add(prop_name)
                i += 1
                continue

            # 8. Arrow functions: `ident =>` or `(params) =>`
            if kind == "PUNCT" and text == "=>":
                if i - 1 >= 0:
                    pk, pt, _, _ = tokens[i - 1]
                    if pk == "IDENT" and pt not in _JS_KEYWORDS:
                        defined.add(pt)
                    elif pk == "PUNCT" and pt == ")":
                        # Walk backwards to find matching '('
                        depth = 0
                        k = i - 1
                        while k >= 0:
                            ck, ct, _, _ = tokens[k]
                            if ck == "PUNCT":
                                if ct == ")":
                                    depth += 1
                                elif ct == "(":
                                    depth -= 1
                                    if depth == 0:
                                        defined.update(_extract_binding_identifiers(tokens, k + 1, i - 1))
                                        break
                            k -= 1
                i += 1
                continue

            # 9. Bare assignment `ident = ...` (sloppy-mode global or reassigned helper)
            if (
                kind == "IDENT"
                and text not in _JS_KEYWORDS
                and i + 1 < n
                and tokens[i + 1][0] == "PUNCT"
                and tokens[i + 1][1] == "="
                and (i == 0 or not (tokens[i - 1][0] == "PUNCT" and tokens[i - 1][1] in {".", "?."}))
            ):
                defined.add(text)
                i += 1
                continue

            # 10. Class / object shorthand method parameters: `methodName(params) {`
            if (
                kind == "IDENT"
                and text not in _JS_KEYWORDS
                and i + 1 < n
                and tokens[i + 1][0] == "PUNCT"
                and tokens[i + 1][1] == "("
            ):
                close_p = _find_matching_paren(tokens, i + 1)
                if close_p > i + 1 and close_p + 1 < n and tokens[close_p + 1][0] == "PUNCT" and tokens[close_p + 1][1] == "{":
                    defined.update(_extract_binding_identifiers(tokens, i + 2, close_p))

            i += 1

    return defined, guarded


def _offset_in_spans(offset: int, spans: list[tuple[int, int]] | None) -> bool:
    if spans is None:
        return True
    for start, end in spans:
        if start <= offset < end:
            return True
    return False


def _run_node_syntax_only_check(html: str) -> tuple[bool, list[str], list[str]]:
    """Run lightweight `new vm.Script` syntax compilation via Node if available.
    Returns (used_node, syntax_issues, warnings)."""
    node_bin = shutil.which("node")
    if not node_bin:
        return False, [], []
    try:
        proc = subprocess.run(
            [node_bin, "-e", _NODE_SYNTAX_ONLY_SCRIPT],
            input=html,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return False, [], [f"Node 语法检查异常，已降级为纯 Python 词法括号检查"]
        data = json.loads(proc.stdout)
        return True, list(data.get("issues") or [])[:8], []
    except Exception as exc:
        return False, [], [f"Node 语法检查不可用（{exc}），已降级为纯 Python 词法括号检查"]


def post_write_static_check_space_app_html(
    html: str,
    *,
    changed_spans: list[tuple[int, int]] | None = None,
    pre_verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Lightweight post-write static check for app.html:
    (a) Inline <script> syntax check (Node vm.Script when available, else pure-Python lexer/bracket/tag check).
    (b) Undefined bare function call detection in newly added code (full-file defs vs added bare calls,
        conservative allowlist & structural exclusions to prevent false positives).

    Never raises; returns structured diagnostics for the model.
    """
    content = html if isinstance(html, str) else str(html or "")
    warnings: list[str] = []
    syntax_issues: list[str] = []

    # 1. HTML tag / <script> closure balance
    syntax_issues.extend(_check_html_script_tag_balance(content))

    # 2. Extract and lex all inline JS <script> blocks
    scripts = _extract_inline_js_scripts(content)
    all_script_tokens: list[list[tuple[str, str, int, int]]] = []
    scanner_syntax_issues: list[str] = []
    for idx, sc in enumerate(scripts, start=1):
        toks, sc_issues = _scan_js_script(
            sc["body"],
            base_offset=sc["start_offset"],
            base_line=sc["start_line"],
        )
        all_script_tokens.append(toks)
        for msg in sc_issues:
            scanner_syntax_issues.append(f"内联 script #{idx} 语法异常：{msg}")

    # 3. Choose syntax verification engine:
    #    - Reuse pre_verification when it already compiled with node_vm and passed (zero extra subprocess cost)
    #    - Otherwise try Node syntax-only compile when available; degrade to pure-Python scanner if Node absent
    pre_engine = str((pre_verification or {}).get("engine") or "")
    pre_ok = bool((pre_verification or {}).get("ok"))
    if pre_engine == "node_vm" and pre_ok:
        engine = "node_vm+static"
        # Still surface any unclosed HTML <script> tag caught above
    else:
        used_node, node_issues, node_warnings = _run_node_syntax_only_check(content)
        warnings.extend(node_warnings)
        if used_node:
            engine = "node_syntax+static"
            syntax_issues.extend(node_issues)
        else:
            engine = "static_scanner"
            if not shutil.which("node"):
                warnings.append("运行环境未检测到 Node.js，内联 script 语法检查已降级为纯 Python 词法与括号/标签配平校验")
            syntax_issues.extend(scanner_syntax_issues)

    # 4. Undefined bare function call check (full-file defined symbols vs newly added bare calls)
    defined_names, guarded_names = _collect_js_defined_and_guarded_names(all_script_tokens)
    undefined_hits: list[dict[str, Any]] = []
    seen_undef: set[str] = set()

    for tokens in all_script_tokens:
        n = len(tokens)
        for i, (kind, name, abs_offset, line) in enumerate(tokens):
            if kind != "IDENT":
                continue
            if name in _JS_KEYWORDS or name in _JS_BUILTIN_AND_GLOBAL_FUNCTIONS:
                continue
            if name in defined_names or name in guarded_names:
                continue
            # Must be immediately followed by '('
            if i + 1 >= n or tokens[i + 1][0] != "PUNCT" or tokens[i + 1][1] != "(":
                continue
            # Exclude method/property calls (`obj.fn()` / `obj?.fn()`) and declaration/constructor prefixes
            if i > 0:
                pk, pt, _, _ = tokens[i - 1]
                if pk == "PUNCT" and pt in {".", "?."}:
                    continue
                if pk == "IDENT" and pt in {"function", "class", "new", "get", "set", "async"}:
                    continue
                if pk == "PUNCT" and pt == "*" and i >= 2 and tokens[i - 2][0] == "IDENT" and tokens[i - 2][1] == "function":
                    continue
            # Exclude method definitions `foo(...) {`
            close_p = _find_matching_paren(tokens, i + 1)
            if close_p != -1 and close_p + 1 < n:
                nk, nt, _, _ = tokens[close_p + 1]
                if nk == "PUNCT" and nt == "{":
                    continue
            # Scope to newly added/changed spans when provided
            if not _offset_in_spans(abs_offset, changed_spans):
                continue
            if name in seen_undef:
                continue
            seen_undef.add(name)
            undefined_hits.append({"name": name, "line": line})
            if len(undefined_hits) >= 12:
                break
        if len(undefined_hits) >= 12:
            break

    undef_issues = [
        f"新增代码调用了未定义函数 `{h['name']}()`（第 {h['line']} 行），请补齐定义或修正函数名"
        for h in undefined_hits
    ]
    all_issues = [*syntax_issues[:8], *undef_issues]
    ok = len(all_issues) == 0

    result: dict[str, Any] = {
        "ok": ok,
        "engine": engine,
        "scripts_checked": len(scripts),
        "syntax_ok": len(syntax_issues) == 0,
        "syntax_issues": syntax_issues[:8],
        "undefined_functions": [h["name"] for h in undefined_hits],
        "undefined_function_details": undefined_hits,
        "issues": all_issues,
        "warnings": warnings[:6],
    }
    if not ok:
        result["action_required"] = (
            "⚠️ 落盘后静态检查发现以下问题，请立即使用 patch_space_app 修复后再结束任务，不得假装已完成："
            + "；".join(all_issues)
        )
    return result
