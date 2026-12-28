import { FormEvent, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, Play, Plus, Shield } from "lucide-react";
import { api } from "../lib/api";
import { describeCron } from "../lib/cronSchedule";
import {
  elapsedSecondsBetween,
  formatAgo,
  formatElapsedSec,
  formatTokens,
  formatWhen,
} from "../lib/format";
import {
  clampJobMaxTokens,
  JOB_NAME_MAX,
  JOB_PROMPT_MAX,
  JOB_TOKENS_DEFAULT,
  JOB_TOKENS_MAX,
  JOB_TOKENS_MIN,
  validateCronExpr,
  validateJobInput,
  type JobFieldErrors,
} from "../lib/jobValidation";
import type {
  ActivityResponse,
  ApprovalItem,
  ApprovalResolveResult,
  SpaceItem,
} from "../lib/types";
import { SchedulePicker } from "./SchedulePicker";
import { SegmentedControl } from "./SegmentedControl";

const APPROVAL_ACTION_LABEL: Record<string, string> = {
  connector_call: "云端连接器写操作",
  pc_browser_act: "本机隔离浏览器敏感操作",
  pc_run_command: "个人电脑命令执行",
  delete_artifact: "删除产物文件",
  credential_use: "使用保险箱凭据",
  request_credential_use: "使用保险箱凭据",
};

const SENSITIVE_KEY_RE =
  /(password|passwd|pwd|secret|token|api[_-]?key|otp|pin|cvv|cvc|card|cookie|authorization|验证码|密码|口令|卡号)/i;
const SENSITIVE_TARGET_RE =
  /(password|passwd|pwd|otp|pin|cvv|cvc|card|secret|token|验证码|密码|口令|银行卡|卡号)/i;

function truncatePreview(text: string, maxLen = 180): string {
  return text.length > maxLen ? `${text.slice(0, maxLen)}…` : text;
}

function sanitizePreviewValue(key: string, value: unknown): unknown {
  if (value === null || value === undefined) return value;
  if (SENSITIVE_KEY_RE.test(key)) {
    return typeof value === "string" && value === "" ? "" : "••••••";
  }
  if (typeof value === "string") {
    return truncatePreview(value, 160);
  }
  if (Array.isArray(value)) {
    return value.slice(0, 8).map((item) => sanitizePreviewValue(key, item));
  }
  if (typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 12)) {
      out[k] = sanitizePreviewValue(k, v);
    }
    return out;
  }
  return value;
}

function sanitizeUrlForPreview(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    for (const key of Array.from(parsed.searchParams.keys())) {
      if (SENSITIVE_KEY_RE.test(key) || /^(code|state|sig|signature|key)$/i.test(key)) {
        parsed.searchParams.set(key, "***");
      }
    }
    return truncatePreview(parsed.toString(), 200);
  } catch {
    return truncatePreview(rawUrl, 200);
  }
}

function formatApprovalPayload(apr: ApprovalItem) {
  const payload = apr.payload || {};

  if (apr.action_type === "connector_call") {
    const provider = typeof payload.provider === "string" ? payload.provider : "";
    const label = typeof payload.label === "string" ? payload.label : "";
    const action = typeof payload.action === "string" ? payload.action : "";
    const rawParams = payload.params;
    const sanitizedParams =
      rawParams && typeof rawParams === "object"
        ? sanitizePreviewValue("params", rawParams)
        : rawParams;
    const paramsJson =
      sanitizedParams !== undefined && sanitizedParams !== null
        ? JSON.stringify(sanitizedParams, null, 2)
        : "";

    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-2 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {provider && (
            <span className="chip num">
              {provider}
            </span>
          )}
          {label && <span className="font-medium text-ink">{label}</span>}
          {action && (
            <span className="code-chip">
              {action}
            </span>
          )}
        </div>
        {paramsJson && paramsJson !== "{}" && (
          <pre className="m-0 num text-[11.5px] leading-[1.5] text-muted max-h-[140px] overflow-auto whitespace-pre-wrap break-all">
            {truncatePreview(paramsJson, 600)}
          </pre>
        )}
      </div>
    );
  }

  if (apr.action_type === "pc_browser_act") {
    const action = typeof payload.action === "string" ? payload.action : "";
    const targetLabel = typeof payload.target_label === "string" ? payload.target_label : "";
    const ref = typeof payload.ref === "string" ? payload.ref : "";
    const direction = typeof payload.direction === "string" ? payload.direction : "";
    const url = typeof payload.url === "string" ? payload.url : "";
    const hasValue = payload.value !== undefined && payload.value !== null && String(payload.value) !== "";
    const isSensitiveInput =
      SENSITIVE_TARGET_RE.test(targetLabel) ||
      SENSITIVE_TARGET_RE.test(ref) ||
      SENSITIVE_TARGET_RE.test(action);
    const displayValue = hasValue
      ? isSensitiveInput
        ? "••••••"
        : truncatePreview(String(payload.value), 120)
      : "";

    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-1.5 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {action && (
            <span className="chip num">
              {action}
            </span>
          )}
          {(targetLabel || ref) && (
            <span className="text-ink">
              {targetLabel || "目标元素"}
              {ref && (
                <span className="num text-[11px] text-subtle ml-1.5">[{ref}]</span>
              )}
            </span>
          )}
          {direction && (
            <span className="num text-[11px] text-subtle">方向：{direction}</span>
          )}
        </div>
        {url && (
          <div className="num text-[11.5px] text-subtle break-all">
            地址：{sanitizeUrlForPreview(url)}
          </div>
        )}
        {hasValue && (
          <div className="num text-[11.5px] text-muted break-all">
            内容：{displayValue}
          </div>
        )}
      </div>
    );
  }

  return null;
}

type HubView = "todo" | "jobs" | "log";

/** Chinese names for known tool ids; unknown ids stay raw. */
const TOOL_LABEL: Record<string, string> = {
  connector_call: "云端连接器",
  pc_browser_act: "本机浏览器操作",
  pc_run_command: "本机命令",
  delete_artifact: "删除文件",
  credential_use: "使用凭据",
  request_credential_use: "使用凭据",
  web_search: "联网搜索",
  progress_set_plan: "规划进度",
  progress_update_step: "更新进度",
};

const TASK_STATUS: Record<string, { label: string; cls: string; textCls: string }> = {
  running: { label: "运行中", cls: "is-live", textCls: "text-ok" },
  waiting_approval: { label: "待审批", cls: "is-warn-live", textCls: "text-warn" },
  succeeded: { label: "已完成", cls: "is-ok", textCls: "text-ok" },
  failed: { label: "失败", cls: "is-danger", textCls: "text-danger" },
  cancelled: { label: "已取消", cls: "", textCls: "text-subtle" },
};

const APPROVAL_STATUS_META: Record<
  "approved" | "rejected" | "expired",
  { label: string; dotCls: string; textCls: string }
> = {
  approved: { label: "已批准", dotCls: "is-ok", textCls: "text-ok" },
  rejected: { label: "已拒绝", dotCls: "is-danger", textCls: "text-danger" },
  expired: { label: "已过期", dotCls: "", textCls: "text-subtle" },
};

const REMINDER_STATUS: Record<string, { label: string; cls: string }> = {
  pending: { label: "待触发", cls: "is-live" },
  sent: { label: "已发送", cls: "is-ok" },
  failed: { label: "失败", cls: "is-danger" },
  cancelled: { label: "已取消", cls: "" },
  expired: { label: "已过期", cls: "" },
};

const JOB_CRON_PRESETS = [
  { label: "每日早 8 点", expr: "0 8 * * *" },
  { label: "每 6 小时", expr: "0 */6 * * *" },
  { label: "周一早 9 点", expr: "0 9 * * 1" },
];

const REMINDER_CRON_PRESETS = [
  { label: "每日早 9 点", expr: "0 9 * * *" },
  { label: "工作日早 9 点", expr: "0 9 * * 1-5" },
  { label: "周一早 9 点", expr: "0 9 * * 1" },
];

const LOG_PAGE = 20;

/** Two-step destructive button: first click arms (“确认？”), auto-resets after 3s. */
function ConfirmButton({
  label,
  onConfirm,
  disabled,
}: {
  label: string;
  onConfirm: () => void | Promise<void>;
  disabled?: boolean;
}) {
  const [armed, setArmed] = useState(false);
  const timer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timer.current) window.clearTimeout(timer.current);
    },
    []
  );
  const click = () => {
    if (armed) {
      if (timer.current) window.clearTimeout(timer.current);
      setArmed(false);
      void onConfirm();
      return;
    }
    setArmed(true);
    timer.current = window.setTimeout(() => setArmed(false), 3000);
  };
  return (
    <button
      type="button"
      disabled={disabled}
      onClick={click}
      className={armed ? "btn-danger" : "btn-ghost"}
    >
      {armed ? "确认？" : label}
    </button>
  );
}

function StatusDot({ cls, label }: { cls: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px] text-muted shrink-0">
      <span className={`dot ${cls}`} />
      {label}
    </span>
  );
}

interface Props {
  activity: ActivityResponse | null;
  spaces: SpaceItem[];
  onRefresh: () => Promise<void>;
  onResolveApproval: (
    id: string,
    decision: "approve" | "reject"
  ) => Promise<ApprovalResolveResult>;
  onCreateReminder: (payload: {
    title: string;
    detail?: string;
    trigger_at: string;
    kind?: "once" | "cron";
    cron_expr?: string | null;
    space_id?: string | null;
  }) => Promise<void>;
  onCancelReminder: (id: string) => Promise<void>;
  onDeleteReminder: (id: string) => Promise<void>;
}

function defaultNextHourLocal(): string {
  const dt = new Date(Date.now() + 60 * 60 * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:00`;
}

export function ActivityHub({
  activity,
  spaces,
  onRefresh,
  onResolveApproval,
  onCreateReminder,
  onCancelReminder,
  onDeleteReminder,
}: Props) {
  const [view, setView] = useState<HubView>("todo");

  const [showNewRem, setShowNewRem] = useState(false);
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");
  const [triggerLocal, setTriggerLocal] = useState(defaultNextHourLocal);
  const [kind, setKind] = useState<"once" | "cron">("once");
  const [cronExpr, setCronExpr] = useState("0 9 * * *");
  const [remCronError, setRemCronError] = useState<string | null>(null);
  const [spaceId, setSpaceId] = useState("");
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const [busyDecisions, setBusyDecisions] = useState<Record<string, "approve" | "reject">>({});
  const [resolvedMap, setResolvedMap] = useState<Record<string, ApprovalResolveResult>>({});
  const [approvalErrors, setApprovalErrors] = useState<Record<string, string>>({});
  const inFlightApprovalsRef = useRef<Set<string>>(new Set());
  const [logLimit, setLogLimit] = useState(LOG_PAGE);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [showNewJob, setShowNewJob] = useState(false);
  const [jobName, setJobName] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobCron, setJobCron] = useState("0 8 * * *");
  const [jobSpaceId, setJobSpaceId] = useState("");
  const [jobChangeOnly, setJobChangeOnly] = useState(true);
  const [jobMaxTokens, setJobMaxTokens] = useState(String(JOB_TOKENS_DEFAULT));
  const [jobBusyId, setJobBusyId] = useState<string | null>(null);
  const [jobFeedback, setJobFeedback] = useState<string | null>(null);
  const [jobErrors, setJobErrors] = useState<JobFieldErrors>({});
  const [jobFormError, setJobFormError] = useState<string | null>(null);

  const allApprovals = activity?.approvals || [];
  const pendingApprovals = allApprovals.filter((a) => a.status === "pending");
  const visibleApprovals = allApprovals.filter(
    (a) => a.status === "pending" || Boolean(resolvedMap[a.id])
  );
  const tasks = activity?.tasks || [];
  const activeTasks = tasks.filter(
    (t) => t.status === "running" || t.status === "waiting_approval"
  );
  const hasActiveTasks = activeTasks.length > 0;
  const reminders = activity?.reminders || [];
  const scheduledJobs = activity?.scheduled_jobs || [];

  useEffect(() => {
    if (!hasActiveTasks) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveTasks]);

  const submitJob = async (e: FormEvent) => {
    e.preventDefault();
    const check = validateJobInput({
      name: jobName,
      prompt: jobPrompt,
      cron_expr: jobCron,
      max_tokens_per_run: jobMaxTokens,
    });
    if (!check.ok) {
      setJobErrors(check.errors);
      setJobFormError(check.message);
      return;
    }
    setJobErrors({});
    setJobFormError(null);
    setJobFeedback(null);
    setJobMaxTokens(String(check.data.max_tokens_per_run));
    setJobBusyId("create");
    try {
      await api.createJob({
        name: check.data.name,
        prompt: check.data.prompt,
        cron_expr: check.data.cron_expr,
        space_id: jobSpaceId || null,
        notify_on_change_only: jobChangeOnly,
        max_tokens_per_run: check.data.max_tokens_per_run,
      });
      setJobName("");
      setJobPrompt("");
      setJobCron("0 8 * * *");
      setJobMaxTokens(String(JOB_TOKENS_DEFAULT));
      setJobErrors({});
      setJobFormError(null);
      setShowNewJob(false);
      await onRefresh();
    } catch (err) {
      setJobFormError(err instanceof Error ? err.message : "创建定时任务失败");
    } finally {
      setJobBusyId(null);
    }
  };

  const submitReminder = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !triggerLocal) return;
    let normalizedCron: string | null = null;
    if (kind === "cron") {
      const check = validateCronExpr(cronExpr);
      if (!check.ok) {
        setRemCronError(check.error);
        return;
      }
      normalizedCron = check.value;
    }
    setRemCronError(null);
    const iso = `${triggerLocal}:00+08:00`;
    await onCreateReminder({
      title: title.trim(),
      detail: detail.trim(),
      trigger_at: iso,
      kind,
      cron_expr: normalizedCron,
      space_id: spaceId || null,
    });
    setTitle("");
    setDetail("");
    setCronExpr("0 9 * * *");
    setRemCronError(null);
    setShowNewRem(false);
  };

  const spaceNameMap = Object.fromEntries(spaces.map((s) => [s.id, s.name]));

  const openNew = () => {
    if (view === "jobs") {
      setShowNewJob(true);
      setJobFeedback(null);
      setJobErrors({});
      setJobFormError(null);
    } else {
      setView("todo");
      setShowNewRem(true);
    }
  };

  const resolve = async (id: string, decision: "approve" | "reject") => {
    if (inFlightApprovalsRef.current.has(id)) return;
    inFlightApprovalsRef.current.add(id);
    setBusyDecisions((prev) => ({ ...prev, [id]: decision }));
    setApprovalErrors((prev) => {
      if (!(id in prev)) return prev;
      const next = { ...prev };
      delete next[id];
      return next;
    });
    try {
      const outcome = await onResolveApproval(id, decision);
      setResolvedMap((prev) => ({ ...prev, [id]: outcome }));
    } catch (err) {
      setApprovalErrors((prev) => ({
        ...prev,
        [id]: err instanceof Error && err.message ? err.message : "操作失败，请稍后重试",
      }));
    } finally {
      inFlightApprovalsRef.current.delete(id);
      setBusyDecisions((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
    }
  };

  const NewButton = ({ className = "btn-primary" }: { className?: string }) => (
    <button type="button" onClick={openNew} className={className}>
      <Plus className="w-3.5 h-3.5" />
      <span>新建</span>
    </button>
  );

  const reminderForm = (
    <form onSubmit={submitReminder} className="anim-rise rounded-[12px] bg-oat border border-line p-4 space-y-3">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <input
          autoFocus
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="提醒内容，如：复盘调研报告"
          aria-label="提醒内容"
          className="field !bg-canvas"
        />
        <input
          value={detail}
          onChange={(e) => setDetail(e.target.value)}
          placeholder="补充说明（可选）"
          aria-label="补充说明"
          className="field !bg-canvas"
        />
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
        <div>
          <input
            type="datetime-local"
            value={triggerLocal}
            onChange={(e) => setTriggerLocal(e.target.value)}
            aria-label="提醒时间"
            className="field num !bg-canvas"
          />
          <div className="hint mt-1">北京时间</div>
        </div>
        <select
          value={kind}
          onChange={(e) => {
            setKind(e.target.value as "once" | "cron");
            setRemCronError(null);
          }}
          aria-label="重复方式"
          className="field !bg-canvas"
        >
          <option value="once">仅一次</option>
          <option value="cron">周期重复</option>
        </select>
        <select
          value={spaceId}
          onChange={(e) => setSpaceId(e.target.value)}
          aria-label="归属"
          className="field !bg-canvas"
        >
          <option value="">归属：主对话</option>
          {spaces.map((s) => (
            <option key={s.id} value={s.id}>
              空间：{s.name}
            </option>
          ))}
        </select>
      </div>
      {kind === "cron" && (
        <div className="pt-1 border-t border-line">
          <div className="field-label">重复规则</div>
          <SchedulePicker
            idPrefix="rem-schedule"
            value={cronExpr}
            onChange={(expr) => {
              setCronExpr(expr);
              if (remCronError) setRemCronError(null);
            }}
            error={remCronError || undefined}
            presets={REMINDER_CRON_PRESETS}
          />
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={() => {
            setShowNewRem(false);
            setRemCronError(null);
          }}
          className="btn-ghost"
        >
          取消
        </button>
        <button type="submit" disabled={!title.trim()} className="btn-small-dark">
          保存
        </button>
      </div>
    </form>
  );

  const jobNameLen = jobName.trim().length;
  const jobPromptLen = jobPrompt.trim().length;

  const jobForm = (
    <form
      onSubmit={submitJob}
      noValidate
      className="anim-rise rounded-[12px] bg-oat border border-line p-4 space-y-3"
    >
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <div>
          <input
            autoFocus
            value={jobName}
            onChange={(e) => {
              setJobName(e.target.value);
              if (jobErrors.name) setJobErrors((prev) => ({ ...prev, name: undefined }));
              if (jobFormError) setJobFormError(null);
            }}
            placeholder="任务名称，如：每日 AI 早报"
            aria-label="任务名称"
            aria-invalid={Boolean(jobErrors.name)}
            className="field !bg-canvas"
          />
          {jobErrors.name ? (
            <div className="text-[12px] text-danger mt-1">{jobErrors.name}</div>
          ) : (
            jobNameLen > 100 && (
              <div className={`hint mt-1 ${jobNameLen > JOB_NAME_MAX ? "!text-danger" : ""}`}>
                {jobNameLen}/{JOB_NAME_MAX} 字
              </div>
            )
          )}
        </div>
        <div>
          <select
            value={jobSpaceId}
            onChange={(e) => setJobSpaceId(e.target.value)}
            aria-label="汇报至"
            className="field !bg-canvas"
          >
            <option value="">汇报至：主对话</option>
            {spaces.map((s) => (
              <option key={s.id} value={s.id}>
                空间：{s.name}
              </option>
            ))}
          </select>
        </div>
      </div>
      <div>
        <textarea
          rows={2}
          value={jobPrompt}
          onChange={(e) => {
            setJobPrompt(e.target.value);
            if (jobErrors.prompt) setJobErrors((prev) => ({ ...prev, prompt: undefined }));
            if (jobFormError) setJobFormError(null);
          }}
          placeholder="每次触发时让管家做什么，如：联网查过去 24 小时世界模型进展，整理 5 条摘要"
          aria-label="任务内容"
          aria-invalid={Boolean(jobErrors.prompt)}
          className="field !bg-canvas resize-y"
        />
        {jobErrors.prompt ? (
          <div className="text-[12px] text-danger mt-1">{jobErrors.prompt}</div>
        ) : (
          jobPromptLen > 3500 && (
            <div className={`hint mt-1 ${jobPromptLen > JOB_PROMPT_MAX ? "!text-danger" : ""}`}>
              {jobPromptLen}/{JOB_PROMPT_MAX} 字
            </div>
          )
        )}
      </div>
      <div className="pt-1 border-t border-line">
        <div className="field-label">执行时间</div>
        <SchedulePicker
          idPrefix="job-schedule"
          value={jobCron}
          onChange={(expr) => {
            setJobCron(expr);
            if (jobErrors.cron_expr) setJobErrors((prev) => ({ ...prev, cron_expr: undefined }));
            if (jobFormError) setJobFormError(null);
          }}
          error={jobErrors.cron_expr}
          presets={JOB_CRON_PRESETS}
          beforeAdvanced={
            <label className="flex items-center gap-2 text-[13px] text-muted cursor-pointer pt-1">
              <input
                type="checkbox"
                checked={jobChangeOnly}
                onChange={(e) => setJobChangeOnly(e.target.checked)}
                className="accent-ink"
              />
              <span>仅结果有变化时通知</span>
            </label>
          }
          advancedExtra={
            <div className="max-w-[260px]">
              <label className="field-label" htmlFor="job-max-tokens">
                单次预算（Token 上限）
              </label>
              <input
                id="job-max-tokens"
                type="number"
                min={JOB_TOKENS_MIN}
                max={JOB_TOKENS_MAX}
                step={1000}
                value={jobMaxTokens}
                onChange={(e) => setJobMaxTokens(e.target.value)}
                onBlur={() => setJobMaxTokens(String(clampJobMaxTokens(jobMaxTokens)))}
                className="field num !bg-canvas"
              />
              <div className="hint mt-1">范围 2,000–100,000（超出自动调整）</div>
            </div>
          }
        />
      </div>
      {jobFormError && (
        <div role="alert" className="text-[12.5px] text-danger">
          {jobFormError}
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={() => {
            setShowNewJob(false);
            setJobErrors({});
            setJobFormError(null);
          }}
          className="btn-ghost"
        >
          取消
        </button>
        <button type="submit" disabled={jobBusyId === "create"} className="btn-small-dark">
          保存
        </button>
      </div>
    </form>
  );

  const loading = activity === null;

  return (
    <div className="h-full overflow-y-auto bg-canvas px-5 sm:px-8 py-6">
      <div className="max-w-[820px] mx-auto space-y-5">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-[22px] font-bold text-ink">活动</h2>
          {view !== "log" && <NewButton />}
        </div>

        <SegmentedControl role="tablist" aria-label="活动视图">
          <button
            type="button"
            role="tab"
            aria-selected={view === "todo"}
            onClick={() => setView("todo")}
            className="inline-flex items-center gap-1.5"
          >
            待办
            {pendingApprovals.length > 0 && (
              <span className="badge-alert">{pendingApprovals.length}</span>
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === "jobs"}
            onClick={() => setView("jobs")}
          >
            定时任务
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={view === "log"}
            onClick={() => setView("log")}
            className="inline-flex items-center gap-1.5"
          >
            {hasActiveTasks && (
              <span
                className={`dot ${
                  activeTasks.some((t) => t.status === "running") ? "is-live" : "is-warn-live"
                }`}
              />
            )}
            后台记录
            {hasActiveTasks && <span className="num text-[11px] opacity-75">{activeTasks.length}</span>}
          </button>
        </SegmentedControl>

        {loading && (
          <div className="space-y-3" aria-busy="true">
            <div className="skeleton h-5 w-1/3" />
            <div className="skeleton h-12 w-full" />
            <div className="skeleton h-12 w-full" />
          </div>
        )}

        {/* ===== 待办 ===== */}
        {!loading && view === "todo" && (
          <div className="space-y-6">
            {hasActiveTasks && (
              <section className="anim-rise space-y-2">
                <div className="section-head">
                  <span className="name">
                    进行中的任务
                    <span className="count">{activeTasks.length}</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setView("log")}
                    className="btn-ghost !px-2"
                  >
                    查看全部
                  </button>
                </div>
                <div>
                  {activeTasks.map((t) => {
                    const st = TASK_STATUS[t.status] || {
                      label: t.status,
                      cls: "",
                      textCls: "text-subtle",
                    };
                    const firstLine = (t.title || "").split("\n")[0].trim() || "（无标题）";
                    const elapsed = elapsedSecondsBetween(t.created_at, null, nowMs);
                    return (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => {
                          setExpandedTaskId(t.id);
                          setView("log");
                        }}
                        className="list-row is-interactive"
                      >
                        <span className={`dot ${st.cls}`} title={st.label} aria-label={st.label} />
                        <span className="min-w-0 flex-1 text-[14px] text-ink truncate">
                          {firstLine}
                        </span>
                        <span className={`text-[12px] font-medium shrink-0 ${st.textCls}`}>
                          {st.label}
                        </span>
                        {elapsed !== null && (
                          <span className="num text-[12px] text-subtle shrink-0">
                            {t.status === "waiting_approval" ? "已等待" : "已运行"}{" "}
                            {formatElapsedSec(elapsed)}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>
              </section>
            )}

            {visibleApprovals.length > 0 && (
              <section className="anim-rise border-l-2 border-ink pl-4 space-y-3">
                <div className="flex items-center gap-2 text-[13px] font-semibold text-ink">
                  <Shield className="w-4 h-4" />
                  <span>待你审批</span>
                  {pendingApprovals.length > 0 && (
                    <span className="text-[12px] font-normal text-subtle">
                      {pendingApprovals.length}
                    </span>
                  )}
                </div>
                <div className="divide-y divide-line">
                  {visibleApprovals.map((apr) => {
                    const actionLabel = APPROVAL_ACTION_LABEL[apr.action_type] || apr.action_type;
                    const busyDecision = busyDecisions[apr.id];
                    const busy = Boolean(busyDecision);
                    const localOutcome = resolvedMap[apr.id];
                    const resolvedStatus =
                      apr.status !== "pending" ? apr.status : localOutcome?.status;
                    const statusMeta = resolvedStatus
                      ? APPROVAL_STATUS_META[resolvedStatus]
                      : null;
                    const errMsg = approvalErrors[apr.id];
                    return (
                      <div key={apr.id} className="py-3 first:pt-0 last:pb-0 space-y-2">
                        <div className="text-[14px] font-semibold text-ink">{apr.risk_reason}</div>
                        <div className="flex flex-wrap items-center gap-2 text-[12px] text-subtle">
                          <span className="chip">{actionLabel}</span>
                          <span>{formatAgo(apr.created_at)}</span>
                        </div>
                        {formatApprovalPayload(apr)}
                        {errMsg && (
                          <div role="alert" className="text-[12px] text-danger">
                            {errMsg}
                          </div>
                        )}
                        <div className="flex items-center justify-end gap-2">
                          {statusMeta ? (
                            <span
                              className={`inline-flex items-center gap-1.5 text-[12.5px] font-medium ${statusMeta.textCls}`}
                            >
                              <span className={`dot ${statusMeta.dotCls}`} />
                              <span>{statusMeta.label}</span>
                              {localOutcome?.alreadyResolved && (
                                <span className="text-[11.5px] font-normal text-subtle">
                                  （已同步最新状态）
                                </span>
                              )}
                            </span>
                          ) : (
                            <>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void resolve(apr.id, "reject")}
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
                                onClick={() => void resolve(apr.id, "approve")}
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
                            </>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </section>
            )}

            {showNewRem && reminderForm}

            <section>
              <div className="section-head">
                <span className="name">
                  提醒
                  {reminders.length > 0 && <span className="count">{reminders.length}</span>}
                </span>
              </div>

              {reminders.length === 0 ? (
                <div className="empty">
                  <div className="title">暂无提醒</div>
                  {!showNewRem && (
                    <button type="button" onClick={openNew} className="btn-small mt-1">
                      <Plus className="w-3 h-3" />
                      <span>新建</span>
                    </button>
                  )}
                </div>
              ) : (
                <div>
                  {reminders.map((rem) => {
                    const st = REMINDER_STATUS[rem.status] || { label: rem.status, cls: "" };
                    const meta = [
                      formatWhen(rem.trigger_at),
                      rem.kind === "cron" ? describeCron(rem.cron_expr) : "",
                      rem.space_id ? spaceNameMap[rem.space_id] || "" : "",
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <div key={rem.id} className="list-row">
                        <div className="min-w-0 flex-1">
                          <div className="text-[14px] font-medium text-ink truncate" title={rem.detail || rem.title}>
                            {rem.title}
                          </div>
                          <div className="text-[12px] text-subtle truncate">
                            {meta}
                            {rem.last_error ? ` · ${rem.last_error}` : ""}
                          </div>
                        </div>
                        <StatusDot cls={st.cls} label={st.label} />
                        <div data-reveal className="flex items-center gap-0.5 shrink-0">
                          {rem.status === "pending" && (
                            <ConfirmButton label="取消" onConfirm={() => onCancelReminder(rem.id)} />
                          )}
                          <ConfirmButton label="删除" onConfirm={() => onDeleteReminder(rem.id)} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        )}

        {/* ===== 定时任务 ===== */}
        {!loading && view === "jobs" && (
          <div className="space-y-4">
            {jobFeedback && (
              <div className="anim-fade text-[13px] text-ink bg-oat border border-line rounded-[8px] px-3 py-2">
                {jobFeedback}
              </div>
            )}

            {showNewJob && jobForm}

            <section>
              <div className="section-head">
                <span className="name">
                  定时任务
                  {scheduledJobs.length > 0 && <span className="count">{scheduledJobs.length}</span>}
                </span>
              </div>

              {scheduledJobs.length === 0 ? (
                <div className="empty">
                  <div className="title">暂无定时任务</div>
                  {!showNewJob && (
                    <button type="button" onClick={openNew} className="btn-small mt-1">
                      <Plus className="w-3 h-3" />
                      <span>新建</span>
                    </button>
                  )}
                </div>
              ) : (
                <div>
                  {scheduledJobs.map((job) => {
                    const failed = job.last_status === "failed" || job.last_status === "error";
                    const ok = job.last_status === "succeeded" || job.last_status === "success";
                    const st = !job.enabled
                      ? { label: "已暂停", cls: "" }
                      : failed
                        ? { label: "失败", cls: "is-danger" }
                        : ok
                          ? { label: "成功", cls: "is-ok" }
                          : { label: "运行中", cls: "is-live" };
                    const meta = [
                      describeCron(job.cron_expr),
                      job.enabled ? `下次 ${formatWhen(job.next_run_at)}` : "",
                      `已运行 ${job.run_count} 次`,
                      job.space_id ? spaceNameMap[job.space_id] || "" : "",
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    const hasResult = !!(job.last_summary || job.last_error || job.last_tokens > 0);
                    const busy = jobBusyId === job.id;
                    return (
                      <div key={job.id} className="list-row !items-start">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="text-[14px] font-medium text-ink truncate">{job.name}</span>
                            {job.notify_on_change_only && <span className="chip">仅变化时通知</span>}
                          </div>
                          <div className="text-[12px] text-subtle truncate" title={job.prompt}>
                            {meta}
                          </div>
                          {hasResult && (
                            <details className="mt-1 text-[12px] text-muted">
                              <summary className="cursor-pointer select-none text-subtle">上次结果</summary>
                              <div className="mt-1 space-y-1">
                                {job.last_summary && <div className="line-clamp-3">{job.last_summary}</div>}
                                {job.last_error && <div>异常：{job.last_error}</div>}
                                <div className="text-subtle">
                                  {job.last_run_at ? `${formatAgo(job.last_run_at)} · ` : ""}
                                  {job.last_tokens > 0 ? `消耗 ${formatTokens(job.last_tokens)} Token · ` : ""}
                                  上限 <span className="num">{formatTokens(job.max_tokens_per_run)}</span>
                                </div>
                              </div>
                            </details>
                          )}
                        </div>
                        <div className="flex items-center gap-2 shrink-0 pt-0.5">
                          <StatusDot cls={st.cls} label={st.label} />
                          <button
                            type="button"
                            disabled={busy}
                            onClick={async () => {
                              setJobBusyId(job.id);
                              setJobFeedback(null);
                              try {
                                const res = await api.runJobNow(job.id);
                                const status = String((res.run as Record<string, unknown>)?.status || "done");
                                setJobFeedback(`「${job.name}」试跑完成（${status}）`);
                                await onRefresh();
                              } catch (err) {
                                setJobFeedback(err instanceof Error ? err.message : "试跑失败");
                              } finally {
                                setJobBusyId(null);
                              }
                            }}
                            title="立即试跑一次"
                            aria-label="立即试跑一次"
                            className="btn-icon"
                          >
                            <Play className="w-3.5 h-3.5" />
                          </button>
                          <div data-reveal className="flex items-center gap-0.5">
                            <button
                              type="button"
                              disabled={busy}
                              onClick={async () => {
                                setJobBusyId(job.id);
                                try {
                                  await api.updateJob(job.id, { enabled: !job.enabled });
                                  await onRefresh();
                                } finally {
                                  setJobBusyId(null);
                                }
                              }}
                              className="btn-ghost"
                            >
                              {job.enabled ? "暂停" : "恢复"}
                            </button>
                            <ConfirmButton
                              label="删除"
                              disabled={busy}
                              onConfirm={async () => {
                                setJobBusyId(job.id);
                                try {
                                  await api.deleteJob(job.id);
                                  await onRefresh();
                                } finally {
                                  setJobBusyId(null);
                                }
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        )}

        {/* ===== 后台记录 ===== */}
        {!loading && view === "log" && (
          <section>
            <div className="section-head">
              <span className="name">
                后台记录
                {tasks.length > 0 && <span className="count">{tasks.length}</span>}
              </span>
            </div>

            {tasks.length === 0 ? (
              <div className="empty">
                <div className="title">暂无后台记录</div>
              </div>
            ) : (
              <div>
                {tasks.slice(0, logLimit).map((t) => {
                  const expanded = expandedTaskId === t.id;
                  const st = TASK_STATUS[t.status] || {
                    label: t.status,
                    cls: "",
                    textCls: "text-subtle",
                  };
                  const firstLine = (t.title || "").split("\n")[0].trim() || "（无标题）";
                  const isLive = t.status === "running" || t.status === "waiting_approval";
                  const elapsed = isLive
                    ? elapsedSecondsBetween(t.created_at, null, nowMs)
                    : elapsedSecondsBetween(t.created_at, t.finished_at, nowMs);
                  return (
                    <div key={t.id} className="border-b border-line">
                      <button
                        type="button"
                        onClick={() => setExpandedTaskId(expanded ? null : t.id)}
                        aria-expanded={expanded}
                        className="list-row is-interactive !border-b-0"
                      >
                        <span className={`dot ${st.cls}`} title={st.label} aria-label={st.label} />
                        <span className="min-w-0 flex-1 text-[14px] text-ink truncate">{firstLine}</span>
                        {t.kind === "scheduled_job" && <span className="chip">定时</span>}
                        <span className={`text-[12px] font-medium shrink-0 ${st.textCls}`}>
                          {st.label}
                        </span>
                        {isLive && elapsed !== null ? (
                          <span className="num text-[12px] text-muted shrink-0">
                            {t.status === "waiting_approval" ? "等待" : "已运行"}{" "}
                            {formatElapsedSec(elapsed)}
                          </span>
                        ) : (
                          <span className="text-[12px] text-subtle shrink-0">
                            {t.finished_at && elapsed !== null
                              ? `${formatElapsedSec(elapsed)} · ${formatAgo(t.created_at)}`
                              : formatAgo(t.created_at)}
                          </span>
                        )}
                        {expanded ? (
                          <ChevronDown className="w-4 h-4 text-muted shrink-0" />
                        ) : (
                          <ChevronRight className="w-4 h-4 text-muted shrink-0" />
                        )}
                      </button>
                      {expanded && (
                        <div className="anim-fade pb-3 pl-5 space-y-1.5">
                          <div className="text-[12px] text-subtle flex flex-wrap items-center gap-x-1.5">
                            <span className={`font-medium ${st.textCls}`}>{st.label}</span>
                            {isLive && elapsed !== null && (
                              <span className="num">· 已运行 {formatElapsedSec(elapsed)}</span>
                            )}
                            <span>· {t.steps.length} 步</span>
                            {t.token_total > 0 && (
                              <span>· 消耗 {formatTokens(t.token_total)} Token</span>
                            )}
                          </div>
                          {t.error_text && (
                            <div className="text-[13px] text-ink bg-oat border border-line px-3 py-1.5 rounded-[8px]">
                              {t.error_text}
                            </div>
                          )}
                          {t.steps.length === 0 ? (
                            <div className="text-[12px] text-subtle">无工具调用</div>
                          ) : (
                            t.steps.map((s, idx) => {
                              const zh = TOOL_LABEL[s.tool];
                              const sd =
                                s.status === "error"
                                  ? "is-danger"
                                  : s.status === "running"
                                    ? "is-live"
                                    : s.status === "waiting_approval"
                                      ? "is-warn"
                                      : "is-ok";
                              return (
                                <div key={`${s.step}_${idx}`} className="text-[12px] flex items-center gap-2">
                                  <span className={`dot ${sd}`} />
                                  {zh ? (
                                    <span className="text-ink shrink-0">{zh}</span>
                                  ) : (
                                    <span className="num text-ink shrink-0">{s.tool}</span>
                                  )}
                                  <span className="text-muted flex-1 truncate">{s.summary || ""}</span>
                                </div>
                              );
                            })
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
                {tasks.length > logLimit && (
                  <div className="flex justify-center pt-3">
                    <button
                      type="button"
                      onClick={() => setLogLimit((n) => n + LOG_PAGE)}
                      className="btn-ghost"
                    >
                      显示更多（还有 {tasks.length - logLimit} 条）
                    </button>
                  </div>
                )}
              </div>
            )}
          </section>
        )}
      </div>
    </div>
  );
}
