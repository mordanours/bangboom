import { FormEvent, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Pencil, Play, Plus, Shield } from "lucide-react";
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
  ApprovalGrantScope,
  ApprovalResolveResult,
  NotifyChannel,
  ScheduledJobItem,
  SpaceItem,
  ToolStep,
} from "../lib/types";
import { ApprovalActionCard, useApprovalResolver } from "./ApprovalActionCard";
import { SchedulePicker } from "./SchedulePicker";
import { SegmentedControl } from "./SegmentedControl";

type HubView = "todo" | "jobs" | "log";

/** Chinese names for known tool ids; unknown ids stay raw. */
const TOOL_LABEL: Record<string, string> = {
  run_cloud_sandbox: "云端沙箱",
  connector_call: "云端连接器",
  pc_browser_act: "本机浏览器操作",
  pc_run_command: "本机命令",
  delete_artifact: "删除文件",
  use_vault_credential: "使用凭据",
  credential_use: "使用凭据",
  request_credential_use: "使用凭据",
  web_search: "联网搜索",
  web_fetch: "读取网页",
  read_artifact: "读取文档",
  save_artifact: "保存文档",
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

function renderStepRows(steps: ToolStep[], keyPrefix: string) {
  if (steps.length === 0) {
    return <div className="text-[12px] text-subtle">无工具调用</div>;
  }
  return steps.map((s, idx) => {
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
      <div key={`${keyPrefix}_${s.step}_${idx}`} className="text-[12px] flex items-center gap-2">
        <span className={`dot ${sd}`} />
        {zh ? (
          <span className="text-ink shrink-0">{zh}</span>
        ) : (
          <span className="num text-ink shrink-0">{s.tool}</span>
        )}
        <span className="text-muted flex-1 truncate">{s.summary || ""}</span>
      </div>
    );
  });
}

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

const NOTIFY_CHANNEL_OPTIONS: ReadonlyArray<{ id: NotifyChannel; label: string }> = [
  { id: "feishu", label: "飞书" },
  { id: "web", label: "网页" },
  { id: "bark", label: "Bark" },
];

const DEFAULT_NOTIFY_CHANNELS: NotifyChannel[] = ["feishu", "web"];

const CHANNEL_LABEL: Record<string, string> = {
  feishu: "飞书",
  web: "网页",
  bark: "Bark",
};

const EMPTY_CHANNEL_ERROR = "请至少选择一个通知渠道";

function sortKnownChannels(channels: readonly string[]): NotifyChannel[] {
  const set = new Set(channels);
  return NOTIFY_CHANNEL_OPTIONS.map((o) => o.id).filter((id) => set.has(id));
}

function getChannelLabels(channels?: readonly string[] | null): string[] {
  if (!channels || channels.length === 0) return [];
  const seen = new Set<string>();
  const labels: string[] = [];
  for (const opt of NOTIFY_CHANNEL_OPTIONS) {
    if (channels.includes(opt.id)) {
      labels.push(opt.label);
      seen.add(opt.id);
    }
  }
  for (const raw of channels) {
    const trimmed = String(raw || "").trim();
    if (trimmed && !seen.has(trimmed)) {
      labels.push(CHANNEL_LABEL[trimmed] || trimmed);
      seen.add(trimmed);
    }
  }
  return labels;
}

function NotifyChannelCheckboxes({
  selected,
  onToggle,
  error,
}: {
  selected: readonly NotifyChannel[];
  onToggle: (ch: NotifyChannel) => void;
  error?: string | null;
}) {
  return (
    <div className="pt-1 border-t border-line">
      <div className="field-label">通知渠道</div>
      <div role="group" aria-label="通知渠道" className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {NOTIFY_CHANNEL_OPTIONS.map((ch) => (
          <label
            key={ch.id}
            className="inline-flex items-center gap-1.5 text-[13px] text-ink cursor-pointer select-none min-h-[28px]"
          >
            <input
              type="checkbox"
              checked={selected.includes(ch.id)}
              onChange={() => onToggle(ch.id)}
              aria-invalid={Boolean(error)}
              className="accent-ink"
            />
            <span>{ch.label}</span>
          </label>
        ))}
      </div>
      {error && (
        <div role="alert" className="text-[12px] text-danger mt-1">
          {error}
        </div>
      )}
    </div>
  );
}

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
    decision: "approve" | "reject",
    grantScope?: ApprovalGrantScope
  ) => Promise<ApprovalResolveResult>;
  onCreateReminder: (payload: {
    title: string;
    detail?: string;
    trigger_at: string;
    kind?: "once" | "cron";
    cron_expr?: string | null;
    space_id?: string | null;
    channels?: NotifyChannel[];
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
  const [remChannels, setRemChannels] = useState<NotifyChannel[]>(DEFAULT_NOTIFY_CHANNELS);
  const [remChannelsError, setRemChannelsError] = useState<string | null>(null);
  const [remFormError, setRemFormError] = useState<string | null>(null);
  const [spaceId, setSpaceId] = useState("");
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const {
    busyActions: busyDecisions,
    resolvedMap,
    errorMap: approvalErrors,
    resolve,
  } = useApprovalResolver(onResolveApproval);
  const [logLimit, setLogLimit] = useState(LOG_PAGE);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [showNewJob, setShowNewJob] = useState(false);
  const [jobName, setJobName] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobCron, setJobCron] = useState("0 8 * * *");
  const [jobSpaceId, setJobSpaceId] = useState("");
  const [jobChannels, setJobChannels] = useState<NotifyChannel[]>(DEFAULT_NOTIFY_CHANNELS);
  const [jobChangeOnly, setJobChangeOnly] = useState(true);
  const [jobMaxTokens, setJobMaxTokens] = useState(String(JOB_TOKENS_DEFAULT));
  const [jobBusyId, setJobBusyId] = useState<string | null>(null);
  const [jobFeedback, setJobFeedback] = useState<string | null>(null);
  const [jobErrors, setJobErrors] = useState<JobFieldErrors>({});
  const [jobFormError, setJobFormError] = useState<string | null>(null);
  const [editingChannelsJobId, setEditingChannelsJobId] = useState<string | null>(null);
  const [editingJobChannels, setEditingJobChannels] = useState<NotifyChannel[]>([]);
  const [editingJobChannelsError, setEditingJobChannelsError] = useState<string | null>(null);

  const allApprovals = activity?.approvals || [];
  const pendingApprovals = allApprovals.filter((a) => a.status === "pending");
  const visibleApprovals = allApprovals.filter(
    (a) => a.status === "pending" || Boolean(resolvedMap[a.id])
  );
  const tasks = activity?.tasks || [];
  const runningTasks = tasks.filter((t) => t.status === "running");
  const pendingApprovalTaskIds = new Set(pendingApprovals.map((a) => a.task_id));
  const getTaskChainIds = (t: (typeof tasks)[number]) =>
    t.chain_task_ids && t.chain_task_ids.length > 0
      ? t.chain_task_ids
      : [t.id, ...(t.resumed_tasks || []).map((r) => r.id)];
  const activeTasks = tasks.filter((t) => {
    if (t.status === "running") return true;
    if (t.status === "waiting_approval") {
      return getTaskChainIds(t).some((cid) => pendingApprovalTaskIds.has(cid));
    }
    return false;
  });
  const hasActiveTasks = activeTasks.length > 0;
  const logBadgeCount = runningTasks.length + pendingApprovals.length;
  const hasLogBadge = logBadgeCount > 0;
  const reminders = activity?.reminders || [];
  const scheduledJobs = activity?.scheduled_jobs || [];

  useEffect(() => {
    if (!hasActiveTasks) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveTasks]);

  const toggleJobChannel = (ch: NotifyChannel) => {
    const next = jobChannels.includes(ch)
      ? jobChannels.filter((c) => c !== ch)
      : sortKnownChannels([...jobChannels, ch]);
    setJobChannels(next);
    setJobErrors((prev) => ({
      ...prev,
      notify_channels: next.length === 0 ? EMPTY_CHANNEL_ERROR : undefined,
    }));
    if (jobFormError) setJobFormError(null);
  };

  const toggleRemChannel = (ch: NotifyChannel) => {
    const next = remChannels.includes(ch)
      ? remChannels.filter((c) => c !== ch)
      : sortKnownChannels([...remChannels, ch]);
    setRemChannels(next);
    setRemChannelsError(next.length === 0 ? EMPTY_CHANNEL_ERROR : null);
    if (remFormError) setRemFormError(null);
  };

  const openJobChannelEditor = (job: ScheduledJobItem) => {
    setEditingChannelsJobId(job.id);
    setEditingJobChannels(sortKnownChannels(job.notify_channels || []));
    setEditingJobChannelsError(null);
    setJobFeedback(null);
  };

  const toggleEditingJobChannel = (ch: NotifyChannel) => {
    const next = editingJobChannels.includes(ch)
      ? editingJobChannels.filter((c) => c !== ch)
      : sortKnownChannels([...editingJobChannels, ch]);
    setEditingJobChannels(next);
    setEditingJobChannelsError(next.length === 0 ? EMPTY_CHANNEL_ERROR : null);
  };

  const saveEditingJobChannels = async (job: ScheduledJobItem) => {
    const next = sortKnownChannels(editingJobChannels);
    if (next.length === 0) {
      setEditingJobChannelsError(EMPTY_CHANNEL_ERROR);
      return;
    }
    const current = sortKnownChannels(job.notify_channels || []);
    if (next.length === current.length && next.every((c, idx) => c === current[idx])) {
      setEditingChannelsJobId(null);
      setEditingJobChannelsError(null);
      return;
    }
    setEditingJobChannelsError(null);
    setJobBusyId(job.id);
    setJobFeedback(null);
    try {
      await api.updateJob(job.id, { notify_channels: next });
      setEditingChannelsJobId(null);
      await onRefresh();
    } catch (err) {
      setEditingJobChannelsError(err instanceof Error ? err.message : "更新通知渠道失败");
    } finally {
      setJobBusyId(null);
    }
  };

  const submitJob = async (e: FormEvent) => {
    e.preventDefault();
    const check = validateJobInput({
      name: jobName,
      prompt: jobPrompt,
      cron_expr: jobCron,
      max_tokens_per_run: jobMaxTokens,
      notify_channels: jobChannels,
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
        notify_channels: sortKnownChannels(jobChannels),
        notify_on_change_only: jobChangeOnly,
        max_tokens_per_run: check.data.max_tokens_per_run,
      });
      setJobName("");
      setJobPrompt("");
      setJobCron("0 8 * * *");
      setJobChannels(DEFAULT_NOTIFY_CHANNELS);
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
    let hasErr = false;
    let normalizedCron: string | null = null;
    if (kind === "cron") {
      const check = validateCronExpr(cronExpr);
      if (!check.ok) {
        setRemCronError(check.error);
        hasErr = true;
      } else {
        normalizedCron = check.value;
        setRemCronError(null);
      }
    } else {
      setRemCronError(null);
    }
    if (remChannels.length === 0) {
      setRemChannelsError(EMPTY_CHANNEL_ERROR);
      hasErr = true;
    } else {
      setRemChannelsError(null);
    }
    if (hasErr) return;
    setRemFormError(null);
    const iso = `${triggerLocal}:00+08:00`;
    try {
      await onCreateReminder({
        title: title.trim(),
        detail: detail.trim(),
        trigger_at: iso,
        kind,
        cron_expr: normalizedCron,
        space_id: spaceId || null,
        channels: sortKnownChannels(remChannels),
      });
      setTitle("");
      setDetail("");
      setCronExpr("0 9 * * *");
      setRemChannels(DEFAULT_NOTIFY_CHANNELS);
      setRemCronError(null);
      setRemChannelsError(null);
      setRemFormError(null);
      setShowNewRem(false);
    } catch (err) {
      setRemFormError(err instanceof Error ? err.message : "创建提醒失败");
    }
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
      setRemCronError(null);
      setRemChannelsError(null);
      setRemFormError(null);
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
      <NotifyChannelCheckboxes
        selected={remChannels}
        onToggle={toggleRemChannel}
        error={remChannelsError}
      />
      {remFormError && (
        <div role="alert" className="text-[12.5px] text-danger">
          {remFormError}
        </div>
      )}
      <div className="flex justify-end gap-2">
        <button
          type="button"
          onClick={() => {
            setShowNewRem(false);
            setRemCronError(null);
            setRemChannelsError(null);
            setRemFormError(null);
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
      <NotifyChannelCheckboxes
        selected={jobChannels}
        onToggle={toggleJobChannel}
        error={jobErrors.notify_channels}
      />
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
            {hasLogBadge && (
              <span
                className={`dot ${runningTasks.length > 0 ? "is-live" : "is-warn-live"}`}
              />
            )}
            后台记录
            {hasLogBadge && <span className="num text-[11px] opacity-75">{logBadgeCount}</span>}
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
                  {visibleApprovals.map((apr) => (
                    <ApprovalActionCard
                      key={apr.id}
                      variant="detail"
                      approvalId={apr.id}
                      actionType={apr.action_type}
                      title={apr.risk_reason}
                      createdAt={apr.created_at}
                      spaceId={apr.space_id}
                      approval={apr}
                      busyAction={busyDecisions[apr.id]}
                      localOutcome={resolvedMap[apr.id]}
                      errorMessage={approvalErrors[apr.id]}
                      onResolve={resolve}
                    />
                  ))}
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
                    const remChannelLabels = getChannelLabels(rem.channels);
                    const meta = [
                      formatWhen(rem.trigger_at),
                      rem.kind === "cron" ? describeCron(rem.cron_expr) : "",
                      rem.space_id ? spaceNameMap[rem.space_id] || "" : "",
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <div key={rem.id} className="list-row !items-start">
                        <div className="min-w-0 flex-1">
                          <div className="text-[14px] font-medium text-ink truncate" title={rem.detail || rem.title}>
                            {rem.title}
                          </div>
                          <div className="text-[12px] text-subtle truncate">
                            {meta}
                            {rem.last_error ? ` · ${rem.last_error}` : ""}
                          </div>
                          {remChannelLabels.length > 0 && (
                            <div className="mt-1 flex flex-wrap items-center gap-1" aria-label="通知渠道">
                              {remChannelLabels.map((label) => (
                                <span key={label} className="chip !h-[19px] !px-2 !text-[11.5px]">
                                  {label}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0 pt-0.5">
                          <StatusDot cls={st.cls} label={st.label} />
                          <div data-reveal className="flex items-center gap-0.5 shrink-0">
                            {rem.status === "pending" && (
                              <ConfirmButton label="取消" onConfirm={() => onCancelReminder(rem.id)} />
                            )}
                            <ConfirmButton label="删除" onConfirm={() => onDeleteReminder(rem.id)} />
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
                    const channelLabels = getChannelLabels(job.notify_channels);
                    const isEditingChannels = editingChannelsJobId === job.id;
                    return (
                      <div key={job.id} className="list-row !flex-col !items-stretch !gap-1.5">
                        <div className="flex flex-wrap sm:flex-nowrap items-start justify-between gap-x-2 gap-y-1.5 min-w-0">
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                              <span className="text-[14px] font-medium text-ink truncate max-w-full">
                                {job.name}
                              </span>
                              {job.notify_on_change_only && <span className="chip">仅变化时通知</span>}
                            </div>
                            <div className="text-[12px] text-subtle truncate mt-0.5" title={job.prompt}>
                              {meta}
                            </div>
                          </div>
                          <div className="flex items-center gap-1.5 sm:gap-2 shrink-0 pt-0.5">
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
                                    if (editingChannelsJobId === job.id) {
                                      setEditingChannelsJobId(null);
                                      setEditingJobChannelsError(null);
                                    }
                                    await onRefresh();
                                  } finally {
                                    setJobBusyId(null);
                                  }
                                }}
                              />
                            </div>
                          </div>
                        </div>

                        <div className="min-w-0">
                          {isEditingChannels ? (
                            <div
                              role="group"
                              aria-label={`修改「${job.name}」的通知渠道`}
                              onKeyDown={(e) => {
                                if (e.key === "Escape") {
                                  setEditingChannelsJobId(null);
                                  setEditingJobChannelsError(null);
                                }
                              }}
                              className="anim-fade flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-[8px] bg-oat border border-line px-2.5 py-1.5 max-w-full"
                            >
                              <span className="text-[12px] text-subtle shrink-0">通知渠道</span>
                              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                                {NOTIFY_CHANNEL_OPTIONS.map((ch) => (
                                  <label
                                    key={ch.id}
                                    className="inline-flex items-center gap-1.5 text-[12.5px] text-ink cursor-pointer select-none min-h-[26px]"
                                  >
                                    <input
                                      type="checkbox"
                                      checked={editingJobChannels.includes(ch.id)}
                                      disabled={busy}
                                      onChange={() => toggleEditingJobChannel(ch.id)}
                                      aria-invalid={Boolean(editingJobChannelsError)}
                                      className="accent-ink"
                                    />
                                    <span>{ch.label}</span>
                                  </label>
                                ))}
                              </div>
                              <div className="inline-flex items-center gap-1 ml-auto shrink-0">
                                <button
                                  type="button"
                                  disabled={busy}
                                  onClick={() => {
                                    setEditingChannelsJobId(null);
                                    setEditingJobChannelsError(null);
                                  }}
                                  className="btn-ghost !h-6 !px-2 !text-[12px]"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  disabled={busy}
                                  onClick={() => void saveEditingJobChannels(job)}
                                  className="btn-small-dark !h-6 !px-2.5 !text-[12px]"
                                >
                                  保存
                                </button>
                              </div>
                              {editingJobChannelsError && (
                                <div role="alert" className="w-full text-[12px] text-danger">
                                  {editingJobChannelsError}
                                </div>
                              )}
                            </div>
                          ) : (
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => openJobChannelEditor(job)}
                              aria-expanded={false}
                              aria-label={`修改「${job.name}」的通知渠道（当前：${channelLabels.join("、") || "未设置"}）`}
                              title="点击修改通知渠道"
                              className="group inline-flex max-w-full flex-wrap items-center gap-1 rounded-[6px] border border-transparent py-0.5 px-1 -ml-1 text-left transition-colors hover:border-line hover:bg-oat"
                            >
                              <span className="text-[11.5px] text-subtle">渠道</span>
                              {channelLabels.length > 0 ? (
                                channelLabels.map((label) => (
                                  <span
                                    key={label}
                                    className="chip !h-[19px] !px-2 !text-[11.5px] group-hover:text-ink"
                                  >
                                    {label}
                                  </span>
                                ))
                              ) : (
                                <span className="text-[12px] text-subtle">未设置</span>
                              )}
                              <Pencil
                                className="w-3 h-3 text-faint group-hover:text-muted transition-colors shrink-0 ml-0.5"
                                aria-hidden="true"
                              />
                            </button>
                          )}
                        </div>

                        {hasResult && (
                          <details className="text-[12px] text-muted">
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
                  const chainIds = new Set(getTaskChainIds(t));
                  const taskApprovals = allApprovals.filter(
                    (a) =>
                      chainIds.has(a.task_id) &&
                      (a.status === "pending" || Boolean(resolvedMap[a.id]))
                  );
                  const pendingTaskApprovals = taskApprovals.filter((a) => a.status === "pending");
                  const effectiveStatus =
                    t.status === "waiting_approval" && pendingTaskApprovals.length === 0
                      ? "succeeded"
                      : t.status;
                  const st = TASK_STATUS[effectiveStatus] || {
                    label: effectiveStatus,
                    cls: "",
                    textCls: "text-subtle",
                  };
                  const firstLine = (t.title || "").split("\n")[0].trim() || "（无标题）";
                  const isLive =
                    effectiveStatus === "running" || effectiveStatus === "waiting_approval";
                  const elapsed = isLive
                    ? elapsedSecondsBetween(t.created_at, null, nowMs)
                    : elapsedSecondsBetween(t.created_at, t.finished_at, nowMs);
                  const resumedList = t.resumed_tasks || [];
                  const totalStepsCount =
                    t.steps.length + resumedList.reduce((acc, r) => acc + r.steps.length, 0);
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
                        {resumedList.length > 0 && (
                          <span className="chip shrink-0">含 {resumedList.length} 次续跑</span>
                        )}
                        {t.kind === "scheduled_job" && <span className="chip">定时</span>}
                        <span className={`text-[12px] font-medium shrink-0 ${st.textCls}`}>
                          {st.label}
                        </span>
                        {isLive && elapsed !== null ? (
                          <span className="num text-[12px] text-muted shrink-0">
                            {effectiveStatus === "waiting_approval" ? "等待" : "已运行"}{" "}
                            {formatElapsedSec(elapsed)}
                          </span>
                        ) : (
                          <span className="text-[12px] text-subtle shrink-0">
                            {t.finished_at && elapsed !== null
                              ? `${formatElapsedSec(elapsed)} · ${formatAgo(t.latest_activity_at || t.created_at)}`
                              : formatAgo(t.latest_activity_at || t.created_at)}
                          </span>
                        )}
                        {expanded ? (
                          <ChevronDown className="w-4 h-4 text-muted shrink-0" />
                        ) : (
                          <ChevronRight className="w-4 h-4 text-muted shrink-0" />
                        )}
                      </button>
                      {expanded && (
                        <div className="anim-fade pb-3 pl-5 space-y-2.5">
                          {taskApprovals.length > 0 && (
                            <div className="space-y-2">
                              {taskApprovals.map((apr) => (
                                <ApprovalActionCard
                                  key={apr.id}
                                  variant="task"
                                  approvalId={apr.id}
                                  actionType={apr.action_type}
                                  title={apr.risk_reason}
                                  createdAt={apr.created_at}
                                  spaceId={apr.space_id}
                                  approval={apr}
                                  busyAction={busyDecisions[apr.id]}
                                  localOutcome={resolvedMap[apr.id]}
                                  errorMessage={approvalErrors[apr.id]}
                                  onResolve={resolve}
                                />
                              ))}
                            </div>
                          )}

                          <div className="space-y-1.5">
                            <div className="text-[12px] text-subtle flex flex-wrap items-center gap-x-1.5">
                              <span className={`font-medium ${st.textCls}`}>{st.label}</span>
                              {isLive && elapsed !== null && (
                                <span className="num">· 已运行 {formatElapsedSec(elapsed)}</span>
                              )}
                              <span>· 共 {totalStepsCount} 步</span>
                              {resumedList.length > 0 && (
                                <span>· 含 {resumedList.length} 次审批后续跑</span>
                              )}
                              {t.token_total > 0 && (
                                <span>· 消耗 {formatTokens(t.token_total)} Token</span>
                              )}
                            </div>
                            {t.error_text && (
                              <div className="text-[13px] text-ink bg-oat border border-line px-3 py-1.5 rounded-[8px]">
                                {t.error_text}
                              </div>
                            )}
                            {renderStepRows(t.steps, t.id)}
                          </div>

                          {resumedList.length > 0 && (
                            <div className="space-y-1.5 border-l border-line pl-3 pt-0.5">
                              {resumedList.map((rt) => {
                                const rSt = TASK_STATUS[rt.status] || {
                                  label: rt.status,
                                  cls: "",
                                  textCls: "text-subtle",
                                };
                                const rIsLive =
                                  rt.status === "running" || rt.status === "waiting_approval";
                                const rElapsed = rIsLive
                                  ? elapsedSecondsBetween(rt.created_at, null, nowMs)
                                  : elapsedSecondsBetween(rt.created_at, rt.finished_at, nowMs);
                                return (
                                  <details
                                    key={rt.id}
                                    open={rIsLive || rt.status === "failed"}
                                    className="text-[12px]"
                                  >
                                    <summary className="cursor-pointer select-none flex flex-wrap items-center gap-2 py-0.5 text-muted hover:text-ink">
                                      <span className={`dot ${rSt.cls}`} />
                                      <span className="font-medium text-ink">
                                        审批后续跑 #{rt.resume_index}
                                      </span>
                                      <span className={rSt.textCls}>{rSt.label}</span>
                                      <span className="text-subtle">· {rt.steps.length} 步</span>
                                      {rElapsed !== null && (
                                        <span className="num text-subtle">
                                          · {formatElapsedSec(rElapsed)}
                                        </span>
                                      )}
                                      {rt.token_total > 0 && (
                                        <span className="num text-subtle">
                                          · {formatTokens(rt.token_total)} Token
                                        </span>
                                      )}
                                    </summary>
                                    <div className="mt-1.5 pl-3 space-y-1.5">
                                      {rt.error_text && (
                                        <div className="text-[12px] text-ink bg-oat border border-line px-2.5 py-1 rounded-[6px]">
                                          {rt.error_text}
                                        </div>
                                      )}
                                      {renderStepRows(rt.steps, rt.id)}
                                    </div>
                                  </details>
                                );
                              })}
                            </div>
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
