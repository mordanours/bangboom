import { FormEvent, useEffect, useState } from "react";
import { Check, Loader2, Plus, Trash2, X } from "lucide-react";
import { api } from "../../lib/api";
import { formatTokens } from "../../lib/format";
import type {
  LLMProviderItem,
  ProtocolType,
  ProviderTestResult,
  SettingsResponse,
} from "../../lib/types";
import { ConfirmButton, InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";

const PROTOCOL_LABEL: Record<ProtocolType, string> = {
  openai: "OpenAI 兼容",
  anthropic: "Anthropic",
  ollama: "Ollama",
};

const BUDGET_PRESETS = [
  { label: "50 万", val: 500_000 },
  { label: "100 万", val: 1_000_000 },
  { label: "200 万", val: 2_000_000 },
  { label: "500 万", val: 5_000_000 },
];

function ProviderCard({
  provider,
  onSaved,
  onDeleted,
}: {
  provider: LLMProviderItem;
  onSaved: () => Promise<void>;
  onDeleted: () => Promise<void>;
}) {
  const [name, setName] = useState(provider.name);
  const [baseUrl, setBaseUrl] = useState(provider.base_url);
  const [apiKey, setApiKey] = useState("");
  const [fastModel, setFastModel] = useState(provider.fast_model);
  const [strongModel, setStrongModel] = useState(provider.strong_model);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saved, flashSaved] = useSavedFlash();
  const [testRes, setTestRes] = useState<ProviderTestResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const save = async (makeDefault?: boolean) => {
    setSaving(true);
    setError(null);
    try {
      await api.updateProvider(provider.id, {
        name,
        base_url: baseUrl,
        ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}),
        fast_model: fastModel,
        strong_model: strongModel,
        ...(makeDefault ? { is_default: true } : {}),
      });
      setApiKey("");
      await onSaved();
      flashSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    setTesting(true);
    setTestRes(null);
    setError(null);
    try {
      await save();
      const res = await api.testProvider(provider.id);
      setTestRes(res);
    } catch (err) {
      setTestRes({
        ok: false,
        latency_ms: 0,
        model: fastModel,
        reply_preview: "",
        error_detail: err instanceof Error ? err.message : "测试失败",
      });
    } finally {
      setTesting(false);
    }
  };

  return (
    <div
      className={`rounded-[14px] border bg-oat p-4 space-y-3 ${
        provider.is_default ? "border-ink" : "border-line"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="truncate text-[14.5px] font-semibold text-ink">{provider.name}</span>
          {provider.is_default && <span className="chip is-solid">默认</span>}
          <span className="chip">{PROTOCOL_LABEL[provider.protocol]}</span>
        </div>
        <div className="flex items-center gap-1">
          {!provider.is_default && (
            <button type="button" onClick={() => void save(true)} className="btn-small">
              设为默认
            </button>
          )}
          <ConfirmButton
            label="删除"
            confirmLabel="确认删除？"
            icon={<Trash2 className="h-3.5 w-3.5" />}
            onConfirm={async () => {
              await api.deleteProvider(provider.id);
              await onDeleted();
            }}
          />
        </div>
      </div>

      {provider.reachability_hint && (
        <MoreInfo summary="连接说明">
          <p>{provider.reachability_hint}</p>
        </MoreInfo>
      )}

      {error && <InlineAlert>{error}</InlineAlert>}

      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        <div>
          <label className="field-label">名称</label>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="显示名称"
            className="field !bg-canvas"
          />
        </div>
        <div>
          <label className="field-label">接口地址</label>
          <input
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://api.openai.com/v1"
            className="field num !bg-canvas text-[13px]"
          />
        </div>
        <div>
          <label className="field-label">轻量模型</label>
          <input
            value={fastModel}
            onChange={(e) => setFastModel(e.target.value)}
            placeholder="摘要、标题与测试"
            className="field num !bg-canvas text-[13px]"
          />
        </div>
        <div>
          <label className="field-label">主力模型</label>
          <input
            value={strongModel}
            onChange={(e) => setStrongModel(e.target.value)}
            placeholder="主对话与空间任务"
            className="field num !bg-canvas text-[13px]"
          />
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2 pt-0.5">
        <input
          type="password"
          autoComplete="new-password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          placeholder={
            provider.has_api_key
              ? `已保存 (${provider.api_key_masked})，留空不变`
              : provider.protocol === "ollama"
              ? "Ollama 通常无需密钥"
              : "输入 API Key"
          }
          className="field num min-w-[200px] flex-1 !bg-canvas text-[13px]"
        />
        <SavedBadge visible={saved} />
        <button type="button" disabled={saving} onClick={() => void save()} className="btn-secondary">
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          <span>保存</span>
        </button>
        <button type="button" disabled={testing} onClick={() => void runTest()} className="btn-primary">
          {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          <span>测试</span>
        </button>
      </div>

      {testRes && (
        <div
          className={`flex items-start gap-2 rounded-[8px] px-3 py-2 text-[12.5px] ${
            testRes.ok
              ? "border border-line bg-canvas text-ink"
              : "border border-line-strong border-l-2 border-l-danger bg-oat-strong text-ink"
          }`}
        >
          {testRes.ok ? (
            <Check className="mt-0.5 h-4 w-4 shrink-0 text-ok" />
          ) : (
            <X className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
          )}
          <div className="min-w-0">
            {testRes.ok
              ? `连接正常 · ${testRes.latency_ms} ms · ${testRes.model}`
              : `连接失败：${testRes.error_detail}`}
            {testRes.ok && testRes.reply_preview && (
              <div className="mt-0.5 truncate text-muted">{testRes.reply_preview}</div>
            )}
            {testRes.hint && <div className="mt-0.5 text-muted">{testRes.hint}</div>}
          </div>
        </div>
      )}
    </div>
  );
}

export function ModelsBudgetTab({
  settings,
  onRefresh,
}: {
  settings: SettingsResponse;
  onRefresh: () => Promise<void>;
}) {
  const [dailyCap, setDailyCap] = useState(settings.daily_token_cap);
  const [maxSteps, setMaxSteps] = useState(settings.max_tool_steps);
  const [savingBudget, setSavingBudget] = useState(false);
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [budgetSaved, flashBudgetSaved] = useSavedFlash();

  const [showAddProv, setShowAddProv] = useState(false);
  const [addingProv, setAddingProv] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);
  const [newProv, setNewProv] = useState({
    name: "",
    protocol: "openai" as ProtocolType,
    base_url: "https://api.openai.com/v1",
    api_key: "",
    fast_model: "gpt-4o-mini",
    strong_model: "gpt-4o",
  });

  useEffect(() => {
    setDailyCap(settings.daily_token_cap);
    setMaxSteps(settings.max_tool_steps);
  }, [settings.daily_token_cap, settings.max_tool_steps]);

  const pct = Math.min(
    100,
    Math.round(
      (settings.today_usage.total_tokens / Math.max(1, settings.today_usage.daily_token_cap)) * 100
    )
  );
  const capReached = settings.today_usage.total_tokens >= settings.today_usage.daily_token_cap;

  const saveBudget = async () => {
    const nextCap = Math.round(dailyCap);
    const nextSteps = Math.round(maxSteps);
    if (!Number.isFinite(nextCap) || nextCap < 1000 || nextCap > 50_000_000) {
      setBudgetError("每日上限需在 1,000 到 5,000 万之间");
      return;
    }
    if (!Number.isFinite(nextSteps) || nextSteps < 1 || nextSteps > 20) {
      setBudgetError("最大工具步数需在 1 到 20 之间");
      return;
    }
    setSavingBudget(true);
    setBudgetError(null);
    try {
      await api.updateSettings({ daily_token_cap: nextCap, max_tool_steps: nextSteps });
      await onRefresh();
      flashBudgetSaved();
    } catch (err) {
      setBudgetError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSavingBudget(false);
    }
  };

  const addProvider = async (e: FormEvent) => {
    e.preventDefault();
    if (!newProv.name.trim()) return;
    setAddingProv(true);
    setAddError(null);
    try {
      await api.createProvider(newProv);
      setShowAddProv(false);
      setNewProv({
        name: "",
        protocol: "openai",
        base_url: "https://api.openai.com/v1",
        api_key: "",
        fast_model: "gpt-4o-mini",
        strong_model: "gpt-4o",
      });
      await onRefresh();
    } catch (err) {
      setAddError(err instanceof Error ? err.message : "添加失败");
    } finally {
      setAddingProv(false);
    }
  };

  return (
    <div className="space-y-8">
      {/* Daily Budget */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">每日额度</span>
          <span className="num text-[12px] text-muted">
            今日已用 {formatTokens(settings.today_usage.total_tokens)} /{" "}
            {formatTokens(settings.today_usage.daily_token_cap)}
          </span>
        </div>

        <div className="space-y-4 rounded-[14px] border border-line bg-oat p-4">
          <div className="h-[3px] overflow-hidden rounded-full bg-oat-strong">
            <div
              className={`h-full transition-all ${capReached ? "bg-danger" : "bg-ink"}`}
              style={{ width: `${pct}%` }}
            />
          </div>

          {capReached && (
            <InlineAlert>今日已达到 Token 上限，调高上限并保存后即可继续使用。</InlineAlert>
          )}
          {budgetError && <InlineAlert>{budgetError}</InlineAlert>}

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="daily-cap" className="field-label">
                每日 Token 上限
              </label>
              <input
                id="daily-cap"
                type="number"
                min={1000}
                max={50000000}
                step={50000}
                value={Number.isFinite(dailyCap) ? dailyCap : ""}
                onChange={(e) => {
                  setDailyCap(e.target.value === "" ? 0 : Number(e.target.value));
                  setBudgetError(null);
                }}
                className="field num !bg-canvas"
              />
            </div>
            <div>
              <label htmlFor="max-steps" className="field-label">
                单次最大工具步数
              </label>
              <input
                id="max-steps"
                type="number"
                min={1}
                max={20}
                value={Number.isFinite(maxSteps) ? maxSteps : ""}
                onChange={(e) => {
                  setMaxSteps(e.target.value === "" ? 1 : Number(e.target.value));
                  setBudgetError(null);
                }}
                className="field num !bg-canvas"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex flex-wrap items-center gap-1.5">
              {BUDGET_PRESETS.map((preset) => (
                <button
                  key={preset.val}
                  type="button"
                  onClick={() => {
                    setDailyCap(preset.val);
                    setBudgetError(null);
                  }}
                  className={dailyCap === preset.val ? "nav-pill-active" : "nav-pill"}
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-2.5">
              <SavedBadge visible={budgetSaved} />
              <button
                type="button"
                disabled={savingBudget}
                onClick={() => void saveBudget()}
                className="btn-primary"
              >
                {savingBudget ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                <span>保存</span>
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Model Providers */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">
            模型服务商
            {settings.providers.length > 0 && (
              <span className="count">{settings.providers.length}</span>
            )}
          </span>
          <button type="button" onClick={() => setShowAddProv((v) => !v)} className="btn-small">
            <Plus className="h-3.5 w-3.5" />
            <span>添加</span>
          </button>
        </div>

        {showAddProv && (
          <form
            onSubmit={addProvider}
            className="anim-rise space-y-3 rounded-[14px] border border-line bg-oat p-4"
          >
            {addError && <InlineAlert>{addError}</InlineAlert>}
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <div>
                <label className="field-label">名称</label>
                <input
                  value={newProv.name}
                  onChange={(e) => setNewProv({ ...newProv, name: e.target.value })}
                  placeholder="如 DeepSeek / 硅基流动"
                  required
                  className="field !bg-canvas"
                />
              </div>
              <div>
                <label className="field-label">协议</label>
                <select
                  value={newProv.protocol}
                  onChange={(e) =>
                    setNewProv({ ...newProv, protocol: e.target.value as ProtocolType })
                  }
                  className="field !bg-canvas"
                >
                  <option value="openai">OpenAI 兼容</option>
                  <option value="anthropic">Anthropic</option>
                  <option value="ollama">Ollama（本地或隧道）</option>
                </select>
              </div>
              <div>
                <label className="field-label">接口地址</label>
                <input
                  value={newProv.base_url}
                  onChange={(e) => setNewProv({ ...newProv, base_url: e.target.value })}
                  placeholder={
                    newProv.protocol === "ollama"
                      ? "http://localhost:11434 或 bridge://ollama"
                      : "https://api.openai.com/v1"
                  }
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
              <div>
                <label className="field-label">API Key</label>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={newProv.api_key}
                  onChange={(e) => setNewProv({ ...newProv, api_key: e.target.value })}
                  placeholder={newProv.protocol === "ollama" ? "可选" : "输入密钥"}
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
              <div>
                <label className="field-label">轻量模型</label>
                <input
                  value={newProv.fast_model}
                  onChange={(e) => setNewProv({ ...newProv, fast_model: e.target.value })}
                  placeholder="gpt-4o-mini"
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
              <div>
                <label className="field-label">主力模型</label>
                <input
                  value={newProv.strong_model}
                  onChange={(e) => setNewProv({ ...newProv, strong_model: e.target.value })}
                  placeholder="gpt-4o"
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
            </div>

            {newProv.protocol === "ollama" && (
              <MoreInfo summary="如何连接本机 Ollama">
                <p>
                  若后端部署在云服务器，可将地址设为 <span className="code-chip">bridge://ollama</span>{" "}
                  并在个人电脑运行 PC Companion，通过加密隧道调用本地模型。
                </p>
              </MoreInfo>
            )}

            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setShowAddProv(false)} className="btn-ghost">
                取消
              </button>
              <button type="submit" disabled={addingProv || !newProv.name.trim()} className="btn-primary">
                {addingProv ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                <span>添加服务商</span>
              </button>
            </div>
          </form>
        )}

        <div className="space-y-3">
          {settings.providers.map((p) => (
            <ProviderCard key={p.id} provider={p} onSaved={onRefresh} onDeleted={onRefresh} />
          ))}
        </div>
      </section>
    </div>
  );
}
