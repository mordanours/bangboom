import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  Bell,
  ChevronLeft,
  ChevronRight,
  FileText,
  Hash,
  Plus,
  Settings,
} from "lucide-react";
import { ApiError, api, getToken, setToken } from "./lib/api";
import { formatWhen } from "./lib/format";
import type {
  ActivityResponse,
  ArtifactItem,
  AuthUser,
  ChatMessage,
  ProgressSnapshot,
  SettingsResponse,
  SpaceItem,
} from "./lib/types";
import { LoginScreen } from "./components/LoginScreen";
import { ChatWorkspace } from "./components/ChatWorkspace";
import { PromoteSpaceModal, SpaceListView } from "./components/SpaceListDrawer";
import { ImportSpaceModal } from "./components/ImportSpaceModal";
import { SpaceBoardPanel } from "./components/SpaceBoardPanel";
import { ActivityHub } from "./components/ActivityHub";
import { ArtifactReaderPanel, DriveViewer } from "./components/DriveViewer";
import { SettingsPanel } from "./components/SettingsPanel";
import { ProgressBoardPanel } from "./components/ProgressBoardPanel";
import { SpaceMicroApp } from "./components/SpaceMicroApp";
import { NavOilIcon } from "./components/NavOilIcon";
import { SegmentedControl } from "./components/SegmentedControl";

type ViewMode = "chat" | "spaces" | "activity" | "drive" | "settings";

const NAV_ICON_SRC = {
  chat: "/icons/nav/chat.png?v=2",
  spaces: "/icons/nav/spaces.png?v=2",
  activity: "/icons/nav/activity.png?v=2",
  files: "/icons/nav/files.png?v=2",
} as const;

function useIsDesktop(): boolean {
  const [isDesktop, setIsDesktop] = useState(() =>
    typeof window !== "undefined" ? window.matchMedia("(min-width: 1024px)").matches : true
  );
  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)");
    const onChange = () => setIsDesktop(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);
  return isDesktop;
}

export default function App() {
  const [authReady, setAuthReady] = useState(false);
  const [authed, setAuthed] = useState(false);
  const [currentUser, setCurrentUser] = useState<AuthUser | null>(null);
  const [usingDefaultPw, setUsingDefaultPw] = useState(false);
  const [registrationMode, setRegistrationMode] = useState<"invite_only" | undefined>(undefined);

  const isDesktop = useIsDesktop();
  const [view, setView] = useState<ViewMode>("chat");
  const [activeSpaceId, setActiveSpaceId] = useState<string | null>(null);
  const [activeSpaceDetail, setActiveSpaceDetail] = useState<SpaceItem | null>(null);
  const [spaceCenterTab, setSpaceCenterTab] = useState<"app" | "chat">("app");
  const [mobileSpacePane, setMobileSpacePane] = useState<"app" | "chat" | "board">("app");
  const [mobileSubTab, setMobileSubTab] = useState<"drive" | "settings">("drive");
  const [navBounceSeq, setNavBounceSeq] = useState<Record<string, number>>({});
  const bumpNavBounce = useCallback((key: string) => {
    setNavBounceSeq((prev) => ({ ...prev, [key]: (prev[key] || 0) + 1 }));
  }, []);

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [spaces, setSpaces] = useState<SpaceItem[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [activity, setActivity] = useState<ActivityResponse | null>(null);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [progress, setProgress] = useState<ProgressSnapshot | null>(null);
  const [rightRailTab, setRightRailTab] = useState<"context" | "chat" | "progress">("context");
  const [mobileActivityTab, setMobileActivityTab] = useState<"activity" | "progress">("activity");

  const [openArtifact, setOpenArtifact] = useState<ArtifactItem | null>(null);
  const [promoteOpen, setPromoteOpen] = useState(false);
  const [importModal, setImportModal] = useState<{
    open: boolean;
    targetSpaceId: string | null;
    tab: "import" | "template";
  }>({ open: false, targetSpaceId: null, tab: "import" });
  const [spaceAppVersion, setSpaceAppVersion] = useState(0);
  const [queuedPrompt, setQueuedPrompt] = useState<{
    id: number;
    spaceId: string | null;
    text: string;
  } | null>(null);

  const clearTenantState = useCallback(() => {
    setMessages([]);
    setSpaces([]);
    setArtifacts([]);
    setActivity(null);
    setSettings(null);
    setProgress(null);
    setOpenArtifact(null);
    setActiveSpaceId(null);
    setActiveSpaceDetail(null);
    setQueuedPrompt(null);
    setPromoteOpen(false);
    setImportModal({ open: false, targetSpaceId: null, tab: "import" });
    setSpaceCenterTab("app");
    setMobileSpacePane("app");
    setRightRailTab("context");
    setMobileActivityTab("activity");
    setView("chat");
  }, []);

  useEffect(() => {
    const check = async () => {
      const token = getToken();
      if (!token) {
        try {
          const st = await api.authStatus();
          setUsingDefaultPw(st.using_default_password);
          setRegistrationMode(st.registration_mode);
        } catch {
          // ignore
        }
        setAuthReady(true);
        return;
      }
      try {
        const me = await api.getMe();
        const isDef = Boolean(me.using_default_password);
        setUsingDefaultPw(isDef);
        setCurrentUser({
          ...me,
          user_id: me.user_id || me.id,
          using_default_password: isDef,
        });
        setAuthed(true);
      } catch {
        setToken(null);
        setCurrentUser(null);
      } finally {
        setAuthReady(true);
      }
    };
    check();
  }, []);

  const refreshGlobal = useCallback(async () => {
    try {
      const [spRes, artRes, actRes, setRes, progRes] = await Promise.all([
        api.getSpaces(),
        api.getArtifacts(),
        api.getActivity(),
        api.getSettings(),
        api.getProgress(),
      ]);
      setSpaces(spRes.spaces);
      setArtifacts(artRes.artifacts);
      setActivity(actRes);
      setSettings(setRes);
      setProgress(progRes);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setToken(null);
        setAuthed(false);
        setCurrentUser(null);
        clearTenantState();
      }
    }
  }, [clearTenantState]);

  const refreshMessages = useCallback(async (spaceId: string | null) => {
    try {
      const res = await api.getMessages(spaceId);
      setMessages(res.messages);
    } catch {
      // ignore
    }
  }, []);

  const refreshSpaceDetail = useCallback(async (spaceId: string | null) => {
    if (!spaceId) {
      setActiveSpaceDetail(null);
      return;
    }
    try {
      const detail = await api.getSpace(spaceId);
      setActiveSpaceDetail(detail);
    } catch {
      setActiveSpaceDetail(null);
    }
  }, []);

  useEffect(() => {
    if (!authed) return;
    refreshGlobal();
    const params = new URLSearchParams(window.location.search);
    const spaceParam = params.get("space");
    const artParam = params.get("artifact");
    const tabParam = params.get("tab");
    if (spaceParam) {
      setActiveSpaceId(spaceParam);
      setView("chat");
    } else if (tabParam === "activity") {
      setView("activity");
    }
    if (artParam) {
      api.getArtifact(artParam).then(setOpenArtifact).catch(() => {});
    }
  }, [authed, refreshGlobal]);

  useEffect(() => {
    if (!authed) return;
    refreshMessages(activeSpaceId);
    refreshSpaceDetail(activeSpaceId);
  }, [authed, activeSpaceId, refreshMessages, refreshSpaceDetail]);

  useEffect(() => {
    if (!authed) return;
    const handlePollError = (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        setToken(null);
        setAuthed(false);
        setCurrentUser(null);
        clearTenantState();
      }
    };
    const timer = window.setInterval(() => {
      api.getActivity().then(setActivity).catch(handlePollError);
      api.getProgress().then(setProgress).catch(handlePollError);
    }, 20000);
    return () => window.clearInterval(timer);
  }, [authed, clearTenantState]);

  const handleEnterSpace = (spaceId: string) => {
    setActiveSpaceId(spaceId);
    setOpenArtifact(null);
    setSpaceCenterTab("app");
    setMobileSpacePane("app");
    setRightRailTab("chat");
    setView("chat");
  };

  const handleSendPromptToSpace = useCallback(
    (prompt: string) => {
      const trimmed = prompt.trim();
      if (!trimmed || !activeSpaceId) return;
      setQueuedPrompt({ id: Date.now(), spaceId: activeSpaceId, text: trimmed });
      setOpenArtifact(null);
      setView("chat");
      if (isDesktop) {
        if (spaceCenterTab === "app") {
          setRightRailTab("chat");
        }
      } else {
        setMobileSpacePane("chat");
      }
    },
    [activeSpaceId, isDesktop, spaceCenterTab]
  );

  const handleOpenArtifact = async (artifactId: string) => {
    try {
      const art = await api.getArtifact(artifactId);
      setOpenArtifact(art);
    } catch {
      // ignore
    }
  };

  const handlePromote = async (topicHint: string, suggestedName?: string) => {
    const res = await api.promoteSpace({ topic_hint: topicHint, suggested_name: suggestedName });
    await refreshGlobal();
    handleEnterSpace(res.space.id);
  };

  const handleResolveApproval = async (id: string, decision: "approve" | "reject") => {
    await api.resolveApproval(id, decision);
    await refreshGlobal();
    await refreshMessages(activeSpaceId);
    await refreshSpaceDetail(activeSpaceId);
  };

  if (!authReady) {
    return (
      <div className="app-shell grid place-items-center bg-canvas">
        <div className="anim-fade flex flex-col items-center gap-3">
          <img
            src="/icons/icon-192.png?v=2"
            alt="B 4 N G B O O M"
            className="h-10 w-10 animate-pulse rounded-[9px] object-contain"
          />
          <span className="label">正在载入</span>
        </div>
      </div>
    );
  }

  if (!authed) {
    return (
      <LoginScreen
        usingDefaultPassword={usingDefaultPw}
        registrationMode={registrationMode}
        onSuccess={(isDef, user) => {
          clearTenantState();
          setUsingDefaultPw(isDef);
          setCurrentUser({
            ...user,
            user_id: user.user_id || user.id,
            using_default_password: isDef,
          });
          setAuthed(true);
        }}
      />
    );
  }

  const badgeCount = (activity?.counts.pending_approvals || 0) + (activity?.counts.running_tasks || 0);
  const hasRunningRuntimeTask = (progress?.runtime_tasks || []).some((t) => t.status === "running");
  const upcomingReminders = (activity?.reminders || []).filter((r) => r.status === "pending").slice(0, 6);
  const recentMainArtifacts = artifacts.slice(0, 6);

  const handleLogout = () => {
    setToken(null);
    setAuthed(false);
    setCurrentUser(null);
    clearTenantState();
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      let changed = false;
      for (const key of ["space", "artifact", "tab"]) {
        if (url.searchParams.has(key)) {
          url.searchParams.delete(key);
          changed = true;
        }
      }
      if (changed) {
        window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
      }
    }
  };

  const renderMainContextRightRail = () => (
    <div className="anim-fade h-full space-y-6 overflow-y-auto px-4 py-4">
      <section>
        <div className="section-head">
          <span className="name">
            提醒
            {upcomingReminders.length > 0 && <span className="count">{upcomingReminders.length}</span>}
          </span>
          <button type="button" onClick={() => setView("activity")} className="btn-ghost !px-2">
            全部
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
        {upcomingReminders.length === 0 ? (
          <div className="py-4 text-[13px] text-subtle">暂无待触发提醒</div>
        ) : (
          upcomingReminders.map((r) => (
            <div key={r.id} className="list-row">
              <span className="min-w-0 flex-1 truncate text-[13.5px] text-ink">{r.title}</span>
              <span className="shrink-0 text-[12px] tabular-nums text-subtle">{formatWhen(r.trigger_at)}</span>
            </div>
          ))
        )}
      </section>

      <section>
        <div className="section-head">
          <span className="name">
            最近文档
            {recentMainArtifacts.length > 0 && <span className="count">{recentMainArtifacts.length}</span>}
          </span>
          <button type="button" onClick={() => setView("drive")} className="btn-ghost !px-2">
            云盘
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
        {recentMainArtifacts.length === 0 ? (
          <div className="py-4 text-[13px] text-subtle">暂无文档</div>
        ) : (
          recentMainArtifacts.map((art) => (
            <button
              key={art.id}
              type="button"
              onClick={() => handleOpenArtifact(art.id)}
              className="list-row"
            >
              <FileText className="h-4 w-4 shrink-0 text-subtle" />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[13.5px] text-ink">{art.title}</span>
                {art.summary && <span className="block truncate text-[12px] text-subtle">{art.summary}</span>}
              </span>
            </button>
          ))
        )}
      </section>
    </div>
  );

  const chatWorkspaceEl = (
    <ChatWorkspace
      space={activeSpaceId ? activeSpaceDetail : null}
      messages={messages}
      onMessagesChange={setMessages}
      onOpenArtifact={handleOpenArtifact}
      onEnterSpace={handleEnterSpace}
      onOpenPromoteModal={() => setPromoteOpen(true)}
      onOpenActivity={() => setView("activity")}
      onSpaceOrDataMutated={() => {
        refreshGlobal();
        refreshSpaceDetail(activeSpaceId);
      }}
      onResolveApproval={handleResolveApproval}
      activeProgress={progress}
      onProgressUpdated={(snap) => {
        setProgress(snap);
        if (!activeSpaceId || spaceCenterTab === "chat") {
          setRightRailTab("progress");
        }
      }}
      onOpenProgressBoard={() => {
        setOpenArtifact(null);
        setRightRailTab("progress");
        if (!isDesktop) {
          setMobileActivityTab("progress");
          setView("activity");
        }
      }}
      onSpaceAppUpdated={() => setSpaceAppVersion((v) => v + 1)}
      queuedPrompt={queuedPrompt}
      onConsumeQueuedPrompt={(id) => {
        setQueuedPrompt((cur) => (cur && cur.id === id ? null : cur));
      }}
    />
  );

  const handleUpdateActiveSpace = async (payload: {
    board?: Record<string, unknown>;
    memory_md?: string;
  }) => {
    if (!activeSpaceDetail) return;
    const updated = await api.updateSpace(activeSpaceDetail.id, payload);
    setActiveSpaceDetail(updated);
    await refreshGlobal();
  };

  const centerContent = () => {
    if (view === "spaces") {
      return (
        <SpaceListView
          spaces={spaces}
          activeSpaceId={activeSpaceId}
          onSelectSpace={handleEnterSpace}
          onOpenPromote={() => setPromoteOpen(true)}
          onOpenImport={(tab = "import") =>
            setImportModal({ open: true, targetSpaceId: null, tab })
          }
          onCreateBlank={async (name, description) => {
            const sp = await api.createSpace({ name, description });
            await refreshGlobal();
            handleEnterSpace(sp.id);
          }}
          onDeleteSpace={async (id) => {
            await api.deleteSpace(id);
            if (activeSpaceId === id) {
              setActiveSpaceId(null);
              setActiveSpaceDetail(null);
            }
            await refreshGlobal();
          }}
        />
      );
    }
    if (view === "activity") {
      const activityPanel = (
        <ActivityHub
          activity={activity}
          spaces={spaces}
          onRefresh={refreshGlobal}
          onResolveApproval={handleResolveApproval}
          onCreateReminder={async (payload) => {
            await api.createReminder(payload);
            await refreshGlobal();
            await refreshSpaceDetail(activeSpaceId);
          }}
          onCancelReminder={async (id) => {
            await api.updateReminder(id, { status: "cancelled" });
            await refreshGlobal();
          }}
          onDeleteReminder={async (id) => {
            await api.deleteReminder(id);
            await refreshGlobal();
          }}
        />
      );
      return (
        <div className="h-full flex flex-col min-h-0">
          {!isDesktop && (
            <div className="shrink-0 flex items-center px-4 py-2.5 bg-canvas border-b border-line">
              <SegmentedControl role="tablist">
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobileActivityTab === "activity"}
                  onClick={() => setMobileActivityTab("activity")}
                >
                  活动
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mobileActivityTab === "progress"}
                  onClick={() => setMobileActivityTab("progress")}
                  className="inline-flex items-center gap-1.5"
                >
                  {hasRunningRuntimeTask && <span className="dot is-live" />}
                  进度
                  {progress?.active_task && (
                    <span className="tabular-nums opacity-70">{progress.metrics.percent}%</span>
                  )}
                </button>
              </SegmentedControl>
            </div>
          )}
          <div className="flex-1 min-h-0">
            {isDesktop || mobileActivityTab === "activity" ? (
              activityPanel
            ) : (
              <ProgressBoardPanel
                progress={progress}
                onArchiveActive={async () => setProgress(await api.archiveProgressPlan())}
                onToggleLesson={async (id) => setProgress(await api.toggleProgressLesson(id))}
                onDeleteLesson={async (id) => setProgress(await api.deleteProgressLesson(id))}
                onClearResolved={async () => setProgress(await api.clearResolvedLessons())}
              />
            )}
          </div>
        </div>
      );
    }
    if (view === "drive") {
      return (
        <DriveViewer
          artifacts={artifacts}
          spaces={spaces}
          onOpenArtifact={handleOpenArtifact}
          onRefresh={refreshGlobal}
        />
      );
    }
    if (view === "settings") {
      return (
        <SettingsPanel
          settings={settings}
          currentUser={currentUser}
          onRefresh={refreshGlobal}
          onLogout={handleLogout}
        />
      );
    }

    if (activeSpaceId && activeSpaceDetail) {
      const microAppEl = (
        <SpaceMicroApp
          space={activeSpaceDetail}
          appVersion={spaceAppVersion}
          onOpenArtifact={handleOpenArtifact}
          onUpdateSpace={handleUpdateActiveSpace}
          onSendPromptToSpace={handleSendPromptToSpace}
          onOpenActivity={() => setView("activity")}
          onOpenImportForSpace={(sid) =>
            setImportModal({ open: true, targetSpaceId: sid, tab: "import" })
          }
        />
      );

      const boardPanelEl = (
        <SpaceBoardPanel
          space={activeSpaceDetail}
          onOpenArtifact={handleOpenArtifact}
          onUpdateSpace={handleUpdateActiveSpace}
          onDeleteSpace={async (id) => {
            await api.deleteSpace(id);
            setActiveSpaceId(null);
            await refreshGlobal();
          }}
        />
      );

      return (
        <div className="h-full flex flex-col min-h-0">
          <div className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-line bg-canvas px-4 sm:px-5">
            {isDesktop ? (
              <div className="flex min-w-0 items-center gap-2">
                <span className="title truncate">{activeSpaceDetail.name}</span>
                {activeSpaceDetail.pending_reminder_count > 0 && (
                  <span className="chip" title="待触发提醒">
                    <Bell className="h-3 w-3" />
                    {activeSpaceDetail.pending_reminder_count}
                  </span>
                )}
              </div>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setActiveSpaceId(null);
                  setView("chat");
                }}
                className="btn-ghost -ml-2"
              >
                <ChevronLeft className="h-4 w-4" />
                主对话
              </button>
            )}

            <SegmentedControl className="shrink-0" role="tablist">
              {(isDesktop
                ? ([["app", "应用"], ["chat", "对话"]] as const)
                : ([["app", "应用"], ["chat", "对话"], ["board", "看板"]] as const)
              ).map(([key, label]) => {
                const active = isDesktop ? spaceCenterTab === key : mobileSpacePane === key;
                return (
                  <button
                    key={key}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    onClick={() => {
                      if (isDesktop) {
                        if (key === "board") return;
                        setSpaceCenterTab(key);
                        if (key === "chat" && rightRailTab === "chat") setRightRailTab("context");
                      } else {
                        setMobileSpacePane(key);
                      }
                    }}
                  >
                    {label}
                  </button>
                );
              })}
            </SegmentedControl>
          </div>

          <div className="flex-1 min-h-0">
            {isDesktop ? (
              spaceCenterTab === "app" ? (
                microAppEl
              ) : (
                chatWorkspaceEl
              )
            ) : (
              <div className="h-full">
                {mobileSpacePane === "app" && microAppEl}
                {mobileSpacePane === "board" && boardPanelEl}
                <div className={mobileSpacePane === "chat" ? "h-full" : "hidden"}>
                  {chatWorkspaceEl}
                </div>
              </div>
            )}
          </div>
        </div>
      );
    }

    return chatWorkspaceEl;
  };

  const railVisible = isDesktop && (view === "chat" || Boolean(openArtifact));
  const planPercent = progress?.active_task ? progress.metrics.percent : null;
  const planRunning = planPercent !== null || hasRunningRuntimeTask;
  const inSpace = Boolean(activeSpaceId && activeSpaceDetail);
  const contextTabActive =
    rightRailTab === "context" || (rightRailTab === "chat" && !(inSpace && spaceCenterTab === "app"));

  const goMain = () => {
    bumpNavBounce("chat");
    setActiveSpaceId(null);
    setView("chat");
    setOpenArtifact(null);
  };
  const openProgress = () => {
    setOpenArtifact(null);
    setRightRailTab("progress");
    setView("chat");
    if (!isDesktop) {
      setMobileActivityTab("progress");
      setView("activity");
    }
  };

  const toolItems: Array<{
    id: ViewMode;
    label: string;
    oilIcon?: { key: string; src: string };
    lucideIcon?: typeof Settings;
    badge: number;
  }> = [
    { id: "activity", label: "活动", oilIcon: { key: "activity", src: NAV_ICON_SRC.activity }, badge: badgeCount },
    { id: "drive", label: "云盘", oilIcon: { key: "files", src: NAV_ICON_SRC.files }, badge: 0 },
    { id: "settings", label: "设置", lucideIcon: Settings, badge: 0 },
  ];

  return (
    <div className="app-shell flex flex-col bg-canvas text-ink lg:flex-row">
      {/* Left rail: main thread, spaces, tools */}
      <aside className="hidden w-[248px] shrink-0 flex-col border-r border-line bg-canvas lg:flex">
        <div className="flex h-12 shrink-0 items-center gap-2.5 px-4">
          <img
            src="/icons/icon-192.png?v=2"
            alt="B 4 N G B O O M"
            className="h-7 w-7 shrink-0 rounded-[7px] object-contain"
          />
          <span className="font-sans-ui text-[14px] font-extrabold tracking-[0.06em] text-ink">
            B 4 N G B O O M
          </span>
        </div>

        <nav className="min-h-0 flex-1 space-y-5 overflow-y-auto px-2 pb-2">
          <button
            type="button"
            onClick={goMain}
            aria-current={view === "chat" && !activeSpaceId}
            className="nav-oil-btn side-item"
          >
            <NavOilIcon
              src={NAV_ICON_SRC.chat}
              size={20}
              active={view === "chat" && !activeSpaceId}
              bounceSeq={navBounceSeq.chat}
            />
            主对话
          </button>

          <div>
            <div className="flex h-7 items-center justify-between px-2">
              <button
                type="button"
                onClick={() => {
                  bumpNavBounce("spaces");
                  setView("spaces");
                  setOpenArtifact(null);
                }}
                title="全部空间"
                className="nav-oil-btn group inline-flex items-center gap-1.5 text-[12px] text-subtle transition-colors hover:text-ink"
              >
                <NavOilIcon
                  src={NAV_ICON_SRC.spaces}
                  size={18}
                  active={view === "spaces"}
                  bounceSeq={navBounceSeq.spaces}
                />
                <span>空间</span>
                {spaces.length > 0 && <span className="tabular-nums">{spaces.length}</span>}
                <ChevronRight className="h-3 w-3 -translate-x-0.5 opacity-0 transition-all group-hover:translate-x-0 group-hover:opacity-100" />
              </button>
              <button
                type="button"
                onClick={() => setPromoteOpen(true)}
                className="btn-icon !h-6 !w-6"
                aria-label="从主对话派生空间"
                title="从主对话派生空间"
              >
                <Plus className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="mt-0.5 space-y-0.5">
              {spaces.map((sp) => (
                <button
                  key={sp.id}
                  type="button"
                  onClick={() => handleEnterSpace(sp.id)}
                  aria-current={view === "chat" && activeSpaceId === sp.id}
                  className="side-item"
                >
                  <Hash className="h-3.5 w-3.5 shrink-0 text-subtle" />
                  <span className="min-w-0 flex-1 truncate">{sp.name}</span>
                  {sp.pending_reminder_count > 0 && (
                    <span className="text-[11px] tabular-nums text-subtle">{sp.pending_reminder_count}</span>
                  )}
                </button>
              ))}
              {spaces.length === 0 && (
                <p className="px-2.5 py-1.5 text-[12px] text-subtle">对话中聊深了，可以派生成空间</p>
              )}
            </div>
          </div>
        </nav>

        <div className="shrink-0 space-y-0.5 border-t border-line p-2">
          {planRunning && (
            <button type="button" onClick={openProgress} className="side-item">
              <span className="dot is-live ml-[7px] mr-[7px]" />
              <span className="flex-1">进行中</span>
              {planPercent !== null && (
                <span className="text-[12px] tabular-nums text-subtle">{planPercent}%</span>
              )}
            </button>
          )}
          {toolItems.map((nav) => (
            <button
              key={nav.id}
              type="button"
              onClick={() => {
                if (nav.oilIcon) bumpNavBounce(nav.oilIcon.key);
                setView(nav.id);
                setOpenArtifact(null);
              }}
              aria-current={view === nav.id}
              className={`${nav.oilIcon ? "nav-oil-btn " : ""}side-item`}
            >
              {nav.oilIcon ? (
                <NavOilIcon
                  src={nav.oilIcon.src}
                  size={20}
                  active={view === nav.id}
                  bounceSeq={navBounceSeq[nav.oilIcon.key]}
                />
              ) : nav.lucideIcon ? (
                <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center">
                  <nav.lucideIcon className="h-4 w-4" />
                </span>
              ) : null}
              <span className="flex-1">{nav.label}</span>
              {nav.badge > 0 && <span className="badge-new">{nav.badge}</span>}
            </button>
          ))}
        </div>
      </aside>

      {/* Center workspace */}
      <main className="flex min-h-0 min-w-0 flex-1 flex-col">
        {(view === "drive" || view === "settings") && (
          <div className="flex shrink-0 items-center border-b border-line bg-canvas px-4 py-2.5 lg:hidden">
            <SegmentedControl>
              <button
                type="button"
                aria-pressed={view === "drive"}
                onClick={() => {
                  setMobileSubTab("drive");
                  setView("drive");
                }}
              >
                云盘
              </button>
              <button
                type="button"
                aria-pressed={view === "settings"}
                onClick={() => {
                  setMobileSubTab("settings");
                  setView("settings");
                }}
              >
                设置
              </button>
            </SegmentedControl>
          </div>
        )}

        <div className="relative min-h-0 flex-1">
          {centerContent()}

          {openArtifact && !isDesktop && (
            <div className="anim-fade absolute inset-0 z-30 bg-canvas">
              <ArtifactReaderPanel
                artifact={openArtifact}
                spaces={spaces}
                onClose={() => setOpenArtifact(null)}
                onUpdated={(updated) => {
                  setOpenArtifact(updated);
                  refreshGlobal();
                }}
                onDeleted={() => {
                  setOpenArtifact(null);
                  refreshGlobal();
                  refreshSpaceDetail(activeSpaceId);
                }}
              />
            </div>
          )}
        </div>
      </main>

      {/* Right rail: context for the current conversation (or the open document) */}
      {railVisible && (
        <aside className="flex w-[360px] shrink-0 flex-col border-l border-line bg-canvas xl:w-[392px]">
          {openArtifact ? (
            <ArtifactReaderPanel
              artifact={openArtifact}
              spaces={spaces}
              onClose={() => setOpenArtifact(null)}
              onUpdated={(updated) => {
                setOpenArtifact(updated);
                refreshGlobal();
              }}
              onDeleted={() => {
                setOpenArtifact(null);
                refreshGlobal();
                refreshSpaceDetail(activeSpaceId);
              }}
            />
          ) : (
            <div className="flex h-full min-h-0 flex-col">
              <div className="flex h-12 shrink-0 items-center overflow-x-auto border-b border-line px-3">
                <SegmentedControl role="tablist">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={contextTabActive}
                    onClick={() => setRightRailTab("context")}
                  >
                    {inSpace ? "看板" : "概览"}
                  </button>
                  {inSpace && spaceCenterTab === "app" && (
                    <button
                      type="button"
                      role="tab"
                      aria-selected={rightRailTab === "chat"}
                      onClick={() => setRightRailTab("chat")}
                    >
                      对话
                    </button>
                  )}
                  <button
                    type="button"
                    role="tab"
                    aria-selected={rightRailTab === "progress"}
                    onClick={() => setRightRailTab("progress")}
                    className="inline-flex items-center gap-1.5"
                  >
                    {hasRunningRuntimeTask && <span className="dot is-live" />}
                    进度
                    {planPercent !== null && <span className="tabular-nums opacity-70">{planPercent}%</span>}
                  </button>
                </SegmentedControl>
              </div>
              <div className="min-h-0 flex-1">
                {inSpace && spaceCenterTab === "app" && (
                  <div className={rightRailTab === "chat" ? "h-full" : "hidden"}>{chatWorkspaceEl}</div>
                )}

                {rightRailTab === "progress" ? (
                  <ProgressBoardPanel
                    progress={progress}
                    onArchiveActive={async () => setProgress(await api.archiveProgressPlan())}
                    onToggleLesson={async (id) => setProgress(await api.toggleProgressLesson(id))}
                    onDeleteLesson={async (id) => setProgress(await api.deleteProgressLesson(id))}
                    onClearResolved={async () => setProgress(await api.clearResolvedLessons())}
                  />
                ) : inSpace && activeSpaceDetail ? (
                  rightRailTab === "chat" && spaceCenterTab === "app" ? null : (
                    <SpaceBoardPanel
                      space={activeSpaceDetail}
                      onOpenArtifact={handleOpenArtifact}
                      onUpdateSpace={handleUpdateActiveSpace}
                      onDeleteSpace={async (id) => {
                        await api.deleteSpace(id);
                        setActiveSpaceId(null);
                        await refreshGlobal();
                      }}
                    />
                  )
                ) : (
                  renderMainContextRightRail()
                )}
              </div>
            </div>
          )}
        </aside>
      )}

      {/* Mobile bottom bar */}
      <nav className="pb-safe grid shrink-0 grid-cols-4 border-t border-line bg-canvas px-2 pt-1 lg:hidden">
        {[
          {
            key: "chat",
            label: "主对话",
            iconSrc: NAV_ICON_SRC.chat,
            active: view === "chat",
            badge: 0,
            onClick: () => {
              bumpNavBounce("chat");
              setOpenArtifact(null);
              setView("chat");
            },
          },
          {
            key: "spaces",
            label: "空间",
            iconSrc: NAV_ICON_SRC.spaces,
            active: view === "spaces",
            badge: 0,
            onClick: () => {
              bumpNavBounce("spaces");
              setOpenArtifact(null);
              setView("spaces");
            },
          },
          {
            key: "activity",
            label: "活动",
            iconSrc: NAV_ICON_SRC.activity,
            active: view === "activity",
            badge: badgeCount,
            onClick: () => {
              bumpNavBounce("activity");
              setOpenArtifact(null);
              setView("activity");
            },
          },
          {
            key: "files",
            label: "更多",
            iconSrc: NAV_ICON_SRC.files,
            active: view === "drive" || view === "settings",
            badge: 0,
            onClick: () => {
              bumpNavBounce("files");
              setOpenArtifact(null);
              setView(mobileSubTab);
            },
          },
        ].map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={tab.onClick}
            aria-current={tab.active}
            className={`nav-oil-btn relative flex min-h-[44px] flex-col items-center justify-center gap-0.5 py-1 text-[11px] leading-tight transition-colors duration-200 ${
              tab.active ? "font-semibold text-ink" : "font-normal text-subtle"
            }`}
          >
            <NavOilIcon
              src={tab.iconSrc}
              size={28}
              active={tab.active}
              bounceSeq={navBounceSeq[tab.key]}
            />
            <span>{tab.label}</span>
            {tab.badge > 0 && <span className="badge-new absolute right-3 top-0.5 z-10">{tab.badge}</span>}
          </button>
        ))}
      </nav>

      <PromoteSpaceModal
        open={promoteOpen}
        onClose={() => setPromoteOpen(false)}
        onPromote={handlePromote}
      />

      <ImportSpaceModal
        open={importModal.open}
        spaces={spaces}
        defaultTargetSpaceId={importModal.targetSpaceId}
        defaultTab={importModal.tab}
        onClose={() => setImportModal((prev) => ({ ...prev, open: false }))}
        onImported={async (importedSpace) => {
          await refreshGlobal();
          handleEnterSpace(importedSpace.id);
          await refreshSpaceDetail(importedSpace.id);
          setSpaceAppVersion((v) => v + 1);
        }}
      />
    </div>
  );
}
