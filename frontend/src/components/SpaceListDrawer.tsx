import { FormEvent, useState } from "react";
import { ArrowRight, Download, Loader2, Plus, Trash2, Upload, X } from "lucide-react";
import { api } from "../lib/api";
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

  return (
    <div className="h-full overflow-y-auto bg-[#faf9f5] px-5 sm:px-8 py-6">
      <div className="max-w-[920px] mx-auto space-y-6">
        {/* Section Count Bar */}
        <div className="pb-4 border-b border-[#dedcd1] flex flex-wrap items-end justify-between gap-3">
          <div>
            <div className="font-mono-label text-[12px] text-[#141413]">
              {String(spaces.length).padStart(2, "0")}{" "}
              <span className="text-[#87867f]">SPACES</span>
            </div>
            <h2 className="text-[24px] font-bold text-[#141413] mt-1">专属空间</h2>
            <p className="font-serif-editorial text-[15px] text-[#5e5d59] mt-0.5">
              日常无需建空间；当主题值得长期沉淀时，从主对话一键派生并同步上下文。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => onOpenImport("import")}
              className="btn-secondary"
              title="导入豆包 / DeepSeek 网页版 / Kimi 生成的 HTML 或 JSON 空间包"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>零 API 导入</span>
            </button>
            <button
              type="button"
              onClick={() => setShowNew((v) => !v)}
              className="btn-secondary"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>新建空白</span>
            </button>
            <button
              type="button"
              onClick={onOpenPromote}
              className="btn-primary"
            >
              <span>从主对话派生</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {showNew && (
          <form
            onSubmit={submitNew}
            className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-6 space-y-3"
          >
            <div className="font-mono-label text-[11px] text-[#5e5d59]">NEW BLANK SPACE</div>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="空间名称，如：论文实验追踪"
              className="w-full h-[38px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[14px] text-[#141413] focus:outline-none focus:border-[#141413]"
            />
            <input
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="一句话职责定义（将自动注入主对话索引）"
              className="w-full h-[38px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[14px] text-[#141413] focus:outline-none focus:border-[#141413]"
            />
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setShowNew(false)} className="btn-small">
                取消
              </button>
              <button
                type="submit"
                disabled={saving || !name.trim()}
                className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]"
              >
                {saving ? "创建中..." : "创建空间"}
              </button>
            </div>
          </form>
        )}

        {spaces.length === 0 ? (
          <div className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-8 space-y-2">
            <div className="flex items-center gap-2">
              <span className="related-dots">···</span>
              <span className="font-mono-label text-[11px] text-[#87867f]">EMPTY</span>
            </div>
            <div className="text-[18px] font-bold text-[#141413]">尚未派生任何专属空间</div>
            <p className="font-serif-editorial text-[15px] text-[#5e5d59]">
              先在主对话中自由沟通、查资料、设提醒；需要独立工作台时，点击「从主对话派生」即可自动抽取相关要点、文档与提醒。
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            {spaces.map((sp) => {
              const checklist = sp.board?.checklist || [];
              const doneCount = checklist.filter((c) => c.done).length;
              const active = activeSpaceId === sp.id;
              return (
                <div
                  key={sp.id}
                  className={`rounded-[16px] p-6 bg-[#f5f4ed] border flex flex-col justify-between gap-4 ${
                    active ? "border-[#141413]" : "border-[#dedcd1]"
                  }`}
                >
                  <div className="space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="related-dots">···</span>
                        <span className="font-mono-label text-[11px] text-[#87867f]">
                          {sp.slug}
                        </span>
                      </div>
                      {active && <span className="badge-new">ACTIVE</span>}
                    </div>

                    <div>
                      <h3 className="text-[20px] font-bold text-[#141413]">{sp.name}</h3>
                      <p className="text-[14px] text-[#5e5d59] mt-1 leading-[1.5]">
                        {sp.description || "专属上下文空间"}
                      </p>
                    </div>

                    {/* Hairline spec-rows */}
                    <div className="pt-1">
                      <div className="flex items-center justify-between py-2.5 border-t border-[#dedcd1] text-[13px]">
                        <span className="text-[#5e5d59]">归属文档</span>
                        <span className="font-mono-label text-[12px] text-[#141413]">
                          {String(sp.artifact_count).padStart(2, "0")} FILES
                        </span>
                      </div>
                      <div className="flex items-center justify-between py-2.5 border-t border-[#dedcd1] text-[13px]">
                        <span className="text-[#5e5d59]">待触发提醒 / 清单</span>
                        <span className="font-mono-label text-[12px] text-[#141413]">
                          {sp.pending_reminder_count} REM · {doneCount}/{checklist.length} DONE
                        </span>
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onSelectSpace(sp.id)}
                      className="btn-secondary flex-1 justify-between"
                    >
                      <span>进入空间工作台</span>
                      <ArrowRight className="w-4 h-4" />
                    </button>
                    <button
                      type="button"
                      onClick={() => void api.exportSpacePackage(sp.id, sp.slug, "html")}
                      className="btn-icon shrink-0 !h-[38px] !w-[38px]"
                      title="导出单文件 HTML 空间包（可发给豆包/Kimi 二次迭代）"
                    >
                      <Download className="w-3.5 h-3.5" />
                    </button>
                    {confirmDeleteId === sp.id ? (
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          disabled={deletingId === sp.id}
                          onClick={async () => {
                            setDeletingId(sp.id);
                            try {
                              await onDeleteSpace(sp.id);
                              setConfirmDeleteId(null);
                            } finally {
                              setDeletingId(null);
                            }
                          }}
                          className="btn-primary !h-[38px] !px-2.5 !text-[12px]"
                          title="确认删除（内含文档会退回主云盘，不会丢失）"
                        >
                          {deletingId === sp.id ? "删..." : "确认"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="btn-icon !h-[38px] !w-[34px]"
                          title="取消"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(sp.id)}
                        className="btn-icon shrink-0 !h-[38px] !w-[38px]"
                        title="删除此空间（内含文档退回主云盘，聊天与微应用清空）"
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
    <div className="fixed inset-0 z-50 bg-[#141413]/45 flex items-center justify-center p-4">
      <div className="w-full max-w-[480px] bg-[#faf9f5] rounded-[16px] border border-[#c2c0b6] p-7 space-y-5">
        <div className="flex items-start justify-between gap-3">
          <div className="space-y-1">
            <div className="font-mono-label text-[11px] text-[#87867f]">CONTEXT PROMOTION</div>
            <h3 className="text-[20px] font-bold text-[#141413]">从主对话一键派生空间</h3>
            <p className="font-serif-editorial text-[14px] text-[#5e5d59]">
              自动筛选主对话近期记录、相关文档与提醒，无损迁移归属进新空间（物理文件仅存一份）。
            </p>
          </div>
          <button type="button" onClick={onClose} className="btn-icon shrink-0">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <label className="block font-mono-label text-[11px] text-[#5e5d59]">
              TOPIC & KEYWORDS *
            </label>
            <textarea
              rows={2}
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              placeholder="例如：刚才聊的世界模型评测基准与实验对比"
              className="w-full px-3.5 py-2.5 text-[14px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
            />
          </div>
          <div className="space-y-1.5">
            <label className="block font-mono-label text-[11px] text-[#5e5d59]">
              SPACE NAME (OPTIONAL)
            </label>
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="留空由 AI 自动拟定"
              className="w-full h-[38px] px-3.5 text-[14px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
            />
          </div>

          {error && (
            <div className="text-[13px] text-[#141413] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3 py-2">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2 border-t border-[#dedcd1]">
            <button type="button" onClick={onClose} className="btn-secondary">
              取消
            </button>
            <button type="submit" disabled={loading || !topic.trim()} className="btn-primary">
              {loading && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              <span>{loading ? "正在抽取并同步..." : "派生并同步上下文"}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
