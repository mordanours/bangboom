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
    <div className="h-full flex flex-col min-h-0 bg-[#faf9f5]">
      {/* Sub-header toolbar */}
      <div className="shrink-0 flex flex-wrap items-center justify-between gap-2 px-5 py-2.5 bg-[#faf9f5] border-b border-[#dedcd1]">
        <div className="flex items-center gap-2 min-w-0">
          <span className={hasApp ? "badge-new" : "related-dots"}>
            {hasApp ? "LIVE APP" : "···"}
          </span>
          <span className="font-mono-label text-[11px] text-[#5e5d59] truncate">
            {hasApp ? `SPACE APP · ${space.slug}` : `EDITORIAL OVERVIEW · ${space.slug}`}
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {hasApp && (
            <button
              type="button"
              onClick={triggerGenerateApp}
              className="btn-small"
              title="让 AI 升级当前微应用"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>AI 迭代</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => void api.exportSpacePackage(space.id, space.slug, "html")}
            className="btn-icon"
            title="导出为单文件 HTML 空间包（可丢给豆包/Kimi 迭代后再导回）"
          >
            <Download className="w-3.5 h-3.5" />
          </button>
          {onOpenImportForSpace && (
            <button
              type="button"
              onClick={() => onOpenImportForSpace(space.id)}
              className="btn-icon"
              title="从外部 AI 导入 HTML / JSON 覆盖更新当前空间"
            >
              <Upload className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={() => loadApp(space.id)}
            className="btn-icon"
            title="刷新微应用"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            onClick={() => {
              if (!editorOpen && !htmlDraft.trim()) {
                setHtmlDraft(rawHtml || STARTER_HTML_TEMPLATE);
              }
              setEditorOpen((v) => !v);
            }}
            className={editorOpen ? "nav-pill-active" : "btn-small"}
          >
            <Code2 className="w-3.5 h-3.5" />
            <span>{editorOpen ? "返回预览" : "HTML 源码"}</span>
          </button>
        </div>
      </div>

      {error && (
        <div className="shrink-0 mx-5 mt-3 rounded-[8px] bg-[#e8e6dc] border border-[#c2c0b6] px-4 py-2.5 text-[13px] text-[#141413] flex items-center justify-between gap-2">
          <span>{error}</span>
          <button type="button" onClick={() => setReloadTick((t) => t + 1)} className="btn-small">
            重试
          </button>
        </div>
      )}

      {/* Main Body: Raw HTML Drawer OR Live Sandboxed Iframe OR Editorial Overview */}
      <div className="flex-1 min-h-0 relative">
        {editorOpen ? (
          <div className="h-full flex flex-col p-5 gap-3 bg-[#faf9f5]">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[#dedcd1]">
              <div>
                <div className="font-mono-label text-[11px] text-[#141413]">
                  RAW APP.HTML · SANDBOXED IFRAME
                </div>
                <div className="text-[12px] text-[#5e5d59] mt-0.5">
                  页面运行于 <span className="code-chip">sandbox="allow-scripts"</span> 隔离沙箱中，可通过{" "}
                  <span className="code-chip">window.MuseSpace</span> 与空间数据双向联动。
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setHtmlDraft(STARTER_HTML_TEMPLATE)}
                  className="btn-small"
                >
                  填入参考模板
                </button>
                <button
                  type="button"
                  onClick={() => setEditorOpen(false)}
                  className="btn-icon"
                  title="关闭"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  disabled={savingHtml}
                  onClick={handleSaveRawHtml}
                  className="btn-primary !h-[28px] !px-3.5 !text-[13px] !rounded-[8px]"
                >
                  {savingHtml ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Save className="w-3.5 h-3.5" />
                  )}
                  <span>保存并运行</span>
                </button>
              </div>
            </div>
            <textarea
              value={htmlDraft}
              onChange={(e) => setHtmlDraft(e.target.value)}
              spellCheck={false}
              placeholder="在此粘贴或编写空间专属 app.html..."
              className="flex-1 min-h-0 w-full resize-none rounded-[12px] bg-[#141413] text-[#faf9f5] border border-[#3d3d3a] p-4 font-mono text-[12.5px] leading-[1.65] focus:outline-none"
            />
          </div>
        ) : loading && !hasApp ? (
          <div className="h-full flex items-center justify-center font-mono-label text-[12px] text-[#87867f]">
            LOADING SPACE MICRO-APP...
          </div>
        ) : hasApp ? (
          <iframe
            ref={iframeRef}
            title={`${space.name} 微应用`}
            sandbox="allow-scripts"
            srcDoc={srcDoc}
            className="w-full h-full border-0 bg-[#faf9f5]"
          />
        ) : (
          /* Clean Anthropic-editorial Space Overview when !has_app */
          <div className="h-full overflow-y-auto px-5 sm:px-8 py-7 pb-12">
            <div className="max-w-[820px] mx-auto space-y-8">
              {/* Hero Statement */}
              <section className="pb-7 border-b border-[#dedcd1] space-y-4">
                <div className="flex items-center gap-2">
                  <span className="related-dots">···</span>
                  <span className="font-mono-label text-[11px] text-[#87867f]">
                    SPACE OVERVIEW · {space.slug}
                  </span>
                </div>

                <h1 className="text-[28px] sm:text-[34px] leading-[1.24] tracking-[-0.4px] text-[#141413]">
                  <span className="font-sans-ui font-semibold">{space.name}。</span>
                  <span className="font-serif-editorial font-normal">
                    {space.description ||
                      "这里是围绕该主题的专属工作台，沉淀推进清单、结构化文档与东八区提醒。"}
                  </span>
                </h1>

                <div className="flex flex-wrap items-center gap-3 pt-1">
                  <button
                    type="button"
                    onClick={triggerGenerateApp}
                    className="btn-primary"
                  >
                    <Sparkles className="w-4 h-4" />
                    <span>让 AI 为此空间生成专属微应用</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setHtmlDraft(STARTER_HTML_TEMPLATE);
                      setEditorOpen(true);
                    }}
                    className="btn-secondary"
                  >
                    <Code2 className="w-4 h-4" />
                    <span>编写自定义 HTML</span>
                  </button>
                </div>
              </section>

              {/* Key Facts if any */}
              {keyFacts.length > 0 && (
                <section className="space-y-2.5">
                  <div className="pb-2 border-b border-[#dedcd1] font-mono-label text-[11px] text-[#87867f]">
                    KEY CONSENSUS
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {keyFacts.map((fact, idx) => (
                      <div
                        key={idx}
                        className="rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] px-4 py-3 font-serif-editorial text-[15px] text-[#141413] leading-[1.55]"
                      >
                        {fact}
                      </div>
                    ))}
                  </div>
                </section>
              )}

              {/* Checklist */}
              <section className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-6 space-y-3">
                <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between">
                  <span className="font-mono-label text-[11px] text-[#141413]">
                    {String(checklist.filter((c) => c.done).length).padStart(2, "0")} /{" "}
                    {String(checklist.length).padStart(2, "0")}{" "}
                    <span className="text-[#87867f]">CHECKLIST</span>
                  </span>
                </div>

                {checklist.length === 0 ? (
                  <div className="py-2 font-serif-editorial text-[14px] text-[#5e5d59]">
                    暂无待办清单，可在下方添加或让 AI 自动梳理。
                  </div>
                ) : (
                  <div>
                    {checklist.map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => handleToggleChecklist(item.id)}
                        className="w-full text-left py-2.5 border-b border-[#dedcd1] last:border-b-0 flex items-start gap-2.5 hover:bg-[#e8e6dc]/45 px-1 transition-colors"
                      >
                        <span className="mt-0.5 text-[#141413] shrink-0">
                          {item.done ? (
                            <CheckSquare className="w-4 h-4" />
                          ) : (
                            <Square className="w-4 h-4 text-[#87867f]" />
                          )}
                        </span>
                        <span
                          className={`text-[14px] leading-[1.5] ${
                            item.done ? "line-through text-[#87867f]" : "text-[#141413]"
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
                    placeholder="新增推进清单项..."
                    className="flex-1 h-[34px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[#141413] focus:outline-none focus:border-[#141413]"
                  />
                  <button type="submit" className="btn-small !h-[34px]">
                    <Plus className="w-3.5 h-3.5" />
                    <span>添加</span>
                  </button>
                </form>
              </section>

              {/* Artifacts & Reminders Grid */}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                <section>
                  <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between">
                    <span className="font-mono-label text-[11px] text-[#141413]">
                      {String(spaceArtifacts.length).padStart(2, "0")}{" "}
                      <span className="text-[#87867f]">ARTIFACTS</span>
                    </span>
                  </div>
                  {spaceArtifacts.length === 0 ? (
                    <div className="py-5 text-[13px] text-[#87867f]">暂无关联文档</div>
                  ) : (
                    <div>
                      {spaceArtifacts.map((art) => (
                        <button
                          key={art.id}
                          type="button"
                          onClick={() => onOpenArtifact(art.id)}
                          className="w-full text-left py-3 border-b border-[#dedcd1] flex items-start justify-between gap-2.5 hover:bg-[#f5f4ed]/70 px-1 transition-colors"
                        >
                          <div className="min-w-0 flex items-start gap-2.5">
                            <FileText className="w-4 h-4 text-[#5e5d59] mt-0.5 shrink-0" />
                            <div className="min-w-0">
                              <div className="text-[14px] font-medium text-[#141413] truncate">
                                {art.title}
                              </div>
                              {art.summary && (
                                <div className="text-[12px] text-[#5e5d59] truncate mt-0.5">
                                  {art.summary}
                                </div>
                              )}
                            </div>
                          </div>
                          <ArrowRight className="w-3.5 h-3.5 text-[#87867f] mt-1 shrink-0" />
                        </button>
                      ))}
                    </div>
                  )}
                </section>

                <section>
                  <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between">
                    <span className="font-mono-label text-[11px] text-[#141413]">
                      {String(spaceReminders.length).padStart(2, "0")}{" "}
                      <span className="text-[#87867f]">REMINDERS</span>
                    </span>
                    {onOpenActivity && (
                      <button
                        type="button"
                        onClick={onOpenActivity}
                        className="text-[12px] text-[#5e5d59] hover:text-[#141413]"
                      >
                        管理 →
                      </button>
                    )}
                  </div>
                  {spaceReminders.length === 0 ? (
                    <div className="py-5 text-[13px] text-[#87867f]">暂无关联提醒</div>
                  ) : (
                    <div>
                      {spaceReminders.map((rem) => (
                        <div
                          key={rem.id}
                          className="py-3 border-b border-[#dedcd1] flex items-start gap-2.5"
                        >
                          <Bell className="w-4 h-4 text-[#5e5d59] mt-0.5 shrink-0" />
                          <div className="min-w-0 flex-1">
                            <div className="text-[14px] font-medium text-[#141413] truncate">
                              {rem.title}
                            </div>
                            <div className="font-mono-label text-[10px] text-[#87867f] mt-0.5">
                              {rem.trigger_at.replace("T", " ").slice(0, 16)} · {rem.status}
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
