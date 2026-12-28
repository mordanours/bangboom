import { FormEvent, useEffect, useRef, useState } from "react";
import { CheckSquare, FileText, Plus, Square, Trash2 } from "lucide-react";
import { formatWhen } from "../lib/format";
import type { ChecklistItem, SpaceItem } from "../lib/types";

interface Props {
  space: SpaceItem;
  onUpdateSpace: (payload: { board?: Record<string, unknown>; memory_md?: string }) => Promise<void>;
  onOpenArtifact: (id: string) => void;
  onDeleteSpace: (id: string) => Promise<void>;
}

const REMINDER_STATUS: Record<string, string> = {
  pending: "待触发",
  sent: "已发送",
  failed: "失败",
  cancelled: "已取消",
  expired: "已过期",
};

export function SpaceBoardPanel({ space, onUpdateSpace, onOpenArtifact, onDeleteSpace }: Props) {
  const [newTask, setNewTask] = useState("");
  const [memoryDraft, setMemoryDraft] = useState(space.memory_md || "");
  const [savingMem, setSavingMem] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const confirmTimer = useRef<number | null>(null);

  useEffect(() => {
    setMemoryDraft(space.memory_md || "");
  }, [space.id, space.memory_md]);

  useEffect(() => {
    setConfirmDelete(false);
  }, [space.id]);

  useEffect(
    () => () => {
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
    },
    []
  );

  const checklist: ChecklistItem[] = space.board?.checklist || [];
  const keyFacts: string[] = space.board?.key_facts || [];
  const artifacts = space.artifacts || [];
  const reminders = space.reminders || [];
  const doneCount = checklist.filter((c) => c.done).length;
  const memoryDirty = memoryDraft !== (space.memory_md || "");

  const saveChecklist = async (next: ChecklistItem[]) => {
    await onUpdateSpace({ board: { ...space.board, checklist: next } });
  };

  const addChecklist = async (e: FormEvent) => {
    e.preventDefault();
    if (!newTask.trim()) return;
    const item: ChecklistItem = {
      id: `chk_${Date.now()}`,
      text: newTask.trim(),
      done: false,
    };
    setNewTask("");
    await saveChecklist([...checklist, item]);
  };

  const handleSaveMemory = async () => {
    setSavingMem(true);
    try {
      await onUpdateSpace({ memory_md: memoryDraft });
    } finally {
      setSavingMem(false);
    }
  };

  const handleDelete = async () => {
    if (!confirmDelete) {
      setConfirmDelete(true);
      if (confirmTimer.current) window.clearTimeout(confirmTimer.current);
      confirmTimer.current = window.setTimeout(() => setConfirmDelete(false), 3000);
      return;
    }
    setDeleting(true);
    try {
      await onDeleteSpace(space.id);
    } finally {
      setDeleting(false);
      setConfirmDelete(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-5 py-5 space-y-6 bg-canvas">
      <h2 className="text-[16px] font-semibold text-ink truncate">{space.name}</h2>

      {keyFacts.length > 0 && (
        <section>
          <div className="section-head">
            <span className="name">
              共识 <span className="count">{keyFacts.length}</span>
            </span>
          </div>
          {keyFacts.map((fact, idx) => (
            <div key={idx} className="list-row !items-start text-[13px] leading-[1.6] text-ink">
              {fact}
            </div>
          ))}
        </section>
      )}

      <section>
        <div className="section-head">
          <span className="name">
            清单{" "}
            <span className="count num">
              {doneCount}/{checklist.length}
            </span>
          </span>
        </div>
        {checklist.map((item) => (
          <div key={item.id} className="list-row is-interactive !py-2">
            <button
              type="button"
              onClick={() =>
                saveChecklist(checklist.map((c) => (c.id === item.id ? { ...c, done: !c.done } : c)))
              }
              className="shrink-0 text-ink"
              aria-label={item.done ? "标记为未完成" : "标记为完成"}
              aria-pressed={item.done}
            >
              {item.done ? (
                <CheckSquare className="w-4 h-4" />
              ) : (
                <Square className="w-4 h-4 text-subtle" />
              )}
            </button>
            <span
              className={`text-[13px] flex-1 leading-[1.5] ${
                item.done ? "line-through text-subtle" : "text-ink"
              }`}
            >
              {item.text}
            </span>
            <span data-reveal>
              <button
                type="button"
                onClick={() => saveChecklist(checklist.filter((c) => c.id !== item.id))}
                className="btn-icon"
                aria-label="删除清单项"
                title="删除"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </span>
          </div>
        ))}
        <form onSubmit={addChecklist} className="flex gap-2 pt-2">
          <input
            value={newTask}
            onChange={(e) => setNewTask(e.target.value)}
            placeholder="添加清单项"
            aria-label="添加清单项"
            className="field !min-h-[32px] !text-[13px]"
          />
          <button type="submit" disabled={!newTask.trim()} className="btn-icon is-outlined" aria-label="添加" title="添加">
            <Plus className="w-3.5 h-3.5" />
          </button>
        </form>
      </section>

      <section>
        <div className="section-head">
          <span className="name">
            文档 <span className="count">{artifacts.length}</span>
          </span>
        </div>
        {artifacts.length === 0 ? (
          <div className="empty !py-5">
            <div>暂无文档</div>
          </div>
        ) : (
          artifacts.map((art) => (
            <button
              key={art.id}
              type="button"
              onClick={() => onOpenArtifact(art.id)}
              className="list-row !py-2"
            >
              <FileText className="w-4 h-4 text-muted shrink-0" />
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium text-ink truncate">{art.title}</span>
                {art.summary && (
                  <span className="block text-[12px] text-subtle truncate">{art.summary}</span>
                )}
              </span>
            </button>
          ))
        )}
      </section>

      <section>
        <div className="section-head">
          <span className="name">
            提醒 <span className="count">{reminders.length}</span>
          </span>
        </div>
        {reminders.length === 0 ? (
          <div className="empty !py-5">
            <div>暂无提醒</div>
          </div>
        ) : (
          reminders.map((rem) => (
            <div key={rem.id} className="list-row !py-2">
              <span
                className={`dot ${
                  rem.status === "pending" ? "is-live" : rem.status === "failed" ? "is-danger" : ""
                }`}
              />
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium text-ink truncate">{rem.title}</span>
                <span className="block text-[12px] text-subtle">
                  {[formatWhen(rem.trigger_at), REMINDER_STATUS[rem.status] || rem.status]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </span>
            </div>
          ))
        )}
      </section>

      <section className="space-y-2">
        <div className="section-head">
          <span className="name">记忆</span>
          <button
            type="button"
            disabled={savingMem || !memoryDirty}
            onClick={handleSaveMemory}
            className="btn-ghost"
          >
            {savingMem ? "保存中" : "保存"}
          </button>
        </div>
        <textarea
          rows={6}
          value={memoryDraft}
          onChange={(e) => setMemoryDraft(e.target.value)}
          aria-label="空间记忆"
          placeholder="Markdown 记忆"
          className="field num !text-[13px] !leading-[1.6] !py-3"
        />
      </section>

      <details className="pt-2 border-t border-line">
        <summary className="cursor-pointer select-none text-[13px] text-muted py-2">危险操作</summary>
        <div className="flex items-center justify-between gap-3 pb-2">
          <span className="hint">文档会退回主云盘，不会丢失</span>
          <button
            type="button"
            disabled={deleting}
            onClick={handleDelete}
            className="btn-danger shrink-0"
          >
            {confirmDelete ? "确认删除？" : "删除空间"}
          </button>
        </div>
      </details>
    </div>
  );
}
