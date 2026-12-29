import { useEffect, useMemo, useRef, useState } from "react";
import {
  BookOpen,
  Cpu,
  Database,
  Globe,
  Link2,
  LogOut,
  Shield,
  Users,
  Wrench,
} from "lucide-react";
import type { AuthUser, SettingsResponse } from "../lib/types";
import { NavSliderList } from "./NavSliderList";
import { ModelsBudgetTab } from "./settings/ModelsBudgetTab";
import { SearchNotifyTab } from "./settings/SearchNotifyTab";
import { ConnectorsTab } from "./settings/ConnectorsTab";
import { ToolsTab } from "./settings/ToolsTab";
import { MemoryDocsTab } from "./settings/MemoryDocsTab";
import { SecurityTab } from "./settings/SecurityTab";
import { DataSftTab } from "./settings/DataSftTab";
import { MembersTab } from "./settings/MembersTab";

interface Props {
  settings: SettingsResponse | null;
  currentUser: AuthUser | null;
  onRefresh: () => Promise<void>;
  onLogout: () => void;
}

type SettingsGroup =
  | "models"
  | "network"
  | "connectors"
  | "tools"
  | "memory"
  | "security"
  | "data"
  | "members";

const STORAGE_KEY = "bb_settings_group";

const ALL_GROUPS: {
  id: SettingsGroup;
  label: string;
  icon: typeof Cpu;
  adminOnly?: boolean;
}[] = [
  { id: "models", label: "模型与预算", icon: Cpu },
  { id: "network", label: "联网与通知", icon: Globe },
  { id: "connectors", label: "连接器", icon: Link2 },
  { id: "tools", label: "工具", icon: Wrench },
  { id: "memory", label: "记忆", icon: BookOpen },
  { id: "security", label: "安全", icon: Shield },
  { id: "data", label: "数据", icon: Database },
  { id: "members", label: "成员", icon: Users, adminOnly: true },
];

function readSavedGroup(isAdmin: boolean): SettingsGroup {
  if (typeof window === "undefined") return "models";
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY) as SettingsGroup | null;
    if (raw && ALL_GROUPS.some((g) => g.id === raw && (!g.adminOnly || isAdmin))) {
      return raw;
    }
  } catch {
    // ignore storage errors
  }
  return "models";
}

export function SettingsPanel({ settings, currentUser, onRefresh, onLogout }: Props) {
  const isAdmin = currentUser?.role === "admin";
  const selfUserId = currentUser?.user_id || currentUser?.id || "";

  const groups = useMemo(
    () => ALL_GROUPS.filter((g) => !g.adminOnly || isAdmin),
    [isAdmin]
  );

  const [activeGroup, setActiveGroup] = useState<SettingsGroup>(() => readSavedGroup(isAdmin));
  const mobileStripRef = useRef<HTMLElement>(null);

  const currentGroup: SettingsGroup = groups.some((g) => g.id === activeGroup)
    ? activeGroup
    : "models";

  useEffect(() => {
    const nav = mobileStripRef.current;
    if (!nav || nav.offsetParent === null) return;
    const activeBtn = nav.querySelector<HTMLElement>('button[aria-current="true"]');
    activeBtn?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [currentGroup]);

  const selectGroup = (id: SettingsGroup) => {
    setActiveGroup(id);
    try {
      window.sessionStorage.setItem(STORAGE_KEY, id);
    } catch {
      // ignore
    }
  };

  if (!settings) {
    return (
      <div className="h-full overflow-y-auto bg-canvas px-6 py-8">
        <div className="mx-auto max-w-[920px] space-y-4">
          <div className="skeleton h-7 w-28" />
          <div className="skeleton h-36 w-full" />
          <div className="skeleton h-36 w-full" />
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      {/* Slim page header */}
      <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-line px-5 sm:px-7">
        <h1 className="title">设置</h1>
        <div className="flex items-center gap-2">
          {currentUser && (() => {
            const roleLabel = isAdmin ? "管理员" : "成员";
            const rawName = (currentUser.display_name || currentUser.username || "").trim();
            const labelName = rawName === roleLabel ? currentUser.username : rawName;
            return (
              <span
                className="hidden items-center gap-1.5 text-[13px] text-muted sm:inline-flex"
                title={`@${currentUser.username}`}
              >
                <span className="max-w-[140px] truncate text-ink">{labelName}</span>
                <span className={isAdmin ? "chip is-solid" : "chip"}>{roleLabel}</span>
              </span>
            );
          })()}
          <button type="button" onClick={onLogout} className="btn-ghost">
            <LogOut className="h-3.5 w-3.5" />
            <span>退出</span>
          </button>
        </div>
      </header>

      {/* Mobile horizontal category strip */}
      <nav
        ref={mobileStripRef}
        aria-label="设置分组"
        className="flex shrink-0 items-center overflow-x-auto border-b border-line px-4 py-2 md:hidden"
      >
        <NavSliderList
          orientation="horizontal"
          activeKey={currentGroup}
          thumbClassName="nav-slider-thumb-pill"
          className="inline-flex shrink-0 items-center gap-1.5"
        >
          {groups.map((g) => (
            <button
              key={g.id}
              type="button"
              onClick={() => selectGroup(g.id)}
              aria-current={currentGroup === g.id}
              className="mobile-settings-tab nav-slider-item shrink-0"
            >
              {g.label}
            </button>
          ))}
        </NavSliderList>
      </nav>

      {/* Two-pane body */}
      <div className="flex min-h-0 flex-1">
        {/* Desktop secondary navigation */}
        <aside className="hidden w-[200px] shrink-0 overflow-y-auto border-r border-line p-2.5 md:block">
          <nav aria-label="设置分组">
            <NavSliderList
              orientation="vertical"
              activeKey={currentGroup}
              className="space-y-0.5"
            >
              {groups.map((g) => (
                <button
                  key={g.id}
                  type="button"
                  onClick={() => selectGroup(g.id)}
                  aria-current={currentGroup === g.id}
                  className="side-item side-settings-item nav-slider-item"
                >
                  <g.icon className="h-4 w-4 shrink-0" />
                  <span className="truncate">{g.label}</span>
                </button>
              ))}
            </NavSliderList>
          </nav>
        </aside>

        {/* Active group content */}
        <div className="min-w-0 flex-1 overflow-y-auto px-5 py-6 pb-12 sm:px-8">
          <div className="anim-fade mx-auto max-w-[720px]" key={currentGroup}>
            {currentGroup === "models" && (
              <ModelsBudgetTab settings={settings} isAdmin={isAdmin} onRefresh={onRefresh} />
            )}
            {currentGroup === "network" && (
              <SearchNotifyTab settings={settings} isAdmin={isAdmin} onRefresh={onRefresh} />
            )}
            {currentGroup === "connectors" && <ConnectorsTab />}
            {currentGroup === "tools" && <ToolsTab isAdmin={isAdmin} />}
            {currentGroup === "memory" && (
              <MemoryDocsTab settings={settings} onRefresh={onRefresh} />
            )}
            {currentGroup === "security" && <SecurityTab />}
            {currentGroup === "data" && (
              <DataSftTab settings={settings} onRefresh={onRefresh} />
            )}
            {currentGroup === "members" && isAdmin && (
              <MembersTab selfUserId={selfUserId} />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
