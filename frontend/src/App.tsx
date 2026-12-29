import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  Bell,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  FileText,
  Hash,
  Plus,
  Settings,
} from "lucide-react";
import { ApiError, api, getToken, setToken } from "./lib/api";
import { formatWhen } from "./lib/format";
import { useMobileKeyboardOpen } from "./lib/useMobileKeyboardOpen";
import type {
  ActiveChatTask,
  ActivityBadgeResponse,
  ActivityResponse,
  ApprovalGrantScope,
  ApprovalResolveResult,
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
import { NavSliderList } from "./components/NavSliderList";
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
  const mobileKeyboardOpen = useMobileKeyboardOpen(!isDesktop);
  const [view, setView] = useState<ViewMode>("chat");
  const [activeSpaceId, setActiveSpaceId] = useState<string | null>(null);
  const [activeSpaceDetail, setActiveSpaceDetail] = useState<SpaceItem | null>(null);
  const [spaceCenterTab, setSpaceCenterTab] = useState<"app" | "chat">("app");
  const [mobileSpacePane, setMobileSpacePane] = useState<"app" | "chat" | "board">("app");
  const [spacesExpanded, setSpacesExpanded] = useState(false);
  const [navBounceSeq, setNavBounceSeq] = useState<Record<string, number>>({});
  const bumpNavBounce = useCallback((key: string) => {
    setNavBounceSeq((prev) => ({ ...prev, [key]: (prev[key] || 0) + 1 }));
  }, []);

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [activeChatTask, setActiveChatTask] = useState<ActiveChatTask | null>(null);
  const [spaces, setSpaces] = useState<SpaceItem[]>([]);
  const [artifacts, setArtifacts] = useState<ArtifactItem[]>([]);
  const [activity, setActivity] = useState<ActivityResponse | null>(null);
  const [activityBadge, setActivityBadge] = useState<ActivityBadgeResponse>({
    pending_approvals: 0,
    running_tasks: 0,
    waiting_approval_tasks: 0,
  });
  const [pageVisible, setPageVisible] = useState<boolean>(() =>
    typeof document === "undefined" ? true : document.visibilityState === "visible"
  );
  const [isStreamingTask, setIsStreamingTask] = useState(false);
  const [resumeEpoch, setResumeEpoch] = useState(0);
  const activeSpaceIdRef = useRef<string | null>(null);
  activeSpaceIdRef.current = activeSpaceId;
  const messagesReqSeqRef = useRef(0);
  const resumeInFlightRef = useRef(false);
  const lastResumeAtRef = useRef(0);
  const lastBadgeRef = useRef<ActivityBadgeResponse>({
    pending_approvals: 0,
    running_tasks: 0,
    waiting_approval_tasks: 0,
  });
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
    messagesReqSeqRef.current += 1;
    setMessages([]);
    setActiveChatTask(null);
    setSpaces([]);
    setArtifacts([]);
    setActivity(null);
    const emptyBadge = { pending_approvals: 0, running_tasks: 0, waiting_approval_tasks: 0 };
    setActivityBadge(emptyBadge);
    lastBadgeRef.current = emptyBadge;
    setSettings(null);
    setProgress(null);
    setOpenArtifact(null);
    setActiveSpaceId(null);
    setActiveSpaceDetail(null);
    setIsStreamingTask(false);
    setQueuedPrompt(null);
    setPromoteOpen(false);
    setImportModal({ open: false, targetSpaceId: null, tab: "import" });
    setSpaceCenterTab("app");
    setMobileSpacePane("app");
    setRightRailTab("context");
    setMobileActivityTab("activity");
    setSpacesExpanded(false);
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

  const syncActivity = useCallback((actRes: ActivityResponse) => {
    setActivity(actRes);
    const nextBadge: ActivityBadgeResponse = {
      pending_approvals: actRes.counts.pending_approvals,
      running_tasks: actRes.counts.running_tasks,
      waiting_approval_tasks:
        actRes.counts.waiting_approval_tasks ??
        actRes.tasks.filter((t) => t.status === "waiting_approval").length,
    };
    setActivityBadge(nextBadge);
    lastBadgeRef.current = nextBadge;
    setActiveChatTask((prev) => {
      if (!prev) return prev;
      for (const t of actRes.tasks) {
        if (t.id === prev.id) {
          const hasRunningChild = (t.resumed_tasks || []).some((r) => r.status === "running");
          return t.status === "running" || hasRunningChild ? prev : null;
        }
        const child = (t.resumed_tasks || []).find((r) => r.id === prev.id);
        if (child) {
          return child.status === "running" ? prev : null;
        }
      }
      return prev;
    });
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
      syncActivity(actRes);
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
  }, [clearTenantState, syncActivity]);

  const refreshMessages = useCallback(async (spaceId: string | null) => {
    const reqSeq = ++messagesReqSeqRef.current;
    try {
      const res = await api.getMessages(spaceId);
      if (reqSeq !== messagesReqSeqRef.current || activeSpaceIdRef.current !== spaceId) {
        return;
      }
      setMessages(res.messages);
      setActiveChatTask(res.active_task ?? null);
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
      setSpacesExpanded(true);
      setView("chat");
    } else if (tabParam === "activity") {
      setView("activity");
    }
    if (artParam) {
      api.getArtifact(artParam).then(setOpenArtifact).catch(() => {});
    }
  }, [authed, refreshGlobal]);

  useEffect(() => {
    if (!authed || view !== "chat") return;
    void refreshMessages(activeSpaceId);
    void refreshSpaceDetail(activeSpaceId);
  }, [authed, view, activeSpaceId, refreshMessages, refreshSpaceDetail]);

  const refreshActivityAndApprovals = useCallback(
    async (opts?: { refreshMessages?: boolean; refreshSpace?: boolean }) => {
      try {
        const spaceId = activeSpaceIdRef.current;
        const tasks: Promise<unknown>[] = [api.getActivity(), api.getProgress()];
        if (opts?.refreshMessages) {
          tasks.push(refreshMessages(spaceId));
        }
        if (opts?.refreshSpace && spaceId) {
          tasks.push(refreshSpaceDetail(spaceId));
        }
        const [actRes, progRes] = (await Promise.all(tasks)) as [
          ActivityResponse,
          ProgressSnapshot,
        ];
        syncActivity(actRes);
        setProgress(progRes);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setToken(null);
          setAuthed(false);
          setCurrentUser(null);
          clearTenantState();
        }
      }
    },
    [clearTenantState, refreshMessages, refreshSpaceDetail, syncActivity]
  );

  useEffect(() => {
    if (typeof document === "undefined" || typeof window === "undefined") return;

    const triggerForegroundCatchUp = () => {
      setPageVisible(true);
      if (!authed) return;
      const now = Date.now();
      if (resumeInFlightRef.current || now - lastResumeAtRef.current < 500) {
        return;
      }
      lastResumeAtRef.current = now;
      resumeInFlightRef.current = true;
      setResumeEpoch((n) => n + 1);
      void refreshActivityAndApprovals({ refreshMessages: true, refreshSpace: true }).finally(
        () => {
          resumeInFlightRef.current = false;
        }
      );
    };

    const onVisChange = () => {
      const visible = document.visibilityState === "visible";
      setPageVisible(visible);
      if (visible) triggerForegroundCatchUp();
    };
    const onFocus = () => {
      if (document.visibilityState === "visible") {
        triggerForegroundCatchUp();
      }
    };
    const onPageShow = () => {
      triggerForegroundCatchUp();
    };
    const onOnline = () => {
      triggerForegroundCatchUp();
    };

    document.addEventListener("visibilitychange", onVisChange);
    window.addEventListener("focus", onFocus);
    window.addEventListener("pageshow", onPageShow);
    window.addEventListener("online", onOnline);
    return () => {
      document.removeEventListener("visibilitychange", onVisChange);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("pageshow", onPageShow);
      window.removeEventListener("online", onOnline);
    };
  }, [authed, refreshActivityAndApprovals]);

  const hasActiveWork =
    isStreamingTask ||
    activityBadge.pending_approvals > 0 ||
    activityBadge.running_tasks > 0 ||
    activityBadge.waiting_approval_tasks > 0;

  useEffect(() => {
    if (!authed || !pageVisible) return;
    let cancelled = false;
    let inFlight = false;

    const handlePollError = (err: unknown) => {
      if (err instanceof ApiError && err.status === 401) {
        setToken(null);
        setAuthed(false);
        setCurrentUser(null);
        clearTenantState();
      }
    };

    if (view === "activity") {
      // Activity page open: poll full /api/activity + /api/progress every 4s (paused when hidden).
      const pollActivity = async () => {
        if (inFlight || cancelled) return;
        inFlight = true;
        try {
          const [actRes, progRes] = await Promise.all([api.getActivity(), api.getProgress()]);
          if (!cancelled) {
            syncActivity(actRes);
            setProgress(progRes);
          }
        } catch (err) {
          if (!cancelled) handlePollError(err);
        } finally {
          inFlight = false;
        }
      };
      void pollActivity();
      const timer = window.setInterval(() => void pollActivity(), 4000);
      return () => {
        cancelled = true;
        window.clearInterval(timer);
      };
    }

    // Outside activity page: poll fast (3.5s) when approvals/tasks/streams are active, else 12s lightweight badge poll.
    const pollIntervalMs = hasActiveWork ? 3500 : 12000;

    const pollBadge = async () => {
      if (inFlight || cancelled) return;
      inFlight = true;
      try {
        const [badge, progRes] = await Promise.all([api.getActivityBadge(), api.getProgress()]);
        if (cancelled) return;
        const prev = lastBadgeRef.current;
        const changed =
          badge.pending_approvals !== prev.pending_approvals ||
          badge.running_tasks !== prev.running_tasks ||
          badge.waiting_approval_tasks !== prev.waiting_approval_tasks;
        const approvalOrTaskResolved =
          badge.pending_approvals < prev.pending_approvals ||
          badge.running_tasks < prev.running_tasks ||
          badge.waiting_approval_tasks < prev.waiting_approval_tasks;
        const newApprovalArrived = badge.pending_approvals > prev.pending_approvals;
        const runningTaskStarted = badge.running_tasks > prev.running_tasks;
        setActivityBadge(badge);
        lastBadgeRef.current = badge;
        setProgress(progRes);
        let latestActivity: ActivityResponse | null = null;
        if (changed || hasActiveWork) {
          const actRes = await api.getActivity();
          if (!cancelled) {
            latestActivity = actRes;
            syncActivity(actRes);
          }
        }
        const hasUnattachedRunningTaskHere =
          view === "chat" &&
          !isStreamingTask &&
          Boolean(
            latestActivity?.tasks.some(
              (t) =>
                t.status === "running" &&
                t.kind === "chat_agent" &&
                (t.space_id || null) === activeSpaceId
            )
          );
        if (
          !cancelled &&
          (approvalOrTaskResolved ||
            newApprovalArrived ||
            runningTaskStarted ||
            hasUnattachedRunningTaskHere)
        ) {
          if (view === "chat") {
            void refreshMessages(activeSpaceId);
          }
          if (approvalOrTaskResolved) {
            void refreshSpaceDetail(activeSpaceId);
          }
        }
      } catch (err) {
        if (!cancelled) handlePollError(err);
      } finally {
        inFlight = false;
      }
    };
    void pollBadge();
    const timer = window.setInterval(() => void pollBadge(), pollIntervalMs);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [
    authed,
    pageVisible,
    view,
    activeSpaceId,
    hasActiveWork,
    isStreamingTask,
    clearTenantState,
    syncActivity,
    refreshMessages,
    refreshSpaceDetail,
  ]);

  const handleEnterSpace = (spaceId: string) => {
    setActiveSpaceId(spaceId);
    setSpacesExpanded(true);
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

  const handleResolveApproval = useCallback(
    async (
      id: string,
      decision: "approve" | "reject",
      grantScope?: ApprovalGrantScope
    ): Promise<ApprovalResolveResult> => {
      const parseStatusFromError = (msg: string): "approved" | "rejected" | "expired" => {
        if (/rejected/i.test(msg)) return "rejected";
        if (/expired/i.test(msg)) return "expired";
        return "approved";
      };

      try {
        const res = await api.resolveApproval(id, decision, grantScope);
        const resolvedStatus: "approved" | "rejected" | "expired" =
          res.approval?.status === "rejected"
            ? "rejected"
            : res.approval?.status === "expired"
              ? "expired"
              : res.approval?.status === "approved"
                ? "approved"
                : decision === "approve"
                  ? "approved"
                  : "rejected";

        const resumedTaskId = res.resumed_task_id ?? null;
        const resumeSkippedReason = res.resume_skipped_reason ?? null;
        const resolvedGrantScope = res.grant_scope ?? null;

        setActivity((prev) => {
          if (!prev) return prev;
          const nextApprovals = prev.approvals.map((a) =>
            a.id === id ? (res.approval ? res.approval : { ...a, status: resolvedStatus }) : a
          );
          const pendingApprovalIds = new Set(
            nextApprovals.filter((a) => a.status === "pending").map((a) => a.id)
          );
          const pendingByTask = new Set(
            nextApprovals.filter((a) => a.status === "pending").map((a) => a.task_id)
          );
          const nextTasks = prev.tasks.map((t) => {
            if (t.status !== "waiting_approval") return t;
            const chainIds = t.chain_task_ids && t.chain_task_ids.length > 0 ? t.chain_task_ids : [t.id];
            const stillHasPending = chainIds.some((cid) => pendingByTask.has(cid));
            if (stillHasPending) {
              return {
                ...t,
                pending_approval_ids: (t.pending_approval_ids || []).filter((pid) =>
                  pendingApprovalIds.has(pid)
                ),
              };
            }
            return {
              ...t,
              status: resumedTaskId ? ("running" as const) : ("succeeded" as const),
              pending_approval_ids: [],
            };
          });
          const pendingCount = nextApprovals.filter((a) => a.status === "pending").length;
          const nextRunning = nextTasks.filter((t) => t.status === "running").length;
          const nextWaiting = nextTasks.filter((t) => t.status === "waiting_approval").length;
          const next: ActivityResponse = {
            ...prev,
            approvals: nextApprovals,
            tasks: nextTasks,
            counts: {
              ...prev.counts,
              pending_approvals: pendingCount,
              running_tasks: nextRunning,
              waiting_approval_tasks: nextWaiting,
            },
          };
          const nextBadge: ActivityBadgeResponse = {
            pending_approvals: pendingCount,
            running_tasks: nextRunning,
            waiting_approval_tasks: nextWaiting,
          };
          setActivityBadge(nextBadge);
          lastBadgeRef.current = nextBadge;
          return next;
        });

        // Ensure the approval execution system_card is loaded before the chat attaches to resumedTaskId.
        await Promise.resolve(refreshMessages(activeSpaceId)).catch(() => {});
        void Promise.all([refreshGlobal(), refreshSpaceDetail(activeSpaceId)]);
        return {
          status: resolvedStatus,
          grantScope: resolvedGrantScope,
          resumedTaskId,
          resumeSkippedReason,
        };
      } catch (err) {
        if (err instanceof ApiError && err.status === 400 && /已处理/.test(err.message)) {
          let realStatus = parseStatusFromError(err.message);
          try {
            const fresh = await api.getActivity();
            syncActivity(fresh);
            const found = fresh.approvals.find((a) => a.id === id);
            if (
              found &&
              (found.status === "approved" ||
                found.status === "rejected" ||
                found.status === "expired")
            ) {
              realStatus = found.status;
            }
          } catch {
            // fallback to parsed status from error detail
          }
          void Promise.all([
            refreshMessages(activeSpaceId),
            refreshSpaceDetail(activeSpaceId),
          ]);
          return { status: realStatus, alreadyResolved: true };
        }
        throw err;
      }
    },
    [activeSpaceId, refreshGlobal, refreshMessages, refreshSpaceDetail, syncActivity]
  );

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

  const pendingApprovalCount = activityBadge.pending_approvals;
  const runningTaskCount = activityBadge.running_tasks;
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

  const resolvedActiveSpace = activeSpaceId
    ? activeSpaceDetail?.id === activeSpaceId
      ? activeSpaceDetail
      : spaces.find((s) => s.id === activeSpaceId) ?? null
    : null;
  const scopedActiveChatTask =
    activeChatTask && (activeChatTask.space_id || null) === activeSpaceId
      ? activeChatTask
      : null;

  const chatWorkspaceEl = (
    <ChatWorkspace
      space={resolvedActiveSpace}
      spaceId={activeSpaceId}
      messages={messages}
      activeTask={scopedActiveChatTask}
      onActiveTaskChange={(task) => {
        setActiveChatTask((prev) => {
          if (task) return task;
          if (prev && (prev.space_id || null) === activeSpaceIdRef.current) {
            return null;
          }
          return prev;
        });
      }}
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
      approvals={activity?.approvals}
      onRefreshMessages={() => refreshMessages(activeSpaceId)}
      onActivityHint={() => void refreshActivityAndApprovals()}
      onStreamingChange={setIsStreamingTask}
      resumeSignal={resumeEpoch}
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
            await api.createReminder({
              title: payload.title,
              detail: payload.detail,
              trigger_at: payload.trigger_at,
              kind: payload.kind,
              cron_expr: payload.cron_expr,
              space_id: payload.space_id,
              channels: payload.channels,
            });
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
    setSpacesExpanded(false);
    setView("chat");
    setOpenArtifact(null);
  };
  const goActivity = () => {
    bumpNavBounce("activity");
    setSpacesExpanded(false);
    setView("activity");
    setOpenArtifact(null);
  };
  const goDrive = () => {
    bumpNavBounce("files");
    setSpacesExpanded(false);
    setView("drive");
    setOpenArtifact(null);
  };
  const goSpaces = () => {
    bumpNavBounce("spaces");
    setOpenArtifact(null);
    if (view === "spaces") {
      setSpacesExpanded((prev) => !prev);
    } else {
      setView("spaces");
      setSpacesExpanded(true);
    }
  };
  const goSettings = () => {
    setSpacesExpanded(false);
    setView("settings");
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

  const inSpaceNav = view === "chat" && Boolean(activeSpaceId);
  const spacesNavCurrent = view === "spaces" || (inSpaceNav && !spacesExpanded);
  const isAccessExpired =
    currentUser?.role !== "admin" &&
    Boolean(settings?.quota?.access_expired ?? currentUser?.access_expired);
  const accessExpiresDate = (
    settings?.quota?.access_expires_at ??
    currentUser?.access_expires_at ??
    ""
  ).slice(0, 10);

  return (
    <div className="app-shell flex flex-col bg-canvas text-ink lg:flex-row">
      {/* Left rail: 4 equal primary entries (主对话 / 活动 / 云盘 / 空间), settings at bottom */}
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

        <nav aria-label="主导航" className="min-h-0 flex-1 overflow-y-auto px-2 py-2">
          <NavSliderList
            orientation="vertical"
            activeKey={
              view === "chat" && !activeSpaceId
                ? "chat"
                : view === "activity"
                  ? "activity"
                  : view === "drive"
                    ? "drive"
                    : spacesNavCurrent
                      ? "spaces"
                      : null
            }
            className="space-y-1"
          >
            <button
              type="button"
              onClick={goMain}
              aria-current={view === "chat" && !activeSpaceId}
              className="nav-oil-btn side-item side-nav-item nav-slider-item"
            >
              <NavOilIcon
                src={NAV_ICON_SRC.chat}
                size={20}
                active={view === "chat" && !activeSpaceId}
                bounceSeq={navBounceSeq.chat}
              />
              <span className="flex-1 truncate">主对话</span>
            </button>

            <button
              type="button"
              onClick={goActivity}
              aria-current={view === "activity"}
              className="nav-oil-btn side-item side-nav-item nav-slider-item"
            >
              <NavOilIcon
                src={NAV_ICON_SRC.activity}
                size={20}
                active={view === "activity"}
                bounceSeq={navBounceSeq.activity}
              />
              <span className="flex-1 truncate">活动</span>
              {pendingApprovalCount > 0 ? (
                <span
                  className="badge-alert"
                  title={`${pendingApprovalCount} 条待审批`}
                  aria-label={`${pendingApprovalCount} 条待审批`}
                >
                  {pendingApprovalCount > 99 ? "99+" : pendingApprovalCount}
                </span>
              ) : runningTaskCount > 0 ? (
                <span
                  className="inline-flex items-center gap-1"
                  title={`${runningTaskCount} 个运行中任务`}
                >
                  <span className="dot is-live" />
                  <span className="badge-new">{runningTaskCount}</span>
                </span>
              ) : null}
            </button>

            <button
              type="button"
              onClick={goDrive}
              aria-current={view === "drive"}
              className="nav-oil-btn side-item side-nav-item nav-slider-item"
            >
              <NavOilIcon
                src={NAV_ICON_SRC.files}
                size={20}
                active={view === "drive"}
                bounceSeq={navBounceSeq.files}
              />
              <span className="flex-1 truncate">云盘</span>
            </button>

            <div className="relative flex items-center">
              <button
                type="button"
                onClick={goSpaces}
                aria-current={spacesNavCurrent}
                className="nav-oil-btn side-item side-nav-item nav-slider-item !pr-9"
              >
                <NavOilIcon
                  src={NAV_ICON_SRC.spaces}
                  size={20}
                  active={view === "spaces" || inSpaceNav}
                  bounceSeq={navBounceSeq.spaces}
                />
                <span className="flex-1 truncate">空间</span>
                {spaces.length > 0 && (
                  <span className="text-[12px] tabular-nums opacity-70">{spaces.length}</span>
                )}
              </button>
              <button
                type="button"
                onClick={() => setSpacesExpanded((prev) => !prev)}
                aria-expanded={spacesExpanded}
                aria-label={spacesExpanded ? "收起空间列表" : "展开空间列表"}
                title={spacesExpanded ? "收起空间列表" : "展开空间列表"}
                className={`btn-icon absolute right-1.5 top-1/2 z-[2] -translate-y-1/2 !h-6 !w-6${
                  spacesNavCurrent ? " !text-[var(--color-brown)]" : ""
                }`}
              >
                {spacesExpanded ? (
                  <ChevronDown className="h-3.5 w-3.5" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5" />
                )}
              </button>
            </div>
          </NavSliderList>

          {spacesExpanded && (
            <div className="anim-fade mt-1.5 ml-3.5 space-y-0.5 border-l border-line pl-2">
              {spaces.map((sp) => (
                <button
                  key={sp.id}
                  type="button"
                  onClick={() => handleEnterSpace(sp.id)}
                  aria-current={view === "chat" && activeSpaceId === sp.id}
                  className="side-item side-sub-item"
                >
                  <Hash className="h-3.5 w-3.5 shrink-0 opacity-65" />
                  <span className="min-w-0 flex-1 truncate">{sp.name}</span>
                  {sp.pending_reminder_count > 0 && (
                    <span className="text-[11px] tabular-nums opacity-70">
                      {sp.pending_reminder_count}
                    </span>
                  )}
                </button>
              ))}
              {spaces.length === 0 && (
                <p className="px-2 py-1 text-[12px] text-subtle">暂无空间</p>
              )}
              <button
                type="button"
                onClick={() => setPromoteOpen(true)}
                className="side-item side-sub-item text-subtle"
                aria-label="从主对话派生空间"
                title="从主对话派生空间"
              >
                <Plus className="h-3.5 w-3.5 shrink-0" />
                <span className="min-w-0 flex-1 truncate">新建空间</span>
              </button>
            </div>
          )}
        </nav>

        <div className="shrink-0 space-y-0.5 border-t border-line p-2">
          {planRunning && (
            <button type="button" onClick={openProgress} className="side-item side-footer-item">
              <span className="dot is-live ml-[7px] mr-[7px]" />
              <span className="flex-1">进行中</span>
              {planPercent !== null && (
                <span className="text-[12px] tabular-nums text-subtle">{planPercent}%</span>
              )}
            </button>
          )}
          <button
            type="button"
            onClick={goSettings}
            aria-current={view === "settings"}
            className="side-item side-footer-item"
          >
            <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center">
              <Settings className="h-4 w-4" />
            </span>
            <span className="flex-1">设置</span>
          </button>
        </div>
      </aside>

      {/* Center workspace */}
      <main className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* Mobile top header: brand + settings entry */}
        <header className="flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-canvas px-4 lg:hidden">
          <div className="flex items-center gap-2">
            <img
              src="/icons/icon-192.png?v=2"
              alt="B 4 N G B O O M"
              className="h-6 w-6 shrink-0 rounded-[6px] object-contain"
            />
            <span className="font-sans-ui text-[13px] font-extrabold tracking-[0.06em] text-ink">
              B 4 N G B O O M
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {planRunning && (
              <button
                type="button"
                onClick={openProgress}
                className="btn-ghost !h-7 !px-2 text-[12px]"
                aria-label="查看进行中任务"
              >
                <span className="dot is-live" />
                {planPercent !== null && <span className="tabular-nums">{planPercent}%</span>}
              </button>
            )}
            <button
              type="button"
              onClick={goSettings}
              aria-current={view === "settings"}
              className={view === "settings" ? "nav-pill-active !h-7 !px-2.5 !text-[12.5px]" : "btn-ghost !h-7 !px-2.5"}
            >
              <Settings className="h-3.5 w-3.5" />
              <span>设置</span>
            </button>
          </div>
        </header>

        {isAccessExpired && (
          <div
            role="alert"
            className="flex shrink-0 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-line border-l-2 border-l-danger bg-oat px-4 py-2 text-[12.5px] text-ink sm:px-5"
          >
            <div className="flex min-w-0 items-center gap-2">
              <span className="dot is-danger shrink-0" />
              <span className="leading-[1.5]">
                账号已到期
                {accessExpiresDate ? (
                  <>
                    （<span className="num">{accessExpiresDate}</span>）
                  </>
                ) : null}
                ，共享额度已暂停使用，请联系管理员续期；也可在设置中配置自有 API Key。
              </span>
            </div>
            {view !== "settings" && (
              <button
                type="button"
                onClick={goSettings}
                className="btn-ghost !h-[26px] shrink-0 !px-2 !text-[12px]"
              >
                前往设置
              </button>
            )}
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

      {/* Mobile bottom bar: fixed order 主对话 / 活动 / 云盘 / 空间; collapses smoothly when keyboard is open */}
      <div
        className={`mobile-bottom-nav-shell shrink-0 lg:hidden${mobileKeyboardOpen ? " is-hidden" : ""}`}
        aria-hidden={mobileKeyboardOpen || undefined}
        inert={mobileKeyboardOpen}
      >
        <div className="mobile-bottom-nav-inner">
          <nav
            aria-label="底部导航"
            className="pb-safe border-t border-line bg-canvas px-2 pt-1.5"
          >
            <NavSliderList
              orientation="horizontal"
              activeKey={
                view === "chat" && !activeSpaceId
                  ? "chat"
                  : view === "activity"
                    ? "activity"
                    : view === "drive"
                      ? "files"
                      : view === "spaces" || inSpaceNav
                        ? "spaces"
                        : null
              }
              className="grid grid-cols-4 gap-1"
            >
              {[
                {
                  key: "chat",
                  label: "主对话",
                  iconSrc: NAV_ICON_SRC.chat,
                  active: view === "chat" && !activeSpaceId,
                  badge: 0,
                  badgeAlert: false,
                  onClick: goMain,
                },
                {
                  key: "activity",
                  label: "活动",
                  iconSrc: NAV_ICON_SRC.activity,
                  active: view === "activity",
                  badge: pendingApprovalCount > 0 ? pendingApprovalCount : runningTaskCount,
                  badgeAlert: pendingApprovalCount > 0,
                  onClick: goActivity,
                },
                {
                  key: "files",
                  label: "云盘",
                  iconSrc: NAV_ICON_SRC.files,
                  active: view === "drive",
                  badge: 0,
                  badgeAlert: false,
                  onClick: goDrive,
                },
                {
                  key: "spaces",
                  label: "空间",
                  iconSrc: NAV_ICON_SRC.spaces,
                  active: view === "spaces" || inSpaceNav,
                  badge: 0,
                  badgeAlert: false,
                  onClick: () => {
                    bumpNavBounce("spaces");
                    setOpenArtifact(null);
                    setView("spaces");
                  },
                },
              ].map((tab) => (
                <button
                  key={tab.key}
                  type="button"
                  onClick={tab.onClick}
                  aria-current={tab.active}
                  className="nav-oil-btn mobile-nav-tab nav-slider-item"
                >
                  <NavOilIcon
                    src={tab.iconSrc}
                    size={26}
                    active={tab.active}
                    bounceSeq={navBounceSeq[tab.key]}
                  />
                  <span>{tab.label}</span>
                  {tab.badge > 0 && (
                    <span
                      className={`${tab.badgeAlert ? "badge-alert" : "badge-new"} absolute right-2 top-1 z-10`}
                    >
                      {tab.badge > 99 ? "99+" : tab.badge}
                    </span>
                  )}
                </button>
              ))}
            </NavSliderList>
          </nav>
        </div>
      </div>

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
