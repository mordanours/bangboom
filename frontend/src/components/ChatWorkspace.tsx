import { FormEvent, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowRight,
  ArrowUp,
  Bell,
  Check,
  ChevronDown,
  ChevronRight,
  FileText,
  Layers,
  Loader2,
  Mic,
  MicOff,
  Paperclip,
  Shield,
  X,
} from "lucide-react";
import { api, subscribeTaskStream } from "../lib/api";
import type { ChatMessage, MessageAttachment, ProgressSnapshot, SpaceItem, ToolStep } from "../lib/types";

interface Props {
  space: SpaceItem | null;
  messages: ChatMessage[];
  onMessagesChange: (updater: (prev: ChatMessage[]) => ChatMessage[]) => void;
  onOpenArtifact: (artifactId: string) => void;
  onEnterSpace: (spaceId: string) => void;
  onOpenPromoteModal: () => void;
  onOpenActivity: () => void;
  onSpaceOrDataMutated: () => void;
  onResolveApproval: (approvalId: string, decision: "approve" | "reject") => Promise<void>;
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

function formatElapsedMMSS(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatShortTime(iso: string): string {
  const m = iso.match(/(\d{2}:\d{2})/);
  return m ? m[1] : iso.slice(0, 16);
}

const TOOL_LABELS: Record<string, string> = {
  web_search: "WEB SEARCH",
  web_fetch: "WEB FETCH",
  read_artifact: "READ ARTIFACT",
  save_artifact: "SAVE ARTIFACT",
  create_reminder: "CREATE REMINDER",
  update_profile_or_memory: "UPDATE MEMORY",
  route_to_space: "ROUTE TO SPACE",
  promote_to_space: "PROMOTE SPACE",
  delete_artifact: "SENTINEL L2 · DELETE",
  save_space_app: "SAVE SPACE APP",
  read_space_app: "READ SPACE APP",
  run_cloud_sandbox: "SENTINEL L2 · SANDBOX",
  list_vault_credentials: "LIST VAULT",
  request_credential_use: "SENTINEL L2 · VAULT",
  pc_companion_status: "PC BRIDGE STATUS",
  pc_run_command: "SENTINEL L2 · PC CMD",
  pc_open_browser_auth: "PC BROWSER AUTH",
  progress_set_plan: "SET PROGRESS PLAN",
  progress_update_step: "UPDATE PROGRESS",
  progress_record_lesson: "RECORD LESSON",
  progress_get_lessons: "READ LESSONS",
};

function getApprovalMeta(att: MessageAttachment): {
  tag: string;
  heading: string;
  approveLabel: string;
} {
  const actionType = att.action_type || "";
  if (actionType === "delete_artifact") {
    return {
      tag: "DELETE ARTIFACT",
      heading: att.title ? `待审批删除文档：${att.title}` : "待审批删除文档",
      approveLabel: "确认删除",
    };
  }
  if (actionType === "run_cloud_sandbox") {
    return {
      tag: "CLOUD SANDBOX",
      heading: att.title ? `待审批云端沙箱执行：${att.title}` : "待审批云端沙箱执行代码",
      approveLabel: "允许执行",
    };
  }
  if (actionType === "pc_run_command") {
    return {
      tag: "PC COMPANION CMD",
      heading: att.title ? `待审批本机命令：${att.title}` : "待审批个人电脑执行命令",
      approveLabel: "允许本机执行",
    };
  }
  if (actionType === "use_vault_credential") {
    return {
      tag: "CREDENTIAL VAULT",
      heading: att.title ? `待审批调用凭据：${att.title}` : "待审批使用凭据保险箱",
      approveLabel: "授权使用",
    };
  }
  return {
    tag: (actionType || "HIGH RISK").toUpperCase(),
    heading: att.title || "待审批高敏操作",
    approveLabel: "批准执行",
  };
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
  const [pendingUploadIds, setPendingUploadIds] = useState<{ id: string; title: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const [recording, setRecording] = useState(false);
  const [stepsExpanded, setStepsExpanded] = useState(true);
  const [busyApprovalId, setBusyApprovalId] = useState<string | null>(null);
  const [dismissedPlanId, setDismissedPlanId] = useState<string | null>(null);

  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const recogRef = useRef<SpeechRecognitionLike | null>(null);
  const voiceBaseRef = useRef<string>("");
  const lastConsumedPromptIdRef = useRef<number | null>(null);

  const hasSpeechApi =
    typeof window !== "undefined" &&
    ("SpeechRecognition" in window || "webkitSpeechRecognition" in window);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, streamText, streamSteps.length]);

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const nextHeight = Math.min(el.scrollHeight, 180);
    el.style.height = `${Math.max(34, nextHeight)}px`;
  }, [input]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      recogRef.current?.stop();
    };
  }, [space?.id]);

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

  const sendMessageText = async (rawContent: string, clearComposer = false) => {
    const content = rawContent.trim();
    if (!content || sending) return;

    setSending(true);
    setStreamError(null);
    setStreamText("");
    setStreamReasoning("");
    setReasoningExpanded(false);
    setToolStreamProgress(null);
    setStreamSteps([]);
    setStepsExpanded(true);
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

      abortRef.current?.abort();
      const ctrl = new AbortController();
      abortRef.current = ctrl;

      await subscribeTaskStream(
        res.task_id,
        (event, data) => {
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
            setStreamSteps((prev) => [...prev.filter((s) => s.step !== step.step), step]);
          } else if (event === "tool_end") {
            const step = data as unknown as ToolStep;
            setStreamSteps((prev) => [...prev.filter((s) => s.step !== step.step), step]);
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
            const msg = data.message as unknown as ChatMessage | undefined;
            if (msg) {
              onMessagesChange((prev) => [...prev, msg]);
            }
            setStreamText("");
            setStreamReasoning("");
            setToolStreamProgress(null);
            setStreamSteps([]);
            setSending(false);
            onSpaceOrDataMutated();
          } else if (event === "error") {
            setStreamError(String(data.message || "任务执行失败"));
            setToolStreamProgress(null);
            setSending(false);
            onSpaceOrDataMutated();
          }
        },
        ctrl.signal
      );
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setStreamError(err instanceof Error ? err.message : "发送失败");
      }
      setSending(false);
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

  const renderAttachmentCard = (att: MessageAttachment, key: string) => {
    if (att.card_type === "artifact_created" || att.card_type === "artifact_ref") {
      return (
        <button
          key={key}
          type="button"
          onClick={() => att.artifact_id && onOpenArtifact(att.artifact_id)}
          className="w-full text-left flex items-center justify-between gap-3 px-4 py-3 rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] hover:border-[#c2c0b6] transition-colors"
        >
          <div className="min-w-0 flex items-start gap-3">
            <FileText className="w-4 h-4 text-[#3d3d3a] mt-0.5 shrink-0" />
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="font-mono-label text-[10px] text-[#87867f]">ARTIFACT</span>
              </div>
              <div className="text-[14px] font-semibold text-[#141413] truncate">
                {att.title || att.artifact_id}
              </div>
              {att.summary && (
                <div className="text-[13px] text-[#5e5d59] truncate mt-0.5">{att.summary}</div>
              )}
            </div>
          </div>
          <ArrowRight className="w-4 h-4 text-[#5e5d59] shrink-0" />
        </button>
      );
    }

    if (att.card_type === "reminder_created" || att.card_type === "reminder_fired") {
      return (
        <button
          key={key}
          type="button"
          onClick={onOpenActivity}
          className="w-full text-left flex items-center justify-between gap-3 py-3 px-1 border-t border-b border-[#dedcd1] hover:bg-[#f5f4ed]/60 transition-colors"
        >
          <div className="min-w-0 flex items-center gap-2.5">
            <span className="badge-new">
              {att.card_type === "reminder_fired" ? "FIRED" : "REMINDER"}
            </span>
            <Bell className="w-3.5 h-3.5 text-[#5e5d59] shrink-0" />
            <span className="text-[14px] font-medium text-[#141413] truncate">{att.title}</span>
          </div>
          <span className="font-mono-label text-[11px] text-[#5e5d59] shrink-0">
            {(att.fired_at || att.trigger_at || "").slice(5, 16).replace("T", " ")} →
          </span>
        </button>
      );
    }

    if (att.card_type === "space_created") {
      return (
        <div
          key={key}
          className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-5 space-y-3"
        >
          <div className="flex items-center gap-2">
            <span className="related-dots">···</span>
            <span className="font-mono-label text-[11px] text-[#5e5d59]">SPACE PROMOTED</span>
          </div>
          <div>
            <div className="text-[18px] font-bold text-[#141413]">{att.name}</div>
            <div className="text-[13px] text-[#5e5d59] mt-1">
              同步 {att.synced_messages ?? 0} 条要点 · {att.synced_artifacts ?? 0} 份文档 ·{" "}
              {att.synced_reminders ?? 0} 条提醒
            </div>
          </div>
          <div className="pt-2 border-t border-[#dedcd1] flex justify-end">
            <button
              type="button"
              onClick={() => att.space_id && onEnterSpace(att.space_id)}
              className="btn-small"
            >
              <span>进入空间</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      );
    }

    if (att.card_type === "approval_created" && att.approval_id) {
      const meta = getApprovalMeta(att);
      const reasonText = att.reason || att.detail || att.description || "";
      return (
        <div
          key={key}
          className="rounded-[12px] bg-[#141413] text-[#faf9f5] p-5 border border-[#3d3d3a] space-y-3"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-mono-label text-[11px] text-[#b0aea5]">
              <Shield className="w-3.5 h-3.5 text-[#faf9f5]" />
              MINI SENTINEL · L2 · {meta.tag}
            </span>
          </div>
          <div>
            <div className="text-[15px] font-semibold text-[#faf9f5]">{meta.heading}</div>
            {reasonText && (
              <div className="text-[13px] text-[#87867f] mt-1">{reasonText}</div>
            )}
          </div>
          <div className="pt-2 border-t border-[#3d3d3a] flex justify-end gap-2">
            <button
              type="button"
              disabled={busyApprovalId === att.approval_id}
              onClick={async () => {
                setBusyApprovalId(att.approval_id!);
                try {
                  await onResolveApproval(att.approval_id!, "reject");
                } finally {
                  setBusyApprovalId(null);
                }
              }}
              className="btn-small-dark"
            >
              拒绝拦截
            </button>
            <button
              type="button"
              disabled={busyApprovalId === att.approval_id}
              onClick={async () => {
                setBusyApprovalId(att.approval_id!);
                try {
                  await onResolveApproval(att.approval_id!, "approve");
                } finally {
                  setBusyApprovalId(null);
                }
              }}
              className="btn-light"
            >
              {meta.approveLabel}
            </button>
          </div>
        </div>
      );
    }

    return null;
  };

  return (
    <div className="flex flex-col h-full min-h-0 bg-[#faf9f5]">
      {/* Editorial Top Bar */}
      <header className="shrink-0 flex items-center justify-between gap-3 px-5 py-3.5 bg-[#faf9f5] border-b border-[#dedcd1]">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="related-dots">···</span>
            <span className="font-mono-label text-[11px] text-[#87867f] truncate">
              {space ? `SPACE · ${space.slug}` : "PRIMARY THREAD"}
            </span>
          </div>
          <h2 className="text-[16px] font-bold text-[#141413] truncate mt-0.5">
            {space ? space.name : "主对话"}
          </h2>
        </div>

        {!space && (
          <button
            type="button"
            onClick={onOpenPromoteModal}
            className="btn-small shrink-0"
          >
            <Layers className="w-3.5 h-3.5" />
            <span>派生空间</span>
            <ArrowRight className="w-3.5 h-3.5" />
          </button>
        )}
      </header>

      {/* Slim editorial progress strip (only for matching space/thread or actively running plan, dismissible) */}
      {activeProgress?.active_task &&
        activeProgress.active_task.id !== dismissedPlanId &&
        (activeProgress.metrics.in_progress > 0 ||
          (activeProgress.active_task.space_id || null) === (space?.id || null)) && (
          <div className="shrink-0 flex items-center justify-between gap-2 px-5 py-2 bg-[#f5f4ed] border-b border-[#dedcd1] text-[#141413]">
            <button
              type="button"
              onClick={onOpenProgressBoard}
              className="min-w-0 flex-1 flex items-center justify-between gap-3 text-left hover:opacity-80 transition-opacity"
            >
              <div className="min-w-0 flex items-center gap-2">
                {activeProgress.metrics.in_progress > 0 ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#141413] shrink-0" />
                ) : (
                  <Check className="w-3.5 h-3.5 text-[#141413] shrink-0" />
                )}
                <span className="font-mono-label text-[10px] text-[#87867f] shrink-0">
                  {activeProgress.metrics.in_progress > 0 ? "IN PROGRESS" : "PLAN DONE"}
                </span>
                <span className="text-[12.5px] font-medium text-[#141413] truncate">
                  {activeProgress.active_task.title}
                </span>
              </div>
              <span className="font-mono-label text-[11px] text-[#5e5d59] shrink-0">
                {String(activeProgress.metrics.completed).padStart(2, "0")}/
                {String(activeProgress.metrics.total).padStart(2, "0")} ·{" "}
                {activeProgress.metrics.percent}%
              </span>
            </button>
            <button
              type="button"
              title={activeProgress.metrics.in_progress > 0 ? "收起进度条" : "关闭并归档此进度"}
              onClick={async (e) => {
                e.stopPropagation();
                const plan = activeProgress.active_task;
                if (!plan) return;
                setDismissedPlanId(plan.id);
                if (activeProgress.metrics.in_progress === 0) {
                  try {
                    const snap = await api.archiveProgressPlan();
                    onProgressUpdated?.(snap);
                  } catch {
                    // keep local dismissal if archive request fails
                  }
                }
              }}
              className="w-6 h-6 rounded-[6px] inline-flex items-center justify-center text-[#87867f] hover:text-[#141413] hover:bg-[#e8e6dc] transition-colors shrink-0"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

      {/* Editorial Reading Stream */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 sm:px-8 py-6">
        <div className="max-w-[680px] mx-auto space-y-6">
          {messages.length === 0 && !sending && (
            <div className="pt-8 space-y-7">
              {/* Signature Anthropic Sans-to-Serif Lead Statement */}
              <div className="space-y-3">
                <div className="font-mono-label text-[11px] text-[#87867f]">
                  {space ? "FOCUSED SPACE SESSION" : "24H CLOUD ASSISTANT"}
                </div>
                <h3 className="text-[24px] sm:text-[28px] leading-[1.32] tracking-[-0.35px] text-[#141413]">
                  <span className="font-sans-ui font-semibold">
                    {space ? `${space.name}。` : "日常主对话。"}
                  </span>
                  <span className="font-serif-editorial font-normal">
                    {space
                      ? space.description || "只加载个人画像与本空间专属记忆和文档，专注推进当前主题。"
                      : "随时查资料、沉淀文档与设东八区提醒；当某件事值得长期深挖时，一句话即可派生专属空间。"}
                  </span>
                </h3>
              </div>

              {!space && (
                <div className="border-t border-[#dedcd1]">
                  {[
                    {
                      tag: "REMINDER",
                      text: "提醒我今晚 9 点复盘今天的学习与实验进度",
                    },
                    {
                      tag: "RESEARCH",
                      text: "帮我分 3 步调研世界模型最新基准、落盘文档并设提醒",
                    },
                    {
                      tag: "SPACE",
                      text: "围绕刚才聊的内容派生一个专属空间并同步上下文",
                    },
                  ].map((item) => (
                    <button
                      key={item.tag}
                      type="button"
                      onClick={() => setInput(item.text)}
                      className="w-full text-left py-3.5 border-b border-[#dedcd1] flex items-center justify-between gap-4 hover:bg-[#f5f4ed]/70 px-1 transition-colors"
                    >
                      <div className="min-w-0 flex items-center gap-3">
                        <span className="font-mono-label text-[11px] text-[#87867f] w-20 shrink-0">
                          {item.tag}
                        </span>
                        <span className="text-[14px] text-[#141413] truncate">{item.text}</span>
                      </div>
                      <ArrowRight className="w-3.5 h-3.5 text-[#5e5d59] shrink-0" />
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}

          {messages.map((msg) => {
            if (msg.role === "system_card") {
              return (
                <div key={msg.id} className="space-y-2">
                  {msg.attachments.length > 0 ? (
                    msg.attachments.map((att, idx) => renderAttachmentCard(att, `${msg.id}_${idx}`))
                  ) : (
                    <div className="py-2.5 border-t border-b border-[#dedcd1] text-[13px] text-[#5e5d59]">
                      {msg.content}
                    </div>
                  )}
                </div>
              );
            }

            if (msg.role === "user") {
              return (
                <div key={msg.id} className="flex flex-col items-end space-y-1.5">
                  <div className="max-w-[88%] rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] px-4 py-3 text-[15px] leading-[1.55] text-[#141413] whitespace-pre-wrap">
                    {msg.content}
                  </div>
                  {msg.attachments?.length > 0 && (
                    <div className="w-full max-w-[88%] space-y-1.5">
                      {msg.attachments.map((att, idx) =>
                        renderAttachmentCard(att, `${msg.id}_att_${idx}`)
                      )}
                    </div>
                  )}
                  <span className="font-mono-label text-[10px] text-[#87867f]">
                    YOU · {formatShortTime(msg.created_at)}
                  </span>
                </div>
              );
            }

            // Assistant message: Editorial Serif prose directly on ivory canvas with top hairline
            return (
              <article key={msg.id} className="pt-4 border-t border-[#dedcd1] space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="related-dots">···</span>
                    <span className="font-mono-label text-[11px] text-[#5e5d59]">
                      MINI-MUSE · {formatShortTime(msg.created_at)}
                    </span>
                  </div>
                  {msg.model_used && <span className="code-chip">{msg.model_used}</span>}
                </div>

                <div className="prose-anthropic">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.content}</ReactMarkdown>
                </div>

                {msg.attachments?.length > 0 && (
                  <div className="space-y-2 pt-1">
                    {msg.attachments.map((att, idx) =>
                      renderAttachmentCard(att, `${msg.id}_att_${idx}`)
                    )}
                  </div>
                )}
              </article>
            );
          })}

          {/* Streaming assistant state */}
          {sending && (
            <article className="pt-4 border-t border-[#dedcd1] space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#141413]" />
                  <span className="font-mono-label text-[11px] text-[#5e5d59]">
                    EXECUTING · LOCK-SCREEN SAFE
                  </span>
                </div>
                <span className="font-mono-label text-[11px] text-[#5e5d59] shrink-0">
                  已耗时 {formatElapsedMMSS(elapsedSec)}
                </span>
              </div>

              {streamReasoning && (
                <div className="rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] overflow-hidden">
                  <button
                    type="button"
                    onClick={() => setReasoningExpanded((v) => !v)}
                    className="w-full flex items-center justify-between px-4 py-2 text-[11px] font-mono-label text-[#5e5d59] hover:text-[#141413]"
                  >
                    <span>
                      THINKING / 思考过程 · {(streamReasoning.length / 1000).toFixed(1)}K 字符
                    </span>
                    {reasoningExpanded ? (
                      <ChevronDown className="w-3.5 h-3.5" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" />
                    )}
                  </button>
                  {reasoningExpanded && (
                    <div className="px-4 pb-3 pt-2 border-t border-[#dedcd1] max-h-[220px] overflow-y-auto text-[12.5px] leading-[1.6] text-[#5e5d59] whitespace-pre-wrap font-mono">
                      {streamReasoning}
                    </div>
                  )}
                </div>
              )}

              {toolStreamProgress && (
                <div className="rounded-[10px] bg-[#f5f4ed] border border-[#c2c0b6] px-4 py-2.5 flex items-center justify-between gap-3">
                  <div className="min-w-0 flex items-center gap-2">
                    <Loader2 className="w-3.5 h-3.5 animate-spin text-[#141413] shrink-0" />
                    <span className="text-[13px] font-medium text-[#141413] truncate">
                      正在生成{" "}
                      <span className="font-mono">{toolStreamProgress.tool}</span>
                      {toolStreamProgress.tool === "save_space_app" ? " 微应用代码..." : " 工具参数..."}
                    </span>
                  </div>
                  <span className="font-mono-label text-[11px] text-[#5e5d59] shrink-0">
                    {toolStreamProgress.bytes >= 1024
                      ? `${(toolStreamProgress.bytes / 1024).toFixed(1)} KB`
                      : `${toolStreamProgress.bytes} B`}
                  </span>
                </div>
              )}

              {streamSteps.length > 0 && (
                <div className="rounded-[12px] bg-[#141413] text-[#faf9f5] border border-[#3d3d3a] overflow-hidden">
                  <button
                    type="button"
                    onClick={() => setStepsExpanded((v) => !v)}
                    className="w-full flex items-center justify-between px-4 py-2.5 text-[11px] font-mono-label text-[#b0aea5]"
                  >
                    <span>TOOL EXECUTION · {String(streamSteps.length).padStart(2, "0")} STEPS</span>
                    {stepsExpanded ? (
                      <ChevronDown className="w-3.5 h-3.5" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" />
                    )}
                  </button>
                  {stepsExpanded && (
                    <div className="px-4 pb-3 space-y-2 border-t border-[#3d3d3a] pt-2.5">
                      {streamSteps.map((s) => (
                        <div key={s.step} className="flex items-start gap-2.5 text-[12px]">
                          <span className="font-mono-label text-[11px] text-[#87867f] shrink-0">
                            {String(s.step).padStart(2, "0")}
                          </span>
                          <span className="font-mono-label text-[11px] text-[#faf9f5] shrink-0">
                            {TOOL_LABELS[s.tool] || s.tool}
                          </span>
                          <span className="text-[#b0aea5] truncate flex-1">
                            {s.status === "running" ? "执行中..." : s.summary || "DONE"}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {streamText ? (
                <div className="prose-anthropic">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{streamText}</ReactMarkdown>
                </div>
              ) : (
                <div className="font-serif-editorial text-[14.5px] text-[#5e5d59]">
                  {toolStreamProgress
                    ? "正在持续接收代码与参数流，请勿关闭..."
                    : streamReasoning
                    ? "模型正在深度思考中（可点击上方「思考过程」实时查看）..."
                    : "等待模型输出中（本地模型冷加载或构建工具参数时可能短暂静默，界面正常运行）..."}
                </div>
              )}
            </article>
          )}

          {streamError && (
            <div className="rounded-[8px] bg-[#e8e6dc] border border-[#c2c0b6] px-4 py-3 text-[13px] text-[#141413]">
              {streamError}
            </div>
          )}

          <div ref={endRef} />
        </div>
      </div>

      {/* Editorial Oat Composer */}
      <form
        onSubmit={handleSend}
        className="shrink-0 px-4 sm:px-6 py-3 bg-[#faf9f5] border-t border-[#dedcd1]"
      >
        <div className="max-w-[680px] mx-auto space-y-2">
          {pendingUploadIds.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {pendingUploadIds.map((p) => (
                <span
                  key={p.id}
                  className="nav-pill-active !h-[24px] !text-[12px]"
                >
                  <FileText className="w-3 h-3" />
                  <span className="max-w-[140px] truncate">{p.title}</span>
                  <button
                    type="button"
                    onClick={() => setPendingUploadIds((prev) => prev.filter((x) => x.id !== p.id))}
                  >
                    <X className="w-3 h-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <div className="flex items-end gap-2 bg-[#f5f4ed] border border-[#dedcd1] focus-within:border-[#141413] rounded-[12px] px-2.5 py-2 transition-colors">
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
              title="上传文档附件"
              className="btn-icon shrink-0 mb-0.5"
            >
              {uploading ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Paperclip className="w-3.5 h-3.5" />
              )}
            </button>

            {hasSpeechApi && (
              <button
                type="button"
                onClick={toggleVoice}
                title="语音输入（也可直接使用系统键盘听写）"
                className={`btn-icon shrink-0 mb-0.5 ${
                  recording ? "!bg-[#141413] !text-[#faf9f5] !border-[#141413]" : ""
                }`}
              >
                {recording ? <MicOff className="w-3.5 h-3.5" /> : <Mic className="w-3.5 h-3.5" />}
              </button>
            )}

            <textarea
              ref={textareaRef}
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend();
                }
              }}
              placeholder={
                space
                  ? `在「${space.name}」继续追问...`
                  : "随口说需求：查资料、建提醒，或“给这件事开个空间”..."
              }
              className="flex-1 min-h-[34px] max-h-[180px] overflow-y-auto resize-none bg-transparent px-1.5 py-1 text-[14px] leading-[1.45] text-[#141413] placeholder:text-[#87867f] focus:outline-none"
            />

            <button
              type="submit"
              disabled={sending || !input.trim()}
              title="发送"
              className="btn-media-control shrink-0"
            >
              {sending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <ArrowUp className="w-4 h-4" />
              )}
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
