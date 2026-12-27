import { useState } from "react";
import {
  Archive,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  Copy,
  Loader2,
  SkipForward,
  Trash2,
  X,
} from "lucide-react";
import type { ProgressSnapshot, ProgressStepStatus } from "../lib/types";

interface Props {
  progress: ProgressSnapshot | null;
  onArchiveActive: () => Promise<void>;
  onToggleLesson: (id: string) => Promise<void>;
  onDeleteLesson: (id: string) => Promise<void>;
  onClearResolved: () => Promise<void>;
}

function formatElapsed(sec: number): string {
  if (sec < 60) return `${sec}S`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m < 60) return `${m}M ${s}S`;
  const h = Math.floor(m / 60);
  return `${h}H ${m % 60}M`;
}

function StepMark({ status }: { status: ProgressStepStatus }) {
  if (status === "done") {
    return (
      <span className="w-5 h-5 rounded-[4px] bg-[#141413] text-[#faf9f5] flex items-center justify-center shrink-0 mt-0.5">
        <Check className="w-3 h-3" />
      </span>
    );
  }
  if (status === "in_progress") {
    return (
      <span className="w-5 h-5 rounded-[4px] bg-[#e8e6dc] border border-[#141413] text-[#141413] flex items-center justify-center shrink-0 mt-0.5">
        <Loader2 className="w-3 h-3 animate-spin" />
      </span>
    );
  }
  if (status === "failed") {
    return (
      <span className="w-5 h-5 rounded-[4px] bg-[#30302e] text-[#faf9f5] flex items-center justify-center shrink-0 mt-0.5">
        <X className="w-3 h-3" />
      </span>
    );
  }
  if (status === "skipped") {
    return (
      <span className="w-5 h-5 rounded-[4px] bg-[#f5f4ed] border border-[#dedcd1] text-[#87867f] flex items-center justify-center shrink-0 mt-0.5">
        <SkipForward className="w-3 h-3" />
      </span>
    );
  }
  return (
    <span className="w-5 h-5 rounded-[4px] bg-[#faf9f5] border border-[#dedcd1] text-[#b0aea5] flex items-center justify-center shrink-0 mt-0.5">
      <Circle className="w-2.5 h-2.5" />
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
        ? "暂无待沉淀的踩坑细则。"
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
    <div className="h-full flex flex-col min-h-0 bg-[#faf9f5]">
      {/* Nav-pill Sub-tabs */}
      <div className="shrink-0 px-5 py-3 border-b border-[#dedcd1] flex items-center gap-1.5">
        <button
          type="button"
          onClick={() => setTab("active")}
          className={tab === "active" ? "nav-pill-active" : "nav-pill"}
        >
          <span>进度</span>
          {metrics.total > 0 && (
            <span className="font-mono-label text-[10px] text-[#5e5d59]">{metrics.percent}%</span>
          )}
        </button>
        <button
          type="button"
          onClick={() => setTab("lessons")}
          className={tab === "lessons" ? "nav-pill-active" : "nav-pill"}
        >
          <span>踩坑</span>
          {unresolvedCount > 0 && (
            <span className="badge-new !h-[17px] !px-1.5 !text-[10px]">{unresolvedCount}</span>
          )}
        </button>
        <button
          type="button"
          onClick={() => setTab("history")}
          className={tab === "history" ? "nav-pill-active" : "nav-pill"}
        >
          <span>历史</span>
        </button>
      </div>

      {/* Body */}
      <div className="flex-1 min-h-0 overflow-y-auto px-5 py-4 space-y-5">
        {tab === "active" && (
          <>
            {!active ? (
              <div className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-6 space-y-2 mt-2">
                <div className="flex items-center gap-2">
                  <span className="related-dots">···</span>
                  <span className="font-mono-label text-[11px] text-[#87867f]">IDLE</span>
                </div>
                <div className="text-[16px] font-bold text-[#141413]">当前无进行中的多步计划</div>
                <p className="font-serif-editorial text-[14px] text-[#5e5d59] leading-[1.55]">
                  派发 3 步以上的任务（如调研 + 落盘文档 + 设提醒）时，AI 会在此实时拆解步骤、刷新进度条并自动沉淀踩坑细则。
                </p>
              </div>
            ) : (
              <>
                {/* Near-black editorial progress summary band */}
                <div className="rounded-[12px] bg-[#141413] text-[#faf9f5] p-5 space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono-label text-[10px] text-[#b0aea5]">
                        ACTIVE PLAN · {formatElapsed(metrics.elapsed_sec)}
                      </div>
                      <h4 className="text-[16px] font-bold text-[#faf9f5] mt-1">{active.title}</h4>
                      {active.goal && (
                        <p className="font-serif-editorial text-[13px] text-[#87867f] mt-1">
                          {active.goal}
                        </p>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={onArchiveActive}
                      title="归档并清空当前看板"
                      className="btn-small-dark !px-2 shrink-0"
                    >
                      <Archive className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  <div className="space-y-1.5 pt-1">
                    <div className="flex items-center justify-between font-mono-label text-[11px] text-[#b0aea5]">
                      <span>
                        {String(metrics.completed).padStart(2, "0")} /{" "}
                        {String(metrics.total).padStart(2, "0")} COMPLETED
                      </span>
                      <span className="text-[#faf9f5]">{metrics.percent}%</span>
                    </div>
                    <div className="h-[3px] bg-[#30302e] overflow-hidden">
                      <div
                        className="h-full bg-[#faf9f5] transition-all duration-300"
                        style={{ width: `${metrics.percent}%` }}
                      />
                    </div>
                  </div>
                </div>

                {/* Hairline-ruled step rows */}
                <div>
                  {active.steps.map((s) => (
                    <div
                      key={s.id}
                      className={`py-3.5 border-b border-[#dedcd1] flex items-start gap-3 ${
                        s.status === "in_progress" ? "bg-[#f5f4ed] -mx-2 px-2 rounded-[8px]" : ""
                      }`}
                    >
                      <StepMark status={s.status} />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex items-baseline gap-2">
                          <span className="font-mono-label text-[11px] text-[#87867f]">
                            {String(s.id).padStart(2, "0")}
                          </span>
                          <span className="text-[14px] font-semibold text-[#141413]">{s.title}</span>
                        </div>
                        {s.summary && (
                          <div className="font-serif-editorial text-[13.5px] text-[#5e5d59] leading-[1.5]">
                            {s.summary}
                          </div>
                        )}
                        {(s.mistake || s.lesson) && (
                          <div className="mt-1.5 bg-[#e8e6dc] border border-[#c2c0b6] rounded-[4px] px-2.5 py-1.5 text-[12px] text-[#141413]">
                            {s.mistake && <div className="text-[#5e5d59]">踩坑：{s.mistake}</div>}
                            {s.lesson && <div className="font-semibold">避坑：{s.lesson}</div>}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}

            {/* Live runtime tasks.steps_json view (updates even without progress_set_plan) */}
            {latestRuntime && (
              <div className="pt-2 space-y-2">
                <div className="pb-2 border-b border-[#dedcd1] flex items-center justify-between gap-2">
                  <span className="font-mono-label text-[11px] text-[#141413]">
                    LIVE TASK STEPS · {latestRuntime.status.toUpperCase()}
                  </span>
                  <span className="font-mono-label text-[10px] text-[#87867f] truncate">
                    {latestRuntime.id}
                  </span>
                </div>
                <div className="text-[13px] font-medium text-[#141413] truncate">
                  {latestRuntime.title}
                </div>
                {latestRuntime.steps.length === 0 ? (
                  <div className="text-[12.5px] text-[#5e5d59] flex items-center gap-2 py-1">
                    {latestRuntime.status === "running" && (
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-[#141413]" />
                    )}
                    <span>
                      {latestRuntime.status === "running"
                        ? "任务运行中，等待模型输出或调用工具..."
                        : "该任务无工具调用步骤"}
                    </span>
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {latestRuntime.steps.map((ts, idx) => (
                      <div
                        key={`${latestRuntime.id}_${ts.step}_${idx}`}
                        className="rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] px-3 py-2 flex items-start gap-2"
                      >
                        {ts.status === "running" ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin text-[#141413] shrink-0 mt-0.5" />
                        ) : ts.status === "error" ? (
                          <X className="w-3.5 h-3.5 text-[#141413] shrink-0 mt-0.5" />
                        ) : (
                          <Check className="w-3.5 h-3.5 text-[#141413] shrink-0 mt-0.5" />
                        )}
                        <div className="min-w-0 flex-1">
                          <div className="font-mono-label text-[10.5px] text-[#141413]">
                            {String(ts.step || idx + 1).padStart(2, "0")} · {ts.tool}
                          </div>
                          {ts.summary && (
                            <div className="text-[12px] text-[#5e5d59] truncate mt-0.5">
                              {ts.summary}
                            </div>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </>
        )}

        {tab === "lessons" && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-[#dedcd1]">
              <div className="flex gap-1.5">
                <button
                  type="button"
                  onClick={() => setShowResolved(false)}
                  className={!showResolved ? "nav-pill-active" : "nav-pill"}
                >
                  待沉淀 ({unresolvedCount})
                </button>
                <button
                  type="button"
                  onClick={() => setShowResolved(true)}
                  className={showResolved ? "nav-pill-active" : "nav-pill"}
                >
                  全部 ({lessons.length})
                </button>
              </div>
              <div className="flex items-center gap-1.5">
                <button type="button" onClick={copyLessonsMarkdown} className="btn-small">
                  <Copy className="w-3 h-3" />
                  <span>{copied ? "已复制" : "复制 MD"}</span>
                </button>
                {lessons.some((l) => l.resolved) && (
                  <button
                    type="button"
                    onClick={onClearResolved}
                    className="text-[12px] text-[#5e5d59] hover:text-[#141413] px-1"
                  >
                    清已沉淀
                  </button>
                )}
              </div>
            </div>

            {visibleLessons.length === 0 ? (
              <div className="py-6 text-[13px] text-[#87867f] text-center">
                {showResolved ? "暂无踩坑记录" : "目前没有待沉淀的经验教训"}
              </div>
            ) : (
              <div>
                {visibleLessons.map((l) => (
                  <div
                    key={l.id}
                    className={`py-3.5 border-b border-[#dedcd1] space-y-1.5 ${
                      l.resolved ? "opacity-55" : ""
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <span className="code-chip">
                          {l.scope === "global" ? "GLOBAL" : "PROJECT"}
                        </span>
                        {l.resolved && (
                          <span className="font-mono-label text-[10px] text-[#87867f]">RESOLVED</span>
                        )}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onToggleLesson(l.id)}
                          className="btn-small !h-[24px] !px-2 !text-[11px]"
                        >
                          {l.resolved ? "恢复" : "标已沉淀"}
                        </button>
                        <button
                          type="button"
                          onClick={() => onDeleteLesson(l.id)}
                          className="btn-icon !w-[24px] !h-[24px]"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                    <div className="text-[14px] font-semibold text-[#141413]">{l.rule}</div>
                    <div className="font-serif-editorial text-[13px] text-[#5e5d59]">
                      起因：{l.mistake}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {tab === "history" && (
          <div>
            {history.length === 0 ? (
              <div className="py-6 text-[13px] text-[#87867f] text-center">暂无归档历史计划</div>
            ) : (
              history.map((plan) => {
                const expanded = expandedHistId === plan.id;
                return (
                  <div key={plan.id} className="border-b border-[#c2c0b6]">
                    <button
                      type="button"
                      onClick={() => setExpandedHistId(expanded ? null : plan.id)}
                      className="w-full text-left py-3 flex items-center justify-between gap-2"
                    >
                      <div className="min-w-0">
                        <div className="text-[14px] font-semibold text-[#141413] truncate">
                          {plan.title}
                        </div>
                        <div className="font-mono-label text-[10px] text-[#87867f] mt-0.5">
                          {plan.metrics.completed}/{plan.metrics.total} ({plan.metrics.percent}%) ·{" "}
                          {plan.created_at.slice(5, 16).replace("T", " ")}
                        </div>
                      </div>
                      {expanded ? (
                        <ChevronDown className="w-4 h-4 text-[#5e5d59] shrink-0" />
                      ) : (
                        <ChevronRight className="w-4 h-4 text-[#5e5d59] shrink-0" />
                      )}
                    </button>
                    {expanded && (
                      <div className="pb-3.5 pl-3 border-l border-[#dedcd1] mb-2 space-y-1.5">
                        {plan.steps.map((s) => (
                          <div key={s.id} className="text-[12px] flex items-start gap-2">
                            <span className="font-mono-label text-[10px] text-[#87867f]">
                              {String(s.id).padStart(2, "0")}
                            </span>
                            <span className="text-[#141413]">{s.title}</span>
                            {s.summary && <span className="text-[#5e5d59]">— {s.summary}</span>}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}
      </div>
    </div>
  );
}
