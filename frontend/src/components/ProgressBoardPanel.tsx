import { useEffect, useState } from "react";
import {
  Archive,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  Copy,
  ListChecks,
  Loader2,
  SkipForward,
  Trash2,
  X,
} from "lucide-react";
import {
  elapsedSecondsBetween,
  formatAgo,
  formatDuration,
  formatElapsedSec,
} from "../lib/format";
import type { ProgressSnapshot, ProgressStepStatus } from "../lib/types";
import { SegmentedControl } from "./SegmentedControl";

interface Props {
  progress: ProgressSnapshot | null;
  onArchiveActive: () => Promise<void>;
  onToggleLesson: (id: string) => Promise<void>;
  onDeleteLesson: (id: string) => Promise<void>;
  onClearResolved: () => Promise<void>;
}

const RUNTIME_STATUS: Record<string, { label: string; dot: string; textCls: string }> = {
  running: { label: "运行中", dot: "is-live", textCls: "text-ok" },
  waiting_approval: { label: "待审批", dot: "is-warn-live", textCls: "text-warn" },
  succeeded: { label: "已完成", dot: "is-ok", textCls: "text-ok" },
  failed: { label: "失败", dot: "is-danger", textCls: "text-danger" },
  cancelled: { label: "已取消", dot: "", textCls: "text-subtle" },
};

function StepMark({ status }: { status: ProgressStepStatus }) {
  if (status === "done") {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-ink text-canvas">
        <Check className="h-2.5 w-2.5" />
      </span>
    );
  }
  if (status === "in_progress") {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-ink bg-oat-strong text-ink">
        <Loader2 className="h-2.5 w-2.5 animate-spin" />
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-danger text-canvas">
        <X className="h-2.5 w-2.5" />
      </span>
    );
  }
  if (status === "skipped") {
    return (
      <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border border-line bg-oat text-subtle">
        <SkipForward className="h-2.5 w-2.5" />
      </span>
    );
  }
  return (
    <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center text-faint">
      <Circle className="h-3.5 w-3.5" />
    </span>
  );
}

export function ProgressBoardPanel({
  progress,
  onArchiveActive,
  onToggleLesson,
  onDeleteLesson,
  onClearResolved,
}: Props) {
  const [tab, setTab] = useState<"active" | "lessons" | "history">("active");
  const [showResolved, setShowResolved] = useState(false);
  const [copied, setCopied] = useState(false);
  const [expandedHistId, setExpandedHistId] = useState<string | null>(null);

  const active = progress?.active_task || null;
  const runtimeTasks = progress?.runtime_tasks || [];
  const latestRuntime = runtimeTasks[0] || null;
  const isLatestRuntimeLive =
    latestRuntime?.status === "running" || latestRuntime?.status === "waiting_approval";
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!isLatestRuntimeLive) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [isLatestRuntimeLive]);
  const metrics = progress?.metrics || {
    total: 0,
    done: 0,
    failed: 0,
    skipped: 0,
    in_progress: 0,
    pending: 0,
    completed: 0,
    percent: 0,
    elapsed_sec: 0,
  };
  const lessons = progress?.lessons || [];
  const unresolvedCount = progress?.lesson_stats?.unresolved || 0;
  const visibleLessons = showResolved ? lessons : lessons.filter((l) => !l.resolved);
  const history = progress?.history || [];

  const copyLessonsMarkdown = async () => {
    const target = lessons.filter((l) => !l.resolved);
    const md =
      target.length === 0
        ? "暂无待沉淀的经验记录。"
        : target
            .map(
              (l, idx) =>
                `${idx + 1}. **[${l.scope === "global" ? "全局" : "项目"}]** ${l.rule}（起因：${l.mistake}）`
            )
            .join("\n");
    try {
      await navigator.clipboard.writeText(md);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-canvas">
      {/* Segmented sub-tabs */}
      <div className="flex shrink-0 items-center border-b border-line px-4 py-2.5">
        <SegmentedControl role="tablist" aria-label="进度视图">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "active"}
            onClick={() => setTab("active")}
          >
            <span>计划</span>
            {metrics.total > 0 && <span className="num text-[11px] opacity-75">{metrics.percent}%</span>}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "lessons"}
            onClick={() => setTab("lessons")}
          >
            <span>经验</span>
            {unresolvedCount > 0 && <span className="num text-[11px] opacity-75">{unresolvedCount}</span>}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "history"}
            onClick={() => setTab("history")}
          >
            历史
          </button>
        </SegmentedControl>
      </div>

      {/* Body */}
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-4 py-4">
        {tab === "active" && (
          <>
            {!active ? (
              <div className="empty">
                <div className="icon">
                  <ListChecks className="h-4 w-4" />
                </div>
                <div className="title">暂无进行中的计划</div>
              </div>
            ) : (
              <div className="space-y-4">
                <div className="space-y-3 rounded-[14px] border border-line bg-oat p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h4 className="text-[15px] font-semibold text-ink">{active.title}</h4>
                      {active.goal && <p className="mt-0.5 text-[12.5px] text-muted">{active.goal}</p>}
                    </div>
                    <button
                      type="button"
                      onClick={() => void onArchiveActive()}
                      aria-label="归档当前计划"
                      title="归档当前计划"
                      className="btn-icon"
                    >
                      <Archive className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between text-[12px] text-subtle">
                      <span className="num">
                        {metrics.completed}/{metrics.total} · {metrics.percent}%
                      </span>
                      <span className="num">{formatDuration(metrics.elapsed_sec)}</span>
                    </div>
                    <div className="h-[2px] overflow-hidden rounded-full bg-oat-strong">
                      <div
                        className="h-full bg-ink transition-all duration-300"
                        style={{ width: `${metrics.percent}%` }}
                      />
                    </div>
                  </div>
                </div>

                <div className="border-t border-line">
                  {active.steps.map((s) => (
                    <div
                      key={s.id}
                      className={`list-row !items-start ${
                        s.status === "in_progress" ? "bg-oat/80" : ""
                      }`}
                    >
                      <StepMark status={s.status} />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="text-[13.5px] font-medium text-ink">{s.title}</div>
                        {s.summary && (
                          <div className="text-[12.5px] leading-[1.5] text-muted">{s.summary}</div>
                        )}
                        {(s.mistake || s.lesson) && (
                          <div className="mt-1 space-y-0.5 rounded-[8px] border border-line bg-oat px-2.5 py-1.5 text-[12px]">
                            {s.mistake && <div className="text-muted">踩坑：{s.mistake}</div>}
                            {s.lesson && <div className="font-medium text-ink">避坑：{s.lesson}</div>}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Live runtime steps */}
            {latestRuntime && (() => {
              const st = RUNTIME_STATUS[latestRuntime.status] || {
                label: latestRuntime.status,
                dot: "",
                textCls: "text-subtle",
              };
              const elapsed = isLatestRuntimeLive
                ? elapsedSecondsBetween(latestRuntime.created_at, null, nowMs)
                : elapsedSecondsBetween(latestRuntime.created_at, latestRuntime.finished_at, nowMs);
              return (
                <section className="space-y-2.5">
                  <div className="section-head">
                    <span className="name">当前任务</span>
                    <span className={`inline-flex items-center gap-1.5 text-[12px] ${st.textCls}`}>
                      <span className={`dot ${st.dot}`} />
                      <span>{st.label}</span>
                      {elapsed !== null && (isLatestRuntimeLive || latestRuntime.finished_at) && (
                        <span className="num text-subtle">
                          · {formatElapsedSec(elapsed)}
                        </span>
                      )}
                    </span>
                  </div>
                  <div className="truncate text-[13px] font-medium text-ink">
                    {latestRuntime.title}
                  </div>
                  {latestRuntime.steps.length === 0 ? (
                    <div className="flex items-center gap-2 py-1 text-[12.5px] text-subtle">
                      {latestRuntime.status === "running" && (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-ink" />
                      )}
                      <span>
                        {latestRuntime.status === "running" ? "正在执行..." : "无工具调用步骤"}
                      </span>
                    </div>
                  ) : (
                    <div className="border-t border-line">
                      {latestRuntime.steps.map((ts, idx) => (
                        <div
                          key={`${latestRuntime.id}_${ts.step}_${idx}`}
                          className="list-row !items-start !py-2"
                        >
                          {ts.status === "running" ? (
                            <Loader2 className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin text-ink" />
                          ) : ts.status === "error" ? (
                            <X className="mt-0.5 h-3.5 w-3.5 shrink-0 text-danger" />
                          ) : (
                            <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ok" />
                          )}
                          <div className="min-w-0 flex-1">
                            <div className="num text-[12px] text-ink">{ts.tool}</div>
                            {ts.summary && (
                              <div className="mt-0.5 truncate text-[12px] text-subtle">
                                {ts.summary}
                              </div>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              );
            })()}
          </>
        )}

        {tab === "lessons" && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <SegmentedControl>
                <button
                  type="button"
                  aria-pressed={!showResolved}
                  onClick={() => setShowResolved(false)}
                >
                  待沉淀 <span className="num text-[11px] opacity-75">{unresolvedCount}</span>
                </button>
                <button
                  type="button"
                  aria-pressed={showResolved}
                  onClick={() => setShowResolved(true)}
                >
                  全部 <span className="num text-[11px] opacity-75">{lessons.length}</span>
                </button>
              </SegmentedControl>
              <div className="flex items-center gap-1">
                <button type="button" onClick={() => void copyLessonsMarkdown()} className="btn-ghost">
                  <Copy className="h-3.5 w-3.5" />
                  <span>{copied ? "已复制" : "复制"}</span>
                </button>
                {lessons.some((l) => l.resolved) && (
                  <button
                    type="button"
                    onClick={() => void onClearResolved()}
                    className="btn-ghost"
                  >
                    清已沉淀
                  </button>
                )}
              </div>
            </div>

            {visibleLessons.length === 0 ? (
              <div className="empty">
                <div className="title">{showResolved ? "暂无经验记录" : "暂无待沉淀记录"}</div>
              </div>
            ) : (
              <div className="border-t border-line">
                {visibleLessons.map((l) => (
                  <div
                    key={l.id}
                    className={`list-row !block space-y-1.5 !py-3 ${l.resolved ? "opacity-55" : ""}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <span className="chip">{l.scope === "global" ? "全局" : "项目"}</span>
                        {l.resolved && <span className="text-[11.5px] text-subtle">已沉淀</span>}
                      </div>
                      <div data-reveal className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => void onToggleLesson(l.id)}
                          className="btn-ghost !h-[24px] !px-2 !text-[12px]"
                        >
                          {l.resolved ? "恢复" : "标已沉淀"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void onDeleteLesson(l.id)}
                          aria-label="删除记录"
                          title="删除"
                          className="btn-icon !h-[24px] !w-[24px]"
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>
                    </div>
                    <div className="text-[13.5px] font-medium text-ink">{l.rule}</div>
                    <div className="text-[12.5px] text-muted">起因：{l.mistake}</div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {tab === "history" && (
          <div>
            {history.length === 0 ? (
              <div className="empty">
                <div className="title">暂无历史计划</div>
              </div>
            ) : (
              <div className="border-t border-line">
                {history.map((plan) => {
                  const expanded = expandedHistId === plan.id;
                  return (
                    <div key={plan.id} className="border-b border-line">
                      <button
                        type="button"
                        onClick={() => setExpandedHistId(expanded ? null : plan.id)}
                        aria-expanded={expanded}
                        className="list-row is-interactive !border-b-0"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-[13.5px] font-medium text-ink">
                            {plan.title}
                          </div>
                          <div className="mt-0.5 text-[12px] text-subtle">
                            <span className="num">
                              {plan.metrics.completed}/{plan.metrics.total} ({plan.metrics.percent}%)
                            </span>{" "}
                            · {formatAgo(plan.created_at)}
                          </div>
                        </div>
                        {expanded ? (
                          <ChevronDown className="h-4 w-4 shrink-0 text-muted" />
                        ) : (
                          <ChevronRight className="h-4 w-4 shrink-0 text-muted" />
                        )}
                      </button>
                      {expanded && (
                        <div className="anim-fade mb-2.5 ml-2 space-y-1.5 border-l border-line pl-3">
                          {plan.steps.map((s) => (
                            <div key={s.id} className="text-[12.5px] text-ink">
                              <span>{s.title}</span>
                              {s.summary && <span className="text-muted"> — {s.summary}</span>}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
