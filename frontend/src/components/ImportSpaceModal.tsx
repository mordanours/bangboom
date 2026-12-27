import { DragEvent, FormEvent, useEffect, useRef, useState } from "react";
import { Check, Copy, FileCode2, Loader2, Sparkles, Upload, X } from "lucide-react";
import { api } from "../lib/api";
import type { SpaceItem } from "../lib/types";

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
  return `请你为我设计并生成一个可直接导入「Personal Mini-Muse」的专属交互空间。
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
      setError("复制失败，请手动选中下方模板文本复制");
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
      setError("请先上传 .html / .json 文件，或直接粘贴豆包 / DeepSeek / Kimi 生成的代码");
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
    <div className="fixed inset-0 z-50 bg-[#141413]/45 flex items-center justify-center p-4">
      <div className="w-full max-w-[640px] max-h-[90dvh] flex flex-col bg-[#faf9f5] rounded-[16px] border border-[#c2c0b6] overflow-hidden">
        {/* Header */}
        <div className="shrink-0 px-6 pt-6 pb-4 border-b border-[#dedcd1] flex items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="font-mono-label text-[11px] text-[#87867f]">
              ZERO-API SPACE PACKAGE · MINI-MUSE-SPACE-V1
            </div>
            <h3 className="text-[20px] font-bold text-[#141413]">零 API 导入外部 AI 空间</h3>
            <p className="font-serif-editorial text-[14px] text-[#5e5d59]">
              无需配置 API Key 或本地显卡——用豆包 / DeepSeek 网页版 / Kimi 免费额度生成单文件 HTML，直接丢进来同步成你的专属空间。
            </p>
          </div>
          <button type="button" onClick={onClose} className="btn-icon shrink-0" title="关闭">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Mode Tabs */}
        <div className="shrink-0 px-6 py-3 bg-[#f5f4ed] border-b border-[#dedcd1] flex items-center gap-2">
          <button
            type="button"
            onClick={() => setTab("import")}
            className={tab === "import" ? "nav-pill-active" : "nav-pill"}
          >
            <Upload className="w-3.5 h-3.5" />
            <span>一键导入空间</span>
          </button>
          <button
            type="button"
            onClick={() => setTab("template")}
            className={tab === "template" ? "nav-pill-active" : "nav-pill"}
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span>复制给豆包/Kimi 的提示词模板</span>
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 min-h-0 overflow-y-auto px-6 py-5 space-y-4">
          {error && (
            <div className="rounded-[8px] bg-[#e8e6dc] border border-[#c2c0b6] px-3.5 py-2.5 text-[13px] text-[#141413]">
              {error}
            </div>
          )}

          {tab === "import" ? (
            <form onSubmit={handleImportSubmit} className="space-y-4">
              {/* Drag & Drop File Zone */}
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
                    ? "bg-[#e8e6dc] border-[#141413]"
                    : "bg-[#f5f4ed] border-[#c2c0b6] hover:border-[#141413]"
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
                  <div className="flex items-center justify-center gap-2.5 text-[13.5px] text-[#141413]">
                    <FileCode2 className="w-4 h-4 shrink-0" />
                    <span className="font-mono font-medium truncate max-w-[340px]">
                      {selectedFile.name}
                    </span>
                    <span className="font-mono-label text-[11px] text-[#87867f]">
                      ({(selectedFile.size / 1024).toFixed(1)} KB)
                    </span>
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        setSelectedFile(null);
                      }}
                      className="btn-icon !w-6 !h-6"
                      title="移除文件"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                ) : (
                  <div className="space-y-1">
                    <div className="text-[14px] font-semibold text-[#141413]">
                      拖拽 `.html` / `.muse-space.json` 文件到这里，或点击选择
                    </div>
                    <div className="text-[12px] text-[#87867f]">
                      自动识别内嵌 <span className="code-chip">muse-space-manifest</span>、普通 HTML 或完整 JSON 空间包（≤ 1.5 MB）
                    </div>
                  </div>
                )}
              </div>

              {/* Or direct paste */}
              {!selectedFile && (
                <div className="space-y-1.5">
                  <label className="block font-mono-label text-[11px] text-[#5e5d59]">
                    OR PASTE CODE DIRECTLY · 直接粘贴豆包 / DeepSeek / Kimi 的整段回复
                  </label>
                  <textarea
                    rows={6}
                    value={rawContent}
                    onChange={(e) => {
                      setRawContent(e.target.value);
                      setError(null);
                    }}
                    spellCheck={false}
                    placeholder="直接 Ctrl+V 粘贴 AI 输出的 HTML 代码（带 ```html 代码块或前后中文说明也没关系，会自动提取）..."
                    className="w-full p-3.5 text-[12.5px] font-mono leading-[1.55] rounded-[10px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
                  />
                </div>
              )}

              {/* Target Mode & Optional Name */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="block font-mono-label text-[10px] text-[#87867f]">
                    IMPORT MODE · 同步方式
                  </label>
                  <select
                    value={targetSpaceId}
                    onChange={(e) => setTargetSpaceId(e.target.value)}
                    className="w-full h-[36px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413]"
                  >
                    <option value="">新建为独立空间（推荐）</option>
                    {spaces.map((sp) => (
                      <option key={sp.id} value={sp.id}>
                        覆盖更新已有空间：{sp.name}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="space-y-1">
                  <label className="block font-mono-label text-[10px] text-[#87867f]">
                    SPACE NAME (OPTIONAL) · 覆盖空间名
                  </label>
                  <input
                    value={spaceName}
                    onChange={(e) => setSpaceName(e.target.value)}
                    placeholder="留空则自动从文件/代码提取"
                    className="w-full h-[36px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
                  />
                </div>
              </div>

              <div className="pt-2 border-t border-[#dedcd1] flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => setTab("template")}
                  className="text-[12.5px] text-[#5e5d59] hover:text-[#141413]"
                >
                  还没生成文件？先拿提示词模板 →
                </button>
                <div className="flex items-center gap-2">
                  <button type="button" onClick={onClose} className="btn-secondary">
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={importing || (!selectedFile && !rawContent.trim())}
                    className="btn-primary"
                  >
                    {importing ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Upload className="w-3.5 h-3.5" />
                    )}
                    <span>{importing ? "导入中..." : targetSpaceId ? "同步覆盖空间" : "一键导入空间"}</span>
                  </button>
                </div>
              </div>
            </form>
          ) : (
            <div className="space-y-4">
              <div className="rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] p-4 space-y-2 text-[13px] text-[#5e5d59] leading-[1.6]">
                <div className="font-semibold text-[#141413]">零 API 三步生成专属空间：</div>
                <div>1. 在下方填入你想做的空间想法，点「一键复制完整提示词」。</div>
                <div>2. 发给 <strong>豆包电脑版 / DeepSeek 网页版 / Kimi / 元宝 / Claude</strong> 等免费聊天 AI。</div>
                <div>3. 把 AI 生成的 HTML 文件（或整段回复）回到「一键导入空间」拖入或粘贴，即可在网站内运行与持久化！</div>
              </div>

              <div className="space-y-1.5">
                <label className="block font-mono-label text-[10px] text-[#87867f]">
                  YOUR REQUIREMENT · 先写下你的需求（会自动填入模板末尾）
                </label>
                <textarea
                  rows={2}
                  value={reqHint}
                  onChange={(e) => setReqHint(e.target.value)}
                  placeholder="例如：帮我做一个「每日菜单管理」空间，包含一周早中晚餐卡片、按菜品自动汇总买菜清单、以及忌口筛选..."
                  className="w-full px-3.5 py-2.5 text-[13.5px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
                />
              </div>

              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-label text-[10px] text-[#87867f]">
                  PROMPT TEMPLATE PREVIEW
                </span>
                <button type="button" onClick={handleCopyTemplate} className="btn-primary !h-[32px] !px-4 !text-[12.5px]">
                  {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                  <span>{copied ? "已复制提示词，快去发给豆包/Kimi" : "一键复制完整提示词"}</span>
                </button>
              </div>

              <pre className="rounded-[10px] bg-[#141413] text-[#faf9f5] border border-[#3d3d3a] p-4 font-mono text-[11.5px] leading-[1.6] overflow-x-auto max-h-[260px] whitespace-pre-wrap m-0">
                {finalPromptTemplate}
              </pre>

              <div className="pt-2 border-t border-[#dedcd1] flex justify-end gap-2">
                <button type="button" onClick={() => setTab("import")} className="btn-secondary">
                  我已拿到 HTML，去一键导入 →
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
