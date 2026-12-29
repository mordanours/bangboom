import { FormEvent, useEffect, useState } from "react";
import { Check, Loader2, Plus, Share2, Trash2, X } from "lucide-react";
import { api } from "../../lib/api";
import { formatTokens } from "../../lib/format";
import type {
  LLMProviderItem,
  ManagedUserItem,
  ProtocolType,
  ProviderTestResult,
  SettingsResponse,
  ShareModeType,
} from "../../lib/types";
import { ConfirmButton, InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";

const PROTOCOL_LABEL: Record<ProtocolType, string> = {
  openai: "OpenAI 兼容",
  anthropic: "Anthropic",
  ollama: "Ollama",
};

function ProviderCard({
  provider,
  isAdmin,
  shareableUsers,
  onSaved,
  onDeleted,
}: {
  provider: LLMProviderItem;
  isAdmin: boolean;
  shareableUsers: ManagedUserItem[];
  onSaved: () => Promise<void>;
  onDeleted: () => Promise<void>;
}) {
  const [name, setName] = useState(provider.name);
  const [baseUrl, setBaseUrl] = useState(provider.base_url);
  const [apiKey, setApiKey] = useState("");
  const [fastModel, setFastModel] = useState(provider.fast_model);
  const [strongModel, setStrongModel] = useState(provider.strong_model);
  const [shareMode, setShareMode] = useState<ShareModeType>(provider.share_mode || "none");
  const [sharedUserIds, setSharedUserIds] = useState<string[]>(provider.shared_user_ids || []);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saved, flashSaved] = useSavedFlash();
  const [testRes, setTestRes] = useState<ProviderTestResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setShareMode(provider.share_mode || "none");
    setSharedUserIds(provider.shared_user_ids || []);
  }, [provider.share_mode, provider.shared_user_ids]);

  const toggleSharedUser = (uid: string) => {
    setSharedUserIds((prev) =>
      prev.includes(uid) ? prev.filter((item) => item !== uid) : [...prev, uid]
    );
  };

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
        ...(isAdmin
          ? {
              share_mode: shareMode,
              shared_user_ids: shareMode === "selected" ? sharedUserIds : [],
            }
          : {}),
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
      className={`space-y-3 rounded-[14px] border bg-oat p-4 ${
        provider.is_default ? "border-ink" : "border-line"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="truncate text-[14.5px] font-semibold text-ink">{provider.name}</span>
          {provider.is_default && <span className="chip is-solid">默认</span>}
          {isAdmin && shareMode !== "none" && (
            <span className="chip is-solid">
              <Share2 className="h-3 w-3" />
              {shareMode === "all" ? "全员共享" : `共享 ${sharedUserIds.length} 人`}
            </span>
          )}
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

      {isAdmin && (
        <div className="space-y-2 rounded-[10px] border border-line bg-canvas px-3.5 py-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-[12.5px] font-medium text-charcoal">
              <Share2 className="h-3.5 w-3.5 text-muted" />
              <span>共享给成员</span>
            </span>
            <select
              value={shareMode}
              onChange={(e) => setShareMode(e.target.value as ShareModeType)}
              className="field !min-h-[30px] !w-auto !bg-oat !px-2.5 text-[12.5px]"
            >
              <option value="none">不共享</option>
              <option value="all">共享给所有成员</option>
              <option value="selected">共享给指定成员</option>
            </select>
          </div>
          {shareMode === "selected" && (
            <div className="pt-0.5">
              {shareableUsers.length === 0 ? (
                <div className="hint">暂无普通成员，可在「成员」页生成邀请码。</div>
              ) : (
                <div className="flex flex-wrap gap-1.5">
                  {shareableUsers.map((u) => {
                    const checked = sharedUserIds.includes(u.id);
                    return (
                      <label
                        key={u.id}
                        className={`inline-flex cursor-pointer items-center gap-1.5 rounded-full border px-2.5 py-1 text-[12px] transition-colors ${
                          checked
                            ? "border-ink bg-ink text-canvas"
                            : "border-line bg-oat text-ink hover:border-line-strong"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleSharedUser(u.id)}
                          className="sr-only"
                        />
                        <span>{u.display_name || u.username}</span>
                        <span className={`num text-[11px] ${checked ? "opacity-75" : "text-subtle"}`}>
                          @{u.username}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
            </div>
          )}
          <div className="hint">仅服务端调用且受成员额度限制；成员配置自有密钥时优先使用自有密钥。</div>
        </div>
      )}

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
  isAdmin,
  onRefresh,
}: {
  settings: SettingsResponse;
  isAdmin: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [shareableUsers, setShareableUsers] = useState<ManagedUserItem[]>([]);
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
    if (!isAdmin) {
      setShareableUsers([]);
      return;
    }
    api
      .listUsers()
      .then((res) => setShareableUsers((res.users || []).filter((u) => u.role !== "admin")))
      .catch(() => {});
  }, [isAdmin]);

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

  const quota = settings.quota;
  const sharedProv = settings.shared_provider;
  const quotaPct =
    quota && !quota.unlimited
      ? Math.min(
          100,
          quota.quota_cny && quota.quota_cny > 0
            ? (quota.used_cny / quota.quota_cny) * 100
            : quota.exceeded
            ? 100
            : 0
        )
      : 0;

  return (
    <div className="space-y-8">
      {/* User API Quota & Shared Provider Status */}
      {quota && (
        <section className="space-y-4">
          <div className="section-head">
            <span className="name">额度与用量</span>
            <span className="inline-flex items-center gap-1.5 text-[12px] text-muted">
              {quota.unlimited ? (
                <>
                  <span className="dot is-ok" />
                  <span>不限额</span>
                </>
              ) : quota.exceeded ? (
                <>
                  <span className="dot is-danger" />
                  <span>额度已用完</span>
                </>
              ) : (
                <span className="num">
                  剩余 ¥{(quota.remaining_cny ?? 0).toFixed(4)} / ¥{(quota.quota_cny ?? 0).toFixed(2)}
                </span>
              )}
            </span>
          </div>

          <div className="space-y-3.5 rounded-[14px] border border-line bg-oat p-4">
            {!quota.unlimited && (
              <>
                <div className="h-[3px] overflow-hidden rounded-full bg-oat-strong">
                  <div
                    className={`h-full transition-all ${quota.exceeded ? "bg-danger" : "bg-ink"}`}
                    style={{ width: `${quotaPct}%` }}
                  />
                </div>
                <div className="grid grid-cols-3 gap-2.5">
                  <div className="rounded-[10px] border border-line bg-canvas px-3.5 py-2.5">
                    <div className="label">已用额度</div>
                    <div className="num mt-0.5 text-[16px] font-semibold text-ink">
                      ¥{quota.used_cny.toFixed(4)}
                    </div>
                  </div>
                  <div className="rounded-[10px] border border-line bg-canvas px-3.5 py-2.5">
                    <div className="label">剩余额度</div>
                    <div className="num mt-0.5 text-[16px] font-semibold text-ink">
                      ¥{(quota.remaining_cny ?? 0).toFixed(4)}
                    </div>
                  </div>
                  <div className="rounded-[10px] border border-line bg-canvas px-3.5 py-2.5">
                    <div className="label">总额度</div>
                    <div className="num mt-0.5 text-[16px] font-semibold text-ink">
                      ¥{(quota.quota_cny ?? 0).toFixed(2)}
                    </div>
                  </div>
                </div>
              </>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-muted">
              <span>
                今日 <span className="num text-ink">¥{quota.today_cost_cny.toFixed(4)}</span> · 累计{" "}
                <span className="num text-ink">{quota.total_calls}</span> 次 /{" "}
                <span className="num text-ink">{formatTokens(quota.total_tokens)}</span> Token
              </span>
              <div className="flex flex-wrap items-center gap-2">
                {quota.access_expires_at && !quota.access_expired && (
                  <span className="num text-[12px] text-subtle">
                    有效期至 {quota.access_expires_at.slice(0, 10)}
                    {quota.access_remaining_days === 0
                      ? "（今日到期）"
                      : typeof quota.access_remaining_days === "number"
                      ? `（剩余 ${quota.access_remaining_days} 天）`
                      : ""}
                  </span>
                )}
                {quota.unlimited && <span className="hint">仅统计用量，不拦截调用</span>}
              </div>
            </div>

            {quota.access_expired && (
              <InlineAlert>
                账号已到期
                {quota.access_expires_at ? `（${quota.access_expires_at.slice(0, 10)}）` : ""}
                ，共享额度已暂停使用，请联系管理员续期；也可在下方添加自有密钥（不受共享额度期限限制）。
              </InlineAlert>
            )}

            {quota.exceeded && (
              <InlineAlert>
                共享额度已用完，请联系管理员调额或重置；也可在下方添加自有密钥（优先使用且不消耗共享额度）。
              </InlineAlert>
            )}

            {sharedProv?.available && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-[10px] border border-line bg-canvas px-3.5 py-2.5 text-[12.5px]">
                <div className="min-w-0 text-ink">
                  <span className="font-medium">
                    {sharedProv.using_shared ? "当前使用共享服务：" : "已获共享服务："}
                  </span>
                  <span>{sharedProv.name}</span>
                  {sharedProv.strong_model && (
                    <span className="num ml-1.5 text-[11.5px] text-subtle">
                      ({sharedProv.fast_model} / {sharedProv.strong_model})
                    </span>
                  )}
                </div>
                <span className={sharedProv.using_shared ? "chip is-solid" : "chip"}>
                  {sharedProv.using_shared ? "共享生效中" : "自有密钥优先"}
                </span>
              </div>
            )}

            {!quota.unlimited && (
              <MoreInfo summary="计费折算说明">
                <p>按 DeepSeek 官方峰谷价折算人民币计费（工作日 9:00-12:00、14:00-18:00 为高峰价，其余时段半价）。</p>
              </MoreInfo>
            )}
          </div>
        </section>
      )}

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
              <button
                type="submit"
                disabled={addingProv || !newProv.name.trim()}
                className="btn-primary"
              >
                {addingProv ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                <span>添加服务商</span>
              </button>
            </div>
          </form>
        )}

        <div className="space-y-3">
          {settings.providers.map((p) => (
            <ProviderCard
              key={p.id}
              provider={p}
              isAdmin={isAdmin}
              shareableUsers={shareableUsers}
              onSaved={onRefresh}
              onDeleted={onRefresh}
            />
          ))}
        </div>
      </section>
    </div>
  );
}
