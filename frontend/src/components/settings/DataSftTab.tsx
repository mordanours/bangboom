import { useState } from "react";
import { Download, Loader2 } from "lucide-react";
import { api } from "../../lib/api";
import { formatBytes } from "../../lib/format";
import type { SettingsResponse } from "../../lib/types";
import { InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";

export function DataSftTab({
  settings,
  onRefresh,
}: {
  settings: SettingsResponse;
  onRefresh: () => Promise<void>;
}) {
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState<"openai" | "sharegpt" | null>(null);
  const [onlyTools, setOnlyTools] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, flashSaved] = useSavedFlash();

  const toggleSetting = async (patch: {
    sft_logging_enabled?: boolean;
    sft_redact_pii?: boolean;
  }) => {
    setSaving(true);
    setError(null);
    try {
      await api.updateSettings(patch);
      await onRefresh();
      flashSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新失败");
    } finally {
      setSaving(false);
    }
  };

  const handleExport = async (fmt: "openai" | "sharegpt") => {
    setExporting(fmt);
    setError(null);
    try {
      await api.downloadSftExport(fmt, {
        only_succeeded: true,
        only_with_tools: onlyTools,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出失败");
    } finally {
      setExporting(null);
    }
  };

  const recording = Boolean(settings.sft_logging_enabled);
  const redactPii = settings.sft_redact_pii ?? true;

  return (
    <section className="space-y-6">
      <div className="section-head">
        <span className="name">
          对话轨迹与导出
          <span className="ml-1 inline-flex items-center gap-1.5 text-[12px] font-normal text-subtle">
            <span className={`dot ${recording ? "is-live" : ""}`} />
            {recording ? "记录中" : "已关闭"}
          </span>
        </span>
        <SavedBadge visible={saved} />
      </div>

      {error && <InlineAlert>{error}</InlineAlert>}

      <div className="border-t border-line">
        <div className="list-row justify-between py-3">
          <div className="min-w-0">
            <div className="text-[14px] font-medium text-ink">记录微调轨迹</div>
            <div className="hint">按日保存完整对话与工具调用记录</div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={recording}
            aria-label="记录微调轨迹"
            disabled={saving}
            onClick={() => void toggleSetting({ sft_logging_enabled: !recording })}
            className="switch"
          >
            <span />
          </button>
        </div>

        <div className="list-row justify-between py-3">
          <div className="min-w-0">
            <div className="text-[14px] font-medium text-ink">隐私信息自动脱敏</div>
            <div className="hint">自动隐藏手机号、邮箱等个人字段（密钥始终脱敏）</div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={redactPii}
            aria-label="隐私信息自动脱敏"
            disabled={saving}
            onClick={() => void toggleSetting({ sft_redact_pii: !redactPii })}
            className="switch"
          >
            <span />
          </button>
        </div>
      </div>

      {settings.sft_stats && (
        <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          {[
            { label: "总计", value: String(settings.sft_stats.total_records) },
            { label: "成功", value: String(settings.sft_stats.succeeded_records) },
            { label: "含工具", value: String(settings.sft_stats.tool_records) },
            { label: "体积", value: formatBytes(settings.sft_stats.total_bytes) },
          ].map((stat) => (
            <div key={stat.label} className="rounded-[12px] border border-line bg-oat px-3.5 py-2.5">
              <div className="label">{stat.label}</div>
              <div className="num mt-0.5 text-[18px] font-semibold text-ink">{stat.value}</div>
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-[14px] border border-line bg-oat p-4">
        <label className="inline-flex cursor-pointer items-center gap-2 text-[13px] text-muted">
          <input
            type="checkbox"
            checked={onlyTools}
            onChange={(e) => setOnlyTools(e.target.checked)}
            className="accent-ink"
          />
          <span>仅导出含工具调用的对话</span>
        </label>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={exporting !== null}
            onClick={() => void handleExport("openai")}
            className="btn-small"
          >
            {exporting === "openai" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            <span>OpenAI 格式</span>
          </button>
          <button
            type="button"
            disabled={exporting !== null}
            onClick={() => void handleExport("sharegpt")}
            className="btn-small"
          >
            {exporting === "sharegpt" ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            <span>ShareGPT 格式</span>
          </button>
        </div>
      </div>

      <MoreInfo summary="存储路径与隐私说明">
        <p>
          开启后，每轮对话（含 <span className="code-chip">tools</span>、
          <span className="code-chip">tool_calls</span> 与返回结果）将按日追加到{" "}
          <span className="code-chip">data/sft_logs/YYYY-MM-DD.jsonl</span>，可直接用于 OpenAI /
          Unsloth 或 LLaMA-Factory 微调。
        </p>
        <p>若站点对外开放，请在隐私政策中向用户明示并取得同意。</p>
      </MoreInfo>
    </section>
  );
}
