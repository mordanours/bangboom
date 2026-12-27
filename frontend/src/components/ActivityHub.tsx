import { FormEvent, useState } from "react";
import { ChevronDown, ChevronRight, Pause, Play, Plus, Shield, Trash2, X } from "lucide-react";
import { api } from "../lib/api";
import type { ActivityResponse, ApprovalItem, SpaceItem } from "../lib/types";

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
      <div className="rounded-[8px] bg-[#262624] border border-[#3d3d3a] px-3.5 py-2.5 space-y-2 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {provider && (
            <span className="font-mono text-[10.5px] uppercase px-1.5 py-0.5 rounded-[4px] bg-[#faf9f5] text-[#141413]">
              {provider}
            </span>
          )}
          {label && <span className="font-semibold text-[#faf9f5]">{label}</span>}
          {action && (
            <span className="font-mono text-[11px] px-1.5 py-0.5 rounded-[4px] bg-[#30302e] border border-[#3d3d3a] text-[#e8e6dc]">
              {action}
            </span>
          )}
        </div>
        {paramsJson && paramsJson !== "{}" && (
          <pre className="m-0 font-mono text-[11.5px] leading-[1.5] text-[#e8e6dc] max-h-[140px] overflow-auto whitespace-pre-wrap break-all">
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
      <div className="rounded-[8px] bg-[#262624] border border-[#3d3d3a] px-3.5 py-2.5 space-y-1.5 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {action && (
            <span className="font-mono text-[10.5px] uppercase px-1.5 py-0.5 rounded-[4px] bg-[#faf9f5] text-[#141413]">
              {action}
            </span>
          )}
          {(targetLabel || ref) && (
            <span className="text-[#faf9f5]">
              {targetLabel || "目标元素"}
              {ref && (
                <span className="font-mono text-[11px] text-[#b0aea5] ml-1.5">[{ref}]</span>
              )}
            </span>
          )}
          {direction && (
            <span className="font-mono text-[11px] text-[#b0aea5]">DIR: {direction}</span>
          )}
        </div>
        {url && (
          <div className="font-mono text-[11.5px] text-[#b0aea5] break-all">
            URL: {sanitizeUrlForPreview(url)}
          </div>
        )}
        {hasValue && (
          <div className="font-mono text-[11.5px] text-[#e8e6dc] break-all">
            VALUE: {displayValue}
          </div>
        )}
      </div>
    );
  }

  return null;
}

interface Props {
  activity: ActivityResponse | null;
  spaces: SpaceItem[];
  onRefresh: () => Promise<void>;
  onResolveApproval: (id: string, decision: "approve" | "reject") => Promise<void>;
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
  const [showNewRem, setShowNewRem] = useState(false);
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");
  const [triggerLocal, setTriggerLocal] = useState(defaultNextHourLocal);
  const [kind, setKind] = useState<"once" | "cron">("once");
  const [cronExpr, setCronExpr] = useState("0 9 * * *");
  const [spaceId, setSpaceId] = useState("");
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const [showNewJob, setShowNewJob] = useState(false);
  const [jobName, setJobName] = useState("");
  const [jobPrompt, setJobPrompt] = useState("");
  const [jobCron, setJobCron] = useState("0 8 * * *");
  const [jobSpaceId, setJobSpaceId] = useState("");
  const [jobChangeOnly, setJobChangeOnly] = useState(true);
  const [jobMaxTokens, setJobMaxTokens] = useState(20000);
  const [jobBusyId, setJobBusyId] = useState<string | null>(null);
  const [jobFeedback, setJobFeedback] = useState<string | null>(null);

  const pendingApprovals = (activity?.approvals || []).filter((a) => a.status === "pending");
  const tasks = activity?.tasks || [];
  const reminders = activity?.reminders || [];
  const scheduledJobs = activity?.scheduled_jobs || [];

  const submitJob = async (e: FormEvent) => {
    e.preventDefault();
    if (!jobName.trim() || !jobPrompt.trim() || !jobCron.trim()) return;
    setJobFeedback(null);
    setJobBusyId("create");
    try {
      await api.createJob({
        name: jobName.trim(),
        prompt: jobPrompt.trim(),
        cron_expr: jobCron.trim(),
        space_id: jobSpaceId || null,
        notify_on_change_only: jobChangeOnly,
        max_tokens_per_run: jobMaxTokens,
      });
      setJobName("");
      setJobPrompt("");
      setShowNewJob(false);
      await onRefresh();
    } catch (err) {
      setJobFeedback(err instanceof Error ? err.message : "创建 24h 值守任务失败");
    } finally {
      setJobBusyId(null);
    }
  };

  const submitReminder = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim() || !triggerLocal) return;
    const iso = `${triggerLocal}:00+08:00`;
    await onCreateReminder({
      title: title.trim(),
      detail: detail.trim(),
      trigger_at: iso,
      kind,
      cron_expr: kind === "cron" ? cronExpr.trim() : null,
      space_id: spaceId || null,
    });
    setTitle("");
    setDetail("");
    setShowNewRem(false);
  };

  const spaceNameMap = Object.fromEntries(spaces.map((s) => [s.id, s.name]));

  return (
    <div className="h-full overflow-y-auto bg-[#faf9f5] px-5 sm:px-8 py-6">
      <div className="max-w-[820px] mx-auto space-y-8">
        {/* Header */}
        <div className="pb-4 border-b border-[#dedcd1] flex flex-wrap items-end justify-between gap-3">
          <div>
            <div className="font-mono-label text-[11px] text-[#87867f]">
              ACTIVITY · SENTINEL · REMINDERS
            </div>
            <h2 className="text-[24px] font-bold text-[#141413] mt-1">活动与提醒中心</h2>
          </div>
          <button
            type="button"
            onClick={() => setShowNewRem((v) => !v)}
            className="btn-primary"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>新建提醒</span>
          </button>
        </div>

        {/* New Reminder Form (Oat Card) */}
        {showNewRem && (
          <form
            onSubmit={submitReminder}
            className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-6 space-y-3"
          >
            <div className="font-mono-label text-[11px] text-[#5e5d59]">
              NEW REMINDER · ASIA/SHANGHAI
            </div>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="提醒标题，如：复盘世界模型调研报告"
              className="w-full h-[38px] px-3.5 text-[14px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
            />
            <input
              value={detail}
              onChange={(e) => setDetail(e.target.value)}
              placeholder="补充说明（可选）"
              className="w-full h-[38px] px-3.5 text-[14px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
            />
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <input
                type="datetime-local"
                value={triggerLocal}
                onChange={(e) => setTriggerLocal(e.target.value)}
                className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
              />
              <select
                value={kind}
                onChange={(e) => setKind(e.target.value as "once" | "cron")}
                className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
              >
                <option value="once">单次提醒</option>
                <option value="cron">周期 Cron</option>
              </select>
              <select
                value={spaceId}
                onChange={(e) => setSpaceId(e.target.value)}
                className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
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
              <input
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                placeholder="5 位 Cron 表达式，如 0 9 * * *"
                className="w-full h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
              />
            )}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setShowNewRem(false)} className="btn-small">
                取消
              </button>
              <button type="submit" className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]">
                保存提醒
              </button>
            </div>
          </form>
        )}

        {/* Near-black High-Contrast Mini Sentinel L2 Pending Approvals */}
        {pendingApprovals.length > 0 && (
          <section className="rounded-[12px] bg-[#141413] text-[#faf9f5] p-6 space-y-4">
            <div className="flex items-center justify-between border-b border-[#3d3d3a] pb-3">
              <span className="inline-flex items-center gap-2 font-mono-label text-[11px] text-[#b0aea5]">
                <Shield className="w-3.5 h-3.5 text-[#faf9f5]" />
                {String(pendingApprovals.length).padStart(2, "0")} PENDING SENTINEL L2 APPROVALS
              </span>
            </div>
            <div className="divide-y divide-[#3d3d3a]">
              {pendingApprovals.map((apr) => {
                const actionLabel = APPROVAL_ACTION_LABEL[apr.action_type] || apr.action_type;
                return (
                  <div key={apr.id} className="py-3.5 first:pt-0 last:pb-0 space-y-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[10.5px] px-2 py-0.5 rounded-[4px] bg-[#30302e] border border-[#3d3d3a] text-[#faf9f5]">
                        {actionLabel}
                      </span>
                      <span className="font-mono-label text-[10.5px] text-[#87867f]">
                        {apr.action_type} · {apr.created_at}
                      </span>
                    </div>
                    <div className="text-[15px] font-semibold text-[#faf9f5]">{apr.risk_reason}</div>
                    {formatApprovalPayload(apr)}
                    <div className="flex justify-end gap-2 pt-1">
                      <button
                        type="button"
                        disabled={busyId === apr.id}
                        onClick={async () => {
                          setBusyId(apr.id);
                          try {
                            await onResolveApproval(apr.id, "reject");
                          } finally {
                            setBusyId(null);
                          }
                        }}
                        className="btn-small-dark"
                      >
                        拒绝拦截
                      </button>
                      <button
                        type="button"
                        disabled={busyId === apr.id}
                        onClick={async () => {
                          setBusyId(apr.id);
                          try {
                            await onResolveApproval(apr.id, "approve");
                          } finally {
                            setBusyId(null);
                          }
                        }}
                        className="btn-light"
                      >
                        批准执行
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        )}

        {/* 24h Autonomous Scheduled Jobs (Phase C1) */}
        <section className="space-y-4">
          <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between gap-2">
            <div className="font-mono-label text-[12px] text-[#141413]">
              {String(scheduledJobs.length).padStart(2, "0")}{" "}
              <span className="text-[#87867f]">24H AUTONOMOUS JOBS</span>
            </div>
            <button
              type="button"
              onClick={() => {
                setShowNewJob((v) => !v);
                setJobFeedback(null);
              }}
              className="btn-small"
            >
              <Plus className="w-3 h-3" />
              <span>新建值守</span>
            </button>
          </div>

          {jobFeedback && (
            <div className="text-[12.5px] text-[#141413] bg-[#f5f4ed] border border-[#dedcd1] rounded-[8px] px-3.5 py-2">
              {jobFeedback}
            </div>
          )}

          {showNewJob && (
            <form
              onSubmit={submitJob}
              className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-5 space-y-3"
            >
              <div className="font-mono-label text-[11px] text-[#5e5d59]">
                NEW AUTONOMOUS JOB · ASIA/SHANGHAI · PER-RUN BUDGET GUARDED
              </div>
              <input
                value={jobName}
                onChange={(e) => setJobName(e.target.value)}
                placeholder="值守名称，如：AI 论文与 GitHub 每日早报"
                className="w-full h-[38px] px-3.5 text-[14px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
              />
              <textarea
                rows={3}
                value={jobPrompt}
                onChange={(e) => setJobPrompt(e.target.value)}
                placeholder="每次触发时让管家自主执行什么（如：联网查过去 24h 世界模型重要进展并结合我的 GitHub 通知生成 5 条摘要落盘）"
                className="w-full px-3.5 py-2.5 text-[13.5px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] resize-y"
              />
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                <input
                  value={jobCron}
                  onChange={(e) => setJobCron(e.target.value)}
                  placeholder="Cron，如 0 8 * * *"
                  className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <select
                  value={jobSpaceId}
                  onChange={(e) => setJobSpaceId(e.target.value)}
                  className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                >
                  <option value="">汇报至：主对话</option>
                  {spaces.map((s) => (
                    <option key={s.id} value={s.id}>
                      空间：{s.name}
                    </option>
                  ))}
                </select>
                <input
                  type="number"
                  min={2000}
                  max={100000}
                  step={1000}
                  value={jobMaxTokens}
                  onChange={(e) => setJobMaxTokens(Number(e.target.value) || 20000)}
                  title="单次最大 Token 预算"
                  className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  {[
                    { label: "每日早 8 点", expr: "0 8 * * *" },
                    { label: "每 6 小时", expr: "0 */6 * * *" },
                    { label: "周一早 9 点", expr: "0 9 * * 1" },
                  ].map((preset) => (
                    <button
                      key={preset.expr}
                      type="button"
                      onClick={() => setJobCron(preset.expr)}
                      className="font-mono text-[11px] px-2 py-0.5 rounded-[6px] bg-[#faf9f5] border border-[#dedcd1] text-[#5e5d59] hover:text-[#141413]"
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
                <label className="inline-flex items-center gap-2 text-[12.5px] text-[#5e5d59] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={jobChangeOnly}
                    onChange={(e) => setJobChangeOnly(e.target.checked)}
                    className="accent-[#141413]"
                  />
                  <span>仅结果有变化时推送通知</span>
                </label>
              </div>
              <div className="flex justify-end gap-2 pt-1">
                <button type="button" onClick={() => setShowNewJob(false)} className="btn-small">
                  取消
                </button>
                <button
                  type="submit"
                  disabled={jobBusyId === "create"}
                  className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]"
                >
                  保存值守
                </button>
              </div>
            </form>
          )}

          {scheduledJobs.length === 0 ? (
            <div className="py-4 font-serif-editorial text-[15px] text-[#5e5d59]">
              暂无 24 小时自主值守任务。可在主对话直接说“每天早上 8 点帮我查一次最新 AI 论文并推飞书”。
            </div>
          ) : (
            <div>
              {scheduledJobs.map((job) => (
                <div
                  key={job.id}
                  className="py-4 border-b border-[#dedcd1] flex items-start justify-between gap-4"
                >
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      {job.enabled ? (
                        <span className="badge-new">ACTIVE</span>
                      ) : (
                        <span className="font-mono-label text-[10px] px-1.5 py-0.5 rounded-[4px] bg-[#e8e6dc] text-[#5e5d59]">
                          PAUSED
                        </span>
                      )}
                      <span className="code-chip">{job.cron_expr}</span>
                      {job.notify_on_change_only && (
                        <span className="font-mono-label text-[10px] px-1.5 py-0.5 rounded-[4px] bg-[#f5f4ed] border border-[#dedcd1] text-[#5e5d59]">
                          CHANGE-ONLY
                        </span>
                      )}
                      {job.last_status && (
                        <span className="font-mono-label text-[10px] text-[#87867f]">
                          LAST: {job.last_status.toUpperCase()}
                        </span>
                      )}
                      {job.space_id && spaceNameMap[job.space_id] && (
                        <span className="text-[12px] text-[#5e5d59]">
                          · {spaceNameMap[job.space_id]}
                        </span>
                      )}
                    </div>
                    <div className="text-[16px] font-bold text-[#141413]">{job.name}</div>
                    <div className="font-serif-editorial text-[13.5px] text-[#5e5d59] line-clamp-2">
                      {job.prompt}
                    </div>
                    <div className="font-mono-label text-[11px] text-[#87867f]">
                      NEXT: {job.next_run_at} · CAP: {job.max_tokens_per_run.toLocaleString()} TOK · RUNS: {job.run_count}
                      {job.last_tokens > 0 ? ` · LAST TOK: ${job.last_tokens.toLocaleString()}` : ""}
                    </div>
                    {job.last_summary && (
                      <div className="text-[12.5px] text-[#5e5d59] bg-[#f5f4ed] border border-[#dedcd1] rounded-[8px] px-3 py-1.5 line-clamp-2">
                        {job.last_summary}
                      </div>
                    )}
                    {job.last_error && (
                      <div className="text-[12px] text-[#5e5d59]">上次异常：{job.last_error}</div>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      disabled={jobBusyId === job.id}
                      onClick={async () => {
                        setJobBusyId(job.id);
                        setJobFeedback(null);
                        try {
                          const res = await api.runJobNow(job.id);
                          const st = String((res.run as Record<string, unknown>)?.status || "done");
                          setJobFeedback(`「${job.name}」试跑完成（状态：${st}）`);
                          await onRefresh();
                        } catch (err) {
                          setJobFeedback(err instanceof Error ? err.message : "试跑失败");
                        } finally {
                          setJobBusyId(null);
                        }
                      }}
                      title="立即试跑一次"
                      className="btn-icon"
                    >
                      <Play className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      disabled={jobBusyId === job.id}
                      onClick={async () => {
                        setJobBusyId(job.id);
                        try {
                          await api.updateJob(job.id, { enabled: !job.enabled });
                          await onRefresh();
                        } finally {
                          setJobBusyId(null);
                        }
                      }}
                      title={job.enabled ? "暂停值守" : "恢复启用"}
                      className="btn-icon"
                    >
                      <Pause className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      disabled={jobBusyId === job.id}
                      onClick={async () => {
                        setJobBusyId(job.id);
                        try {
                          await api.deleteJob(job.id);
                          await onRefresh();
                        } finally {
                          setJobBusyId(null);
                        }
                      }}
                      title="删除值守"
                      className="btn-icon"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Hairline-Ruled Reminders List (release-row rhythm) */}
        <section>
          <div className="pb-2.5 border-b border-[#dedcd1] font-mono-label text-[12px] text-[#141413]">
            {String(reminders.length).padStart(2, "0")}{" "}
            <span className="text-[#87867f]">REMINDERS</span>
          </div>

          {reminders.length === 0 ? (
            <div className="py-6 font-serif-editorial text-[15px] text-[#5e5d59]">
              暂无提醒事项。可以在主对话里直接说“提醒我明晚 8 点复盘”。
            </div>
          ) : (
            <div>
              {reminders.map((rem) => (
                <div
                  key={rem.id}
                  className="py-4 border-b border-[#dedcd1] flex items-start justify-between gap-4"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {rem.status === "pending" ? (
                        <span className="badge-new">PENDING</span>
                      ) : (
                        <span className="font-mono-label text-[10px] px-1.5 py-0.5 rounded-[4px] bg-[#e8e6dc] text-[#5e5d59]">
                          {rem.status}
                        </span>
                      )}
                      {rem.kind === "cron" && rem.cron_expr && (
                        <span className="code-chip">{rem.cron_expr}</span>
                      )}
                      {rem.space_id && spaceNameMap[rem.space_id] && (
                        <span className="text-[12px] text-[#5e5d59]">
                          · {spaceNameMap[rem.space_id]}
                        </span>
                      )}
                    </div>
                    <div className="text-[16px] font-bold text-[#141413]">{rem.title}</div>
                    {rem.detail && (
                      <div className="font-serif-editorial text-[14px] text-[#5e5d59]">
                        {rem.detail}
                      </div>
                    )}
                    <div className="font-mono-label text-[11px] text-[#87867f]">
                      TRIGGER: {rem.trigger_at}
                    </div>
                    {rem.last_error && (
                      <div className="text-[12px] text-[#5e5d59]">说明：{rem.last_error}</div>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    {rem.status === "pending" && (
                      <button
                        type="button"
                        onClick={() => onCancelReminder(rem.id)}
                        title="取消提醒"
                        className="btn-icon"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onDeleteReminder(rem.id)}
                      title="删除"
                      className="btn-icon"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Hairline-Ruled Background Tasks (faq-row accordion rhythm) */}
        <section>
          <div className="pb-2.5 border-b border-[#dedcd1] font-mono-label text-[12px] text-[#141413]">
            {String(tasks.length).padStart(2, "0")}{" "}
            <span className="text-[#87867f]">BACKGROUND TASKS</span>
          </div>

          {tasks.length === 0 ? (
            <div className="py-6 text-[14px] text-[#87867f]">暂无后台任务记录</div>
          ) : (
            <div>
              {tasks.map((t) => {
                const expanded = expandedTaskId === t.id;
                return (
                  <div key={t.id} className="border-b border-[#c2c0b6]">
                    <button
                      type="button"
                      onClick={() => setExpandedTaskId(expanded ? null : t.id)}
                      className="w-full text-left py-3.5 flex items-center justify-between gap-3"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="text-[14px] font-semibold text-[#141413] truncate">
                          {t.title}
                        </div>
                        <div className="font-mono-label text-[11px] text-[#87867f] mt-0.5">
                          {t.status} · {t.steps.length} STEPS · {t.token_total} TOKENS ·{" "}
                          {t.created_at.slice(5, 16).replace("T", " ")}
                        </div>
                      </div>
                      {expanded ? (
                        <ChevronDown className="w-4 h-4 text-[#5e5d59] shrink-0" />
                      ) : (
                        <ChevronRight className="w-4 h-4 text-[#5e5d59] shrink-0" />
                      )}
                    </button>
                    {expanded && (
                      <div className="pb-4 space-y-1.5 pl-3 border-l border-[#dedcd1] mb-2">
                        {t.error_text && (
                          <div className="text-[13px] text-[#141413] bg-[#e8e6dc] px-3 py-1.5 rounded-[4px]">
                            {t.error_text}
                          </div>
                        )}
                        {t.steps.length === 0 ? (
                          <div className="text-[12px] text-[#87867f]">无工具调用</div>
                        ) : (
                          t.steps.map((s) => (
                            <div key={s.step} className="text-[12px] flex items-start gap-2.5">
                              <span className="font-mono-label text-[11px] text-[#87867f]">
                                {String(s.step).padStart(2, "0")}
                              </span>
                              <span className="code-chip">{s.tool}</span>
                              <span className="text-[#5e5d59] flex-1 truncate">
                                {s.summary || s.status}
                              </span>
                            </div>
                          ))
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
