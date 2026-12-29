import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  RefreshCw,
  Search,
  Wrench,
  X,
} from "lucide-react";
import { api } from "../../lib/api";
import { formatAgo } from "../../lib/format";
import type {
  ToolPermissionLevel,
  ToolRegistryItem,
  ToolsOverviewResponse,
} from "../../lib/types";
import { SegmentedControl } from "../SegmentedControl";
import { InlineAlert, MoreInfo } from "./shared";

interface Props {
  isAdmin: boolean;
}

type LevelFilter = "ALL" | ToolPermissionLevel;

const LEVEL_META: Record<
  ToolPermissionLevel,
  { label: string; dotClass: string; desc: string }
> = {
  L0: { label: "L0 只读", dotClass: "dot is-ok", desc: "只读查询，无副作用，自动放行" },
  L1: { label: "L1 写入", dotClass: "dot is-warn", desc: "可逆局部写入，自动执行并留痕" },
  L2: { label: "L2 审批", dotClass: "dot is-danger", desc: "高危或外部写操作，需用户审批" },
};

function formatDefaultValue(value: unknown): string {
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") return String(value);
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

export function ToolsTab({ isAdmin }: Props) {
  const [data, setData] = useState<ToolsOverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [levelFilter, setLevelFilter] = useState<LevelFilter>("ALL");
  const [expandedName, setExpandedName] = useState<string | null>(null);

  const loadTools = useCallback(async (isManual = false) => {
    if (isManual) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);
    try {
      const res = await api.getTools({ days: 7 });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载工具清单失败");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    void loadTools(false);
  }, [loadTools]);

  const filteredTools = useMemo(() => {
    if (!data) return [];
    const q = query.trim().toLowerCase();
    return data.tools.filter((tool) => {
      if (levelFilter !== "ALL" && tool.permission_level !== levelFilter) {
        return false;
      }
      if (!q) return true;
      const paramText = tool.parameters
        .map((p) => `${p.name} ${p.description}`)
        .join(" ");
      const haystack = [
        tool.name,
        tool.description,
        tool.category,
        tool.permission_level,
        tool.permission_note,
        tool.params_summary,
        paramText,
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [data, query, levelFilter]);

  const groupedTools = useMemo(() => {
    if (!data) return [] as { category: string; items: ToolRegistryItem[] }[];
    const map = new Map<string, ToolRegistryItem[]>();
    for (const tool of filteredTools) {
      const list = map.get(tool.category) || [];
      list.push(tool);
      map.set(tool.category, list);
    }
    const order = data.categories.length > 0 ? data.categories : Array.from(map.keys());
    const result: { category: string; items: ToolRegistryItem[] }[] = [];
    const seen = new Set<string>();
    for (const cat of order) {
      const items = map.get(cat);
      if (items && items.length > 0) {
        result.push({ category: cat, items });
        seen.add(cat);
      }
    }
    for (const [cat, items] of map.entries()) {
      if (!seen.has(cat) && items.length > 0) {
        result.push({ category: cat, items });
      }
    }
    return result;
  }, [data, filteredTools]);

  const stats = data?.stats;
  const successRateText = useMemo(() => {
    if (!stats || stats.total_calls <= 0) return "—";
    const pct = Math.round((stats.success_calls / stats.total_calls) * 100);
    return `${pct}%`;
  }, [stats]);

  const scopeLabel = stats
    ? stats.scope === "all"
      ? "全量统计"
      : "仅我的调用"
    : isAdmin
      ? "全量统计"
      : "仅我的调用";

  const focusTool = (toolName: string) => {
    setQuery(toolName);
    setLevelFilter("ALL");
    setExpandedName(toolName);
  };

  if (loading && !data) {
    return (
      <div className="space-y-6">
        <div className="space-y-2.5">
          <div className="skeleton h-6 w-32" />
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="skeleton h-16 w-full" />
            <div className="skeleton h-16 w-full" />
            <div className="skeleton h-16 w-full" />
            <div className="skeleton h-16 w-full" />
          </div>
        </div>
        <div className="space-y-2">
          <div className="skeleton h-12 w-full" />
          <div className="skeleton h-12 w-full" />
          <div className="skeleton h-12 w-full" />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-8">
      {error && <InlineAlert>{error}</InlineAlert>}

      {/* 7-day Stats & Rankings */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">
            近 {stats?.window_days ?? 7} 天统计
            <span className="chip font-normal">{scopeLabel}</span>
          </span>
          <button
            type="button"
            onClick={() => void loadTools(true)}
            disabled={refreshing}
            className="btn-icon"
            aria-label="刷新工具清单与统计"
            title="刷新"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} />
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <div className="rounded-[12px] border border-line bg-oat px-3.5 py-2.5">
            <div className="label">工具调用</div>
            <div className="num mt-1 text-[18px] font-semibold text-ink">
              {stats?.total_calls ?? 0}
            </div>
          </div>
          <div className="rounded-[12px] border border-line bg-oat px-3.5 py-2.5">
            <div className="label">成功率</div>
            <div className="mt-1 flex items-baseline gap-1.5">
              <span className="num text-[18px] font-semibold text-ink">
                {successRateText}
              </span>
              {(stats?.failed_calls ?? 0) > 0 && (
                <span className="num text-[11.5px] text-danger">
                  {stats?.failed_calls} 失败
                </span>
              )}
            </div>
          </div>
          <div className="rounded-[12px] border border-line bg-oat px-3.5 py-2.5">
            <div className="label">缺失工具请求</div>
            <div className="num mt-1 text-[18px] font-semibold text-ink">
              {stats?.missing_calls ?? 0}
            </div>
          </div>
          <div className="rounded-[12px] border border-line bg-oat px-3.5 py-2.5">
            <div className="label">已注册工具</div>
            <div className="num mt-1 text-[18px] font-semibold text-ink">
              {data?.registered_total ?? 0}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-5 sm:grid-cols-2">
          {/* Top Called Tools */}
          <div className="space-y-2">
            <div className="section-head">
              <span className="name">
                调用排行
                {stats && stats.top_tools.length > 0 && (
                  <span className="count">{stats.top_tools.length}</span>
                )}
              </span>
            </div>
            {!stats || stats.top_tools.length === 0 ? (
              <div className="empty !py-6">
                <div className="title text-[13px]">近 7 天暂无调用记录</div>
              </div>
            ) : (
              <div>
                {stats.top_tools.map((item, idx) => (
                  <button
                    key={item.tool_name}
                    type="button"
                    onClick={() => focusTool(item.tool_name)}
                    className="list-row !py-2 transition-colors hover:bg-oat/70"
                    title="点击筛选并查看该工具详情"
                  >
                    <span className="num w-4 shrink-0 text-[12px] text-subtle">
                      {idx + 1}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="num truncate text-[13px] font-medium text-ink">
                        {item.tool_name}
                      </div>
                      <div className="text-[11.5px] text-subtle">
                        {item.category} · {item.permission_level}
                        {item.last_called_at ? ` · ${formatAgo(item.last_called_at)}` : ""}
                      </div>
                    </div>
                    <div className="num shrink-0 text-right text-[12.5px] text-muted">
                      <span>{item.total_calls} 次</span>
                      {item.failed_calls > 0 && (
                        <span className="ml-1.5 text-[11.5px] text-danger">
                          {item.failed_calls} 失败
                        </span>
                      )}
                    </div>
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Missing Tools Ranking */}
          <div className="space-y-2">
            <div className="section-head">
              <span className="name">
                缺失工具排行
                {stats && stats.missing_tools.length > 0 && (
                  <span className="count">{stats.missing_tools.length}</span>
                )}
              </span>
            </div>
            {!stats || stats.missing_tools.length === 0 ? (
              <div className="empty !py-6">
                <div className="title text-[13px]">近 7 天无缺失工具</div>
              </div>
            ) : (
              <div>
                {stats.missing_tools.map((item) => (
                  <div key={item.tool_name} className="list-row !py-2">
                    <span className="dot is-warn" aria-hidden="true" />
                    <div className="min-w-0 flex-1">
                      <div className="num truncate text-[13px] font-medium text-ink">
                        {item.tool_name}
                      </div>
                      {item.last_called_at && (
                        <div className="text-[11.5px] text-subtle">
                          最近请求 {formatAgo(item.last_called_at)}
                        </div>
                      )}
                    </div>
                    <span className="num shrink-0 text-[12.5px] text-muted">
                      {item.count} 次
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Catalog Header, Search & Level Filter */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">
            工具清单
            <span className="count">{filteredTools.length}</span>
          </span>
        </div>

        <MoreInfo summary="权限等级说明">
          <p>
            <span className="dot is-ok mr-1.5 align-middle" />
            <strong>L0 只读</strong>：检索、读取文档或查询状态，无副作用，助手自动调用。
          </p>
          <p>
            <span className="dot is-warn mr-1.5 align-middle" />
            <strong>L1 写入</strong>：保存笔记、更新空间微应用、建提醒或记进度，可逆且自动留痕。
          </p>
          <p>
            <span className="dot is-danger mr-1.5 align-middle" />
            <strong>L2 审批</strong>：删除文档、云端沙箱、本机命令、外部写操作与凭据授权，需用户审批。
          </p>
        </MoreInfo>

        <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
          <div className="relative min-w-0 flex-1">
            <Search
              className="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-subtle"
              aria-hidden="true"
            />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索工具名称、描述或参数…"
              aria-label="搜索工具"
              className="field !pl-8 !pr-8"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery("")}
                aria-label="清空搜索"
                title="清空搜索"
                className="btn-icon absolute top-1/2 right-1 -translate-y-1/2"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          <SegmentedControl aria-label="按权限等级筛选" className="self-start sm:self-auto">
            {(["ALL", "L0", "L1", "L2"] as LevelFilter[]).map((lv) => (
              <button
                key={lv}
                type="button"
                aria-pressed={levelFilter === lv}
                onClick={() => setLevelFilter(lv)}
              >
                {lv === "ALL" ? "全部" : lv}
              </button>
            ))}
          </SegmentedControl>
        </div>

        {/* Grouped Tool List */}
        {groupedTools.length === 0 ? (
          <div className="empty">
            <div className="icon">
              <Wrench className="h-4 w-4" />
            </div>
            <div className="title">未找到匹配的工具</div>
            {(query || levelFilter !== "ALL") && (
              <button
                type="button"
                onClick={() => {
                  setQuery("");
                  setLevelFilter("ALL");
                }}
                className="btn-small mt-1"
              >
                清空筛选
              </button>
            )}
          </div>
        ) : (
          <div className="space-y-6 pt-1">
            {groupedTools.map((group) => (
              <div key={group.category} className="space-y-0">
                <div className="section-head">
                  <span className="name">
                    {group.category}
                    <span className="count">{group.items.length}</span>
                  </span>
                </div>

                <div>
                  {group.items.map((tool) => {
                    const meta = LEVEL_META[tool.permission_level] || LEVEL_META.L1;
                    const isOpen = expandedName === tool.name;
                    return (
                      <div key={tool.name} className="border-b border-line">
                        <button
                          type="button"
                          aria-expanded={isOpen}
                          onClick={() => setExpandedName(isOpen ? null : tool.name)}
                          className="flex w-full items-start gap-2.5 px-1.5 py-3 text-left transition-colors hover:bg-oat/60"
                        >
                          <span className="mt-1 shrink-0 text-subtle" aria-hidden="true">
                            {isOpen ? (
                              <ChevronDown className="h-3.5 w-3.5" />
                            ) : (
                              <ChevronRight className="h-3.5 w-3.5" />
                            )}
                          </span>

                          <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <code className="code-chip">{tool.name}</code>
                                <span
                                  className="inline-flex items-center gap-1.5 text-[12px] text-muted"
                                  title={tool.permission_note || meta.desc}
                                >
                                  <span className={meta.dotClass} aria-hidden="true" />
                                  <span>{meta.label}</span>
                                </span>
                                {tool.permission_note && (
                                  <span className="text-[11.5px] text-subtle">
                                    {tool.permission_note}
                                  </span>
                                )}
                              </div>

                              {tool.call_count_7d > 0 && (
                                <span className="num shrink-0 text-[12px] text-subtle">
                                  近 7 天 {tool.call_count_7d} 次
                                </span>
                              )}
                            </div>

                            <p className="text-[13px] leading-[1.55] text-muted">
                              {tool.summary || tool.description}
                            </p>

                            <div className="truncate text-[12px] text-subtle">
                              <span>参数：</span>
                              <span className="num">{tool.params_summary}</span>
                            </div>
                          </div>
                        </button>

                        {isOpen && (
                          <div className="anim-fade mb-2.5 ml-6 space-y-3 rounded-[10px] border border-line bg-oat/70 px-3.5 py-3">
                            {tool.description && tool.description !== tool.summary && (
                              <div className="space-y-1">
                                <div className="label">完整说明</div>
                                <p className="whitespace-pre-line text-[12.5px] leading-[1.6] text-muted">
                                  {tool.description}
                                </p>
                              </div>
                            )}

                            <div className="space-y-1.5">
                              <div className="label">参数列表</div>
                              {tool.parameters.length === 0 ? (
                                <div className="text-[12.5px] text-subtle">该工具无需传参</div>
                              ) : (
                                <div className="divide-y divide-line/80">
                                  {tool.parameters.map((param) => (
                                    <div
                                      key={param.name}
                                      className="flex flex-col gap-0.5 py-1.5 first:pt-0 last:pb-0"
                                    >
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        <span className="num text-[12.5px] font-medium text-ink">
                                          {param.name}
                                        </span>
                                        <span className="chip num !h-[18px] !px-1.5 !text-[11px]">
                                          {param.type}
                                        </span>
                                        {param.required && (
                                          <span className="text-[11px] text-danger">必填</span>
                                        )}
                                        {param.default !== null && param.default !== undefined && (
                                          <span className="num text-[11px] text-subtle">
                                            默认 {formatDefaultValue(param.default)}
                                          </span>
                                        )}
                                      </div>
                                      {param.description && (
                                        <div className="text-[12px] leading-[1.55] text-muted">
                                          {param.description}
                                        </div>
                                      )}
                                      {param.enum && param.enum.length > 0 && (
                                        <div className="num text-[11.5px] text-subtle">
                                          可选值：{param.enum.join(" / ")}
                                        </div>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
