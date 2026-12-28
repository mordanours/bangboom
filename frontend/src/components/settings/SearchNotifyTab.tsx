import { useEffect, useState } from "react";
import { Loader2, Send } from "lucide-react";
import { api } from "../../lib/api";
import type { SearchProviderType, SettingsResponse } from "../../lib/types";
import { InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";

export function SearchNotifyTab({
  settings,
  isAdmin = false,
  onRefresh,
}: {
  settings: SettingsResponse;
  isAdmin?: boolean;
  onRefresh: () => Promise<void>;
}) {
  const [searchProvider, setSearchProvider] = useState<SearchProviderType>(settings.search_provider);
  const [searchKey, setSearchKey] = useState("");
  const [searxngUrl, setSearxngUrl] = useState(settings.searxng_base_url);
  const [sharedSearchEnabled, setSharedSearchEnabled] = useState(
    Boolean(settings.shared_search_enabled)
  );
  const [togglingSharedSearch, setTogglingSharedSearch] = useState(false);
  const [feishuWebhook, setFeishuWebhook] = useState(settings.feishu_webhook_url);
  const [feishuSecret, setFeishuSecret] = useState("");
  const [barkUrl, setBarkUrl] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, flashSaved] = useSavedFlash();
  const [testingNotify, setTestingNotify] = useState(false);
  const [notifyFeedback, setNotifyFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    setSearchProvider(settings.search_provider);
    setSearxngUrl(settings.searxng_base_url);
    setSharedSearchEnabled(Boolean(settings.shared_search_enabled));
    setFeishuWebhook(settings.feishu_webhook_url);
  }, [
    settings.search_provider,
    settings.searxng_base_url,
    settings.shared_search_enabled,
    settings.feishu_webhook_url,
  ]);

  const handleToggleSharedSearch = async (next: boolean) => {
    if (!isAdmin) return;
    setTogglingSharedSearch(true);
    setError(null);
    setSharedSearchEnabled(next);
    try {
      await api.updateSettings({ shared_search_enabled: next });
      await onRefresh();
      flashSaved();
    } catch (err) {
      setSharedSearchEnabled(!next);
      setError(err instanceof Error ? err.message : "更新共享搜索开关失败");
    } finally {
      setTogglingSharedSearch(false);
    }
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.updateSettings({
        search_provider: searchProvider,
        ...(searchKey.trim() ? { search_api_key: searchKey.trim() } : {}),
        searxng_base_url: searxngUrl,
        ...(isAdmin ? { shared_search_enabled: sharedSearchEnabled } : {}),
        feishu_webhook_url: feishuWebhook,
        ...(feishuSecret.trim() ? { feishu_secret: feishuSecret.trim() } : {}),
        ...(barkUrl.trim() ? { bark_url: barkUrl.trim() } : {}),
      });
      setSearchKey("");
      setFeishuSecret("");
      setBarkUrl("");
      await onRefresh();
      flashSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

  const testNotify = async () => {
    setTestingNotify(true);
    setNotifyFeedback(null);
    try {
      const res = await api.testNotifications();
      setNotifyFeedback(
        res.ok
          ? { ok: true, text: "已发送测试通知，请在飞书或 Bark 查看" }
          : { ok: false, text: res.errors.join("；") || "尚未配置推送通道" }
      );
    } catch (err) {
      setNotifyFeedback({ ok: false, text: err instanceof Error ? err.message : "测试失败" });
    } finally {
      setTestingNotify(false);
    }
  };

  const searchKeyPlaceholder =
    searchProvider === "auto"
      ? "自动跟随默认模型，无需单独填写"
      : settings.has_search_key
      ? `已保存 (${settings.search_key_masked})，留空不变`
      : searchProvider === "deepseek" || searchProvider === "zhipu"
      ? "留空将自动复用对应模型密钥（可选）"
      : "输入搜索 API Key";

  return (
    <div className="space-y-8">
      {error && <InlineAlert>{error}</InlineAlert>}

      {/* Web Search */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">联网搜索</span>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor="search-provider" className="field-label">
              搜索源
            </label>
            <select
              id="search-provider"
              value={searchProvider}
              onChange={(e) => setSearchProvider(e.target.value as SearchProviderType)}
              className="field"
            >
              <option value="auto">自动跟随默认模型（推荐）</option>
              <option value="deepseek">DeepSeek 搜索</option>
              <option value="zhipu">智谱 BigModel 搜索</option>
              <option value="bocha">博查 Bocha</option>
              <option value="tavily">Tavily</option>
              <option value="searxng">自建 SearXNG</option>
            </select>
          </div>

          <div>
            <label htmlFor="search-cred" className="field-label">
              {searchProvider === "searxng" ? "服务地址" : "API Key"}
            </label>
            {searchProvider === "searxng" ? (
              <input
                id="search-cred"
                value={searxngUrl}
                onChange={(e) => setSearxngUrl(e.target.value)}
                placeholder="https://your-searxng.example.com"
                className="field num text-[13px]"
              />
            ) : (
              <input
                id="search-cred"
                type="password"
                autoComplete="new-password"
                disabled={searchProvider === "auto"}
                value={searchKey}
                onChange={(e) => setSearchKey(e.target.value)}
                placeholder={searchKeyPlaceholder}
                className="field num text-[13px] disabled:opacity-55"
              />
            )}
          </div>
        </div>

        {isAdmin && (
          <div className="border-t border-line pt-1">
            <div className="list-row justify-between py-2.5">
              <div className="min-w-0 pr-3">
                <div className="text-[14px] font-medium text-ink">
                  允许成员借用我的 DeepSeek 搜索
                </div>
                <div className="hint">
                  开启后，未自配搜索密钥的成员将自动借用你的 DeepSeek Key 联网搜索，按次估算（约 ¥0.01/次）计入其共享额度；管理员本人不扣费
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={sharedSearchEnabled}
                aria-label="允许成员借用我的 DeepSeek 搜索"
                disabled={saving || togglingSharedSearch}
                onClick={() => void handleToggleSharedSearch(!sharedSearchEnabled)}
                className="switch shrink-0"
              >
                <span />
              </button>
            </div>
          </div>
        )}

        <MoreInfo summary="搜索源选择说明">
          <p>自动模式下，DeepSeek / 智谱会直接调用各自的官方搜索接口，不会跨模型借用密钥。</p>
          <p>若默认模型为 Ollama 或未自带搜索能力，请手动选择博查、Tavily 或自建 SearXNG。</p>
        </MoreInfo>
      </section>

      {/* Push Notifications */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">消息推送</span>
          <button
            type="button"
            disabled={testingNotify}
            onClick={() => void testNotify()}
            className="btn-small"
          >
            {testingNotify ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Send className="h-3 w-3" />
            )}
            <span>测试推送</span>
          </button>
        </div>

        <div className="space-y-3">
          <div>
            <label htmlFor="feishu-webhook" className="field-label">
              飞书机器人 Webhook
            </label>
            <input
              id="feishu-webhook"
              value={feishuWebhook}
              onChange={(e) => setFeishuWebhook(e.target.value)}
              placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
              className="field num text-[13px]"
            />
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="feishu-secret" className="field-label">
                飞书签名密钥（可选）
              </label>
              <input
                id="feishu-secret"
                type="password"
                autoComplete="new-password"
                value={feishuSecret}
                onChange={(e) => setFeishuSecret(e.target.value)}
                placeholder={
                  settings.has_feishu_secret
                    ? `已保存 (${settings.feishu_secret_masked})，留空不变`
                    : "勾选加签时填写"
                }
                className="field num text-[13px]"
              />
            </div>

            <div>
              <label htmlFor="bark-url" className="field-label">
                iOS Bark 地址（可选）
              </label>
              <input
                id="bark-url"
                type="password"
                autoComplete="new-password"
                value={barkUrl}
                onChange={(e) => setBarkUrl(e.target.value)}
                placeholder={
                  settings.has_bark_url
                    ? `已保存 (${settings.bark_url_masked})，留空不变`
                    : "https://api.day.app/..."
                }
                className="field num text-[13px]"
              />
            </div>
          </div>

          {notifyFeedback && (
            <InlineAlert tone={notifyFeedback.ok ? "info" : "error"}>
              {notifyFeedback.text}
            </InlineAlert>
          )}
        </div>
      </section>

      <div className="flex items-center justify-end gap-3 border-t border-line pt-4">
        <SavedBadge visible={saved} />
        <button type="button" disabled={saving} onClick={() => void handleSave()} className="btn-primary">
          {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
          <span>保存设置</span>
        </button>
      </div>
    </div>
  );
}
