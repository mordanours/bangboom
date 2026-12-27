import { FormEvent, useEffect, useState } from "react";
import { ArrowRight, CheckSquare, Plus, Save, Square, Trash2 } from "lucide-react";
import type { ChecklistItem, SpaceItem } from "../lib/types";

interface Props {
  space: SpaceItem;
  onUpdateSpace: (payload: { board?: Record<string, unknown>; memory_md?: string }) => Promise<void>;
  onOpenArtifact: (id: string) => void;
  onDeleteSpace: (id: string) => Promise<void>;
}

export function SpaceBoardPanel({ space, onUpdateSpace, onOpenArtifact, onDeleteSpace }: Props) {
  const [newTask, setNewTask] = useState("");
  const [memoryDraft, setMemoryDraft] = useState(space.memory_md || "");
  const [savingMem, setSavingMem] = useState(false);

  useEffect(() => {
    setMemoryDraft(space.memory_md || "");
  }, [space.id, space.memory_md]);

  const checklist: ChecklistItem[] = space.board?.checklist || [];
  const keyFacts: string[] = space.board?.key_facts || [];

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

  return (
    <div className="h-full overflow-y-auto px-5 py-5 space-y-6 bg-[#faf9f5]">
      {keyFacts.length > 0 && (
        <section>
          <div className="pb-2 border-b border-[#dedcd1] font-mono-label text-[11px] text-[#87867f]">
            KEY CONSENSUS
          </div>
          <div>
            {keyFacts.map((fact, idx) => (
              <div
                key={idx}
                className="py-2.5 border-b border-[#dedcd1] font-serif-editorial text-[14px] text-[#141413] leading-[1.55]"
              >
                {fact}
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Checklist */}
      <section className="space-y-2.5">
        <div className="pb-2 border-b border-[#dedcd1] flex items-center justify-between">
          <span className="font-mono-label text-[11px] text-[#141413]">
            CHECKLIST · {checklist.filter((c) => c.done).length}/{checklist.length}
          </span>
        </div>

        <div>
          {checklist.map((item) => (
            <div
              key={item.id}
              className="py-2.5 border-b border-[#dedcd1] flex items-start gap-2.5 group"
            >
              <button
                type="button"
                onClick={() =>
                  saveChecklist(
                    checklist.map((c) => (c.id === item.id ? { ...c, done: !c.done } : c))
                  )
                }
                className="mt-0.5 text-[#141413] shrink-0"
              >
                {item.done ? (
                  <CheckSquare className="w-4 h-4" />
                ) : (
                  <Square className="w-4 h-4 text-[#87867f]" />
                )}
              </button>
              <span
                className={`text-[13px] flex-1 leading-[1.5] ${
                  item.done ? "line-through text-[#87867f]" : "text-[#141413]"
                }`}
              >
                {item.text}
              </span>
              <button
                type="button"
                onClick={() => saveChecklist(checklist.filter((c) => c.id !== item.id))}
                className="opacity-50 hover:opacity-100 text-[#5e5d59]"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </div>
          ))}
        </div>

        <form onSubmit={addChecklist} className="flex gap-2 pt-1">
          <input
            value={newTask}
            onChange={(e) => setNewTask(e.target.value)}
            placeholder="新增推进清单项..."
            className="flex-1 h-[30px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#e8e6dc] text-[#141413] focus:outline-none focus:border-[#141413]"
          />
          <button type="submit" className="btn-icon !w-[30px] !h-[30px]">
            <Plus className="w-3.5 h-3.5" />
          </button>
        </form>
      </section>

      {/* Space Artifacts */}
      <section>
        <div className="pb-2 border-b border-[#dedcd1] font-mono-label text-[11px] text-[#141413]">
          {String(space.artifacts?.length || 0).padStart(2, "0")}{" "}
          <span className="text-[#87867f]">SPACE ARTIFACTS</span>
        </div>
        {(space.artifacts || []).length === 0 ? (
          <div className="py-4 text-[13px] text-[#87867f]">暂无归属本空间的文档</div>
        ) : (
          <div>
            {(space.artifacts || []).map((art) => (
              <button
                key={art.id}
                type="button"
                onClick={() => onOpenArtifact(art.id)}
                className="w-full text-left py-2.5 border-b border-[#dedcd1] hover:bg-[#f5f4ed]/70 px-1 flex items-center justify-between gap-2 transition-colors"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-medium text-[#141413] truncate">{art.title}</div>
                  {art.summary && (
                    <div className="text-[12px] text-[#5e5d59] truncate">{art.summary}</div>
                  )}
                </div>
                <ArrowRight className="w-3.5 h-3.5 text-[#87867f] shrink-0" />
              </button>
            ))}
          </div>
        )}
      </section>

      {/* Space Reminders */}
      <section>
        <div className="pb-2 border-b border-[#dedcd1] font-mono-label text-[11px] text-[#141413]">
          {String(space.reminders?.length || 0).padStart(2, "0")}{" "}
          <span className="text-[#87867f]">REMINDERS</span>
        </div>
        {(space.reminders || []).length === 0 ? (
          <div className="py-4 text-[13px] text-[#87867f]">暂无关联提醒</div>
        ) : (
          <div>
            {(space.reminders || []).map((rem) => (
              <div key={rem.id} className="py-2.5 border-b border-[#dedcd1]">
                <div className="text-[13px] font-medium text-[#141413]">{rem.title}</div>
                <div className="font-mono-label text-[10px] text-[#87867f] mt-0.5">
                  {rem.trigger_at.replace("T", " ").slice(0, 16)} · {rem.status}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Memory.md */}
      <section className="space-y-2">
        <div className="pb-2 border-b border-[#dedcd1] flex items-center justify-between">
          <span className="font-mono-label text-[11px] text-[#141413]">MEMORY.MD</span>
          <button
            type="button"
            disabled={savingMem}
            onClick={handleSaveMemory}
            className="btn-small"
          >
            <Save className="w-3 h-3" />
            <span>{savingMem ? "保存中" : "保存"}</span>
          </button>
        </div>
        <textarea
          rows={6}
          value={memoryDraft}
          onChange={(e) => setMemoryDraft(e.target.value)}
          className="w-full text-[13px] font-mono leading-[1.6] p-3 rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
        />
      </section>

      <div className="pt-2 border-t border-[#dedcd1]">
        <button
          type="button"
          onClick={() => {
            if (confirm(`确认删除空间「${space.name}」？（内含文档会自动退回主云盘，不会丢失）`)) {
              onDeleteSpace(space.id);
            }
          }}
          className="text-[12px] text-[#5e5d59] hover:text-[#141413] inline-flex items-center gap-1.5"
        >
          <Trash2 className="w-3.5 h-3.5" />
          <span>删除此空间（文档退回主云盘）</span>
        </button>
      </div>
    </div>
  );
}
