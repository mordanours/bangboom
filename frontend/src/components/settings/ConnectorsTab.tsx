import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  KeyRound,
  Link2,
  Loader2,
  Plus,
  RefreshCw,
  Unplug,
} from "lucide-react";
import { api } from "../../lib/api";
import { formatAgo } from "../../lib/format";
import type {
  BridgeStatusResponse,
  BridgeTokenResponse,
  ConnectorAuthKind,
  ConnectorCatalogItem,
  ConnectorRecord,
  FeishuBotConfigResponse,
} from "../../lib/types";
import { ConfirmButton, InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";
import { SegmentedControl } from "../SegmentedControl";

const FALLBACK_CATALOG: ConnectorCatalogItem[] = [
  {
    provider: "github",
    name: "GitHub",
    auth_kinds: ["api_token", "oauth2_pkce"],
    description: "仓库、Issue 与通知",
    default_base_url: "https://api.github.com",
    default_scopes: ["repo", "notifications"],
    read_actions: ["whoami", "list_repos", "search_issues", "list_notifications"],
    write_actions: ["create_issue"],
    token_help_url: "https://github.com/settings/tokens",
  },
  {
    provider: "notion",
    name: "Notion",
    auth_kinds: ["api_token", "oauth2_pkce"],
    description: "搜索、阅读与创建页面",
    default_base_url: "https://api.notion.com",
    default_scopes: [],
    read_actions: ["whoami", "search", "read_page"],
    write_actions: ["create_page"],
    token_help_url: "https://www.notion.so/profile/integrations",
  },
  {
    provider: "feishu",
    name: "飞书",
    auth_kinds: ["api_token"],
    description: "读取任务与发送消息",
    default_base_url: "https://open.feishu.cn",
    default_scopes: [],
    read_actions: ["whoami", "list_tasks"],
    write_actions: ["send_message"],
    token_help_url: "https://open.feishu.cn/app",
  },
  {
    provider: "generic_oauth2",
    name: "通用 OAuth2",
    auth_kinds: ["oauth2_pkce"],
    description: "标准 PKCE OAuth 2.1 服务",
    default_base_url: "",
    default_scopes: [],
    read_actions: [],
    write_actions: [],
    token_help_url: "",
  },
];

const CONNECTOR_STATUS: Record<string, { label: string; dot: string }> = {
  connected: { label: "已连接", dot: "is-ok" },
  pending_oauth: { label: "待授权", dot: "is-warn" },
  expired: { label: "已过期", dot: "is-warn" },
  revoked: { label: "已撤销", dot: "" },
};

const PROVIDER_NAME: Record<string, string> = {
  github: "GitHub",
  notion: "Notion",
  feishu: "飞书",
  generic_oauth2: "OAuth2",
};

const CAP_LABEL: Record<string, string> = {
  browser_isolated: "隔离浏览器",
  takeover_active: "人工接管中",
  shell: "本机命令",
  ollama: "本地模型隧道",
};

function summarizeAccountMeta(meta: Record<string, unknown> | undefined): string {
  if (!meta) return "";
  for (const key of ["login", "username", "name", "bot_name", "workspace_name", "email", "user"]) {
    const val = meta[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "";
}

export function ConnectorsTab() {
  const [subTab, setSubTab] = useState<"connectors" | "companion">("connectors");

  // Cloud connectors
  const [connectors, setConnectors] = useState<ConnectorRecord[]>([]);
  const [catalog, setCatalog] = useState<ConnectorCatalogItem[]>([]);
  const [connectorsLoading, setConnectorsLoading] = useState(true);
  const [connectorsError, setConnectorsError] = useState<string | null>(null);
  const [connectorNotice, setConnectorNotice] = useState<{
    text: string;
    linkUrl?: string;
    linkLabel?: string;
  } | null>(null);
  const [showAdd, setShowAdd] = useState(false);
  const [savingConn, setSavingConn] = useState(false);
  const [busyConnId, setBusyConnId] = useState<string | null>(null);
  const [newConn, setNewConn] = useState({
    provider: "github",
    label: "",
    auth_kind: "api_token" as ConnectorAuthKind,
    base_url: "https://api.github.com",
    api_token: "",
    app_id: "",
    app_secret: "",
    client_id: "",
    client_secret: "",
    scopes: "repo, notifications",
  });

  // Feishu two-way bot callback
  const [feishuBotCfg, setFeishuBotCfg] = useState<FeishuBotConfigResponse | null>(null);
  const [feishuBotOpen, setFeishuBotOpen] = useState(false);
  const [feishuBotSaving, setFeishuBotSaving] = useState(false);
  const [feishuBotSaved, flashFeishuBotSaved] = useSavedFlash();
  const [feishuBotVerToken, setFeishuBotVerToken] = useState("");
  const [feishuBotEncKey, setFeishuBotEncKey] = useState("");
  const [feishuBotOpenIds, setFeishuBotOpenIds] = useState("");
  const [feishuBotConnId, setFeishuBotConnId] = useState("");

  // PC Companion bridge
  const [bridgeStatus, setBridgeStatus] = useState<BridgeStatusResponse | null>(null);
  const [bridgeLoading, setBridgeLoading] = useState(true);
  const [bridgeError, setBridgeError] = useState<string | null>(null);
  const [rotatedToken, setRotatedToken] = useState<BridgeTokenResponse | null>(null);
  const [rotatingToken, setRotatingToken] = useState(false);
  const [disconnectingBridge, setDisconnectingBridge] = useState(false);
  const [copiedCmd, setCopiedCmd] = useState(false);

  const loadConnectors = useCallback(async () => {
    setConnectorsLoading(true);
    setConnectorsError(null);
    try {
      const [res, botRes] = await Promise.all([
        api.listConnectors(),
        api.getFeishuBotConfig().catch(() => null),
      ]);
      setConnectors(res.connectors || []);
      setCatalog(res.catalog || []);
      if (botRes) {
        setFeishuBotCfg(botRes);
        setFeishuBotOpenIds((botRes.allowed_open_ids || []).join(", "));
        setFeishuBotConnId(botRes.connector_id || "");
      }
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "加载连接器失败");
    } finally {
      setConnectorsLoading(false);
    }
  }, []);

  const loadBridge = useCallback(async () => {
    setBridgeLoading(true);
    setBridgeError(null);
    try {
      const res = await api.getBridgeStatus();
      setBridgeStatus(res);
    } catch (err) {
      setBridgeError(err instanceof Error ? err.message : "加载本机浏览器状态失败");
    } finally {
      setBridgeLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadConnectors();
    void loadBridge();
  }, [loadConnectors, loadBridge]);

  const catalogItems = catalog.length > 0 ? catalog : FALLBACK_CATALOG;
  const activeCatalog =
    catalogItems.find((item) => item.provider === newConn.provider) ?? catalogItems[0];

  const selectProvider = (providerKey: string) => {
    const meta = catalogItems.find((item) => item.provider === providerKey) ?? catalogItems[0];
    const nextAuthKind: ConnectorAuthKind = meta.auth_kinds.includes("api_token")
      ? "api_token"
      : meta.auth_kinds[0] ?? "oauth2_pkce";
    setNewConn({
      provider: meta.provider,
      label: "",
      auth_kind: nextAuthKind,
      base_url: meta.default_base_url || "",
      api_token: "",
      app_id: "",
      app_secret: "",
      client_id: "",
      client_secret: "",
      scopes: (meta.default_scopes || []).join(", "),
    });
    setConnectorsError(null);
  };

  const handleLaunchOAuth = async (connectorId: string) => {
    setBusyConnId(connectorId);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      const res = await api.startConnectorOAuth(connectorId);
      let safeUrl = "";
      try {
        const parsed = new URL(res.authorize_url);
        if (parsed.protocol === "https:" || parsed.protocol === "http:") {
          safeUrl = parsed.toString();
        }
      } catch {
        // invalid URL
      }
      if (!safeUrl) {
        setConnectorsError("服务端返回的授权地址无效");
        return;
      }
      const win = window.open(safeUrl, "_blank", "noopener,noreferrer");
      setConnectorNotice({
        text: win ? "已在新标签页打开授权页面，完成后请刷新状态。" : "弹窗被拦截，请手动打开授权链接。",
        linkUrl: safeUrl,
        linkLabel: "前往授权",
      });
      await loadConnectors();
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "启动授权失败");
    } finally {
      setBusyConnId(null);
    }
  };

  const handleCreateConnector = async (e: FormEvent) => {
    e.preventDefault();
    const label = newConn.label.trim();
    if (!label) return;
    if (
      newConn.auth_kind === "api_token" &&
      newConn.provider === "feishu" &&
      !newConn.api_token.trim() &&
      !(newConn.app_id.trim() && newConn.app_secret.trim())
    ) {
      setConnectorsError("请填写飞书 App ID 与 App Secret，或直接填写 Tenant Token。");
      return;
    }
    setSavingConn(true);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      const scopes = newConn.scopes
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await api.createConnector({
        provider: newConn.provider,
        label,
        auth_kind: newConn.auth_kind,
        ...(newConn.base_url.trim() ? { base_url: newConn.base_url.trim() } : {}),
        ...(newConn.api_token.trim() ? { api_token: newConn.api_token.trim() } : {}),
        ...(newConn.app_id.trim() ? { app_id: newConn.app_id.trim() } : {}),
        ...(newConn.app_secret.trim() ? { app_secret: newConn.app_secret.trim() } : {}),
        ...(newConn.client_id.trim() ? { client_id: newConn.client_id.trim() } : {}),
        ...(newConn.client_secret.trim() ? { client_secret: newConn.client_secret.trim() } : {}),
        ...(scopes.length > 0 ? { scopes } : {}),
      });
      setNewConn((prev) => ({
        ...prev,
        label: "",
        api_token: "",
        app_id: "",
        app_secret: "",
        client_id: "",
        client_secret: "",
      }));
      setShowAdd(false);
      await loadConnectors();

      if (newConn.auth_kind === "oauth2_pkce") {
        await handleLaunchOAuth(created.id);
      } else {
        setConnectorNotice({ text: `已添加「${created.label}」，可点击测试验证连通性。` });
      }
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "添加连接器失败");
    } finally {
      setSavingConn(false);
    }
  };

  const handleTestConnector = async (item: ConnectorRecord) => {
    setBusyConnId(item.id);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      const res = await api.testConnector(item.id);
      await loadConnectors();
      setConnectorNotice({
        text: `${res.ok ? "连接正常" : "测试未通过"} · ${item.label}：${res.message}`,
      });
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : `测试「${item.label}」失败`);
    } finally {
      setBusyConnId(null);
    }
  };

  const handleDeleteConnector = async (item: ConnectorRecord) => {
    setBusyConnId(item.id);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      await api.deleteConnector(item.id);
      await loadConnectors();
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : `断开「${item.label}」失败`);
    } finally {
      setBusyConnId(null);
    }
  };

  const saveFeishuBotConfig = async (e: FormEvent) => {
    e.preventDefault();
    setFeishuBotSaving(true);
    setConnectorsError(null);
    try {
      const updated = await api.updateFeishuBotConfig({
        ...(feishuBotVerToken.trim() ? { verification_token: feishuBotVerToken.trim() } : {}),
        ...(feishuBotEncKey.trim() ? { encrypt_key: feishuBotEncKey.trim() } : {}),
        allowed_open_ids: feishuBotOpenIds,
        connector_id: feishuBotConnId.trim() || null,
      });
      setFeishuBotCfg(updated);
      setFeishuBotVerToken("");
      setFeishuBotEncKey("");
      setFeishuBotOpenIds((updated.allowed_open_ids || []).join(", "));
      setFeishuBotConnId(updated.connector_id || "");
      flashFeishuBotSaved();
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "保存飞书回调失败");
    } finally {
      setFeishuBotSaving(false);
    }
  };

  const handleRotateBridgeToken = async () => {
    setRotatingToken(true);
    setBridgeError(null);
    try {
      const res = await api.rotateBridgeToken();
      setRotatedToken(res);
      setCopiedCmd(false);
      await loadBridge();
    } catch (err) {
      setBridgeError(err instanceof Error ? err.message : "重置令牌失败");
    } finally {
      setRotatingToken(false);
    }
  };

  const handleDisconnectBridge = async () => {
    setDisconnectingBridge(true);
    setBridgeError(null);
    try {
      await api.disconnectBridge();
      await loadBridge();
    } catch (err) {
      setBridgeError(err instanceof Error ? err.message : "断开连接失败");
    } finally {
      setDisconnectingBridge(false);
    }
  };

  const fallbackWsUrl =
    typeof window !== "undefined"
      ? `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}/api/bridge/ws`
      : "wss://mordanours.site/api/bridge/ws";
  const companionCommand = `muse-companion --server ${
    rotatedToken?.ws_url_hint || fallbackWsUrl
  } --token ${rotatedToken?.token || "<YOUR_PAIRING_TOKEN>"} --allow-browser`;

  const handleCopyCommand = async () => {
    try {
      await navigator.clipboard.writeText(companionCommand);
      setCopiedCmd(true);
      setTimeout(() => setCopiedCmd(false), 2000);
    } catch {
      setBridgeError("剪贴板写入失败，请手动复制命令");
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl role="tablist" aria-label="连接器类型">
          <button
            type="button"
            role="tab"
            aria-selected={subTab === "connectors"}
            onClick={() => setSubTab("connectors")}
          >
            云端账号
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={subTab === "companion"}
            onClick={() => setSubTab("companion")}
          >
            本机浏览器
          </button>
        </SegmentedControl>
      </div>

      {subTab === "connectors" ? (
        <div className="space-y-6">
          <section className="space-y-3.5">
            <div className="section-head">
              <span className="name">
                云端账号
                {connectors.length > 0 && <span className="count">{connectors.length}</span>}
              </span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => void loadConnectors()}
                  className="btn-icon"
                  aria-label="刷新连接器"
                  title="刷新"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${connectorsLoading ? "animate-spin" : ""}`} />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setShowAdd((v) => !v);
                    setConnectorsError(null);
                  }}
                  className="btn-small"
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>添加</span>
                </button>
              </div>
            </div>

            <p className="hint">接入 GitHub、Notion、飞书等服务，写入操作均需你审批。</p>

            {connectorsError && <InlineAlert>{connectorsError}</InlineAlert>}

            {connectorNotice && (
              <InlineAlert tone="info">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>{connectorNotice.text}</span>
                  {connectorNotice.linkUrl && (
                    <a
                      href={connectorNotice.linkUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 font-medium text-ink underline underline-offset-2"
                    >
                      <span>{connectorNotice.linkLabel || "打开链接"}</span>
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
              </InlineAlert>
            )}

            {showAdd && (
              <form
                onSubmit={handleCreateConnector}
                className="anim-rise space-y-3 rounded-[14px] border border-line bg-oat p-4"
              >
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div>
                    <label className="field-label">服务类型</label>
                    <select
                      value={newConn.provider}
                      onChange={(e) => selectProvider(e.target.value)}
                      className="field !bg-canvas"
                    >
                      {catalogItems.map((item) => (
                        <option key={item.provider} value={item.provider}>
                          {item.name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="field-label">名称</label>
                    <input
                      value={newConn.label}
                      onChange={(e) => setNewConn((p) => ({ ...p, label: e.target.value }))}
                      placeholder={`如：我的 ${activeCatalog.name}`}
                      required
                      className="field !bg-canvas"
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <SegmentedControl>
                    {activeCatalog.auth_kinds.map((kind) => (
                      <button
                        key={kind}
                        type="button"
                        aria-pressed={newConn.auth_kind === kind}
                        onClick={() => setNewConn((p) => ({ ...p, auth_kind: kind }))}
                      >
                        {kind === "api_token" ? "API 令牌" : "OAuth 授权"}
                      </button>
                    ))}
                  </SegmentedControl>
                  {activeCatalog.token_help_url && newConn.auth_kind === "api_token" && (
                    <a
                      href={activeCatalog.token_help_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 text-[12px] text-muted underline underline-offset-2 hover:text-ink"
                    >
                      <span>获取凭据</span>
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>

                {newConn.auth_kind === "api_token" ? (
                  newConn.provider === "feishu" ? (
                    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                      <input
                        value={newConn.app_id}
                        onChange={(e) => setNewConn((p) => ({ ...p, app_id: e.target.value }))}
                        placeholder="飞书 App ID（cli_...）"
                        className="field num !bg-canvas text-[13px]"
                      />
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={newConn.app_secret}
                        onChange={(e) => setNewConn((p) => ({ ...p, app_secret: e.target.value }))}
                        placeholder="飞书 App Secret"
                        className="field num !bg-canvas text-[13px]"
                      />
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={newConn.api_token}
                        onChange={(e) => setNewConn((p) => ({ ...p, api_token: e.target.value }))}
                        placeholder="或直接填写 Tenant Access Token（可选）"
                        className="field num !bg-canvas text-[13px] sm:col-span-2"
                      />
                    </div>
                  ) : (
                    <input
                      type="password"
                      autoComplete="new-password"
                      value={newConn.api_token}
                      onChange={(e) => setNewConn((p) => ({ ...p, api_token: e.target.value }))}
                      placeholder={
                        newConn.provider === "github"
                          ? "GitHub Personal Access Token"
                          : newConn.provider === "notion"
                          ? "Notion Integration Token"
                          : "输入 API Token"
                      }
                      required
                      className="field num !bg-canvas text-[13px]"
                    />
                  )
                ) : (
                  <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                    <input
                      value={newConn.client_id}
                      onChange={(e) => setNewConn((p) => ({ ...p, client_id: e.target.value }))}
                      placeholder="Client ID（必填）"
                      required
                      className="field num !bg-canvas text-[13px]"
                    />
                    <input
                      type="password"
                      autoComplete="new-password"
                      value={newConn.client_secret}
                      onChange={(e) => setNewConn((p) => ({ ...p, client_secret: e.target.value }))}
                      placeholder="Client Secret（可选）"
                      className="field num !bg-canvas text-[13px]"
                    />
                    <input
                      value={newConn.scopes}
                      onChange={(e) => setNewConn((p) => ({ ...p, scopes: e.target.value }))}
                      placeholder="权限范围（逗号分隔，如 repo, notifications）"
                      className="field num !bg-canvas text-[13px] sm:col-span-2"
                    />
                  </div>
                )}

                <input
                  value={newConn.base_url}
                  onChange={(e) => setNewConn((p) => ({ ...p, base_url: e.target.value }))}
                  placeholder={activeCatalog.default_base_url || "接口地址（https://...）"}
                  className="field num !bg-canvas text-[13px]"
                />

                {(activeCatalog.read_actions.length > 0 ||
                  activeCatalog.write_actions.length > 0) && (
                  <MoreInfo summary="支持的操作">
                    {activeCatalog.read_actions.length > 0 && (
                      <div>只读：{activeCatalog.read_actions.join("、")}</div>
                    )}
                    {activeCatalog.write_actions.length > 0 && (
                      <div>需审批写入：{activeCatalog.write_actions.join("、")}</div>
                    )}
                  </MoreInfo>
                )}

                <div className="flex justify-end gap-2 pt-1">
                  <button type="button" onClick={() => setShowAdd(false)} className="btn-ghost">
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={savingConn || !newConn.label.trim()}
                    className="btn-primary"
                  >
                    {savingConn ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                    <span>{newConn.auth_kind === "oauth2_pkce" ? "保存并授权" : "保存"}</span>
                  </button>
                </div>
              </form>
            )}

            {connectorsLoading && connectors.length === 0 ? (
              <div className="space-y-2 py-2">
                <div className="skeleton h-12 w-full" />
                <div className="skeleton h-12 w-full" />
              </div>
            ) : connectors.length === 0 ? (
              <div className="empty">
                <div className="icon">
                  <Link2 className="h-4 w-4" />
                </div>
                <div className="title">还没有连接云端账号</div>
                <button type="button" onClick={() => setShowAdd(true)} className="btn-small mt-1">
                  <Plus className="h-3.5 w-3.5" />
                  <span>添加连接器</span>
                </button>
              </div>
            ) : (
              <div className="border-t border-line">
                {connectors.map((item) => {
                  const st = CONNECTOR_STATUS[item.status] ?? { label: item.status, dot: "" };
                  const accountLabel = summarizeAccountMeta(item.account_meta);
                  const isBusy = busyConnId === item.id;
                  const meta = [
                    PROVIDER_NAME[item.provider] || item.provider,
                    accountLabel || null,
                    item.token_masked || null,
                  ].filter(Boolean);

                  return (
                    <div key={item.id} className="list-row">
                      <span className={`dot ${st.dot}`} title={st.label} />
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[14px] font-medium text-ink">{item.label}</span>
                          <span className="text-[12px] text-subtle">{st.label}</span>
                        </div>
                        {meta.length > 0 && (
                          <div className="mt-0.5 truncate text-[12px] text-subtle">
                            {meta.join(" · ")}
                          </div>
                        )}
                      </div>

                      <div data-reveal className="flex shrink-0 items-center gap-1">
                        {item.auth_kind === "oauth2_pkce" &&
                          (item.status === "pending_oauth" || item.status === "expired") && (
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void handleLaunchOAuth(item.id)}
                              className="btn-small"
                            >
                              授权
                            </button>
                          )}
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void handleTestConnector(item)}
                          className="btn-ghost"
                        >
                          {isBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "测试"}
                        </button>
                        <ConfirmButton
                          label="断开"
                          confirmLabel="确认断开？"
                          disabled={isBusy}
                          onConfirm={() => handleDeleteConnector(item)}
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          {/* Feishu Two-Way DM Bot Callback */}
          <section className="space-y-3">
            <div className="section-head">
              <span className="name">
                飞书私聊机器人
                <span className="ml-1 inline-flex items-center gap-1.5 text-[12px] font-normal text-subtle">
                  <span className={`dot ${feishuBotCfg?.configured ? "is-ok" : ""}`} />
                  {feishuBotCfg?.configured ? "已启用" : "未配置"}
                </span>
              </span>
              <button
                type="button"
                onClick={() => setFeishuBotOpen((v) => !v)}
                className="btn-ghost"
              >
                {feishuBotOpen ? "收起" : "配置"}
              </button>
            </div>

            {feishuBotOpen && (
              <form
                onSubmit={saveFeishuBotConfig}
                className="anim-rise space-y-3 rounded-[14px] border border-line bg-oat p-4"
              >
                <div className="hint break-all">
                  回调地址：
                  <span className="num select-all text-ink">
                    {feishuBotCfg?.callback_url_hint || "加载中..."}
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <div>
                    <label className="field-label">验证令牌（Verification Token）</label>
                    <input
                      type="password"
                      autoComplete="new-password"
                      value={feishuBotVerToken}
                      onChange={(e) => setFeishuBotVerToken(e.target.value)}
                      placeholder={
                        feishuBotCfg?.has_verification_token
                          ? `已保存 (${feishuBotCfg.verification_token_masked})，留空不变`
                          : "必填"
                      }
                      className="field num !bg-canvas text-[13px]"
                    />
                  </div>
                  <div>
                    <label className="field-label">加密密钥（可选）</label>
                    <input
                      type="password"
                      autoComplete="new-password"
                      value={feishuBotEncKey}
                      onChange={(e) => setFeishuBotEncKey(e.target.value)}
                      placeholder={
                        feishuBotCfg?.has_encrypt_key
                          ? `已保存 (${feishuBotCfg.encrypt_key_masked})，留空不变`
                          : "Encrypt Key"
                      }
                      className="field num !bg-canvas text-[13px]"
                    />
                  </div>
                  <div>
                    <label className="field-label">本人 open_id 白名单</label>
                    <input
                      value={feishuBotOpenIds}
                      onChange={(e) => setFeishuBotOpenIds(e.target.value)}
                      placeholder="ou_xxx（多个用逗号分隔）"
                      className="field num !bg-canvas text-[13px]"
                    />
                  </div>
                  <div>
                    <label className="field-label">回发连接器</label>
                    <select
                      value={feishuBotConnId}
                      onChange={(e) => setFeishuBotConnId(e.target.value)}
                      className="field !bg-canvas"
                    >
                      <option value="">自动选用已连接的飞书</option>
                      {connectors
                        .filter((c) => c.provider === "feishu")
                        .map((c) => (
                          <option key={c.id} value={c.id}>
                            {c.label}
                          </option>
                        ))}
                    </select>
                  </div>
                </div>
                <div className="flex items-center justify-end gap-2.5 pt-1">
                  <SavedBadge visible={feishuBotSaved} />
                  <button type="submit" disabled={feishuBotSaving} className="btn-primary">
                    {feishuBotSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                    <span>保存回调</span>
                  </button>
                </div>
              </form>
            )}
          </section>
        </div>
      ) : (
        /* PC Companion */
        <section className="space-y-4">
          <div className="section-head">
            <span className="name">本机隔离浏览器</span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => void loadBridge()}
                className="btn-icon"
                aria-label="刷新状态"
                title="刷新"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${bridgeLoading ? "animate-spin" : ""}`} />
              </button>
              <ConfirmButton
                label="重置令牌"
                confirmLabel="确认重置？"
                disabled={rotatingToken}
                icon={<KeyRound className="h-3.5 w-3.5" />}
                onConfirm={handleRotateBridgeToken}
              />
              {bridgeStatus?.connected && (
                <ConfirmButton
                  label="断开"
                  confirmLabel="确认断开？"
                  disabled={disconnectingBridge}
                  icon={<Unplug className="h-3.5 w-3.5" />}
                  onConfirm={handleDisconnectBridge}
                />
              )}
            </div>
          </div>

          {bridgeError && <InlineAlert>{bridgeError}</InlineAlert>}

          <div className="space-y-4 rounded-[14px] border border-line bg-oat p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className={`dot ${bridgeStatus?.connected ? "is-live" : ""}`} />
                <span className="text-[14.5px] font-semibold text-ink">
                  {bridgeStatus?.connected
                    ? bridgeStatus.device_name || "个人电脑已连接"
                    : "未连接"}
                </span>
                {bridgeStatus?.os && <span className="chip">{bridgeStatus.os}</span>}
              </div>
              <span className="num text-[12px] text-subtle">
                {bridgeStatus?.last_heartbeat_at
                  ? `心跳 ${formatAgo(bridgeStatus.last_heartbeat_at)}`
                  : bridgeStatus?.has_token
                  ? `令牌 ${bridgeStatus.token_masked}`
                  : "未生成令牌"}
              </span>
            </div>

            {(() => {
              const caps = bridgeStatus?.capabilities || [];
              const list = [...caps];
              if (bridgeStatus?.browser_ready && !list.includes("browser_isolated")) {
                list.unshift("browser_isolated");
              }
              if (bridgeStatus?.takeover_active && !list.includes("takeover_active")) {
                list.push("takeover_active");
              }
              if (list.length === 0) return null;
              return (
                <div className="flex flex-wrap items-center gap-1.5">
                  {list.map((cap) => (
                    <span
                      key={cap}
                      className={
                        cap === "browser_isolated" || cap === "takeover_active"
                          ? "chip is-solid"
                          : "chip"
                      }
                    >
                      {CAP_LABEL[cap] || cap}
                    </span>
                  ))}
                </div>
              );
            })()}

            {rotatedToken && (
              <div className="space-y-1.5 rounded-[10px] bg-ink p-3.5 text-canvas">
                <div className="flex items-center justify-between text-[12px] text-faint">
                  <span>新配对令牌（仅显示一次）</span>
                  <span className="num">{rotatedToken.token_masked}</span>
                </div>
                <div className="num break-all text-[12.5px] select-all text-canvas">
                  {rotatedToken.token}
                </div>
              </div>
            )}

            <div className="space-y-2 border-t border-line pt-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12.5px] font-medium text-charcoal">启动命令</span>
                <button type="button" onClick={() => void handleCopyCommand()} className="btn-small">
                  {copiedCmd ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
                  <span>{copiedCmd ? "已复制" : "复制"}</span>
                </button>
              </div>
              <pre className="num m-0 whitespace-pre-wrap break-all rounded-[8px] border border-line-dark bg-ink px-3.5 py-2.5 text-[12px] leading-[1.6] text-canvas">
                {companionCommand}
              </pre>
            </div>

            <MoreInfo summary="工作原理与隐私说明">
              <p>登录密码、验证码与支付全程在本机隔离 Chrome 内由你操作，云端不保存明文 Cookie。</p>
              <p>
                配对后也可在「模型与预算」中新增 Ollama 服务商，将接口地址设为{" "}
                <span className="code-chip">bridge://ollama</span> 以调用本机模型。
              </p>
            </MoreInfo>
          </div>
        </section>
      )}
    </div>
  );
}
