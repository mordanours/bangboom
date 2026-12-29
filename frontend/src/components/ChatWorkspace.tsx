import { FormEvent, useEffect, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Bell,
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  FileText,
  Layers,
  Loader2,
  Mic,
  MicOff,
  Paperclip,
  RefreshCw,
  Shield,
  X,
} from "lucide-react";
import { ApiError, api, subscribeTaskStream } from "../lib/api";
import { formatBytes, formatClock, formatDuration, formatWhen } from "../lib/format";
import type {
  ActiveChatTask,
  ApprovalGrantScope,
  ApprovalItem,
  ApprovalResolveResult,
  ChatMessage,
  MessageAttachment,
  ProgressSnapshot,
  SpaceItem,
  ToolStep,
} from "../lib/types";
import {
  ApprovalActionCard,
  formatApprovalPayload,
  getApprovalCardMeta,
  getApprovalItemMeta,
  supportsTaskGrant,
  useApprovalResolver,
} from "./ApprovalActionCard";
import { RichMessageContent, SystemCardContent } from "./CollapsibleOutputBlock";

const SSE_RETRY_DELAYS_MS = [1000, 2000, 3500, 5000, 8000, 10000];
const SSE_STALL_RECONNECT_MS = 40_000;
const SSE_RESUME_STALE_MS = 3_000;

interface Props {
  space: SpaceItem | null;
  spaceId?: string | null;
  messages: ChatMessage[];
  activeTask?: ActiveChatTask | null;
  onActiveTaskChange?: (task: ActiveChatTask | null) => void;
  onMessagesChange: (updater: (prev: ChatMessage[]) => ChatMessage[]) => void;
  onOpenArtifact: (artifactId: string) => void;
  onEnterSpace: (spaceId: string) => void;
  onOpenPromoteModal: () => void;
  onOpenActivity: () => void;
  onSpaceOrDataMutated: () => void;
  onResolveApproval: (
    approvalId: string,
    decision: "approve" | "reject",
    grantScope?: ApprovalGrantScope
  ) => Promise<ApprovalResolveResult>;
  approvals?: ApprovalItem[];
  onRefreshMessages?: () => Promise<void> | void;
  onActivityHint?: () => void;
  onStreamingChange?: (streaming: boolean) => void;
  resumeSignal?: number;
  activeProgress?: ProgressSnapshot | null;
  onProgressUpdated?: (snapshot: ProgressSnapshot) => void;
  onOpenProgressBoard?: () => void;
  onSpaceAppUpdated?: () => void;
  queuedPrompt?: { id: number; spaceId: string | null; text: string } | null;
  onConsumeQueuedPrompt?: (id: number) => void;
}

interface SpeechRecognitionResultItem {
  isFinal?: boolean;
  0: { transcript: string };
}

interface SpeechRecognitionLike {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { results: ArrayLike<SpeechRecognitionResultItem> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

const TOOL_LABELS: Record<string, string> = {
  web_search: "联网搜索",
  web_fetch: "读取网页",
  read_artifact: "读取文档",
  save_artifact: "保存文档",
  create_reminder: "创建提醒",
  update_profile_or_memory: "更新记忆",
  route_to_space: "转入空间",
  promote_to_space: "派生空间",
  delete_artifact: "删除文档",
  save_space_app: "保存空间应用",
  patch_space_app: "修补空间应用",
  inject_artifact_into_space_app: "注入文档到应用",
  read_space_app: "读取空间应用",
  run_cloud_sandbox: "云端沙箱",
  list_vault_credentials: "查看凭据",
  request_credential_use: "使用凭据",
  pc_companion_status: "电脑状态",
  pc_run_command: "电脑命令",
  pc_open_browser_auth: "电脑登录",
  progress_set_plan: "制定计划",
  progress_update_step: "更新进度",
  progress_record_lesson: "记录经验",
  progress_get_lessons: "读取经验",
};

const HIGH_RISK_TOOLS = new Set([
  "delete_artifact",
  "run_cloud_sandbox",
  "request_credential_use",
  "pc_run_command",
]);

const toolLabel = (tool: string) => TOOL_LABELS[tool] || tool;

const SPACE_SUGGESTIONS = ["总结一下这个空间目前的进展", "帮我整理接下来的待办", "列出相关文档里的要点"];
const MAIN_SUGGESTIONS = [
  "提醒我今晚 9 点复盘今天",
  "帮我调研一个新主题并存成文档",
  "围绕刚才聊的内容派生一个空间",
];

/** One quiet line per turn: "用了 3 个工具" + chevron; expands to a plain list. */
function ToolStepsLine({ steps }: { steps: ToolStep[] }) {
  const [open, setOpen] = useState(false);
  if (!steps.length) return null;
  const sorted = [...steps].sort((a, b) => a.step - b.step);
  return (
    <div className="text-[13px]">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="inline-flex items-center gap-1 text-subtle hover:text-ink transition-colors"
      >
        <span>用了 {steps.length} 个工具</span>
        {open ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
      </button>
      {open && <ToolStepList steps={sorted} />}
    </div>
  );
}

function ToolStepList({ steps }: { steps: ToolStep[] }) {
  return (
    <ul className="mt-1.5 space-y-1 pl-1 anim-fade">
      {steps.map((s) => (
        <li key={s.step} className="flex items-center gap-2 text-[12.5px] text-muted min-w-0">
          {HIGH_RISK_TOOLS.has(s.tool) ? (
            <Shield className="w-3.5 h-3.5 text-subtle shrink-0" aria-label="高风险" />
          ) : (
            <span className="dot" />
          )}
          <span className="text-ink shrink-0">{toolLabel(s.tool)}</span>
          <span className="truncate text-subtle">
            {s.status === "running"
              ? "执行中…"
              : s.status === "waiting_approval"
              ? "等待确认"
              : s.status === "error"
              ? s.summary || "失败"
              : s.summary || "完成"}
          </span>
        </li>
      ))}
    </ul>
  );
}

export function ChatWorkspace({
  space,
  spaceId,
  messages,
  activeTask,
  onActiveTaskChange,
  onMessagesChange,
  onOpenArtifact,
  onEnterSpace,
  onOpenPromoteModal,
  onOpenActivity,
  onSpaceOrDataMutated,
  onResolveApproval,
  approvals,
  onRefreshMessages,
  onActivityHint,
  onStreamingChange,
  resumeSignal = 0,
  activeProgress,
  onProgressUpdated,
  onOpenProgressBoard,
  onSpaceAppUpdated,
  queuedPrompt,
  onConsumeQueuedPrompt,
}: Props) {
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [streamText, setStreamText] = useState("");
  const [streamReasoning, setStreamReasoning] = useState("");
  const [reasoningExpanded, setReasoningExpanded] = useState(false);
  const [toolStreamProgress, setToolStreamProgress] = useState<{
    step: number;
    tool: string;
    bytes: number;
  } | null>(null);
  const [streamSteps, setStreamSteps] = useState<ToolStep[]>([]);
  const [streamApprovals, setStreamApprovals] = useState<MessageAttachment[]>([]);
  const [retryStatus, setRetryStatus] = useState<{
    attempt: number;
    maxAttempts: number;
    delaySec: number;
    message: string;
  } | null>(null);
  const [continuingStatus, setContinuingStatus] = useState<{
    continuation: number;
    maxContinuations: number;
    stepsCompleted: number;
    message: string;
  } | null>(null);
  const [stickyUnattachedIds, setStickyUnattachedIds] = useState<string[]>([]);
  const [turnSteps, setTurnSteps] = useState<Record<string, ToolStep[]>>({});
  const currentSpaceId = spaceId !== undefined ? spaceId : space?.id || null;
  const [elapsedSec, setElapsedSec] = useState(0);
  const streamStartedAtRef = useRef<number | null>(null);

  useEffect(() => {
    if (!sending) {
      setElapsedSec(0);
      return;
    }
    const startedAt = streamStartedAtRef.current ?? Date.now();
    setElapsedSec(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)));
    const timer = window.setInterval(() => {
      const base = streamStartedAtRef.current ?? startedAt;
      setElapsedSec(Math.max(0, Math.floor((Date.now() - base) / 1000)));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [sending]);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamDisconnected, setStreamDisconnected] = useState(false);
  const [streamStalled, setStreamStalled] = useState(false);
  const [streamReconnecting, setStreamReconnecting] = useState<{
    attempt: number;
    maxAttempts: number;
  } | null>(null);
  const [bannerExpandedId, setBannerExpandedId] = useState<string | null>(null);
  const [syncingStream, setSyncingStream] = useState(false);
  const [pendingUploadIds, setPendingUploadIds] = useState<{ id: string; title: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const [recording, setRecording] = useState(false);
  const [stepsExpanded, setStepsExpanded] = useState(false);
  const [dismissedPlanId, setDismissedPlanId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [focused, setFocused] = useState(false);
  const [atBottom, setAtBottom] = useState(true);

  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const fileRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const recogRef = useRef<SpeechRecognitionLike | null>(null);
  const voiceBaseRef = useRef<string>("");
  const lastConsumedPromptIdRef = useRef<number | null>(null);
  const streamStepsRef = useRef<ToolStep[]>([]);
  const sendingRef = useRef(false);
  const pendingResumeTaskIdRef = useRef<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const lastStreamActivityRef = useRef<number>(0);
  const streamSessionIdRef = useRef(0);
  const activeTaskIdRef = useRef<string | null>(null);
  const lastDisconnectedTaskIdRef = useRef<string | null>(null);
  const reconnectKickRef = useRef<null | "stall" | "resume">(null);
  const wasHiddenSinceActivityRef = useRef(false);
  const inBackoffRef = useRef(false);
  const wakeReconnectRef = useRef<((reason: "resume" | "cancel") => void) | null>(null);
  const completedTaskIdsRef = useRef<Set<string>>(new Set());
  const onStreamingChangeRef = useRef(onStreamingChange);
  onStreamingChangeRef.current = onStreamingChange;
  const onActiveTaskChangeRef = useRef(onActiveTaskChange);
  onActiveTaskChangeRef.current = onActiveTaskChange;

  sendingRef.current = sending;

  useEffect(() => {
    onStreamingChangeRef.current?.(sending);
  }, [sending]);

  useEffect(() => {
    return () => {
      onStreamingChangeRef.current?.(false);
    };
  }, []);

  // Watchdog: server sends SSE heartbeat/ping every 15s (including during upstream 429 retries).
  // If silent >40s (e.g. half-open TCP on iOS Safari), abort the hung fetch so attachTaskStream auto-reconnects.
  useEffect(() => {
    if (!sending) {
      setStreamStalled(false);
      return;
    }
    lastStreamActivityRef.current = Date.now();
    const checkTimer = window.setInterval(() => {
      if (inBackoffRef.current) return;
      if (Date.now() - lastStreamActivityRef.current > SSE_STALL_RECONNECT_MS) {
        setStreamStalled(true);
        if (activeTaskIdRef.current && abortRef.current && !abortRef.current.signal.aborted) {
          reconnectKickRef.current = "stall";
          abortRef.current.abort();
        }
      }
    }, 4000);
    const onOffline = () => setStreamStalled(true);
    const onHidden = () => {
      if (document.visibilityState === "hidden") {
        wasHiddenSinceActivityRef.current = true;
      }
    };
    const onOnline = () => {
      if (wakeReconnectRef.current) {
        wakeReconnectRef.current("resume");
      } else if (
        activeTaskIdRef.current &&
        abortRef.current &&
        !abortRef.current.signal.aborted &&
        (wasHiddenSinceActivityRef.current ||
          Date.now() - lastStreamActivityRef.current > SSE_RESUME_STALE_MS)
      ) {
        reconnectKickRef.current = "resume";
        abortRef.current.abort();
      }
    };
    document.addEventListener("visibilitychange", onHidden);
    window.addEventListener("offline", onOffline);
    window.addEventListener("online", onOnline);
    return () => {
      window.clearInterval(checkTimer);
      document.removeEventListener("visibilitychange", onHidden);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("online", onOnline);
    };
  }, [sending]);

  const hasSpeechApi =
    typeof window !== "undefined" &&
    ("SpeechRecognition" in window || "webkitSpeechRecognition" in window);

  const scrollToBottom = () => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    stickRef.current = near;
    setAtBottom(near);
  };

  // Stick to bottom while content grows, unless the user scrolled up.
  useEffect(() => {
    if (stickRef.current) scrollToBottom();
  }, [
    messages.length,
    streamText,
    streamSteps.length,
    streamApprovals.length,
    retryStatus?.attempt,
    continuingStatus?.continuation,
    sending,
    toolStreamProgress?.step,
    streamError,
  ]);

  useEffect(() => {
    stickRef.current = true;
    setAtBottom(true);
    setStickyUnattachedIds([]);
    setStreamApprovals([]);
    setRetryStatus(null);
    setContinuingStatus(null);
    setStreamReconnecting(null);
    setStreamDisconnected(false);
    setStreamStalled(false);
    setStreamError(null);
    setStreamText("");
    setStreamReasoning("");
    setReasoningExpanded(false);
    setToolStreamProgress(null);
    setStreamSteps([]);
    streamStepsRef.current = [];
    setSending(false);
    sendingRef.current = false;
    streamStartedAtRef.current = null;
    setBannerExpandedId(null);
    pendingResumeTaskIdRef.current = null;
    lastDisconnectedTaskIdRef.current = null;
    scrollToBottom();
  }, [currentSpaceId]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const nextHeight = Math.min(el.scrollHeight, 180);
    el.style.height = `${Math.max(24, nextHeight)}px`;
  }, [input]);

  useEffect(() => {
    return () => {
      streamSessionIdRef.current += 1;
      activeTaskIdRef.current = null;
      reconnectKickRef.current = null;
      wakeReconnectRef.current?.("cancel");
      wakeReconnectRef.current = null;
      abortRef.current?.abort();
      recogRef.current?.stop();
    };
  }, [currentSpaceId]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    };
  }, []);

  const copyMessage = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopiedId(null), 1500);
    } catch {
      // clipboard unavailable; ignore
    }
  };

  const toggleVoice = () => {
    if (!hasSpeechApi) return;
    if (recording && recogRef.current) {
      recogRef.current.stop();
      setRecording(false);
      return;
    }
    const win = window as unknown as Record<string, new () => SpeechRecognitionLike>;
    const Ctor = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!Ctor) return;
    voiceBaseRef.current = input.trimEnd();
    const recog = new Ctor();
    recog.lang = "zh-CN";
    recog.interimResults = true;
    recog.continuous = false;
    recog.onresult = (e) => {
      // Rebuild full session transcript from e.results instead of appending to prev on every callback.
      const parts: string[] = [];
      for (let i = 0; i < e.results.length; i += 1) {
        const seg = e.results[i]?.[0]?.transcript || "";
        if (seg) parts.push(seg);
      }
      const spoken = parts.join("").trim();
      const base = voiceBaseRef.current;
      setInput(base ? (spoken ? `${base} ${spoken}` : base) : spoken);
    };
    recog.onerror = () => setRecording(false);
    recog.onend = () => setRecording(false);
    recogRef.current = recog;
    setRecording(true);
    recog.start();
  };

  const handleFileChange = async (files: FileList | null) => {
    if (!files || !files.length) return;
    setUploading(true);
    try {
      for (const file of Array.from(files)) {
        const art = await api.uploadArtifact(file, currentSpaceId);
        setPendingUploadIds((prev) => [...prev, { id: art.id, title: art.title }]);
      }
      onSpaceOrDataMutated();
    } catch (err) {
      setStreamError(err instanceof Error ? err.message : "上传失败");
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const waitForReconnect = (delayMs: number): Promise<"retry" | "resume" | "cancel"> =>
    new Promise((resolve) => {
      inBackoffRef.current = true;
      let done = false;
      let timer: number | null = null;

      const finish = (reason: "retry" | "resume" | "cancel") => {
        if (done) return;
        done = true;
        inBackoffRef.current = false;
        if (timer !== null) window.clearTimeout(timer);
        window.removeEventListener("online", onOnline);
        if (wakeReconnectRef.current === wake) {
          wakeReconnectRef.current = null;
        }
        resolve(reason);
      };

      const wake = (reason: "resume" | "cancel") => finish(reason);
      const onOnline = () => finish("resume");

      wakeReconnectRef.current = wake;
      window.addEventListener("online", onOnline);
      // If browser is currently offline, wait for online/resume event rather than burning retry attempts.
      if (typeof navigator === "undefined" || navigator.onLine !== false) {
        timer = window.setTimeout(() => finish("retry"), delayMs);
      }
    });

  const attachTaskStream = async (
    taskId: string,
    options?: { startedAt?: string | null }
  ) => {
    if (activeTaskIdRef.current === taskId && sendingRef.current) {
      return;
    }
    const sessionId = ++streamSessionIdRef.current;
    activeTaskIdRef.current = taskId;
    lastDisconnectedTaskIdRef.current = null;
    reconnectKickRef.current = null;
    wakeReconnectRef.current?.("cancel");
    wakeReconnectRef.current = null;
    abortRef.current?.abort();

    const parsedStart = options?.startedAt ? Date.parse(options.startedAt) : NaN;
    streamStartedAtRef.current = Number.isFinite(parsedStart) ? parsedStart : Date.now();
    setElapsedSec(Math.max(0, Math.floor((Date.now() - streamStartedAtRef.current) / 1000)));

    stickRef.current = true;
    setAtBottom(true);
    setSending(true);
    sendingRef.current = true;
    setStreamError(null);
    setStreamDisconnected(false);
    setStreamStalled(false);
    setStreamReconnecting(null);
    setRetryStatus(null);
    setContinuingStatus(null);
    setStreamText("");
    setStreamReasoning("");
    setReasoningExpanded(false);
    setToolStreamProgress(null);
    setStreamSteps([]);
    setStreamApprovals([]);
    streamStepsRef.current = [];
    setStepsExpanded(false);

    onActivityHint?.();

    const updateSteps = (updater: (prev: ToolStep[]) => ToolStep[]) => {
      const next = updater(streamStepsRef.current);
      streamStepsRef.current = next;
      setStreamSteps(next);
    };

    // Persist across reconnect attempts for the same taskId so backend bus.history replay is 100% idempotent.
    let highWaterTextLen = 0;
    let highWaterReasoningLen = 0;
    const seenApprovalIds = new Set<string>();
    const seenMutatedEvents = new Set<string>();
    let receivedTerminal = false;
    let retryAttempt = 0;
    const maxRetries = SSE_RETRY_DELAYS_MS.length;

    try {
      while (sessionId === streamSessionIdRef.current && !receivedTerminal) {
        if (retryAttempt > 0) {
          setStreamReconnecting({ attempt: retryAttempt, maxAttempts: maxRetries });
          // Catch up approvals/activity immediately during reconnect so pending approvals never wait for SSE.
          onActivityHint?.();
        }

        const ctrl = new AbortController();
        abortRef.current = ctrl;
        reconnectKickRef.current = null;
        wasHiddenSinceActivityRef.current = false;
        lastStreamActivityRef.current = Date.now();

        let attemptText = "";
        let attemptReasoning = "";
        let attemptGotRealData = false;
        let fatalErrorMessage: string | null = null;

        try {
          await subscribeTaskStream(
            taskId,
            (event, data) => {
              if (sessionId !== streamSessionIdRef.current) return;
              lastStreamActivityRef.current = Date.now();
              wasHiddenSinceActivityRef.current = false;
              attemptGotRealData = true;
              setStreamStalled(false);
              setStreamReconnecting(null);

              if (event === "ping") {
                if (data.status === "retrying" && data.retry && typeof data.retry === "object") {
                  const r = data.retry as Record<string, unknown>;
                  setRetryStatus((prev) =>
                    prev || {
                      attempt: Number(r.attempt || 1),
                      maxAttempts: Number(r.max_attempts || 5),
                      delaySec: Number(r.delay_sec || 0),
                      message: String(r.message || "模型繁忙，正在重试…"),
                    }
                  );
                }
              } else if (event === "delta") {
                setRetryStatus(null);
                attemptText += String(data.text || "");
                if (attemptText.length >= highWaterTextLen) {
                  highWaterTextLen = attemptText.length;
                  setStreamText(attemptText);
                }
                setToolStreamProgress(null);
              } else if (event === "reasoning") {
                setRetryStatus(null);
                attemptReasoning += String(data.text || "");
                if (attemptReasoning.length >= highWaterReasoningLen) {
                  highWaterReasoningLen = attemptReasoning.length;
                  setStreamReasoning(attemptReasoning);
                }
              } else if (event === "retry") {
                setStreamError(null);
                setRetryStatus({
                  attempt: Number(data.attempt || 1),
                  maxAttempts: Number(data.max_attempts || 5),
                  delaySec: Number(data.delay_sec || 0),
                  message: String(data.message || "模型繁忙，正在重试…"),
                });
              } else if (event === "continuing") {
                setRetryStatus(null);
                setToolStreamProgress(null);
                setContinuingStatus({
                  continuation: Number(data.continuation || 1),
                  maxContinuations: Number(data.max_continuations || 2),
                  stepsCompleted: Number(data.steps_completed || 0),
                  message: String(data.message || "继续执行中"),
                });
              } else if (event === "tool_progress") {
                setRetryStatus(null);
                setToolStreamProgress({
                  step: Number(data.step || 1),
                  tool: String(data.tool || "tool"),
                  bytes: Number(data.bytes || 0),
                });
              } else if (event === "tool_start") {
                setRetryStatus(null);
                const step = data as unknown as ToolStep;
                setToolStreamProgress(null);
                updateSteps((prev) => [...prev.filter((s) => s.step !== step.step), step]);
              } else if (event === "tool_end") {
                const step = data as unknown as ToolStep;
                updateSteps((prev) => [...prev.filter((s) => s.step !== step.step), step]);
              } else if (event === "progress_updated") {
                if (onProgressUpdated) {
                  onProgressUpdated(data as unknown as ProgressSnapshot);
                }
              } else if (event === "space_app_updated") {
                const key = `space_app_${JSON.stringify(data)}`;
                if (!seenMutatedEvents.has(key)) {
                  seenMutatedEvents.add(key);
                  onSpaceAppUpdated?.();
                  onSpaceOrDataMutated();
                }
              } else if (event === "approval_created") {
                const card = data as unknown as MessageAttachment;
                if (card.approval_id) {
                  setStreamApprovals((prev) =>
                    prev.some((a) => a.approval_id === card.approval_id)
                      ? prev
                      : [...prev, { ...card, card_type: "approval_created" }]
                  );
                  if (!seenApprovalIds.has(card.approval_id)) {
                    seenApprovalIds.add(card.approval_id);
                    onActivityHint?.();
                    onSpaceOrDataMutated();
                  }
                }
              } else if (
                event === "artifact_created" ||
                event === "reminder_created" ||
                event === "space_created"
              ) {
                const key = `${event}_${String(
                  data.artifact_id || data.reminder_id || data.space_id || ""
                )}`;
                if (!seenMutatedEvents.has(key)) {
                  seenMutatedEvents.add(key);
                  onSpaceOrDataMutated();
                }
              } else if (event === "done") {
                receivedTerminal = true;
                completedTaskIdsRef.current.add(taskId);
                onActiveTaskChangeRef.current?.(null);
                const msg = data.message as unknown as ChatMessage | undefined;
                if (msg) {
                  const finished = streamStepsRef.current;
                  if (finished.length > 0) {
                    setTurnSteps((prev) => ({ ...prev, [msg.id]: finished }));
                  }
                  onMessagesChange((prev) =>
                    prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]
                  );
                } else {
                  // DB-fallback done payload (e.g. task finished while client was suspended): load persisted message.
                  void Promise.resolve(onRefreshMessages?.());
                }
                setStreamText("");
                setStreamReasoning("");
                setRetryStatus(null);
                setContinuingStatus(null);
                setToolStreamProgress(null);
                setStreamApprovals([]);
                streamStepsRef.current = [];
                setStreamSteps([]);
                setStreamReconnecting(null);
                setStreamStalled(false);
                setStreamDisconnected(false);
                setStreamError(null);
                setSending(false);
                sendingRef.current = false;
                onActivityHint?.();
                onSpaceOrDataMutated();
              } else if (event === "error") {
                receivedTerminal = true;
                completedTaskIdsRef.current.add(taskId);
                onActiveTaskChangeRef.current?.(null);
                const errMsg = data.assistant_message as unknown as ChatMessage | undefined;
                if (errMsg && errMsg.id) {
                  const finished = streamStepsRef.current;
                  if (finished.length > 0) {
                    setTurnSteps((prev) => ({ ...prev, [errMsg.id]: finished }));
                  }
                  onMessagesChange((prev) =>
                    prev.some((m) => m.id === errMsg.id) ? prev : [...prev, errMsg]
                  );
                  setStreamText("");
                  setStreamReasoning("");
                  streamStepsRef.current = [];
                  setStreamSteps([]);
                }
                setRetryStatus(null);
                setContinuingStatus(null);
                setStreamReconnecting(null);
                setStreamError(String(data.message || "任务执行失败"));
                setStreamDisconnected(false);
                setToolStreamProgress(null);
                setSending(false);
                sendingRef.current = false;
                setStreamStalled(false);
                onActivityHint?.();
                onSpaceOrDataMutated();
              }
            },
            ctrl.signal,
            {
              onActivity: () => {
                if (sessionId !== streamSessionIdRef.current) return;
                lastStreamActivityRef.current = Date.now();
                wasHiddenSinceActivityRef.current = false;
                attemptGotRealData = true;
                setStreamStalled(false);
                setStreamReconnecting(null);
              },
            }
          );
        } catch (err) {
          if (sessionId !== streamSessionIdRef.current) break;
          const isAbort = (err as Error).name === "AbortError";
          const kickReason = reconnectKickRef.current;
          reconnectKickRef.current = null;

          if (isAbort && !kickReason) {
            // Cancelled intentionally (unmount / space change / manual sync).
            break;
          }

          if (
            !isAbort &&
            err instanceof ApiError &&
            err.status >= 400 &&
            err.status < 500 &&
            err.status !== 408 &&
            err.status !== 429
          ) {
            fatalErrorMessage = err.message || "连接任务流失败";
          } else if (kickReason === "resume") {
            // Foreground resume kick: immediately reconnect without backoff penalty.
            retryAttempt = 0;
            setStreamStalled(false);
            setStreamReconnecting({ attempt: 1, maxAttempts: maxRetries });
            continue;
          }
        }

        if (sessionId !== streamSessionIdRef.current || receivedTerminal) break;

        if (fatalErrorMessage) {
          completedTaskIdsRef.current.add(taskId);
          onActiveTaskChangeRef.current?.(null);
          setRetryStatus(null);
          setContinuingStatus(null);
          setStreamReconnecting(null);
          setStreamDisconnected(false);
          setStreamError(fatalErrorMessage);
          setToolStreamProgress(null);
          setSending(false);
          sendingRef.current = false;
          setStreamStalled(false);
          onActivityHint?.();
          onSpaceOrDataMutated();
          break;
        }

        // Stream dropped unexpectedly or stalled without terminal event -> auto-reconnect with backoff.
        if (attemptGotRealData) {
          retryAttempt = 0;
        }
        if (retryAttempt >= maxRetries) {
          lastDisconnectedTaskIdRef.current = taskId;
          setRetryStatus(null);
          setContinuingStatus(null);
          setStreamReconnecting(null);
          setStreamDisconnected(true);
          setStreamError(
            "连接中断，自动重连已暂停（任务仍在后台正常运行，不受影响）。切回页面将自动重连，也可点击重新连接或刷新同步。"
          );
          setToolStreamProgress(null);
          setSending(false);
          sendingRef.current = false;
          setStreamStalled(false);
          onActivityHint?.();
          onSpaceOrDataMutated();
          break;
        }

        const delayMs = SSE_RETRY_DELAYS_MS[retryAttempt] ?? 8000;
        retryAttempt += 1;
        setStreamReconnecting({ attempt: retryAttempt, maxAttempts: maxRetries });
        onActivityHint?.();

        const wakeReason = await waitForReconnect(delayMs);
        if (wakeReason === "cancel" || sessionId !== streamSessionIdRef.current) {
          break;
        }
        if (wakeReason === "resume") {
          retryAttempt = 0;
        }
      }
    } finally {
      if (sessionId === streamSessionIdRef.current) {
        activeTaskIdRef.current = null;
        inBackoffRef.current = false;
        setStreamReconnecting(null);
        const queuedResume = pendingResumeTaskIdRef.current;
        if (queuedResume) {
          pendingResumeTaskIdRef.current = null;
          void attachTaskStream(queuedResume);
        } else if (!receivedTerminal && sendingRef.current) {
          setSending(false);
          sendingRef.current = false;
        }
      }
    }
  };

  // Auto-reattach to an in-flight backend task for the current conversation
  // (e.g. after navigating to Activity / Spaces / Drive and returning, switching desktop
  // Space app/chat tabs, reloading the page, or approving an action from Activity).
  useEffect(() => {
    if (!activeTask || activeTask.status !== "running") return;
    if ((activeTask.space_id || null) !== currentSpaceId) return;
    if (activeTaskIdRef.current === activeTask.id) return;
    if (completedTaskIdsRef.current.has(activeTask.id)) return;
    if (sendingRef.current) return;
    void attachTaskStream(activeTask.id, { startedAt: activeTask.created_at });
  }, [activeTask, currentSpaceId]);

  // On foreground resume (visibilitychange / focus / pageshow / online):
  // kick any hung/backoff SSE stream immediately, or auto-recover a previously disconnected stream.
  const prevResumeSignalRef = useRef(resumeSignal);
  useEffect(() => {
    if (resumeSignal === prevResumeSignalRef.current) return;
    prevResumeSignalRef.current = resumeSignal;

    if (activeTaskIdRef.current) {
      if (wakeReconnectRef.current) {
        wakeReconnectRef.current("resume");
      } else if (
        abortRef.current &&
        !abortRef.current.signal.aborted &&
        (wasHiddenSinceActivityRef.current ||
          Date.now() - lastStreamActivityRef.current > SSE_RESUME_STALE_MS)
      ) {
        wasHiddenSinceActivityRef.current = false;
        reconnectKickRef.current = "resume";
        abortRef.current.abort();
      }
    } else if (streamDisconnected && lastDisconnectedTaskIdRef.current && !sendingRef.current) {
      const targetTaskId = lastDisconnectedTaskIdRef.current;
      lastDisconnectedTaskIdRef.current = null;
      void attachTaskStream(targetTaskId);
    }
  }, [resumeSignal, streamDisconnected]);

  const sendMessageText = async (rawContent: string, clearComposer = false) => {
    const content = rawContent.trim();
    if (!content || sending || sendingRef.current) return;

    stickRef.current = true;
    setAtBottom(true);
    setSending(true);
    sendingRef.current = true;
    streamStartedAtRef.current = Date.now();
    setStreamError(null);
    setStreamDisconnected(false);
    setStreamStalled(false);
    setStreamText("");
    setStreamReasoning("");
    setReasoningExpanded(false);
    setToolStreamProgress(null);
    setStreamSteps([]);
    streamStepsRef.current = [];
    setStepsExpanded(false);
    const attachmentIds = clearComposer ? pendingUploadIds.map((p) => p.id) : [];
    if (clearComposer) {
      setInput("");
      setPendingUploadIds([]);
    }

    try {
      const res = await api.sendChat({
        content,
        space_id: currentSpaceId,
        attachment_ids: attachmentIds,
      });
      onMessagesChange((prev) =>
        prev.some((m) => m.id === res.message.id) ? prev : [...prev, res.message]
      );
      onActiveTaskChangeRef.current?.({
        id: res.task_id,
        space_id: currentSpaceId,
        title: content.slice(0, 60),
        kind: "chat_agent",
        status: "running",
        steps: [],
        created_at: res.message.created_at || new Date().toISOString(),
        live: true,
      });
      await attachTaskStream(res.task_id, { startedAt: res.message.created_at });
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        const rawMsg = err instanceof Error ? err.message : "";
        setStreamError(rawMsg || "发送失败");
        onSpaceOrDataMutated();
      }
      setSending(false);
      sendingRef.current = false;
      setStreamStalled(false);
    }
  };

  const reconnectAfterDisconnect = () => {
    const targetTaskId = lastDisconnectedTaskIdRef.current;
    if (!targetTaskId || sendingRef.current) {
      void syncAfterDisconnect();
      return;
    }
    completedTaskIdsRef.current.delete(targetTaskId);
    lastDisconnectedTaskIdRef.current = null;
    void attachTaskStream(targetTaskId);
  };

  const syncAfterDisconnect = async () => {
    const retryTaskId = lastDisconnectedTaskIdRef.current;
    if (sending && (streamStalled || streamReconnecting)) {
      streamSessionIdRef.current += 1;
      activeTaskIdRef.current = null;
      reconnectKickRef.current = null;
      wakeReconnectRef.current?.("cancel");
      abortRef.current?.abort();
      setSending(false);
      sendingRef.current = false;
    }
    if (retryTaskId) {
      completedTaskIdsRef.current.delete(retryTaskId);
    }
    setSyncingStream(true);
    try {
      await Promise.resolve(onRefreshMessages?.());
      onActivityHint?.();
      onSpaceOrDataMutated();
      setStreamError(null);
      setStreamDisconnected(false);
      setStreamStalled(false);
      setStreamReconnecting(null);
      if (retryTaskId) {
        lastDisconnectedTaskIdRef.current = null;
      }
    } finally {
      setSyncingStream(false);
    }
  };

  useEffect(() => {
    if (!queuedPrompt) return;
    if (queuedPrompt.spaceId !== currentSpaceId) return;
    if (lastConsumedPromptIdRef.current === queuedPrompt.id) return;
    if (sending) return;
    lastConsumedPromptIdRef.current = queuedPrompt.id;
    onConsumeQueuedPrompt?.(queuedPrompt.id);
    void sendMessageText(queuedPrompt.text, false);
  }, [queuedPrompt, currentSpaceId, sending]);

  const handleSend = async (e?: FormEvent) => {
    if (e) e.preventDefault();
    await sendMessageText(input, true);
  };

  const {
    busyActions: busyApprovals,
    resolvedMap: resolvedApprovals,
    errorMap: approvalErrors,
    resolve: resolveApproval,
  } = useApprovalResolver(onResolveApproval, (_id, decision, outcome) => {
    if (decision === "approve" && outcome.resumedTaskId) {
      onActiveTaskChangeRef.current?.({
        id: outcome.resumedTaskId,
        space_id: currentSpaceId,
        title: "审批续跑任务",
        kind: "chat_agent",
        status: "running",
        steps: [],
        created_at: new Date().toISOString(),
        live: true,
      });
      if (sendingRef.current) {
        pendingResumeTaskIdRef.current = outcome.resumedTaskId;
      } else {
        void attachTaskStream(outcome.resumedTaskId);
      }
    }
  });

  const renderAttachmentCard = (att: MessageAttachment, key: string) => {
    if (att.card_type === "artifact_created" || att.card_type === "artifact_ref") {
      return (
        <button
          key={key}
          type="button"
          onClick={() => att.artifact_id && onOpenArtifact(att.artifact_id)}
          className="w-full text-left flex items-center justify-between gap-3 px-4 py-2.5 rounded-xl bg-oat border border-line hover:border-line-strong transition-colors"
        >
          <div className="min-w-0 flex items-center gap-3">
            <FileText className="w-4 h-4 text-muted shrink-0" />
            <div className="min-w-0">
              <div className="text-[14px] font-medium text-ink truncate">
                {att.title || att.artifact_id}
              </div>
              {(att.summary || att.size_bytes) && (
                <div className="text-[12px] text-subtle truncate">
                  {[att.summary, att.size_bytes ? formatBytes(att.size_bytes) : ""]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
              )}
            </div>
          </div>
          <ArrowRight className="w-4 h-4 text-subtle shrink-0" />
        </button>
      );
    }

    if (att.card_type === "reminder_created" || att.card_type === "reminder_fired") {
      const when = formatWhen(att.fired_at || att.trigger_at);
      return (
        <button
          key={key}
          type="button"
          onClick={onOpenActivity}
          className="w-full text-left flex items-center justify-between gap-3 px-4 py-2.5 rounded-xl bg-oat border border-line hover:border-line-strong transition-colors"
        >
          <div className="min-w-0 flex items-center gap-2.5">
            <Bell className="w-4 h-4 text-muted shrink-0" />
            <span className="text-[14px] text-ink truncate">{att.title}</span>
            {att.card_type === "reminder_fired" && <span className="chip">已触发</span>}
          </div>
          {when && <span className="num text-[12px] text-subtle shrink-0">{when}</span>}
        </button>
      );
    }

    if (att.card_type === "space_created") {
      return (
        <div
          key={key}
          className="flex items-center justify-between gap-3 px-4 py-3 rounded-xl bg-oat border border-line"
        >
          <div className="min-w-0">
            <div className="text-[14px] font-medium text-ink truncate">已派生空间「{att.name}」</div>
            <div className="text-[12px] text-subtle">
              {att.synced_messages ?? 0} 条要点 · {att.synced_artifacts ?? 0} 份文档 ·{" "}
              {att.synced_reminders ?? 0} 条提醒
            </div>
          </div>
          <button
            type="button"
            onClick={() => att.space_id && onEnterSpace(att.space_id)}
            className="btn-small shrink-0"
          >
            <span>进入</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        </div>
      );
    }

    if (att.card_type === "approval_created" && att.approval_id) {
      const approvalId = att.approval_id;
      const meta = getApprovalCardMeta(att);
      const liveApproval = approvals?.find((a) => a.id === approvalId) || null;
      return (
        <ApprovalActionCard
          key={key}
          variant="chat"
          approvalId={approvalId}
          actionType={att.action_type}
          title={meta.title}
          detail={meta.detail}
          spaceId={liveApproval?.space_id ?? att.space_id ?? null}
          approval={liveApproval}
          statusHint={att.status}
          grantScopeHint={att.grant_scope}
          supportsTaskGrantFlag={att.supports_task_grant}
          supportsSpaceGrantFlag={att.supports_space_grant}
          busyAction={busyApprovals[approvalId]}
          localOutcome={resolvedApprovals[approvalId]}
          errorMessage={approvalErrors[approvalId]}
          onResolve={resolveApproval}
        />
      );
    }

    return null;
  };

  const renderedMsgApprovalIds = new Set<string>();
  for (const m of messages) {
    for (const att of m.attachments || []) {
      if (att.card_type === "approval_created" && att.approval_id) {
        renderedMsgApprovalIds.add(att.approval_id);
      }
    }
  }
  const visibleStreamApprovals = streamApprovals.filter(
    (att) => att.approval_id && !renderedMsgApprovalIds.has(att.approval_id)
  );
  const renderedAllApprovalIds = new Set<string>(renderedMsgApprovalIds);
  for (const att of visibleStreamApprovals) {
    if (att.approval_id) renderedAllApprovalIds.add(att.approval_id);
  }
  const stickyUnattachedSet = new Set(stickyUnattachedIds);
  const unattachedApprovals = (approvals || []).filter((apr) => {
    if ((apr.space_id || null) !== currentSpaceId) return false;
    if (renderedAllApprovalIds.has(apr.id)) return false;
    return (
      apr.status === "pending" ||
      Boolean(resolvedApprovals[apr.id]) ||
      stickyUnattachedSet.has(apr.id)
    );
  });

  // Remember unattached pending approvals shown in this chat so they flip to "已批准" instead of vanishing.
  const unattachedPendingKey = unattachedApprovals
    .filter((apr) => apr.status === "pending")
    .map((apr) => apr.id)
    .join(",");
  useEffect(() => {
    if (!unattachedPendingKey) return;
    const ids = unattachedPendingKey.split(",");
    setStickyUnattachedIds((prev) => {
      const next = new Set(prev);
      let changed = false;
      for (const id of ids) {
        if (!next.has(id)) {
          next.add(id);
          changed = true;
        }
      }
      return changed ? Array.from(next) : prev;
    });
    if (stickRef.current) scrollToBottom();
  }, [unattachedPendingKey]);

  const plan = activeProgress?.active_task || null;
  const showPlanChip =
    !!plan &&
    plan.id !== dismissedPlanId &&
    ((activeProgress?.metrics.in_progress ?? 0) > 0 ||
      (plan.space_id || null) === currentSpaceId);
  const planRunning = (activeProgress?.metrics.in_progress ?? 0) > 0;

  const runningStep = streamSteps.find((s) => s.status === "running");
  const streamStatus = streamReconnecting
    ? `连接中断，自动重连中（${streamReconnecting.attempt}/${streamReconnecting.maxAttempts}）· 任务后台运行不受影响`
    : retryStatus
    ? retryStatus.message || "模型繁忙，正在重试…"
    : continuingStatus
    ? runningStep
      ? `${continuingStatus.message || "继续执行中"} · ${toolLabel(runningStep.tool)}`
      : toolStreamProgress
      ? `${continuingStatus.message || "继续执行中"} · 准备${toolLabel(toolStreamProgress.tool)}`
      : continuingStatus.message || "继续执行中"
    : runningStep
    ? toolLabel(runningStep.tool)
    : toolStreamProgress
    ? `准备${toolLabel(toolStreamProgress.tool)}`
    : streamText
    ? "正在回复"
    : streamReasoning
    ? "思考中"
    : "正在处理";

  // Build sticky pending approval list pinned above the composer (does not scroll out of view).
  const approvalsById = new Map<string, ApprovalItem>();
  for (const apr of approvals || []) {
    approvalsById.set(apr.id, apr);
  }
  const stickyPendingItems: {
    id: string;
    actionType: string;
    title: string;
    detail: string;
    spaceId: string | null;
    approval: ApprovalItem | null;
    canSpaceGrant: boolean;
  }[] = [];
  const stickySeenIds = new Set<string>();
  for (const apr of approvals || []) {
    if (apr.status !== "pending") continue;
    if ((apr.space_id || null) !== currentSpaceId) continue;
    if (resolvedApprovals[apr.id]) continue;
    stickySeenIds.add(apr.id);
    const meta = getApprovalItemMeta(apr);
    stickyPendingItems.push({
      id: apr.id,
      actionType: apr.action_type,
      title: meta.title,
      detail: meta.detail,
      spaceId: apr.space_id,
      approval: apr,
      canSpaceGrant: supportsTaskGrant(
        apr.action_type,
        apr.supports_space_grant ?? apr.supports_task_grant
      ),
    });
  }
  for (const att of streamApprovals) {
    const aid = att.approval_id;
    if (!aid || stickySeenIds.has(aid) || resolvedApprovals[aid]) continue;
    const live = approvalsById.get(aid);
    if (live && live.status !== "pending") continue;
    if (att.status && att.status !== "pending") continue;
    stickySeenIds.add(aid);
    const meta = getApprovalCardMeta(att);
    stickyPendingItems.push({
      id: aid,
      actionType: att.action_type || "",
      title: meta.title,
      detail: meta.detail,
      spaceId: att.space_id ?? currentSpaceId,
      approval: live || null,
      canSpaceGrant: supportsTaskGrant(
        att.action_type,
        att.supports_space_grant ?? att.supports_task_grant
      ),
    });
  }
  const otherSpacePendingCount = (approvals || []).filter(
    (apr) =>
      apr.status === "pending" &&
      (apr.space_id || null) !== currentSpaceId &&
      !resolvedApprovals[apr.id]
  ).length;
  const totalPendingCount = stickyPendingItems.length + otherSpacePendingCount;
  const headStickyPending = stickyPendingItems[0] || null;
  const headStickyPayloadEl =
    headStickyPending?.approval ? formatApprovalPayload(headStickyPending.approval) : null;
  const headStickyExpanded =
    Boolean(headStickyPending && headStickyPayloadEl && bannerExpandedId === headStickyPending.id);

  const suggestions = space ? SPACE_SUGGESTIONS : MAIN_SUGGESTIONS;
  const canSend = !sending && !!input.trim();

  const lastIndex = messages.length - 1;

  return (
    <div className="flex flex-col h-full min-h-0 bg-canvas">
      {/* Header: one line */}
      <header className="shrink-0 flex items-center justify-between gap-3 px-5 h-12 bg-canvas border-b border-line">
        <h2 className="text-[15px] font-semibold text-ink truncate min-w-0">
          {space ? space.name : "主对话"}
        </h2>

        <div className="flex items-center gap-1.5 shrink-0">
          {showPlanChip && plan && activeProgress && (
            <span className="inline-flex items-center gap-0.5">
              <button
                type="button"
                onClick={onOpenProgressBoard}
                title={`${plan.title}（打开进度看板）`}
                aria-label="打开进度看板"
                className="chip is-outline !h-7 !px-2.5 hover:border-line-strong transition-colors"
              >
                <span className={`dot ${planRunning ? "is-live" : "is-ok"}`} />
                <span className="num text-ink">
                  {activeProgress.metrics.completed}/{activeProgress.metrics.total}
                </span>
                <span className="num">{activeProgress.metrics.percent}%</span>
              </button>
              <button
                type="button"
                aria-label={planRunning ? "收起进度" : "关闭并归档进度"}
                title={planRunning ? "收起进度" : "关闭并归档进度"}
                onClick={async () => {
                  setDismissedPlanId(plan.id);
                  if (!planRunning) {
                    try {
                      const snap = await api.archiveProgressPlan();
                      onProgressUpdated?.(snap);
                    } catch {
                      // keep local dismissal if archive request fails
                    }
                  }
                }}
                className="btn-icon !w-6 !h-6"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </span>
          )}
          {!space && (
            <button
              type="button"
              onClick={onOpenPromoteModal}
              aria-label="派生空间"
              title="派生空间"
              className="btn-icon"
            >
              <Layers className="w-4 h-4" />
            </button>
          )}
        </div>
      </header>

      {/* Reading stream */}
      <div className="relative flex-1 min-h-0">
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          className="h-full overflow-y-auto px-5 sm:px-8 py-6"
        >
          <div className="max-w-[680px] mx-auto">
            {messages.length === 0 && !sending && (
              <div className="pt-[12vh] flex flex-col items-center text-center gap-5 anim-rise">
                <h3 className="font-serif-editorial text-[24px] leading-[1.35] text-ink">
                  {space ? `在「${space.name}」里继续` : "今天想做点什么？"}
                </h3>
                <div className="flex flex-wrap justify-center gap-2">
                  {suggestions.map((text) => (
                    <button
                      key={text}
                      type="button"
                      onClick={() => {
                        setInput(text);
                        textareaRef.current?.focus();
                      }}
                      className="chip is-outline !h-8 !px-3 !text-[13px] hover:border-line-strong hover:text-ink transition-colors"
                    >
                      {text}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((msg, idx) => {
              const prev = idx > 0 ? messages[idx - 1] : null;
              const sameSender = !!prev && prev.role === msg.role && msg.role !== "system_card";
              const spacing = idx === 0 ? "" : sameSender ? "mt-2" : "mt-6";
              const rise = idx === lastIndex ? "anim-rise" : "";
              const clock = formatClock(msg.created_at);

              if (msg.role === "system_card") {
                const canManualContinue =
                  idx === lastIndex &&
                  !sending &&
                  msg.attachments.length === 0 &&
                  /云端沙箱|自动续跑|PC Companion|隔离浏览器|连接器|已授权使用凭据/.test(
                    msg.content
                  );
                return (
                  <div key={msg.id} className={`${spacing} ${rise} space-y-2`}>
                    {msg.attachments.length > 0 ? (
                      msg.attachments.map((att, i) => renderAttachmentCard(att, `${msg.id}_${i}`))
                    ) : (
                      <div className="space-y-2">
                        <SystemCardContent content={msg.content} />
                        {canManualContinue && (
                          <button
                            type="button"
                            onClick={() =>
                              void sendMessageText(
                                "请基于上面的审批执行结果继续完成刚才的任务。",
                                false
                              )
                            }
                            className="btn-small"
                          >
                            让 AI 继续处理
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                );
              }

              if (msg.role === "user") {
                return (
                  <div key={msg.id} className={`group flex flex-col items-end ${spacing} ${rise}`}>
                    <div className="max-w-[80%] rounded-2xl bg-oat px-4 py-2.5 text-[15px] leading-[1.6] text-ink whitespace-pre-wrap break-words">
                      {msg.content}
                    </div>
                    {msg.attachments?.length > 0 && (
                      <div className="w-full max-w-[80%] space-y-1.5 mt-1.5">
                        {msg.attachments.map((att, i) =>
                          renderAttachmentCard(att, `${msg.id}_att_${i}`)
                        )}
                      </div>
                    )}
                    {clock && (
                      <span className="num text-[11px] text-subtle mt-1 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity">
                        {clock}
                      </span>
                    )}
                  </div>
                );
              }

              // Assistant: serif prose, no bubble, no sender name
              const steps = turnSteps[msg.id];
              return (
                <article key={msg.id} className={`group ${spacing} ${rise}`}>
                  {steps && steps.length > 0 && (
                    <div className="mb-2">
                      <ToolStepsLine steps={steps} />
                    </div>
                  )}
                  <RichMessageContent content={msg.content} />

                  {msg.attachments?.length > 0 && (
                    <div className="space-y-2 pt-2">
                      {msg.attachments.map((att, i) =>
                        renderAttachmentCard(att, `${msg.id}_att_${i}`)
                      )}
                    </div>
                  )}

                  <div className="mt-1 flex items-center gap-1.5 h-7 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity">
                    <button
                      type="button"
                      onClick={() => void copyMessage(msg.id, msg.content)}
                      aria-label="复制"
                      title="复制"
                      className="btn-icon"
                    >
                      {copiedId === msg.id ? (
                        <Check className="w-3.5 h-3.5" />
                      ) : (
                        <Copy className="w-3.5 h-3.5" />
                      )}
                    </button>
                    <span className="num text-[11px] text-subtle truncate">
                      {[clock, msg.model_used].filter(Boolean).join(" · ")}
                    </span>
                  </div>
                </article>
              );
            })}

            {/* Unattached pending (or just-resolved) approvals for this conversation */}
            {unattachedApprovals.length > 0 && (
              <div className={`${messages.length > 0 ? "mt-5" : ""} space-y-2 anim-rise`}>
                {unattachedApprovals.map((apr) => {
                  const meta = getApprovalItemMeta(apr);
                  return (
                    <ApprovalActionCard
                      key={`unattached_${apr.id}`}
                      variant="chat"
                      approvalId={apr.id}
                      actionType={apr.action_type}
                      title={meta.title}
                      detail={meta.detail}
                      createdAt={apr.created_at}
                      spaceId={apr.space_id}
                      approval={apr}
                      busyAction={busyApprovals[apr.id]}
                      localOutcome={resolvedApprovals[apr.id]}
                      errorMessage={approvalErrors[apr.id]}
                      onResolve={resolveApproval}
                    />
                  );
                })}
              </div>
            )}

            {/* Streaming assistant state */}
            {sending && (
              <article
                className={`${messages.length > 0 && messages[lastIndex].role !== "user" ? "mt-6" : "mt-2"} space-y-2 anim-rise`}
              >
                <div className="text-[13px]">
                  <button
                    type="button"
                    onClick={() => setStepsExpanded((v) => !v)}
                    disabled={streamSteps.length === 0 && !toolStreamProgress}
                    aria-expanded={stepsExpanded}
                    className={`inline-flex items-center gap-2 transition-colors disabled:cursor-default ${
                      retryStatus || streamReconnecting
                        ? "text-warn"
                        : "text-muted hover:text-ink disabled:hover:text-muted"
                    }`}
                  >
                    <span
                      className={`dot ${retryStatus || streamReconnecting ? "is-warn-live" : "is-live"}`}
                    />
                    <span>{streamStatus}</span>
                    <span className="num text-subtle">{formatDuration(elapsedSec)}</span>
                    {(streamSteps.length > 0 || toolStreamProgress) &&
                      (stepsExpanded ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      ))}
                  </button>
                  {stepsExpanded && (
                    <>
                      {streamSteps.length > 0 && (
                        <ToolStepList steps={[...streamSteps].sort((a, b) => a.step - b.step)} />
                      )}
                      {toolStreamProgress && (
                        <div className="mt-1.5 pl-1 text-[12.5px] text-subtle flex items-center gap-2">
                          <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
                          <span>
                            正在生成{toolLabel(toolStreamProgress.tool)}
                            {toolStreamProgress.tool === "save_space_app" ? "的代码" : "的参数"}
                          </span>
                          <span className="num">{formatBytes(toolStreamProgress.bytes)}</span>
                        </div>
                      )}
                    </>
                  )}
                </div>

                {visibleStreamApprovals.length > 0 && (
                  <div className="space-y-2 pt-1">
                    {visibleStreamApprovals.map((att, i) =>
                      renderAttachmentCard(att, `stream_apr_${att.approval_id || i}`)
                    )}
                  </div>
                )}

                {streamReasoning && (
                  <div className="text-[13px]">
                    <button
                      type="button"
                      onClick={() => setReasoningExpanded((v) => !v)}
                      aria-expanded={reasoningExpanded}
                      className="inline-flex items-center gap-1 text-subtle hover:text-ink transition-colors"
                    >
                      <span>思考过程</span>
                      {reasoningExpanded ? (
                        <ChevronDown className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronRight className="w-3.5 h-3.5" />
                      )}
                    </button>
                    {reasoningExpanded && (
                      <div className="mt-1.5 pl-3 border-l border-line max-h-[220px] overflow-y-auto text-[12.5px] leading-[1.6] text-muted whitespace-pre-wrap">
                        {streamReasoning}
                      </div>
                    )}
                  </div>
                )}

                {streamStalled && !streamReconnecting && (
                  <div
                    role="status"
                    className="flex flex-wrap items-center gap-2 text-[12.5px] text-warn anim-fade"
                  >
                    <span className="dot is-warn-live" />
                    <span>连接中断，正在自动重连… 任务仍在后台运行，不受影响</span>
                    <button
                      type="button"
                      disabled={syncingStream}
                      onClick={() => void syncAfterDisconnect()}
                      className="btn-ghost !h-6 !px-2 !text-[12px]"
                    >
                      <RefreshCw
                        className={`w-3 h-3 ${syncingStream ? "animate-spin" : ""}`}
                      />
                      <span>刷新同步</span>
                    </button>
                  </div>
                )}

                {streamText ? (
                  <RichMessageContent content={streamText} streaming />
                ) : (
                  <div className="space-y-2 pt-1" aria-hidden>
                    <div className="skeleton h-3.5 w-[72%]" />
                    <div className="skeleton h-3.5 w-[48%]" />
                  </div>
                )}
              </article>
            )}

            {streamError && (
              <div
                role={streamDisconnected ? "status" : "alert"}
                className={`mt-4 flex flex-wrap items-center gap-2 text-[13px] ${
                  streamDisconnected ? "text-warn" : "text-muted"
                }`}
              >
                <span className={`dot ${streamDisconnected ? "is-warn" : "is-danger"}`} />
                <span className="min-w-0 break-words">
                  {streamDisconnected ? streamError : `任务失败：${streamError}`}
                </span>
                {streamDisconnected && (
                  <>
                    <button
                      type="button"
                      onClick={reconnectAfterDisconnect}
                      className="btn-small !h-6 !px-2.5 !text-[12px]"
                    >
                      <RefreshCw className="w-3 h-3" />
                      <span>重新连接</span>
                    </button>
                    <button
                      type="button"
                      disabled={syncingStream}
                      onClick={() => void syncAfterDisconnect()}
                      className="btn-ghost !h-6 !px-2 !text-[12px]"
                    >
                      <RefreshCw
                        className={`w-3 h-3 ${syncingStream ? "animate-spin" : ""}`}
                      />
                      <span>刷新同步</span>
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        </div>

        {!atBottom && (
          <button
            type="button"
            onClick={() => {
              stickRef.current = true;
              setAtBottom(true);
              scrollRef.current?.scrollTo({
                top: scrollRef.current.scrollHeight,
                behavior: "smooth",
              });
            }}
            aria-label="回到底部"
            title="回到底部"
            className="btn-icon is-outlined !w-8 !h-8 !rounded-full !bg-canvas !border-line absolute bottom-3 left-1/2 -translate-x-1/2 anim-fade"
          >
            <ArrowDown className="w-4 h-4" />
          </button>
        )}
      </div>

      {/* Fixed bottom pending approval banner: never scrolls out of view */}
      {(headStickyPending || otherSpacePendingCount > 0) && (
        <div
          role="region"
          aria-label="待审批提醒"
          className="shrink-0 border-t border-line bg-oat px-4 sm:px-6 py-2.5 anim-fade"
        >
          <div className="max-w-[680px] mx-auto space-y-2">
            {headStickyPending ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
                  <div className="min-w-0 flex-1 basis-48 flex items-center gap-2">
                    <span className="dot is-warn-live shrink-0" />
                    <Shield className="w-4 h-4 text-warn shrink-0" aria-hidden />
                    <span className="badge-alert shrink-0">
                      {stickyPendingItems.length > 1
                        ? `待审批 1/${stickyPendingItems.length}`
                        : "待审批"}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="text-[13.5px] font-medium text-ink truncate">
                        {headStickyPending.title}
                      </div>
                      {headStickyPending.detail && (
                        <div className="text-[12px] text-subtle truncate">
                          {headStickyPending.detail}
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-end gap-1.5 shrink-0">
                    {headStickyPayloadEl && (
                      <button
                        type="button"
                        onClick={() =>
                          setBannerExpandedId((cur) =>
                            cur === headStickyPending.id ? null : headStickyPending.id
                          )
                        }
                        aria-expanded={headStickyExpanded}
                        className="btn-ghost !h-7 !px-2 !text-[12px]"
                      >
                        <span>详情</span>
                        {headStickyExpanded ? (
                          <ChevronDown className="w-3.5 h-3.5" />
                        ) : (
                          <ChevronRight className="w-3.5 h-3.5" />
                        )}
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={Boolean(busyApprovals[headStickyPending.id])}
                      onClick={() => void resolveApproval(headStickyPending.id, "reject")}
                      className="btn-small"
                    >
                      {busyApprovals[headStickyPending.id] === "reject" ? (
                        <>
                          <Loader2 className="w-3 h-3 animate-spin" />
                          <span>处理中…</span>
                        </>
                      ) : (
                        "拒绝"
                      )}
                    </button>
                    {headStickyPending.canSpaceGrant && (
                      <button
                        type="button"
                        disabled={Boolean(busyApprovals[headStickyPending.id])}
                        onClick={() =>
                          void resolveApproval(headStickyPending.id, "approve", "once")
                        }
                        title="仅批准本次执行，后续沙箱调用仍需再次确认"
                        className="btn-small"
                      >
                        {busyApprovals[headStickyPending.id] === "approve_once" ? (
                          <>
                            <Loader2 className="w-3 h-3 animate-spin" />
                            <span>处理中…</span>
                          </>
                        ) : (
                          "仅本次"
                        )}
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={Boolean(busyApprovals[headStickyPending.id])}
                      onClick={() =>
                        void resolveApproval(
                          headStickyPending.id,
                          "approve",
                          headStickyPending.canSpaceGrant ? "space" : "once"
                        )
                      }
                      className="btn-small-dark"
                    >
                      {busyApprovals[headStickyPending.id] === "approve_task" ||
                      (!headStickyPending.canSpaceGrant &&
                        busyApprovals[headStickyPending.id] === "approve_once") ? (
                        <>
                          <Loader2 className="w-3 h-3 animate-spin" />
                          <span>处理中…</span>
                        </>
                      ) : headStickyPending.canSpaceGrant ? (
                        "允许（本空间自动放行）"
                      ) : (
                        "允许"
                      )}
                    </button>
                    {totalPendingCount > 1 && (
                      <button
                        type="button"
                        onClick={onOpenActivity}
                        className="btn-ghost !h-7 !px-2 !text-[12px]"
                      >
                        全部 ({totalPendingCount})
                      </button>
                    )}
                  </div>
                </div>
                {headStickyExpanded && headStickyPayloadEl && (
                  <div className="anim-fade">{headStickyPayloadEl}</div>
                )}
                {approvalErrors[headStickyPending.id] && (
                  <div role="alert" className="text-[12px] text-danger">
                    {approvalErrors[headStickyPending.id]}
                  </div>
                )}
              </>
            ) : (
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0 flex items-center gap-2 text-[13px] text-ink">
                  <span className="dot is-warn-live shrink-0" />
                  <Shield className="w-4 h-4 text-warn shrink-0" aria-hidden />
                  <span className="truncate">
                    其他对话有 {otherSpacePendingCount} 项待审批操作
                  </span>
                </div>
                <button
                  type="button"
                  onClick={onOpenActivity}
                  className="btn-small shrink-0"
                >
                  <span>前往处理</span>
                  <ArrowRight className="w-3.5 h-3.5" />
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Composer */}
      <form onSubmit={handleSend} className="shrink-0 px-4 sm:px-6 pt-2 pb-3 bg-canvas">
        <div className="max-w-[680px] mx-auto space-y-2">
          {pendingUploadIds.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {pendingUploadIds.map((p) => (
                <span key={p.id} className="chip">
                  <FileText className="w-3 h-3" />
                  <span className="max-w-[140px] truncate">{p.title}</span>
                  <button
                    type="button"
                    aria-label={`移除 ${p.title}`}
                    title="移除"
                    onClick={() => setPendingUploadIds((prev) => prev.filter((x) => x.id !== p.id))}
                    className="hover:text-ink"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <div className="bg-oat border border-line rounded-2xl px-3 pt-2.5 pb-2 transition-[border-color,box-shadow] focus-within:border-ink focus-within:shadow-[0_0_0_3px_rgb(20_20_19/0.06)]">
            <textarea
              ref={textareaRef}
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onFocus={() => setFocused(true)}
              onBlur={() => setFocused(false)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void handleSend();
                }
              }}
              placeholder={space ? "在此空间里发消息…" : "发消息…"}
              aria-label="消息"
              className="block w-full min-h-[24px] max-h-[180px] overflow-y-auto resize-none bg-transparent px-1 text-[15px] leading-[1.55] text-ink placeholder:text-subtle focus:outline-none"
            />

            <div className="mt-1.5 flex items-center gap-1">
              <input
                ref={fileRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => handleFileChange(e.target.files)}
              />
              <button
                type="button"
                disabled={uploading}
                onClick={() => fileRef.current?.click()}
                aria-label="添加附件"
                title="添加附件"
                className="btn-icon"
              >
                {uploading ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Paperclip className="w-4 h-4" />
                )}
              </button>

              {hasSpeechApi && (
                <button
                  type="button"
                  onClick={toggleVoice}
                  aria-label={recording ? "停止语音输入" : "语音输入"}
                  title={recording ? "停止语音输入" : "语音输入"}
                  aria-pressed={recording}
                  className={`btn-icon ${recording ? "!bg-ink !text-canvas !border-ink" : ""}`}
                >
                  {recording ? <MicOff className="w-4 h-4" /> : <Mic className="w-4 h-4" />}
                </button>
              )}

              <div className="flex-1 min-w-0 flex justify-end items-center pr-1">
                {focused && input.trim() && (
                  <span className="hidden md:inline-flex items-center gap-1.5 text-[12px] text-subtle anim-fade">
                    <span className="kbd">Enter</span>发送
                    <span>·</span>
                    <span className="kbd">Shift+Enter</span>换行
                  </span>
                )}
              </div>

              <button
                type="submit"
                disabled={!canSend}
                aria-label={sending ? "正在回复" : "发送"}
                title={sending ? "正在回复" : "发送"}
                className="shrink-0 inline-flex items-center justify-center w-8 h-8 rounded-full bg-ink text-canvas hover:bg-charcoal transition-[background-color,opacity,transform] active:scale-95 disabled:opacity-30 disabled:cursor-not-allowed"
              >
                {sending ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <ArrowUp className="w-4 h-4" />
                )}
              </button>
            </div>
          </div>
        </div>
      </form>
    </div>
  );
}
