import { FormEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { ArrowLeft, ArrowRight, Download, Edit3, Eye, Plus, Save, Trash2, Upload } from "lucide-react";
import { api } from "../lib/api";
import type { ArtifactItem, SpaceItem } from "../lib/types";

interface ReaderProps {
  artifact: ArtifactItem;
  spaces: SpaceItem[];
  onClose: () => void;
  onUpdated: (art: ArtifactItem) => void;
  onDeleted: (id: string) => void;
}

export function ArtifactReaderPanel({ artifact, spaces, onClose, onUpdated, onDeleted }: ReaderProps) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(artifact.title);
  const [content, setContent] = useState(artifact.content || "");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setTitle(artifact.title);
    setContent(artifact.content || "");
    setEditing(false);
  }, [artifact.id, artifact.title, artifact.content]);

  const handleSave = async () => {
    setSaving(true);
    try {
      const updated = await api.updateArtifact(artifact.id, { title, content });
      onUpdated(updated);
      setEditing(false);
    } finally {
      setSaving(false);
    }
  };

  const spaceName = spaces.find((s) => s.id === artifact.space_id)?.name || "主云盘";

  return (
    <div className="h-full flex flex-col bg-[#faf9f5]">
      <div className="shrink-0 h-16 px-4 border-b border-[#dedcd1] flex items-center justify-between gap-2">
        <button type="button" onClick={onClose} className="btn-small">
          <ArrowLeft className="w-3.5 h-3.5" />
          <span>返回</span>
        </button>
        <div className="flex items-center gap-1.5">
          {artifact.is_text !== false && (
            <button type="button" onClick={() => setEditing((v) => !v)} className="btn-small">
              {editing ? <Eye className="w-3.5 h-3.5" /> : <Edit3 className="w-3.5 h-3.5" />}
              <span>{editing ? "预览" : "编辑"}</span>
            </button>
          )}
          {editing && (
            <button
              type="button"
              disabled={saving}
              onClick={handleSave}
              className="btn-primary !h-[28px] !px-3 !text-[13px] !rounded-[8px]"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{saving ? "保存中" : "保存"}</span>
            </button>
          )}
          <button
            type="button"
            onClick={() =>
              api.downloadArtifactFile(
                artifact.id,
                artifact.rel_path.split("/").pop() || `${artifact.title}.md`
              )
            }
            title="下载原文件"
            className="btn-icon"
          >
            <Download className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={async () => {
              if (!confirm(`确定永久删除「${artifact.title}」？`)) return;
              await api.deleteArtifact(artifact.id);
              onDeleted(artifact.id);
            }}
            title="删除"
            className="btn-icon"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto px-6 py-5 space-y-4">
        {editing ? (
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            className="w-full text-[18px] font-bold px-3.5 py-2 rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
          />
        ) : (
          <div className="pb-3 border-b border-[#dedcd1]">
            <div className="font-mono-label text-[10px] text-[#87867f]">
              {spaceName} · {Math.max(1, Math.round(artifact.size_bytes / 1024))} KB
            </div>
            <h3 className="text-[20px] font-bold text-[#141413] mt-1">{artifact.title}</h3>
            <div className="font-mono text-[11px] text-[#87867f] mt-1 truncate">
              {artifact.rel_path}
            </div>
          </div>
        )}

        {artifact.is_text === false ? (
          <div className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[12px] p-6 text-center text-[13px] text-[#5e5d59]">
            二进制文件 <span className="code-chip">{artifact.mime_type}</span>，请点击右上角下载查看。
          </div>
        ) : editing ? (
          <textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            className="w-full h-[65%] min-h-[280px] text-[13px] font-mono leading-[1.65] p-4 rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
          />
        ) : (
          <div className="prose-anthropic">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>
              {artifact.content || "（空文档）"}
            </ReactMarkdown>
          </div>
        )}
      </div>
    </div>
  );
}

interface DriveProps {
  artifacts: ArtifactItem[];
  spaces: SpaceItem[];
  onOpenArtifact: (id: string) => void;
  onRefresh: () => Promise<void>;
}

export function DriveViewer({ artifacts, spaces, onOpenArtifact, onRefresh }: DriveProps) {
  const [filter, setFilter] = useState<string>("all");
  const [showNew, setShowNew] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newContent, setNewContent] = useState("");
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const filtered = artifacts.filter((a) => {
    if (filter === "all") return true;
    if (filter === "main") return !a.space_id;
    return a.space_id === filter;
  });

  const spaceNameMap = Object.fromEntries(spaces.map((s) => [s.id, s.name]));

  const handleUpload = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    try {
      const targetSpace = filter !== "all" && filter !== "main" ? filter : null;
      for (const file of Array.from(files)) {
        await api.uploadArtifact(file, targetSpace);
      }
      await onRefresh();
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const handleCreateNote = async (e: FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) return;
    const targetSpace = filter !== "all" && filter !== "main" ? filter : null;
    const created = await api.createArtifact({
      title: newTitle.trim(),
      content: newContent,
      space_id: targetSpace,
    });
    setNewTitle("");
    setNewContent("");
    setShowNew(false);
    await onRefresh();
    onOpenArtifact(created.id);
  };

  return (
    <div className="h-full overflow-y-auto bg-[#faf9f5] px-5 sm:px-8 py-6">
      <div className="max-w-[880px] mx-auto space-y-6">
        <div className="pb-4 border-b border-[#dedcd1] flex flex-wrap items-end justify-between gap-3">
          <div>
            <div className="font-mono-label text-[12px] text-[#141413]">
              {String(filtered.length).padStart(2, "0")}{" "}
              <span className="text-[#87867f]">ARTIFACTS</span>
            </div>
            <h2 className="text-[24px] font-bold text-[#141413] mt-1">云盘文件柜</h2>
            <p className="font-serif-editorial text-[14px] text-[#5e5d59] mt-0.5">
              主云盘与专属空间共享单一物理实体，派生空间自动无损归属迁移。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              multiple
              className="hidden"
              onChange={(e) => handleUpload(e.target.files)}
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileRef.current?.click()}
              className="btn-secondary"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>{uploading ? "上传中" : "上传文件"}</span>
            </button>
            <button type="button" onClick={() => setShowNew((v) => !v)} className="btn-primary">
              <Plus className="w-3.5 h-3.5" />
              <span>新建笔记</span>
            </button>
          </div>
        </div>

        {/* Nav-pill Filter Row */}
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            onClick={() => setFilter("all")}
            className={filter === "all" ? "nav-pill-active" : "nav-pill"}
          >
            全部 ({artifacts.length})
          </button>
          <button
            type="button"
            onClick={() => setFilter("main")}
            className={filter === "main" ? "nav-pill-active" : "nav-pill"}
          >
            主云盘 ({artifacts.filter((a) => !a.space_id).length})
          </button>
          {spaces.map((sp) => (
            <button
              key={sp.id}
              type="button"
              onClick={() => setFilter(sp.id)}
              className={filter === sp.id ? "nav-pill-active" : "nav-pill"}
            >
              {sp.name} ({artifacts.filter((a) => a.space_id === sp.id).length})
            </button>
          ))}
        </div>

        {showNew && (
          <form
            onSubmit={handleCreateNote}
            className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-6 space-y-3"
          >
            <div className="font-mono-label text-[11px] text-[#5e5d59]">NEW MARKDOWN NOTE</div>
            <input
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="文档标题"
              className="w-full h-[38px] px-3.5 text-[14px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
            />
            <textarea
              rows={5}
              value={newContent}
              onChange={(e) => setNewContent(e.target.value)}
              placeholder="Markdown 正文..."
              className="w-full p-3.5 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowNew(false)} className="btn-small">
                取消
              </button>
              <button type="submit" className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]">
                创建
              </button>
            </div>
          </form>
        )}

        {/* Hairline-ruled Editorial File Table */}
        {filtered.length === 0 ? (
          <div className="py-8 font-serif-editorial text-[15px] text-[#87867f] text-center">
            当前筛选下暂无文档
          </div>
        ) : (
          <div className="border-t border-[#dedcd1]">
            {filtered.map((art) => (
              <button
                key={art.id}
                type="button"
                onClick={() => onOpenArtifact(art.id)}
                className="w-full text-left py-4 border-b border-[#dedcd1] hover:bg-[#f5f4ed]/70 px-2 flex items-start justify-between gap-4 transition-colors"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="related-dots">···</span>
                    <span className="font-mono-label text-[10px] text-[#87867f]">
                      {art.space_id ? spaceNameMap[art.space_id] || "SPACE" : "GENERAL"} ·{" "}
                      {Math.max(1, Math.round(art.size_bytes / 1024))} KB
                    </span>
                  </div>
                  <div className="text-[16px] font-bold text-[#141413] truncate">{art.title}</div>
                  {art.summary && (
                    <div className="font-serif-editorial text-[14px] text-[#5e5d59] line-clamp-1">
                      {art.summary}
                    </div>
                  )}
                </div>
                <ArrowRight className="w-4 h-4 text-[#5e5d59] mt-2 shrink-0" />
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
