import { FormEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowLeft,
  Download,
  Edit3,
  Eye,
  File as FileIcon,
  FileImage,
  FileText,
  FolderInput,
  Save,
  Search,
  Trash2,
  Upload,
} from "lucide-react";
import { api } from "../lib/api";
import { formatAgo, formatBytes, formatWhen } from "../lib/format";
import type { ArtifactItem, SpaceItem } from "../lib/types";

interface ReaderProps {
  artifact: ArtifactItem;
  spaces: SpaceItem[];
  onClose: () => void;
  onUpdated: (art: ArtifactItem) => void;
  onDeleted: (id: string) => void;
}

function fileKind(art: ArtifactItem): "md" | "pdf" | "img" | "other" {
  const name = (art.rel_path || "").toLowerCase();
  const mime = (art.mime_type || "").toLowerCase();
  if (mime.startsWith("image/") || /\.(png|jpe?g|gif|webp|svg)$/.test(name)) return "img";
  if (mime === "application/pdf" || name.endsWith(".pdf")) return "pdf";
  if (mime.startsWith("text/") || /\.(md|markdown|txt)$/.test(name) || art.is_text !== false) return "md";
  return "other";
}

function KindIcon({ art }: { art: ArtifactItem }) {
  const kind = fileKind(art);
  const cls = "w-4 h-4";
  if (kind === "img") return <FileImage className={cls} />;
  if (kind === "other") return <FileIcon className={cls} />;
  return <FileText className={cls} />;
}

export function ArtifactReaderPanel({ artifact, spaces, onClose, onUpdated, onDeleted }: ReaderProps) {
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(artifact.title);
  const [content, setContent] = useState(artifact.content || "");
  const [saving, setSaving] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [moveOpen, setMoveOpen] = useState(false);
  const confirmTimer = useRef<number | null>(null);

  useEffect(() => {
    setTitle(artifact.title);
    setContent(artifact.content || "");
    setEditing(false);
    setConfirmDelete(false);
    setMoveOpen(false);
  }, [artifact.id, artifact.title, artifact.content]);

  useEffect(
    () => () => {
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
    },
    []
  );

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

  const handleDelete = async () => {
    if (!confirmDelete) {
      setConfirmDelete(true);
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
      confirmTimer.current = window.setTimeout(() => setConfirmDelete(false), 3000);
      return;
    }
    await api.deleteArtifact(artifact.id);
    onDeleted(artifact.id);
  };

  const handleMove = async (spaceId: string | null) => {
    setMoveOpen(false);
    if ((artifact.space_id || null) === spaceId) return;
    const updated = await api.updateArtifact(
      artifact.id,
      spaceId ? { space_id: spaceId } : { move_to_main: true }
    );
    onUpdated(updated);
  };

  const spaceName = spaces.find((s) => s.id === artifact.space_id)?.name || "主云盘";

  return (
    <div className="h-full flex flex-col bg-canvas">
      <div className="shrink-0 h-12 px-3 border-b border-line flex items-center gap-2">
        <button type="button" onClick={onClose} className="btn-icon" aria-label="返回" title="返回">
          <ArrowLeft className="w-4 h-4" />
        </button>
        <div className="min-w-0 flex-1 truncate text-[14px] font-semibold text-ink">
          {artifact.title}
        </div>
        <div className="flex items-center gap-0.5 relative">
          {artifact.is_text !== false && (
            <button
              type="button"
              onClick={() => setEditing((v) => !v)}
              className="btn-icon"
              aria-label={editing ? "预览" : "编辑"}
              title={editing ? "预览" : "编辑"}
            >
              {editing ? <Eye className="w-4 h-4" /> : <Edit3 className="w-4 h-4" />}
            </button>
          )}
          {editing && (
            <button type="button" disabled={saving} onClick={handleSave} className="btn-small-dark">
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
            aria-label="下载"
            title="下载原文件"
            className="btn-icon"
          >
            <Download className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => setMoveOpen((v) => !v)}
            aria-label="移动到"
            title="移动到"
            aria-expanded={moveOpen}
            className="btn-icon"
          >
            <FolderInput className="w-4 h-4" />
          </button>
          {moveOpen && (
            <div className="popover absolute right-0 top-9 z-20 w-[200px] max-h-[260px] overflow-y-auto p-1">
              <div className="px-2 py-1 hint">移动到</div>
              {[{ id: null as string | null, name: "主云盘" }, ...spaces.map((s) => ({ id: s.id as string | null, name: s.name }))].map(
                (opt) => (
                  <button
                    key={opt.id ?? "main"}
                    type="button"
                    onClick={() => void handleMove(opt.id)}
                    aria-current={(artifact.space_id || null) === opt.id}
                    className="side-item !h-8"
                  >
                    <span className="truncate">{opt.name}</span>
                  </button>
                )
              )}
            </div>
          )}
          {confirmDelete ? (
            <button type="button" onClick={handleDelete} className="btn-danger" aria-label="确认删除">
              确认删除？
            </button>
          ) : (
            <button
              type="button"
              onClick={handleDelete}
              aria-label="删除"
              title="删除"
              className="btn-icon"
            >
              <Trash2 className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto px-6 py-5 space-y-4">
        <div className="max-w-[760px] mx-auto space-y-4">
          {editing ? (
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              aria-label="标题"
              className="field !text-[16px] !font-semibold !min-h-[40px]"
            />
          ) : (
            <div className="text-[12px] text-subtle truncate">
              {[spaceName, formatBytes(artifact.size_bytes), formatWhen(artifact.updated_at)]
                .filter(Boolean)
                .join(" · ")}
            </div>
          )}

          {artifact.is_text === false ? (
            <div className="empty">
              <div className="title">无法预览此文件</div>
              <div>
                <span className="code-chip">{artifact.mime_type}</span> 请下载后查看
              </div>
            </div>
          ) : editing ? (
            <textarea
              value={content}
              onChange={(e) => setContent(e.target.value)}
              aria-label="正文"
              className="field num !text-[13px] h-[65vh] min-h-[280px] !py-3 leading-[1.65]"
            />
          ) : (
            <div className="prose-anthropic anim-fade">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>
                {artifact.content || "（空文档）"}
              </ReactMarkdown>
            </div>
          )}
        </div>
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
  const [query, setQuery] = useState("");
  const [showNew, setShowNew] = useState(false);
  const [newTitle, setNewTitle] = useState("");
  const [newContent, setNewContent] = useState("");
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const q = query.trim().toLowerCase();
  const filtered = artifacts.filter((a) => {
    if (q && !a.title.toLowerCase().includes(q)) return false;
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

  const pills: { id: string; label: string; count: number }[] = [
    { id: "all", label: "全部", count: artifacts.length },
    { id: "main", label: "主云盘", count: artifacts.filter((a) => !a.space_id).length },
    ...spaces.map((sp) => ({
      id: sp.id,
      label: sp.name,
      count: artifacts.filter((a) => a.space_id === sp.id).length,
    })),
  ];

  return (
    <div className="h-full overflow-y-auto bg-canvas px-5 sm:px-8 py-6">
      <div className="max-w-[880px] mx-auto space-y-4">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-[20px] font-semibold text-ink">云盘</h2>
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
              className="btn-primary"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>{uploading ? "上传中" : "上传"}</span>
            </button>
            <button type="button" onClick={() => setShowNew((v) => !v)} className="btn-secondary">
              新建笔记
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="筛选">
            {pills.map((p) => {
              const active = filter === p.id;
              return (
                <button
                  key={p.id}
                  type="button"
                  aria-pressed={active}
                  title={p.label}
                  onClick={() => setFilter(p.id)}
                  className={
                    active
                      ? "nav-pill-active !bg-ink !text-canvas !border-ink max-w-[200px]"
                      : "nav-pill max-w-[200px]"
                  }
                >
                  <span className="truncate">{p.label}</span>
                  <span className="num text-[11.5px] opacity-75 shrink-0">{p.count}</span>
                </button>
              );
            })}
          </div>
          <div className="relative flex-1 min-w-[160px] max-w-[240px]">
            <Search className="w-3.5 h-3.5 text-subtle absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索标题"
              aria-label="搜索标题"
              className="field !pl-8"
            />
          </div>
        </div>

        {showNew && (
          <form
            onSubmit={handleCreateNote}
            className="card p-4 space-y-3 anim-rise"
          >
            <input
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              placeholder="标题"
              aria-label="标题"
              autoFocus
              className="field"
            />
            <textarea
              rows={5}
              value={newContent}
              onChange={(e) => setNewContent(e.target.value)}
              placeholder="Markdown 正文"
              aria-label="正文"
              className="field num !text-[13px]"
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowNew(false)} className="btn-ghost">
                取消
              </button>
              <button type="submit" disabled={!newTitle.trim()} className="btn-primary">
                创建
              </button>
            </div>
          </form>
        )}

        {filtered.length === 0 ? (
          <div className="empty">
            <div className="title">{q ? "没有匹配的文件" : "还没有文件"}</div>
          </div>
        ) : (
          <div className="border-t border-line">
            {filtered.map((art) => {
              const spaceName = art.space_id ? spaceNameMap[art.space_id] : null;
              return (
                <div key={art.id} className="list-row is-interactive">
                  <button
                    type="button"
                    onClick={() => onOpenArtifact(art.id)}
                    className="flex min-w-0 flex-1 items-center gap-3 text-left"
                  >
                    <span className="grid place-items-center w-8 h-8 shrink-0 rounded-[8px] bg-oat-strong text-muted">
                      <KindIcon art={art} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[14px] font-medium text-ink">{art.title}</span>
                      <span className="flex items-center gap-2 text-[12px] text-subtle">
                        <span className="truncate">
                          {[formatAgo(art.updated_at) || formatWhen(art.updated_at), formatBytes(art.size_bytes)]
                            .filter(Boolean)
                            .join(" · ")}
                        </span>
                        {filter === "all" && spaceName && <span className="chip">{spaceName}</span>}
                      </span>
                    </span>
                  </button>
                  <span data-reveal className="flex items-center gap-1 shrink-0">
                    <button
                      type="button"
                      aria-label="下载"
                      title="下载"
                      className="btn-icon"
                      onClick={() =>
                        void api.downloadArtifactFile(
                          art.id,
                          art.rel_path.split("/").pop() || `${art.title}.md`
                        )
                      }
                    >
                      <Download className="w-4 h-4" />
                    </button>
                  </span>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
