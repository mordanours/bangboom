import { useCallback, useEffect, useState } from "react";
import {
  ArrowRight,
  Loader2,
  Plus,
  Settings,
} from "lucide-react";
import { ApiError, api, getToken, setToken } from "./lib/api";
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

type ViewMode = "chat" | "spaces" | "activity" | "drive" | "settings";

const NAV_ICON_SRC = {
  chat: "/icons/nav/chat.png",
  spaces: "/icons/nav/spaces.png",
  activity: "/icons/nav/activity.png",
  files: "/icons/nav/files.png",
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
      <div className="app-shell flex items-center justify-center bg-[#faf9f5] font-mono-label text-[12px] text-[#87867f]">
        LOADING BANGBOOM...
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
    <div className="h-full overflow-y-auto px-5 py-5 space-y-7 bg-[#faf9f5]">
      <section>
        <div className="flex items-center justify-between pb-2.5 border-b border-[#dedcd1]">
          <span className="font-mono-label text-[11px] text-[#141413]">
            {String(upcomingReminders.length).padStart(2, "0")}{" "}
            <span className="text-[#87867f]">UPCOMING REMINDERS</span>
          </span>
          <button
            type="button"
            onClick={() => setView("activity")}
            className="text-[12px] text-[#5e5d59] hover:text-[#141413]"
          >
            全部 →
          </button>
        </div>

        {upcomingReminders.length === 0 ? (
          <div className="py-5 text-[13px] text-[#87867f]">暂无待触发提醒</div>
        ) : (
          <div>
            {upcomingReminders.map((r) => (
              <div key={r.id} className="py-3 border-b border-[#dedcd1]">
                <div className="text-[14px] font-medium text-[#141413] truncate">{r.title}</div>
                <div className="font-mono-label text-[11px] text-[#87867f] mt-0.5">
                  {r.trigger_at.replace("T", " ").slice(0, 16)}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <div className="flex items-center justify-between pb-2.5 border-b border-[#dedcd1]">
          <span className="font-mono-label text-[11px] text-[#141413]">
            {String(recentMainArtifacts.length).padStart(2, "0")}{" "}
            <span className="text-[#87867f]">RECENT ARTIFACTS</span>
          </span>
          <button
            type="button"
            onClick={() => setView("drive")}
            className="text-[12px] text-[#5e5d59] hover:text-[#141413]"
          >
            云盘 →
          </button>
        </div>

        {recentMainArtifacts.length === 0 ? (
          <div className="py-5 text-[13px] text-[#87867f]">
            主对话生成或上传的文档会按时间线出现在这里
          </div>
        ) : (
          <div>
            {recentMainArtifacts.map((art) => (
              <button
                key={art.id}
                type="button"
                onClick={() => handleOpenArtifact(art.id)}
                className="w-full text-left py-3 border-b border-[#dedcd1] hover:bg-[#f5f4ed]/70 px-1 transition-colors flex items-start justify-between gap-2"
              >
                <div className="min-w-0">
                  <div className="text-[14px] font-medium text-[#141413] truncate">{art.title}</div>
                  {art.summary && (
                    <div className="text-[12px] text-[#5e5d59] truncate mt-0.5">{art.summary}</div>
                  )}
                </div>
                <ArrowRight className="w-3.5 h-3.5 text-[#87867f] mt-1 shrink-0" />
              </button>
            ))}
          </div>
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
            <div className="shrink-0 flex items-center gap-2 px-4 py-2.5 bg-[#faf9f5] border-b border-[#dedcd1]">
              <button
                type="button"
                onClick={() => setMobileActivityTab("activity")}
                className={mobileActivityTab === "activity" ? "nav-pill-active" : "nav-pill"}
              >
                提醒与审批
              </button>
              <button
                type="button"
                onClick={() => setMobileActivityTab("progress")}
                className={mobileActivityTab === "progress" ? "nav-pill-active" : "nav-pill"}
              >
                {hasRunningRuntimeTask && <Loader2 className="w-3 h-3 animate-spin" />}
                <span>
                  干活进度
                  {progress?.active_task
                    ? ` · ${progress.metrics.percent}%`
                    : hasRunningRuntimeTask
                    ? " · LIVE"
                    : ""}
                </span>
              </button>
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
          {/* Segmented Pill Bar for Space Center */}
          <div className="shrink-0 flex items-center justify-between gap-2 px-4 sm:px-5 py-2.5 bg-[#faf9f5] border-b border-[#dedcd1]">
            {isDesktop ? (
              <div className="min-w-0 flex items-center gap-2.5">
                <span className="related-dots">···</span>
                <span className="text-[15px] font-bold text-[#141413] truncate">
                  {activeSpaceDetail.name}
                </span>
                <span className="font-mono-label text-[10px] text-[#87867f] truncate hidden xl:inline">
                  {activeSpaceDetail.slug}
                </span>
              </div>
            ) : (
              <button
                type="button"
                onClick={() => {
                  setActiveSpaceId(null);
                  setView("chat");
                }}
                className="btn-small"
              >
                ← 主对话
              </button>
            )}

            {isDesktop ? (
              <div className="flex items-center gap-1.5 bg-[#f5f4ed] border border-[#dedcd1] rounded-full p-0.5 shrink-0">
                <button
                  type="button"
                  onClick={() => setSpaceCenterTab("app")}
                  className={
                    spaceCenterTab === "app"
                      ? "nav-pill-active !h-[26px]"
                      : "nav-pill !h-[26px] !bg-transparent !border-transparent"
                  }
                >
                  微应用
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSpaceCenterTab("chat");
                    if (rightRailTab === "chat") setRightRailTab("context");
                  }}
                  className={
                    spaceCenterTab === "chat"
                      ? "nav-pill-active !h-[26px]"
                      : "nav-pill !h-[26px] !bg-transparent !border-transparent"
                  }
                >
                  空间对话
                </button>
              </div>
            ) : (
              <div className="flex items-center gap-1 bg-[#f5f4ed] border border-[#dedcd1] rounded-full p-0.5 shrink-0">
                <button
                  type="button"
                  onClick={() => setMobileSpacePane("app")}
                  className={
                    mobileSpacePane === "app"
                      ? "nav-pill-active !h-[26px]"
                      : "nav-pill !h-[26px] !bg-transparent !border-transparent"
                  }
                >
                  微应用
                </button>
                <button
                  type="button"
                  onClick={() => setMobileSpacePane("chat")}
                  className={
                    mobileSpacePane === "chat"
                      ? "nav-pill-active !h-[26px]"
                      : "nav-pill !h-[26px] !bg-transparent !border-transparent"
                  }
                >
                  空间对话
                </button>
                <button
                  type="button"
                  onClick={() => setMobileSpacePane("board")}
                  className={
                    mobileSpacePane === "board"
                      ? "nav-pill-active !h-[26px]"
                      : "nav-pill !h-[26px] !bg-transparent !border-transparent"
                  }
                >
                  看板
                </button>
              </div>
            )}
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

  return (
    <div className="app-shell flex flex-col lg:flex-row bg-[#faf9f5] text-[#141413]">
      {/* Desktop / Huawei Tablet Left Navigation Rail */}
      <aside className="hidden lg:flex lg:flex-col w-[260px] shrink-0 bg-[#faf9f5] border-r border-[#dedcd1]">
        {/* Editorial Brand Wordmark */}
        <div className="h-16 px-5 border-b border-[#dedcd1] flex items-center justify-between">
          <span className="font-sans-ui text-[13px] font-bold tracking-[0.2em] text-[#141413]">
            BANGBOOM
          </span>
          <span className="font-mono-label text-[10px] text-[#87867f]">V1</span>
        </div>

        <div className="p-4 space-y-5 flex-1 min-h-0 overflow-y-auto">
          {/* Primary Thread Pill */}
          <div className="space-y-1.5">
            <button
              type="button"
              onClick={() => {
                bumpNavBounce("chat");
                setActiveSpaceId(null);
                setView("chat");
                setOpenArtifact(null);
              }}
              className={`nav-oil-btn w-full justify-between ${
                view === "chat" && !activeSpaceId ? "nav-pill-active" : "nav-pill"
              } !h-[34px] !px-3.5`}
            >
              <span className="inline-flex items-center gap-2">
                <NavOilIcon
                  src={NAV_ICON_SRC.chat}
                  size={20}
                  active={view === "chat" && !activeSpaceId}
                  bounceSeq={navBounceSeq.chat}
                />
                <span>主对话</span>
              </span>
              <span className="font-mono-label text-[10px] text-[#87867f]">MAIN</span>
            </button>
          </div>

          {/* Hairline-Ruled Spaces Section */}
          <div>
            <div className="flex items-center justify-between pb-2 border-b border-[#dedcd1]">
              <span className="font-mono-label text-[11px] text-[#141413]">
                {String(spaces.length).padStart(2, "0")}{" "}
                <span className="text-[#87867f]">SPACES</span>
              </span>
              <button
                type="button"
                onClick={() => setPromoteOpen(true)}
                className="btn-icon"
                title="从主对话派生空间"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>

            <div>
              {spaces.map((sp) => {
                const isSelected = view === "chat" && activeSpaceId === sp.id;
                return (
                  <button
                    key={sp.id}
                    type="button"
                    onClick={() => handleEnterSpace(sp.id)}
                    className={`w-full text-left py-2.5 px-2 border-b border-[#dedcd1] flex items-center justify-between gap-2 text-[13px] transition-colors ${
                      isSelected
                        ? "bg-[#e8e6dc] text-[#141413] font-semibold"
                        : "text-[#3d3d3a] hover:bg-[#f5f4ed]"
                    }`}
                  >
                    <span className="truncate">{sp.name}</span>
                    {sp.pending_reminder_count > 0 && (
                      <span className="font-mono-label text-[10px] text-[#5e5d59]">
                        {String(sp.pending_reminder_count).padStart(2, "0")}
                      </span>
                    )}
                  </button>
                );
              })}
              {spaces.length === 0 && (
                <button
                  type="button"
                  onClick={() => setView("spaces")}
                  className="w-full text-left py-3 text-[12px] text-[#87867f] hover:text-[#141413]"
                >
                  按需派生空间 →
                </button>
              )}
            </div>
          </div>

          {/* Utility Pills */}
          <div className="space-y-1.5 pt-1">
            <div className="font-mono-label text-[11px] text-[#87867f] pb-1">SECTIONS</div>
            {[
              {
                id: "spaces" as ViewMode,
                label: "空间总览",
                oilIcon: { key: "spaces", src: NAV_ICON_SRC.spaces },
                badge: 0,
              },
              {
                id: "activity" as ViewMode,
                label: "活动与提醒",
                oilIcon: { key: "activity", src: NAV_ICON_SRC.activity },
                badge: badgeCount,
              },
              {
                id: "drive" as ViewMode,
                label: "云盘文件柜",
                oilIcon: { key: "files", src: NAV_ICON_SRC.files },
                badge: 0,
              },
              {
                id: "settings" as ViewMode,
                label: "系统设置",
                lucideIcon: Settings,
                badge: 0,
              },
            ].map((nav) => (
              <button
                key={nav.id}
                type="button"
                onClick={() => {
                  if (nav.oilIcon) bumpNavBounce(nav.oilIcon.key);
                  setView(nav.id);
                  setOpenArtifact(null);
                }}
                className={`${nav.oilIcon ? "nav-oil-btn " : ""}w-full justify-between ${
                  view === nav.id ? "nav-pill-active" : "nav-pill"
                } !h-[32px] !px-3.5`}
              >
                <span className="inline-flex items-center gap-2">
                  {nav.oilIcon ? (
                    <NavOilIcon
                      src={nav.oilIcon.src}
                      size={20}
                      active={view === nav.id}
                      bounceSeq={navBounceSeq[nav.oilIcon.key]}
                    />
                  ) : nav.lucideIcon ? (
                    <nav.lucideIcon className="w-3.5 h-3.5" />
                  ) : null}
                  <span>{nav.label}</span>
                </span>
                {nav.badge > 0 && <span className="badge-new">{nav.badge}</span>}
              </button>
            ))}
          </div>
        </div>

        {/* Near-black closing band echoing DESIGN.md footer */}
        <div className="shrink-0 bg-[#141413] text-[#87867f] px-5 py-3 flex items-center justify-between">
          <span className="font-mono-label text-[10px] text-[#faf9f5]">ASIA/SHANGHAI</span>
          <span className="font-mono-label text-[10px] text-[#87867f]">
            {progress?.active_task ? `PLAN ${progress.metrics.percent}%` : "24H ONLINE"}
          </span>
        </div>
      </aside>

      {/* Center Editorial Workspace */}
      <main className="flex-1 min-w-0 min-h-0 flex flex-col">
        <div
          className={`lg:hidden shrink-0 ${
            view === "drive" || view === "settings" ? "flex" : "hidden"
          } items-center gap-2 px-4 py-2.5 bg-[#faf9f5] border-b border-[#dedcd1]`}
        >
          <button
            type="button"
            onClick={() => {
              setMobileSubTab("drive");
              setView("drive");
            }}
            className={view === "drive" ? "nav-pill-active" : "nav-pill"}
          >
            云盘文件柜
          </button>
          <button
            type="button"
            onClick={() => {
              setMobileSubTab("settings");
              setView("settings");
            }}
            className={view === "settings" ? "nav-pill-active" : "nav-pill"}
          >
            系统设置
          </button>
        </div>

        <div className="flex-1 min-h-0 relative">
          {centerContent()}

          {openArtifact && (
            <div className="lg:hidden absolute inset-0 z-30 bg-[#faf9f5]">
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

      {/* Desktop / Huawei Tablet Right Context Rail */}
      {isDesktop && (
        <aside className="flex flex-col w-[380px] xl:w-[410px] shrink-0 bg-[#faf9f5] border-l border-[#dedcd1]">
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
            <div className="h-full flex flex-col min-h-0">
              <div className="shrink-0 h-16 px-4 border-b border-[#dedcd1] flex items-center gap-1.5 bg-[#faf9f5] overflow-x-auto">
                <button
                  type="button"
                  onClick={() => setRightRailTab("context")}
                  className={
                    rightRailTab === "context" ||
                    (rightRailTab === "chat" && !(activeSpaceId && activeSpaceDetail && spaceCenterTab === "app"))
                      ? "nav-pill-active shrink-0"
                      : "nav-pill shrink-0"
                  }
                >
                  {activeSpaceId && activeSpaceDetail ? "空间看板" : "提醒与文档"}
                </button>
                {activeSpaceId && activeSpaceDetail && spaceCenterTab === "app" && (
                  <button
                    type="button"
                    onClick={() => setRightRailTab("chat")}
                    className={rightRailTab === "chat" ? "nav-pill-active shrink-0" : "nav-pill shrink-0"}
                  >
                    空间对话
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setRightRailTab("progress")}
                  className={rightRailTab === "progress" ? "nav-pill-active shrink-0" : "nav-pill shrink-0"}
                >
                  {hasRunningRuntimeTask && <Loader2 className="w-3 h-3 animate-spin shrink-0" />}
                  <span>干活进度</span>
                  {progress?.active_task ? (
                    <span className="font-mono-label text-[10px] text-[#5e5d59]">
                      {progress.metrics.percent}%
                    </span>
                  ) : hasRunningRuntimeTask ? (
                    <span className="badge-new !h-[16px] !px-1.5 !text-[9px]">LIVE</span>
                  ) : null}
                </button>
              </div>
              <div className="flex-1 min-h-0">
                {activeSpaceId && activeSpaceDetail && spaceCenterTab === "app" && (
                  <div className={rightRailTab === "chat" ? "h-full" : "hidden"}>
                    {chatWorkspaceEl}
                  </div>
                )}

                {rightRailTab === "progress" ? (
                  <ProgressBoardPanel
                    progress={progress}
                    onArchiveActive={async () => setProgress(await api.archiveProgressPlan())}
                    onToggleLesson={async (id) => setProgress(await api.toggleProgressLesson(id))}
                    onDeleteLesson={async (id) => setProgress(await api.deleteProgressLesson(id))}
                    onClearResolved={async () => setProgress(await api.clearResolvedLessons())}
                  />
                ) : activeSpaceId && activeSpaceDetail ? (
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

      {/* Mobile Bottom Editorial Bar */}
      <nav className="lg:hidden shrink-0 bg-[#faf9f5] border-t border-[#dedcd1] px-2 pt-1.5 pb-safe grid grid-cols-4">
        {[
          {
            key: "chat",
            label: "主对话",
            iconSrc: NAV_ICON_SRC.chat,
            active: view === "chat",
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
            label: "云盘/设置",
            iconSrc: NAV_ICON_SRC.files,
            active: view === "drive" || view === "settings",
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
            className={`nav-oil-btn relative flex flex-col items-center justify-center gap-0.5 py-1.5 text-[11px] leading-tight transition-colors duration-200 ${
              tab.active ? "text-[#141413] font-semibold" : "text-[#87867f] font-normal"
            }`}
          >
            <NavOilIcon
              src={tab.iconSrc}
              size={28}
              active={tab.active}
              bounceSeq={navBounceSeq[tab.key]}
            />
            <span>{tab.label}</span>
            {tab.badge && tab.badge > 0 ? (
              <span className="badge-new !h-[16px] !px-1.5 !text-[10px] absolute top-0.5 right-3 z-10">
                {tab.badge}
              </span>
            ) : null}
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
