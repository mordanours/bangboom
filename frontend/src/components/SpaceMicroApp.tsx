import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Bell,
  CheckSquare,
  Code2,
  Download,
  FileText,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  Sparkles,
  Square,
  Upload,
  X,
} from "lucide-react";
import { ApiError, api } from "../lib/api";
import { formatWhen } from "../lib/format";
import type { ChecklistItem, SpaceItem } from "../lib/types";

interface Props {
  space: SpaceItem;
  appVersion: number;
  onOpenArtifact: (artifactId: string) => void;
  onUpdateSpace: (payload: { board?: Record<string, unknown>; memory_md?: string }) => Promise<void>;
  onSendPromptToSpace: (prompt: string) => void;
  onOpenActivity?: () => void;
  onOpenImportForSpace?: (spaceId: string) => void;
}

const STARTER_HTML_TEMPLATE = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    :root {
      --bg: #faf9f5;
      --card: #f5f4ed;
      --strong: #e8e6dc;
      --ink: #141413;
      --muted: #5e5d59;
      --hairline: #dedcd1;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 28px 24px 48px;
      background: var(--bg);
      color: var(--ink);
      font-family: Inter, -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif;
    }
    .wrap { max-width: 820px; margin: 0 auto; }
    .kicker { font-family: "JetBrains Mono", monospace; font-size: 11px; color: #87867f; letter-spacing: 0.08em; text-transform: uppercase; }
    h1 { font-size: 28px; line-height: 1.25; margin: 8px 0 18px; }
    .serif { font-family: "Source Serif 4", Georgia, serif; font-weight: 400; color: var(--muted); }
    .card { background: var(--card); border: 1px solid var(--hairline); border-radius: 12px; padding: 20px; margin-bottom: 16px; }
    .row { display: flex; align-items: center; justify-content: space-between; padding: 10px 0; border-bottom: 1px solid var(--hairline); gap: 12px; }
    .row:last-child { border-bottom: none; }
    button { background: var(--ink); color: var(--bg); border: 1px solid var(--ink); border-radius: 8px; padding: 6px 14px; font-size: 13px; cursor: pointer; }
    button.ghost { background: var(--strong); color: var(--ink); border-color: var(--hairline); }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="kicker" id="kicker">SPACE MICRO-APP</div>
    <h1 id="title"></h1>
    <div class="card">
      <div class="kicker" style="margin-bottom:8px;">CHECKLIST</div>
      <div id="checklist"></div>
    </div>
    <div class="card">
      <div class="kicker" style="margin-bottom:8px;">ARTIFACTS</div>
      <div id="artifacts"></div>
    </div>
  </div>
  <script>
    const d = window.__MUSE_SPACE_DATA__ || {};
    document.getElementById("kicker").textContent = "SPACE · " + ((d.space && d.space.slug) || "");
    document.getElementById("title").innerHTML =
      "<span>" + ((d.space && d.space.name) || "") + "。</span>" +
      "<span class='serif'>" + ((d.space && d.space.description) || "") + "</span>";
    const cl = document.getElementById("checklist");
    (d.checklist || []).forEach(function (item) {
      const div = document.createElement("div");
      div.className = "row";
      const label = document.createElement("span");
      label.textContent = (item.done ? "✓ " : "○ ") + item.text;
      if (item.done) label.style.textDecoration = "line-through";
      const btn = document.createElement("button");
      btn.className = "ghost";
      btn.textContent = item.done ? "撤销" : "完成";
      btn.onclick = function () { window.MuseSpace.toggleChecklist(item.id); };
      div.appendChild(label);
      div.appendChild(btn);
      cl.appendChild(div);
    });
    const arts = document.getElementById("artifacts");
    (d.artifacts || []).forEach(function (art) {
      const div = document.createElement("div");
      div.className = "row";
      const label = document.createElement("span");
      label.textContent = art.title;
      const btn = document.createElement("button");
      btn.className = "ghost";
      btn.textContent = "打开 →";
      btn.onclick = function () { window.MuseSpace.openArtifact(art.id); };
      div.appendChild(label);
      div.appendChild(btn);
      arts.appendChild(div);
    });
  </script>
</body>
</html>`;

function buildSpacePayload(space: SpaceItem) {
  return {
    space: {
      id: space.id,
      slug: space.slug,
      name: space.name,
      description: space.description,
      updated_at: space.updated_at,
    },
    checklist: space.board?.checklist || [],
    key_facts: space.board?.key_facts || [],
    app_state: space.board?.app_state || {},
    artifacts: (space.artifacts || []).map((a) => ({
      id: a.id,
      title: a.title,
      summary: a.summary,
      mime_type: a.mime_type,
      size_bytes: a.size_bytes,
      updated_at: a.updated_at,
    })),
    reminders: (space.reminders || []).map((r) => ({
      id: r.id,
      title: r.title,
      detail: r.detail,
      trigger_at: r.trigger_at,
      kind: r.kind,
      status: r.status,
    })),
  };
}

function buildInjectedSrcDoc(html: string, space: SpaceItem): string {
  const spaceData = buildSpacePayload(space);

  const safeJson = JSON.stringify(spaceData)
    .replace(/</g, "\\u003c")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
  const safeSpaceId = JSON.stringify(space.id).replace(/</g, "\\u003c");

  const bridgeScript = `<script>
(function(){
  window.__MUSE_SPACE_DATA__ = ${safeJson};
  var __SPACE_ID__ = ${safeSpaceId};
  function __post(action, payload){
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({
        __muse_space_bridge__: true,
        spaceId: __SPACE_ID__,
        action: action,
        payload: payload || {}
      }, "*");
    }
  }
  window.addEventListener("message", function(event){
    var msg = event && event.data;
    if (msg && typeof msg === "object" && msg.__muse_space_data_sync__ === true && msg.spaceId === __SPACE_ID__ && msg.data) {
      window.__MUSE_SPACE_DATA__ = msg.data;
    }
  });
  window.MuseSpace = {
    getData: function(){ return window.__MUSE_SPACE_DATA__; },
    toggleChecklist: function(id){ __post("toggleChecklist", { id: String(id || "") }); },
    addChecklist: function(text){ __post("addChecklist", { text: String(text || "") }); },
    openArtifact: function(id){ __post("openArtifact", { id: String(id || "") }); },
    sendPromptToSpace: function(prompt){ __post("sendPromptToSpace", { prompt: String(prompt || "") }); },
    saveAppState: function(keyOrObj, value){
      if (arguments.length <= 1 && keyOrObj && typeof keyOrObj === "object" && !Array.isArray(keyOrObj)) {
        __post("saveAppState", { merge: keyOrObj });
      } else {
        __post("saveAppState", { key: String(keyOrObj || ""), value: value });
      }
    }
  };
})();
</script>`;

  const headMatch = html.match(/<head[^>]*>/i);
  if (headMatch && headMatch.index !== undefined) {
    const insertAt = headMatch.index + headMatch[0].length;
    return html.slice(0, insertAt) + bridgeScript + html.slice(insertAt);
  }
  const htmlMatch = html.match(/<html[^>]*>/i);
  if (htmlMatch && htmlMatch.index !== undefined) {
    const insertAt = htmlMatch.index + htmlMatch[0].length;
    return html.slice(0, insertAt) + `<head>${bridgeScript}</head>` + html.slice(insertAt);
  }
  return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8" /><meta name="viewport" content="width=device-width, initial-scale=1" />${bridgeScript}</head><body>${html}</body></html>`;
}

export function SpaceMicroApp({
  space,
  appVersion,
  onOpenArtifact,
  onUpdateSpace,
  onSendPromptToSpace,
  onOpenActivity,
  onOpenImportForSpace,
}: Props) {
  const [loading, setLoading] = useState(true);
  const [hasApp, setHasApp] = useState(false);
  const [rawHtml, setRawHtml] = useState("");
  const [htmlDraft, setHtmlDraft] = useState("");
  const [editorOpen, setEditorOpen] = useState(false);
  const [savingHtml, setSavingHtml] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newChecklistText, setNewChecklistText] = useState("");
  const [reloadTick, setReloadTick] = useState(0);

  const iframeRef = useRef<HTMLIFrameElement>(null);
  const spaceRef = useRef(space);
  spaceRef.current = space;
  const callbacksRef = useRef({ onOpenArtifact, onUpdateSpace, onSendPromptToSpace });
  callbacksRef.current = { onOpenArtifact, onUpdateSpace, onSendPromptToSpace };

  const loadApp = useCallback(async (spaceId: string) => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getSpaceApp(spaceId);
      setHasApp(Boolean(res.has_app && res.html?.trim()));
      setRawHtml(res.html || "");
      setHtmlDraft(res.html || "");
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setHasApp(false);
        setRawHtml("");
        setHtmlDraft("");
      } else {
        setError(err instanceof Error ? err.message : "加载空间微应用失败");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const run = async () => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.getSpaceApp(space.id);
        if (!active) return;
        setHasApp(Boolean(res.has_app && res.html?.trim()));
        setRawHtml(res.html || "");
        setHtmlDraft(res.html || "");
      } catch (err) {
        if (!active) return;
        if (err instanceof ApiError && err.status === 404) {
          setHasApp(false);
          setRawHtml("");
          setHtmlDraft("");
        } else {
          setError(err instanceof Error ? err.message : "加载空间微应用失败");
        }
      } finally {
        if (active) setLoading(false);
      }
    };
    run();
    return () => {
      active = false;
    };
  }, [space.id, appVersion, reloadTick]);

  useEffect(() => {
    const handleMessage = (event: MessageEvent) => {
      if (!iframeRef.current || event.source !== iframeRef.current.contentWindow) return;
      const msg = event.data as Record<string, unknown> | null;
      if (!msg || typeof msg !== "object" || msg.__muse_space_bridge__ !== true) return;
      const curSpace = spaceRef.current;
      if (msg.spaceId !== curSpace.id) return;

      const action = typeof msg.action === "string" ? msg.action : "";
      const payload =
        msg.payload && typeof msg.payload === "object"
          ? (msg.payload as Record<string, unknown>)
          : {};
      const cbs = callbacksRef.current;

      if (action === "toggleChecklist") {
        const id = typeof payload.id === "string" ? payload.id : "";
        if (!id) return;
        const checklist: ChecklistItem[] = curSpace.board?.checklist || [];
        const next = checklist.map((c) => (c.id === id ? { ...c, done: !c.done } : c));
        cbs.onUpdateSpace({ board: { ...curSpace.board, checklist: next } }).catch(() => {});
      } else if (action === "addChecklist") {
        const text = typeof payload.text === "string" ? payload.text.trim() : "";
        if (!text) return;
        const checklist: ChecklistItem[] = curSpace.board?.checklist || [];
        const next: ChecklistItem[] = [
          ...checklist,
          { id: `chk_${Date.now()}`, text, done: false },
        ];
        cbs.onUpdateSpace({ board: { ...curSpace.board, checklist: next } }).catch(() => {});
      } else if (action === "openArtifact") {
        const id = typeof payload.id === "string" ? payload.id.trim() : "";
        if (id) cbs.onOpenArtifact(id);
      } else if (action === "sendPromptToSpace") {
        const prompt = typeof payload.prompt === "string" ? payload.prompt.trim() : "";
        if (prompt) cbs.onSendPromptToSpace(prompt);
      } else if (action === "saveAppState") {
        const forbidden = new Set(["__proto__", "constructor", "prototype"]);
        const currentAppState =
          curSpace.board?.app_state && typeof curSpace.board.app_state === "object"
            ? (curSpace.board.app_state as Record<string, unknown>)
            : {};
        let nextState: Record<string, unknown> | null = null;
        if (payload.merge && typeof payload.merge === "object" && !Array.isArray(payload.merge)) {
          const patch: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(payload.merge as Record<string, unknown>)) {
            if (!forbidden.has(k) && v !== undefined) patch[k] = v;
          }
          nextState = { ...currentAppState, ...patch };
        } else {
          const key = typeof payload.key === "string" ? payload.key.trim() : "";
          if (key && !forbidden.has(key) && payload.value !== undefined) {
            nextState = { ...currentAppState, [key]: payload.value };
          }
        }
        if (!nextState) return;
        cbs.onUpdateSpace({ board: { ...curSpace.board, app_state: nextState } }).catch(() => {});
      }
    };

    window.addEventListener("message", handleMessage);
    return () => window.removeEventListener("message", handleMessage);
  }, []);

  // Only rebuild srcDoc (which reloads the iframe) when HTML content, space identity, or explicit reload changes.
  // Live board/app_state mutations sync via postMessage without resetting user navigation inside the micro-app.
  const srcDoc = useMemo(() => {
    if (!hasApp || !rawHtml.trim()) return "";
    return buildInjectedSrcDoc(rawHtml, spaceRef.current);
  }, [hasApp, rawHtml, space.id, appVersion, reloadTick]);

  useEffect(() => {
    const win = iframeRef.current?.contentWindow;
    if (!win || !hasApp) return;
    win.postMessage(
      {
        __muse_space_data_sync__: true,
        spaceId: space.id,
        data: buildSpacePayload(space),
      },
      "*"
    );
  }, [hasApp, space]);

  const checklist: ChecklistItem[] = space.board?.checklist || [];
  const keyFacts: string[] = space.board?.key_facts || [];
  const spaceArtifacts = space.artifacts || [];
  const spaceReminders = space.reminders || [];

  const handleToggleChecklist = async (id: string) => {
    const next = checklist.map((c) => (c.id === id ? { ...c, done: !c.done } : c));
    await onUpdateSpace({ board: { ...space.board, checklist: next } });
  };

  const handleAddChecklist = async (e: FormEvent) => {
    e.preventDefault();
    const text = newChecklistText.trim();
    if (!text) return;
    setNewChecklistText("");
    const next: ChecklistItem[] = [...checklist, { id: `chk_${Date.now()}`, text, done: false }];
    await onUpdateSpace({ board: { ...space.board, checklist: next } });
  };

  const handleSaveRawHtml = async () => {
    setSavingHtml(true);
    setError(null);
    try {
      const res = await api.saveSpaceApp(space.id, htmlDraft);
      setRawHtml(htmlDraft);
      setHasApp(Boolean(res.has_app && htmlDraft.trim()));
      setEditorOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存微应用 HTML 失败");
    } finally {
      setSavingHtml(false);
    }
  };

  const triggerGenerateApp = () => {
    onSendPromptToSpace(
      `请为当前空间「${space.name}」设计并生成一个专属的交互式微应用页面（调用 save_space_app 保存 app.html）。请遵循 Anthropic 极简编辑部风格（#faf9f5 米白纸面、#f5f4ed 燕麦卡片、#141413 墨黑文字、#dedcd1 细线、无阴影），并通过 window.__MUSE_SPACE_DATA__ 与 window.MuseSpace（toggleChecklist / addChecklist / openArtifact / sendPromptToSpace / saveAppState）联动本空间的清单、文档与提醒。`
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      {/* Slim outer toolbar */}
      <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line bg-canvas px-4 py-2 sm:px-5">
        <div className="flex min-w-0 items-center gap-2 text-[12.5px] text-subtle">
          <span className={`dot ${hasApp ? "is-ok" : ""}`} />
          <span>{hasApp ? "微应用" : "概览"}</span>
        </div>

        <div className="flex items-center gap-1">
          {hasApp && (
            <button
              type="button"
              onClick={triggerGenerateApp}
              className="btn-ghost"
              title="让助手重新生成或升级当前微应用"
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>重新生成</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => void api.exportSpacePackage(space.id, space.slug, "html")}
            className="btn-icon"
            aria-label="导出空间包"
            title="导出 HTML 空间包"
          >
            <Download className="h-3.5 w-3.5" />
          </button>
          {onOpenImportForSpace && (
            <button
              type="button"
              onClick={() => onOpenImportForSpace(space.id)}
              className="btn-icon"
              aria-label="导入覆盖"
              title="导入 HTML / JSON 覆盖更新"
            >
              <Upload className="h-3.5 w-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => loadApp(space.id)}
            className="btn-icon"
            aria-label="刷新"
            title="刷新"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            onClick={() => {
              if (!editorOpen && !htmlDraft.trim()) {
                setHtmlDraft(rawHtml || STARTER_HTML_TEMPLATE);
              }
              setEditorOpen((v) => !v);
            }}
            className={editorOpen ? "nav-pill-active" : "btn-ghost"}
          >
            <Code2 className="h-3.5 w-3.5" />
            <span>{editorOpen ? "返回预览" : "源码"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="mx-5 mt-3 flex shrink-0 items-center justify-between gap-2 rounded-[8px] border border-line-strong border-l-2 border-l-danger bg-oat-strong px-3.5 py-2 text-[12.5px] text-ink"
        >
          <span>{error}</span>
          <button type="button" onClick={() => setReloadTick((t) => t + 1)} className="btn-small">
            重试
          </button>
        </div>
      )}

      {/* Main Body: Raw HTML Editor OR Sandboxed Iframe OR Overview */}
      <div className="relative min-h-0 flex-1">
        {editorOpen ? (
          <div className="flex h-full flex-col gap-3 bg-canvas p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-2.5">
              <span className="title">编辑微应用源码</span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => setHtmlDraft(STARTER_HTML_TEMPLATE)}
                  className="btn-ghost"
                >
                  填入模板
                </button>
                <button
                  type="button"
                  onClick={() => setEditorOpen(false)}
                  className="btn-icon"
                  aria-label="关闭源码编辑"
                  title="关闭"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  disabled={savingHtml}
                  onClick={handleSaveRawHtml}
                  className="btn-primary !h-[28px] !rounded-[8px] !px-3.5 !text-[13px]"
                >
                  {savingHtml ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Save className="h-3.5 w-3.5" />
                  )}
                  <span>保存并运行</span>
                </button>
              </div>
            </div>
            <textarea
              value={htmlDraft}
              onChange={(e) => setHtmlDraft(e.target.value)}
              spellCheck={false}
              placeholder="在此编写空间专属 app.html..."
              className="num min-h-0 w-full flex-1 resize-none rounded-[12px] border border-line-dark bg-ink p-4 text-[12.5px] leading-[1.65] text-canvas focus:outline-none"
            />
          </div>
        ) : loading && !hasApp ? (
          <div className="mx-auto max-w-[760px] space-y-4 px-6 py-8">
            <div className="skeleton h-8 w-56" />
            <div className="skeleton h-28 w-full" />
            <div className="skeleton h-36 w-full" />
          </div>
        ) : hasApp ? (
          <iframe
            ref={iframeRef}
            title={`${space.name} 微应用`}
            sandbox="allow-scripts"
            srcDoc={srcDoc}
            className="h-full w-full border-0 bg-canvas"
          />
        ) : (
          /* Space overview when no micro-app yet */
          <div className="h-full overflow-y-auto px-5 py-7 pb-12 sm:px-8">
            <div className="mx-auto max-w-[780px] space-y-8">
              <section className="space-y-4 border-b border-line pb-6">
                <h1 className="text-[26px] leading-[1.3] tracking-[-0.35px] text-ink sm:text-[30px]">
                  <span className="font-sans-ui font-semibold">{space.name}。</span>
                  <span className="font-serif-editorial font-normal">
                    {space.description || "围绕此主题整理待办、文档与提醒。"}
                  </span>
                </h1>

                <div className="flex flex-wrap items-center gap-2.5">
                  <button type="button" onClick={triggerGenerateApp} className="btn-primary">
                    <Sparkles className="h-4 w-4" />
                    <span>生成专属微应用</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setHtmlDraft(STARTER_HTML_TEMPLATE);
                      setEditorOpen(true);
                    }}
                    className="btn-secondary"
                  >
                    <Code2 className="h-4 w-4" />
                    <span>编写 HTML</span>
                  </button>
                </div>
              </section>

              {keyFacts.length > 0 && (
                <section className="space-y-3">
                  <div className="section-head">
                    <span className="name">
                      核心共识
                      <span className="count">{keyFacts.length}</span>
                    </span>
                  </div>
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                    {keyFacts.map((fact, idx) => (
                      <div
                        key={idx}
                        className="rounded-[12px] border border-line bg-oat px-4 py-3 font-serif-editorial text-[14.5px] leading-[1.6] text-ink"
                      >
                        {fact}
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Checklist */}
              <section className="space-y-3">
                <div className="section-head">
                  <span className="name">
                    待办清单
                    {checklist.length > 0 && (
                      <span className="count">
                        {checklist.filter((c) => c.done).length}/{checklist.length}
                      </span>
                    )}
                  </span>
                </div>

                {checklist.length === 0 ? (
                  <div className="py-2 text-[13px] text-subtle">暂无待办</div>
                ) : (
                  <div>
                    {checklist.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => handleToggleChecklist(item.id)}
                        className="list-row !items-start"
                      >
                        <span className="mt-0.5 shrink-0 text-ink">
                          {item.done ? (
                            <CheckSquare className="h-4 w-4" />
                          ) : (
                            <Square className="h-4 w-4 text-subtle" />
                          )}
                        </span>
                        <span
                          className={`text-[14px] leading-[1.5] ${
                            item.done ? "text-subtle line-through" : "text-ink"
                          }`}
                        >
                          {item.text}
                        </span>
                      </button>
                    ))}
                  </div>
                )}

                <form onSubmit={handleAddChecklist} className="flex gap-2 pt-1">
                  <input
                    value={newChecklistText}
                    onChange={(e) => setNewChecklistText(e.target.value)}
                    placeholder="添加待办..."
                    className="field flex-1"
                  />
                  <button type="submit" className="btn-secondary">
                    <Plus className="h-3.5 w-3.5" />
                    <span>添加</span>
                  </button>
                </form>
              </section>

              {/* Artifacts & Reminders */}
              <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
                <section>
                  <div className="section-head">
                    <span className="name">
                      文档
                      {spaceArtifacts.length > 0 && (
                        <span className="count">{spaceArtifacts.length}</span>
                      )}
                    </span>
                  </div>
                  {spaceArtifacts.length === 0 ? (
                    <div className="py-4 text-[13px] text-subtle">暂无文档</div>
                  ) : (
                    <div>
                      {spaceArtifacts.map((art) => (
                        <button
                          key={art.id}
                          type="button"
                          onClick={() => onOpenArtifact(art.id)}
                          className="list-row"
                        >
                          <FileText className="h-4 w-4 shrink-0 text-subtle" />
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-[13.5px] font-medium text-ink">
                              {art.title}
                            </div>
                            {art.summary && (
                              <div className="mt-0.5 truncate text-[12px] text-subtle">
                                {art.summary}
                              </div>
                            )}
                          </div>
                          <ArrowRight className="h-3.5 w-3.5 shrink-0 text-subtle" />
                        </button>
                      ))}
                    </div>
                  )}
                </section>

                <section>
                  <div className="section-head">
                    <span className="name">
                      提醒
                      {spaceReminders.length > 0 && (
                        <span className="count">{spaceReminders.length}</span>
                      )}
                    </span>
                    {onOpenActivity && (
                      <button type="button" onClick={onOpenActivity} className="btn-ghost !px-2">
                        管理
                        <ArrowRight className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                  {spaceReminders.length === 0 ? (
                    <div className="py-4 text-[13px] text-subtle">暂无提醒</div>
                  ) : (
                    <div>
                      {spaceReminders.map((rem) => (
                        <div key={rem.id} className="list-row">
                          <Bell className="h-4 w-4 shrink-0 text-subtle" />
                          <div className="min-w-0 flex-1">
                            <div className="truncate text-[13.5px] text-ink">{rem.title}</div>
                            <div className="mt-0.5 text-[12px] text-subtle">
                              {formatWhen(rem.trigger_at)}
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
