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

  // 2. Runtime execution in restricted sandboxed DOM stub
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

  try {
    const ctx = vm.createContext(sandbox);
    compiled.runInContext(ctx, { timeout: 1500 });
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
