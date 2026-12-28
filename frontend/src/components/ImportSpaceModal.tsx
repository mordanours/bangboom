import { DragEvent, FormEvent, useEffect, useRef, useState } from "react";
import { Check, ChevronRight, Copy, FileCode2, Loader2, Upload, X } from "lucide-react";
import { api } from "../lib/api";
import { formatBytes } from "../lib/format";
import type { SpaceItem } from "../lib/types";
import { SegmentedControl } from "./SegmentedControl";

interface Props {
  open: boolean;
  spaces: SpaceItem[];
  defaultTargetSpaceId?: string | null;
  defaultTab?: "import" | "template";
  onClose: () => void;
  onImported: (space: SpaceItem, mode: "created" | "updated") => Promise<void>;
}

function buildFallbackTemplate(requirement: string): string {
  const req =
    requirement.trim() || "【在这里写下你想要的空间主题、核心功能、固定栏目和预置示例数据】";
  return `请你为我设计并生成一个可直接导入「BangBoom」的专属交互空间。
请严格输出 **一个完整的、自包含的单文件 HTML（不要拆成多个文件，不要省略代码，不要依赖需要编译的 React/Vue 脚手架）**，并遵守以下规范：

### 1. 必须内嵌空间元数据块
在 \`<head>\` 末尾加入如下 \`<script type="application/json" id="muse-space-manifest">\` 标签（必须是合法严格 JSON，不能含注释或尾逗号）：
{
  "schema_version": "mini-muse-space-v1",
  "name": "简短中文空间名（2-14字）",
  "slug": "ascii-kebab-case-slug",
  "icon": "Sparkles | BookOpen | FlaskConical | Target | Briefcase | Calendar | Heart | Code2 选其一",
  "description": "一句话说明空间用途",
  "key_facts": ["核心约束或预设规则1", "核心约束或预设规则2"],
  "checklist": ["初始待办1", "初始待办2", "初始待办3"],
  "memory_md": "# 空间名\\n\\n用 Markdown 简要写明背景与使用约定",
  "artifacts": [
    { "title": "可选配套参考文档标题", "summary": "一句话摘要", "content": "完整 Markdown 正文" }
  ],
  "reminders": []
}

### 2. 视觉与排版规范（极简暖纸编辑部风）
- 配色固定：页面底色 \`#faf9f5\`、卡片背景 \`#f5f4ed\`、主文字 \`#141413\`、次级文字 \`#5e5d59\`、弱提示 \`#87867f\`、分割细线 \`#dedcd1\`。
- 禁止炫酷渐变、霓虹色、大投影；依靠留白、1px 细线与清晰层级排版；支持手机端与桌面端自适应。
- 所有交互与文本使用简体中文。

### 3. 数据联动与状态持久化规范
- 页面运行在 \`<iframe sandbox="allow-scripts">\` 中，且需要同时支持在电脑浏览器直接双击预览：
  - 读取上下文时兼容：\`const SDATA = window.__MUSE_SPACE_DATA__ || {};\`
  - 优先从 \`SDATA.app_state\` 恢复状态（若为空对象 \`{}\` 则跳过并回退 \`try { localStorage } catch(e) {}\`）。
  - 保存状态时做判空调用：
    \`if (window.MuseSpace && typeof window.MuseSpace.saveAppState === 'function') { window.MuseSpace.saveAppState(stateSnapshot); }\`
    同时 \`try { localStorage.setItem(KEY, JSON.stringify(stateSnapshot)); } catch(e) {}\`。
  - 如页面提供待办勾选/添加或文档打开按钮，分别判空调用 \`window.MuseSpace.toggleChecklist(id)\`、\`window.MuseSpace.addChecklist(text)\`、\`window.MuseSpace.openArtifact(id)\`。
- 禁止使用 \`alert()\` / \`confirm()\` / \`prompt()\`（请用页内轻提示或二次点击确认）。

### 4. 我的需求
${req}`;
}

export function ImportSpaceModal({
  open,
  spaces,
  defaultTargetSpaceId = null,
  defaultTab = "import",
  onClose,
  onImported,
}: Props) {
  const [tab, setTab] = useState<"import" | "template">(defaultTab);
  const [rawContent, setRawContent] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [spaceName, setSpaceName] = useState("");
  const [targetSpaceId, setTargetSpaceId] = useState<string>(defaultTargetSpaceId || "");
  const [dragOver, setDragOver] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [reqHint, setReqHint] = useState("");
  const [serverTemplate, setServerTemplate] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setTab(defaultTab);
    setTargetSpaceId(defaultTargetSpaceId || "");
    setError(null);
    api
      .getSpaceImportTemplate()
      .then((res) => setServerTemplate(res.prompt_template))
      .catch(() => setServerTemplate(null));
  }, [open, defaultTargetSpaceId, defaultTab]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  const finalPromptTemplate = (() => {
    const base = serverTemplate || buildFallbackTemplate("");
    const placeholder = "【在这里写下你想要的空间主题、核心功能、固定栏目和预置示例数据】";
    if (reqHint.trim() && base.includes(placeholder)) {
      return base.replace(placeholder, reqHint.trim());
    }
    return reqHint.trim() ? buildFallbackTemplate(reqHint) : base;
  })();

  const handleCopyTemplate = async () => {
    try {
      await navigator.clipboard.writeText(finalPromptTemplate);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setError("复制失败，请展开模板手动复制");
    }
  };

  const acceptFile = (file: File) => {
    setSelectedFile(file);
    setError(null);
    if (!spaceName.trim()) {
      const cleaned = file.name
        .replace(/\.muse-space\.(html|htm|json)$/i, "")
        .replace(/\.(html|htm|json|txt|md)$/i, "");
      if (cleaned) setSpaceName(cleaned.slice(0, 40));
    }
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setDragOver(false);
    const f = e.dataTransfer.files?.[0];
    if (f) acceptFile(f);
  };

  const handleImportSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!selectedFile && !rawContent.trim()) {
      setError("请上传文件或粘贴 HTML 代码");
      return;
    }
    setImporting(true);
    setError(null);
    try {
      const res = selectedFile
        ? await api.importSpaceFromFile(selectedFile, {
            space_name: spaceName.trim() || undefined,
            target_space_id: targetSpaceId || null,
          })
        : await api.importSpaceFromText({
            content: rawContent,
            space_name: spaceName.trim() || undefined,
            target_space_id: targetSpaceId || null,
          });
      setRawContent("");
      setSelectedFile(null);
      setSpaceName("");
      await onImported(res.space, res.mode);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入失败");
    } finally {
      setImporting(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="import-space-title"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal max-w-[580px]">
        {/* Header */}
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-line px-5 py-3.5">
          <div className="flex items-center gap-3">
            <h3 id="import-space-title" className="title">
              导入空间
            </h3>
            <SegmentedControl role="tablist" aria-label="导入方式">
              <button
                type="button"
                role="tab"
                aria-selected={tab === "import"}
                onClick={() => setTab("import")}
              >
                导入
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === "template"}
                onClick={() => setTab("template")}
              >
                模板
              </button>
            </SegmentedControl>
          </div>
          <button type="button" onClick={onClose} className="btn-icon" aria-label="关闭" title="关闭">
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {error && (
            <div
              role="alert"
              className="rounded-[8px] border border-line-strong border-l-2 border-l-danger bg-oat-strong px-3.5 py-2 text-[12.5px] text-ink"
            >
              {error}
            </div>
          )}

          {tab === "import" ? (
            <form id="import-space-form" onSubmit={handleImportSubmit} className="space-y-4">
              {/* Drop Zone */}
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragOver(true);
                }}
                onDragLeave={() => setDragOver(false)}
                onDrop={handleDrop}
                onClick={() => fileInputRef.current?.click()}
                className={`cursor-pointer rounded-[12px] border border-dashed p-5 text-center transition-colors ${
                  dragOver
                    ? "border-ink bg-oat-strong"
                    : "border-line-strong bg-oat hover:border-ink"
                }`}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".html,.htm,.json,.txt,.md"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) acceptFile(f);
                  }}
                />
                {selectedFile ? (
                  <div className="flex items-center justify-center gap-2 text-[13.5px] text-ink">
                    <FileCode2 className="h-4 w-4 shrink-0" />
                    <span className="num max-w-[300px] truncate font-medium">
                      {selectedFile.name}
                    </span>
                    <span className="num text-[12px] text-subtle">
                      {formatBytes(selectedFile.size)}
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelectedFile(null);
                      }}
                      aria-label="移除文件"
                      className="btn-icon !h-6 !w-6"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </div>
                ) : (
                  <div className="space-y-1">
                    <div className="text-[14px] font-medium text-ink">
                      拖拽或点击选择 .html / .json 文件
                    </div>
                    <div className="hint">支持单文件 HTML 与空间包（≤ 1.5 MB）</div>
                  </div>
                )}
              </div>

              {!selectedFile && (
                <div>
                  <label htmlFor="import-code" className="field-label">
                    粘贴代码
                  </label>
                  <textarea
                    id="import-code"
                    rows={6}
                    value={rawContent}
                    onChange={(e) => {
                      setRawContent(e.target.value);
                      setError(null);
                    }}
                    spellCheck={false}
                    placeholder="直接粘贴外部 AI 生成的 HTML 或整段回复，系统会自动提取"
                    className="field num text-[12.5px]"
                  />
                </div>
              )}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label htmlFor="import-mode" className="field-label">
                    同步方式
                  </label>
                  <select
                    id="import-mode"
                    value={targetSpaceId}
                    onChange={(e) => setTargetSpaceId(e.target.value)}
                    className="field"
                  >
                    <option value="">新建为独立空间</option>
                    {spaces.map((sp) => (
                      <option key={sp.id} value={sp.id}>
                        覆盖更新：{sp.name}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="import-name" className="field-label">
                    空间名称（可选）
                  </label>
                  <input
                    id="import-name"
                    value={spaceName}
                    onChange={(e) => setSpaceName(e.target.value)}
                    placeholder="留空自动识别"
                    className="field"
                  />
                </div>
              </div>
            </form>
          ) : (
            <div className="space-y-4">
              <p className="hint">
                写下需求并复制提示词，发给豆包、DeepSeek 或 Kimi 生成 HTML 后切回「导入」即可。
              </p>

              <div>
                <label htmlFor="import-req" className="field-label">
                  你的需求
                </label>
                <textarea
                  id="import-req"
                  rows={3}
                  value={reqHint}
                  onChange={(e) => setReqHint(e.target.value)}
                  placeholder="例如：做一个每周菜单与买菜清单空间，支持按菜品汇总食材和忌口筛选"
                  className="field"
                />
              </div>

              <details className="group text-[12.5px] text-subtle">
                <summary className="inline-flex cursor-pointer list-none items-center gap-1 select-none text-subtle transition-colors hover:text-ink [&::-webkit-details-marker]:hidden">
                  <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" />
                  <span>查看模板</span>
                </summary>
                <pre className="num mt-2 max-h-[240px] overflow-auto whitespace-pre-wrap rounded-[10px] border border-line-dark bg-ink p-3.5 text-[11.5px] leading-[1.6] text-canvas">
                  {finalPromptTemplate}
                </pre>
              </details>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex shrink-0 items-center justify-end gap-2 border-t border-line px-5 py-3">
          <button type="button" onClick={onClose} className="btn-ghost">
            取消
          </button>
          {tab === "import" ? (
            <button
              type="submit"
              form="import-space-form"
              disabled={importing || (!selectedFile && !rawContent.trim())}
              className="btn-primary"
            >
              {importing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Upload className="h-3.5 w-3.5" />
              )}
              <span>{importing ? "导入中..." : targetSpaceId ? "覆盖更新" : "导入"}</span>
            </button>
          ) : (
            <button type="button" onClick={() => void handleCopyTemplate()} className="btn-primary">
              {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
              <span>{copied ? "已复制提示词" : "复制提示词"}</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
