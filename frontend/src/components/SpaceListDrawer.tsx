import { FormEvent, useEffect, useRef, useState } from "react";
import { Download, FolderPlus, Loader2, Plus, Trash2, X } from "lucide-react";
import { api } from "../lib/api";
import { formatAgo } from "../lib/format";
import type { SpaceItem } from "../lib/types";

interface ListProps {
  spaces: SpaceItem[];
  activeSpaceId: string | null;
  onSelectSpace: (spaceId: string) => void;
  onOpenPromote: () => void;
  onOpenImport: (tab?: "import" | "template") => void;
  onCreateBlank: (name: string, description: string) => Promise<void>;
  onDeleteSpace: (spaceId: string) => Promise<void>;
}

interface NewMenuProps {
  onBlank: () => void;
  onPromote: () => void;
  onImport: () => void;
  primary?: boolean;
}

function NewMenu({ onBlank, onPromote, onImport, primary = true }: NewMenuProps) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const pick = (fn: () => void) => () => {
    setOpen(false);
    fn();
  };

  return (
    <div ref={ref} className="relative inline-block">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="menu"
        aria-expanded={open}
        className={primary ? "btn-primary" : "btn-secondary"}
      >
        <Plus className="w-3.5 h-3.5" />
        <span>新建</span>
      </button>
      {open && (
        <div role="menu" className="popover absolute right-0 top-10 z-20 w-[168px] p-1">
          <button type="button" role="menuitem" onClick={pick(onBlank)} className="side-item">
            空白空间
          </button>
          <button type="button" role="menuitem" onClick={pick(onPromote)} className="side-item">
            从主对话派生
          </button>
          <button type="button" role="menuitem" onClick={pick(onImport)} className="side-item">
            导入空间包
          </button>
        </div>
      )}
    </div>
  );
}

export function SpaceListView({
  spaces,
  activeSpaceId,
  onSelectSpace,
  onOpenPromote,
  onOpenImport,
  onCreateBlank,
  onDeleteSpace,
}: ListProps) {
  const [showNew, setShowNew] = useState(false);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [saving, setSaving] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const confirmTimer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
    },
    []
  );

  useEffect(() => {
    if (!showNew) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setShowNew(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [showNew]);

  const submitNew = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setSaving(true);
    try {
      await onCreateBlank(name.trim(), desc.trim());
      setName("");
      setDesc("");
      setShowNew(false);
    } finally {
      setSaving(false);
    }
  };

  const askDelete = async (id: string) => {
    if (confirmDeleteId !== id) {
      setConfirmDeleteId(id);
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
      confirmTimer.current = window.setTimeout(() => setConfirmDeleteId(null), 3000);
      return;
    }
    setDeletingId(id);
    try {
      await onDeleteSpace(id);
      setConfirmDeleteId(null);
    } finally {
      setDeletingId(null);
    }
  };

  const menu = (
    <NewMenu
      onBlank={() => setShowNew(true)}
      onPromote={onOpenPromote}
      onImport={() => onOpenImport("import")}
    />
  );

  return (
    <div className="h-full overflow-y-auto bg-canvas px-5 sm:px-8 py-6">
      <div className="max-w-[920px] mx-auto space-y-5">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-[20px] font-semibold text-ink">空间</h2>
          {menu}
        </div>

        {spaces.length === 0 ? (
          <div className="empty">
            <div className="icon">
              <FolderPlus className="w-4 h-4" />
            </div>
            <div className="title">还没有空间</div>
            <div className="mt-2">{menu}</div>
          </div>
        ) : (
          <div className="grid gap-3 grid-cols-[repeat(auto-fill,minmax(260px,1fr))]">
            {spaces.map((sp) => {
              const checklist = sp.board?.checklist || [];
              const doneCount = checklist.filter((c) => c.done).length;
              const active = activeSpaceId === sp.id;
              const confirming = confirmDeleteId === sp.id;
              const meta = [
                sp.artifact_count > 0 ? `${sp.artifact_count} 个文件` : "",
                sp.pending_reminder_count > 0 ? `${sp.pending_reminder_count} 个提醒` : "",
                checklist.length > 0 ? `完成 ${doneCount}/${checklist.length}` : "",
                formatAgo(sp.updated_at),
              ].filter(Boolean);
              return (
                <div
                  key={sp.id}
                  className={`group relative card !rounded-[12px] anim-rise transition-colors ${
                    active ? "!border-ink" : "hover:!border-line-strong"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => onSelectSpace(sp.id)}
                    className="block w-full text-left p-4 rounded-[12px]"
                  >
                    <span className="block text-[15px] font-semibold text-ink truncate pr-14">
                      {sp.name}
                    </span>
                    <span className="block mt-1 text-[13px] leading-[1.55] text-muted line-clamp-2 min-h-[40px]">
                      {sp.description || ""}
                    </span>
                    <span className="block mt-3 text-[12px] text-subtle truncate">
                      {meta.join(" · ")}
                    </span>
                  </button>
                  <div
                    data-reveal
                    className={`absolute right-2 top-2 flex items-center gap-0.5 transition-opacity ${
                      confirming ? "opacity-100" : "opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100"
                    }`}
                  >
                    {!confirming && (
                      <button
                        type="button"
                        onClick={() => void api.exportSpacePackage(sp.id, sp.slug, "html")}
                        className="btn-icon"
                        aria-label="导出空间包"
                        title="导出空间包"
                      >
                        <Download className="w-3.5 h-3.5" />
                      </button>
                    )}
                    {confirming ? (
                      <button
                        type="button"
                        disabled={deletingId === sp.id}
                        onClick={() => void askDelete(sp.id)}
                        className="btn-danger"
                        title="空间内文档会退回主云盘"
                      >
                        {deletingId === sp.id ? "删除中" : "确认删除？"}
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => void askDelete(sp.id)}
                        className="btn-icon"
                        aria-label="删除空间"
                        title="删除空间（文档退回主云盘）"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {showNew && (
        <div
          className="modal-backdrop"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setShowNew(false);
          }}
        >
          <form onSubmit={submitNew} className="modal max-w-[420px]" role="dialog" aria-label="新建空白空间">
            <div className="flex items-center justify-between px-5 pt-4 pb-2">
              <h3 className="text-[16px] font-semibold text-ink">新建空白空间</h3>
              <button type="button" onClick={() => setShowNew(false)} className="btn-icon" aria-label="关闭">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="px-5 py-3 space-y-3">
              <div>
                <label className="field-label" htmlFor="blank-space-name">
                  名称
                </label>
                <input
                  id="blank-space-name"
                  autoFocus
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="如：论文实验追踪"
                  className="field"
                />
              </div>
              <div>
                <label className="field-label" htmlFor="blank-space-desc">
                  简介
                </label>
                <input
                  id="blank-space-desc"
                  value={desc}
                  onChange={(e) => setDesc(e.target.value)}
                  placeholder="一句话说明用途"
                  className="field"
                />
              </div>
            </div>
            <div className="flex justify-end gap-2 px-5 pb-4 pt-2">
              <button type="button" onClick={() => setShowNew(false)} className="btn-ghost">
                取消
              </button>
              <button type="submit" disabled={saving || !name.trim()} className="btn-primary">
                {saving ? "创建中" : "创建"}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

interface PromoteModalProps {
  open: boolean;
  onClose: () => void;
  onPromote: (topicHint: string, suggestedName?: string) => Promise<void>;
}

export function PromoteSpaceModal({ open, onClose, onPromote }: PromoteModalProps) {
  const [topic, setTopic] = useState("");
  const [name, setName] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!topic.trim()) return;
    setLoading(true);
    setError(null);
    try {
      await onPromote(topic.trim(), name.trim() || undefined);
      setTopic("");
      setName("");
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "派生失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <form onSubmit={handleSubmit} className="modal max-w-[440px]" role="dialog" aria-label="从主对话派生">
        <div className="flex items-center justify-between px-5 pt-4 pb-2">
          <h3 className="text-[16px] font-semibold text-ink">从主对话派生</h3>
          <button type="button" onClick={onClose} className="btn-icon" aria-label="关闭">
            <X className="w-4 h-4" />
          </button>
        </div>
        <div className="px-5 py-3 space-y-3">
          <div>
            <label className="field-label" htmlFor="promote-topic">
              主题
            </label>
            <textarea
              id="promote-topic"
              autoFocus
              rows={2}
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              placeholder="如：刚才聊的世界模型评测基准"
              className="field"
            />
            <p className="hint mt-1">自动带入相关记录、文档与提醒</p>
          </div>
          <div>
            <label className="field-label" htmlFor="promote-name">
              名称（可选）
            </label>
            <input
              id="promote-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="留空由 AI 拟定"
              className="field"
            />
          </div>
          {error && (
            <div className="text-[13px] text-ink bg-oat-strong border border-line-strong rounded-[8px] px-3 py-2">
              {error}
            </div>
          )}
        </div>
        <div className="flex justify-end gap-2 px-5 pb-4 pt-2">
          <button type="button" onClick={onClose} className="btn-ghost">
            取消
          </button>
          <button type="submit" disabled={loading || !topic.trim()} className="btn-primary">
            {loading && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
            <span>{loading ? "派生中" : "派生"}</span>
          </button>
        </div>
      </form>
    </div>
  );
}
