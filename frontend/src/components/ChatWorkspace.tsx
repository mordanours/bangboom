import { FormEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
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
  ApprovalItem,
  ApprovalResolveResult,
  ChatMessage,
  MessageAttachment,
  ProgressSnapshot,
  SpaceItem,
  ToolStep,
} from "../lib/types";

interface Props {
  space: SpaceItem | null;
  messages: ChatMessage[];
  onMessagesChange: (updater: (prev: ChatMessage[]) => ChatMessage[]) => void;
  onOpenArtifact: (artifactId: string) => void;
  onEnterSpace: (spaceId: string) => void;
  onOpenPromoteModal: () => void;
  onOpenActivity: () => void;
  onSpaceOrDataMutated: () => void;
  onResolveApproval: (
    approvalId: string,
    decision: "approve" | "reject"
  ) => Promise<ApprovalResolveResult>;
  approvals?: ApprovalItem[];
  onRefreshMessages?: () => Promise<void> | void;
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

function getApprovalMeta(att: MessageAttachment): { title: string; detail: string } {
  const actionType = att.action_type || "";
  const reason = att.reason || att.detail || att.description || "";
  switch (actionType) {
    case "delete_artifact":
      return { title: att.title ? `删除文档「${att.title}」` : "删除文档", detail: reason };
    case "run_cloud_sandbox":
      return { title: "在云端沙箱运行代码", detail: reason || att.title || "" };
    case "pc_run_command":
      return { title: "在电脑上运行命令", detail: reason || att.title || "" };
    case "use_vault_credential":
      return { title: att.title ? `使用凭据「${att.title}」` : "使用凭据", detail: reason };
    default:
      return { title: att.title || "高风险操作", detail: reason };
  }
}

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
  messages,
  onMessagesChange,
  onOpenArtifact,
  onEnterSpace,
  onOpenPromoteModal,
  onOpenActivity,
  onSpaceOrDataMutated,
  onResolveApproval,
  approvals,
  onRefreshMessages,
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
  const [turnSteps, setTurnSteps] = useState<Record<string, ToolStep[]>>({});
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    if (!sending) {
      setElapsedSec(0);
      return;
    }
    const startedAt = Date.now();
    setElapsedSec(0);
    const timer = window.setInterval(() => {
      setElapsedSec(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [sending]);
  const [streamError, setStreamError] = useState<string | null>(null);
  const [streamDisconnected, setStreamDisconnected] = useState(false);
  const [streamStalled, setStreamStalled] = useState(false);
  const [syncingStream, setSyncingStream] = useState(false);
  const [pendingUploadIds, setPendingUploadIds] = useState<{ id: string; title: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const [recording, setRecording] = useState(false);
  const [stepsExpanded, setStepsExpanded] = useState(false);
  const [busyApprovals, setBusyApprovals] = useState<Record<string, "approve" | "reject">>({});
  const [resolvedApprovals, setResolvedApprovals] = useState<Record<string, ApprovalResolveResult>>({});
  const [approvalErrors, setApprovalErrors] = useState<Record<string, string>>({});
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
  const copyTimerRef = useRef<number | null>(null);
  const lastStreamActivityRef = useRef<number>(0);
  const inFlightApprovalsRef = useRef<Set<string>>(new Set());

  // Detect stalled SSE stream (>45s without any byte/heartbeat; server sends heartbeat every 20s) or browser offline.
  useEffect(() => {
    if (!sending) {
      setStreamStalled(false);
      return;
    }
    lastStreamActivityRef.current = Date.now();
    const checkTimer = window.setInterval(() => {
      if (Date.now() - lastStreamActivityRef.current > 45_000) {
        setStreamStalled(true);
      }
    }, 5000);
    const onOffline = () => setStreamStalled(true);
    window.addEventListener("offline", onOffline);
    return () => {
      window.clearInterval(checkTimer);
      window.removeEventListener("offline", onOffline);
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
  }, [messages.length, streamText, streamSteps.length, sending, toolStreamProgress?.step, streamError]);

  useEffect(() => {
    stickRef.current = true;
    setAtBottom(true);
    scrollToBottom();
  }, [space?.id]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const nextHeight = Math.min(el.scrollHeight, 180);
    el.style.height = `${Math.max(24, nextHeight)}px`;
  }, [input]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      recogRef.current?.stop();
    };
  }, [space?.id]);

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
        const art = await api.uploadArtifact(file, space?.id || null);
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

  const attachTaskStream = async (taskId: string) => {
    stickRef.current = true;
    setAtBottom(true);
    setSending(true);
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

    const updateSteps = (updater: (prev: ToolStep[]) => ToolStep[]) => {
      const next = updater(streamStepsRef.current);
      streamStepsRef.current = next;
      setStreamSteps(next);
    };

    let receivedTerminal = false;
    let ctrl: AbortController | null = null;

    try {
      abortRef.current?.abort();
      ctrl = new AbortController();
      abortRef.current = ctrl;
      lastStreamActivityRef.current = Date.now();

      await subscribeTaskStream(
        taskId,
        (event, data) => {
          lastStreamActivityRef.current = Date.now();
          setStreamStalled(false);
          if (event === "delta") {
            setStreamText((prev) => prev + String(data.text || ""));
            setToolStreamProgress(null);
          } else if (event === "reasoning") {
            setStreamReasoning((prev) => prev + String(data.text || ""));
          } else if (event === "tool_progress") {
            setToolStreamProgress({
              step: Number(data.step || 1),
              tool: String(data.tool || "tool"),
              bytes: Number(data.bytes || 0),
            });
          } else if (event === "tool_start") {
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
            onSpaceAppUpdated?.();
            onSpaceOrDataMutated();
          } else if (
            event === "artifact_created" ||
            event === "reminder_created" ||
            event === "space_created" ||
            event === "approval_created"
          ) {
            onSpaceOrDataMutated();
          } else if (event === "done") {
            receivedTerminal = true;
            const msg = data.message as unknown as ChatMessage | undefined;
            if (msg) {
              const finished = streamStepsRef.current;
              if (finished.length > 0) {
                setTurnSteps((prev) => ({ ...prev, [msg.id]: finished }));
              }
              onMessagesChange((prev) =>
                prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]
              );
            }
            setStreamText("");
            setStreamReasoning("");
            setToolStreamProgress(null);
            streamStepsRef.current = [];
            setStreamSteps([]);
            setSending(false);
            setStreamStalled(false);
            setStreamDisconnected(false);
            onSpaceOrDataMutated();
          } else if (event === "error") {
            receivedTerminal = true;
            setStreamError(String(data.message || "任务执行失败"));
            setStreamDisconnected(false);
            setToolStreamProgress(null);
            setSending(false);
            setStreamStalled(false);
            onSpaceOrDataMutated();
          }
        },
        ctrl.signal,
        {
          onActivity: () => {
            lastStreamActivityRef.current = Date.now();
            setStreamStalled(false);
          },
        }
      );

      if (!receivedTerminal && !ctrl.signal.aborted) {
        setStreamDisconnected(true);
        setStreamError("流式连接已断开，任务可能仍在后台运行，请刷新同步最新回复。");
        setToolStreamProgress(null);
        setSending(false);
        setStreamStalled(false);
        onSpaceOrDataMutated();
      }
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        const isApiErr = err instanceof ApiError;
        const rawMsg = err instanceof Error ? err.message : "";
        const looksLikeDisconnect =
          !isApiErr ||
          rawMsg.includes("SSE") ||
          /network|fetch|stream|abort|reset/i.test(rawMsg);
        if (looksLikeDisconnect && !isApiErr) {
          setStreamDisconnected(true);
          setStreamError("流式连接已中断，任务可能仍在后台运行，请刷新同步最新回复。");
        } else {
          setStreamDisconnected(isApiErr && rawMsg.includes("SSE"));
          setStreamError(rawMsg || "连接任务流失败");
        }
        onSpaceOrDataMutated();
      }
      setSending(false);
      setStreamStalled(false);
    }
  };

  const sendMessageText = async (rawContent: string, clearComposer = false) => {
    const content = rawContent.trim();
    if (!content || sending) return;

    stickRef.current = true;
    setAtBottom(true);
    setSending(true);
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
        space_id: space?.id || null,
        attachment_ids: attachmentIds,
      });
      onMessagesChange((prev) => [...prev, res.message]);
      await attachTaskStream(res.task_id);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        const rawMsg = err instanceof Error ? err.message : "";
        setStreamError(rawMsg || "发送失败");
        onSpaceOrDataMutated();
      }
      setSending(false);
      setStreamStalled(false);
    }
  };

  const syncAfterDisconnect = async () => {
    if (sending && streamStalled) {
      abortRef.current?.abort();
      setSending(false);
    }
    setSyncingStream(true);
    try {
      await Promise.resolve(onRefreshMessages?.());
      onSpaceOrDataMutated();
      setStreamError(null);
      setStreamDisconnected(false);
      setStreamStalled(false);
    } finally {
      setSyncingStream(false);
    }
  };

  useEffect(() => {
    if (!queuedPrompt) return;
    if (queuedPrompt.spaceId !== (space?.id || null)) return;
    if (lastConsumedPromptIdRef.current === queuedPrompt.id) return;
    if (sending) return;
    lastConsumedPromptIdRef.current = queuedPrompt.id;
    onConsumeQueuedPrompt?.(queuedPrompt.id);
    void sendMessageText(queuedPrompt.text, false);
  }, [queuedPrompt, space?.id, sending]);

  const handleSend = async (e?: FormEvent) => {
    if (e) e.preventDefault();
    await sendMessageText(input, true);
  };

  const resolveApproval = async (approvalId: string, decision: "approve" | "reject") => {
    if (inFlightApprovalsRef.current.has(approvalId)) return;
    inFlightApprovalsRef.current.add(approvalId);
    setBusyApprovals((prev) => ({ ...prev, [approvalId]: decision }));
    setApprovalErrors((prev) => {
      if (!(approvalId in prev)) return prev;
      const next = { ...prev };
      delete next[approvalId];
      return next;
    });
    try {
      const outcome = await onResolveApproval(approvalId, decision);
      setResolvedApprovals((prev) => ({ ...prev, [approvalId]: outcome }));
      if (decision === "approve" && outcome.resumedTaskId && !sending) {
        void attachTaskStream(outcome.resumedTaskId);
      }
    } catch (err) {
      setApprovalErrors((prev) => ({
        ...prev,
        [approvalId]: err instanceof Error && err.message ? err.message : "操作失败，请稍后重试",
      }));
    } finally {
      inFlightApprovalsRef.current.delete(approvalId);
      setBusyApprovals((prev) => {
        const next = { ...prev };
        delete next[approvalId];
        return next;
      });
    }
  };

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
      const meta = getApprovalMeta(att);
      const local = resolvedApprovals[approvalId];
      const liveApproval = approvals?.find((a) => a.id === approvalId);
      const statusText = liveApproval?.status || att.status || "";
      const finalStatus: "approved" | "rejected" | "expired" | null =
        local?.status ||
        (statusText === "approved" || statusText === "succeeded"
          ? "approved"
          : statusText === "rejected"
          ? "rejected"
          : statusText === "expired"
          ? "expired"
          : null);
      if (finalStatus) {
        const label =
          finalStatus === "approved"
            ? "已批准"
            : finalStatus === "expired"
            ? "已过期"
            : "已拒绝";
        const dotCls =
          finalStatus === "approved"
            ? "is-ok"
            : finalStatus === "rejected"
            ? "is-danger"
            : "";
        return (
          <div key={key} className="flex items-center gap-2 text-[13px] text-subtle min-w-0">
            <span className={`dot ${dotCls}`} />
            <span className="truncate">
              {label} · {meta.title}
            </span>
          </div>
        );
      }
      const busyDecision = busyApprovals[approvalId];
      const busy = Boolean(busyDecision);
      const errMsg = approvalErrors[approvalId];
      return (
        <div
          key={key}
          className="rounded-xl bg-oat border border-line px-4 py-3 space-y-2"
        >
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <Shield className="w-4 h-4 text-muted shrink-0" aria-hidden />
            <div className="min-w-0 flex-1 basis-48">
              <div className="text-[14px] font-medium text-ink truncate">{meta.title}</div>
              {meta.detail && <div className="text-[12.5px] text-subtle truncate">{meta.detail}</div>}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                disabled={busy}
                onClick={() => void resolveApproval(approvalId, "reject")}
                className="btn-small"
              >
                {busyDecision === "reject" ? (
                  <>
                    <Loader2 className="w-3 h-3 animate-spin" />
                    <span>处理中…</span>
                  </>
                ) : (
                  "拒绝"
                )}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void resolveApproval(approvalId, "approve")}
                className="btn-small-dark"
              >
                {busyDecision === "approve" ? (
                  <>
                    <Loader2 className="w-3 h-3 animate-spin" />
                    <span>处理中…</span>
                  </>
                ) : (
                  "允许"
                )}
              </button>
            </div>
          </div>
          {errMsg && (
            <div role="alert" className="text-[12px] text-danger">
              {errMsg}
            </div>
          )}
        </div>
      );
    }

    return null;
  };

  const plan = activeProgress?.active_task || null;
  const showPlanChip =
    !!plan &&
    plan.id !== dismissedPlanId &&
    ((activeProgress?.metrics.in_progress ?? 0) > 0 ||
      (plan.space_id || null) === (space?.id || null));
  const planRunning = (activeProgress?.metrics.in_progress ?? 0) > 0;

  const runningStep = streamSteps.find((s) => s.status === "running");
  const streamStatus = runningStep
    ? toolLabel(runningStep.tool)
    : toolStreamProgress
    ? `准备${toolLabel(toolStreamProgress.tool)}`
    : streamText
    ? "正在回复"
    : streamReasoning
    ? "思考中"
    : "正在处理";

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
                        <div className="text-[13px] text-subtle whitespace-pre-wrap break-words">
                          {msg.content}
                        </div>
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
                  <div className="prose-anthropic">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
                  </div>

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
                    className="inline-flex items-center gap-2 text-muted hover:text-ink transition-colors disabled:hover:text-muted disabled:cursor-default"
                  >
                    <span className="dot is-live" />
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

                {streamStalled && (
                  <div
                    role="status"
                    className="flex flex-wrap items-center gap-2 text-[12.5px] text-warn anim-fade"
                  >
                    <span className="dot is-warn-live" />
                    <span>连接长时间未收到响应，可能已断开（任务可能仍在后台运行）</span>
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
                  <div className="prose-anthropic">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{streamText}</ReactMarkdown>
                  </div>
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
                role="alert"
                className="mt-4 flex flex-wrap items-center gap-2 text-[13px] text-muted"
              >
                <span className="dot is-danger" />
                <span className="min-w-0 break-words">{streamError}</span>
                {streamDisconnected && (
                  <button
                    type="button"
                    disabled={syncingStream}
                    onClick={() => void syncAfterDisconnect()}
                    className="btn-small !h-6 !px-2.5 !text-[12px]"
                  >
                    <RefreshCw
                      className={`w-3 h-3 ${syncingStream ? "animate-spin" : ""}`}
                    />
                    <span>刷新同步</span>
                  </button>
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
