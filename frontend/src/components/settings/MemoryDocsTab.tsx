import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { api } from "../../lib/api";
import type { SettingsResponse } from "../../lib/types";
import { InlineAlert, SavedBadge, useSavedFlash } from "./shared";
import { SegmentedControl } from "../SegmentedControl";

type MemoryDocKey = "profile" | "persona" | "memory";

const DOC_TABS: {
  key: MemoryDocKey;
  label: string;
  filename: string;
  placeholder: string;
}[] = [
  {
    key: "profile",
    label: "个人画像",
    filename: "profile.md",
    placeholder: "记录你的称呼、背景、长期目标与偏好...",
  },
  {
    key: "persona",
    label: "助手人设",
    filename: "persona.md",
    placeholder: "定义助手的角色定位、沟通语气与行为边界...",
  },
  {
    key: "memory",
    label: "全局记忆",
    filename: "memory.md",
    placeholder: "沉淀跨空间通用的已确认事实与决策备忘...",
  },
];

export function MemoryDocsTab({
  settings,
  onRefresh,
}: {
  settings: SettingsResponse;
  onRefresh: () => Promise<void>;
}) {
  const [activeDoc, setActiveDoc] = useState<MemoryDocKey>("profile");
  const [docs, setDocs] = useState<Record<MemoryDocKey, string>>({
    profile: settings.profile_md ?? "",
    persona: settings.persona_md ?? "",
    memory: settings.global_memory_md ?? "",
  });
  const dirtyRef = useRef<Record<MemoryDocKey, boolean>>({
    profile: false,
    persona: false,
    memory: false,
  });
  const [dirtyMap, setDirtyMap] = useState<Record<MemoryDocKey, boolean>>({
    profile: false,
    persona: false,
    memory: false,
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, flashSaved] = useSavedFlash();

  useEffect(() => {
    setDocs((prev) => ({
      profile: dirtyRef.current.profile ? prev.profile : settings.profile_md ?? "",
      persona: dirtyRef.current.persona ? prev.persona : settings.persona_md ?? "",
      memory: dirtyRef.current.memory ? prev.memory : settings.global_memory_md ?? "",
    }));
  }, [settings.profile_md, settings.persona_md, settings.global_memory_md]);

  const currentTab = DOC_TABS.find((t) => t.key === activeDoc) ?? DOC_TABS[0];
  const isDirty = dirtyMap[activeDoc];

  const handleSave = async () => {
    const content = docs[activeDoc] ?? "";
    setSaving(true);
    setError(null);
    try {
      if (activeDoc === "profile") {
        await api.updateProfile(content);
      } else if (activeDoc === "persona") {
        await api.updatePersona(content);
      } else {
        await api.updateGlobalMemory(content);
      }
      dirtyRef.current[activeDoc] = false;
      setDirtyMap((prev) => ({ ...prev, [activeDoc]: false }));
      await onRefresh();
      flashSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="space-y-4">
      <div className="section-head">
        <span className="name">记忆文档</span>
        <div className="flex items-center gap-2.5">
          <SavedBadge visible={saved} />
          {isDirty && !saved && <span className="hint">未保存</span>}
          <button
            type="button"
            disabled={saving}
            onClick={() => void handleSave()}
            className="btn-primary !h-[28px] !rounded-[8px] !px-3.5 !text-[13px]"
          >
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
            <span>保存</span>
          </button>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl role="tablist" aria-label="记忆文档">
          {DOC_TABS.map((tab) => (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={activeDoc === tab.key}
              onClick={() => setActiveDoc(tab.key)}
            >
              {tab.label}
            </button>
          ))}
        </SegmentedControl>
        <span className="num text-[12px] text-subtle">
          {settings.memory_files_dir
            ? `${settings.memory_files_dir.replace(/[\\/]+$/, "")}/${currentTab.filename}`
            : currentTab.filename}
        </span>
      </div>

      {error && <InlineAlert>{error}</InlineAlert>}

      <textarea
        rows={14}
        value={docs[activeDoc] ?? ""}
        onChange={(e) => {
          const val = e.target.value;
          setDocs((prev) => ({ ...prev, [activeDoc]: val }));
          dirtyRef.current[activeDoc] = true;
          setDirtyMap((prev) => ({ ...prev, [activeDoc]: true }));
        }}
        placeholder={currentTab.placeholder}
        className="field num min-h-[280px] resize-y !rounded-[12px] !p-4 text-[13px] leading-[1.65]"
      />
    </section>
  );
}
