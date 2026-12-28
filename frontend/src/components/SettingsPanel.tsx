import { FormEvent, Fragment, useCallback, useEffect, useRef, useState } from "react";
import {
  Check,
  Coins,
  Copy,
  Database,
  Download,
  ExternalLink,
  KeyRound,
  Laptop,
  Link2,
  Loader2,
  LogOut,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Send,
  Share2,
  Shield,
  Ticket,
  Trash2,
  Unplug,
  Users,
  X,
} from "lucide-react";
import { api } from "../lib/api";
import type {
  AuthUser,
  BridgeStatusResponse,
  BridgeTokenResponse,
  ConnectorAuthKind,
  ConnectorCatalogItem,
  ConnectorRecord,
  FeishuBotConfigResponse,
  InviteCodeItem,
  LLMProviderItem,
  ManagedUserItem,
  ProtocolType,
  ProviderTestResult,
  SearchProviderType,
  SettingsResponse,
  ShareModeType,
  UsageLogItem,
  VaultCredentialItem,
} from "../lib/types";

interface Props {
  settings: SettingsResponse | null;
  currentUser: AuthUser | null;
  onRefresh: () => Promise<void>;
  onLogout: () => void;
}

const PROTOCOL_LABEL: Record<ProtocolType, string> = {
  openai: "OPENAI COMPATIBLE",
  anthropic: "ANTHROPIC CLAUDE",
  ollama: "OLLAMA",
};

const FALLBACK_CONNECTOR_CATALOG: ConnectorCatalogItem[] = [
  {
    provider: "github",
    name: "GitHub",
    auth_kinds: ["api_token", "oauth2_pkce"],
    description: "仓库、Issue 与通知（支持 PAT 或 OAuth 2.1 PKCE）",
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
    description: "搜索、阅读与创建 Notion 页面",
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
    description: "读取任务与发送消息（App ID/Secret 或租户 Token）",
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
    description: "标准 RFC 7636 PKCE OAuth 2.1 SaaS / MCP 服务",
    default_base_url: "",
    default_scopes: [],
    read_actions: [],
    write_actions: [],
    token_help_url: "",
  },
];

const CONNECTOR_STATUS_META: Record<string, { label: string; isActive: boolean }> = {
  connected: { label: "CONNECTED", isActive: true },
  pending_oauth: { label: "PENDING OAUTH", isActive: false },
  expired: { label: "EXPIRED", isActive: false },
  revoked: { label: "REVOKED", isActive: false },
};

function summarizeAccountMeta(meta: Record<string, unknown> | undefined): string {
  if (!meta) return "";
  for (const key of ["login", "username", "name", "bot_name", "workspace_name", "email", "user"]) {
    const val = meta[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "";
}

type IntegrationTabKey = "connectors" | "companion";

type MemoryDocKey = "profile" | "persona" | "memory";

const MEMORY_DOC_TABS: {
  key: MemoryDocKey;
  label: string;
  title: string;
  savedMsg: string;
  placeholder: string;
}[] = [
  {
    key: "profile",
    label: "profile.md",
    title: "画像",
    savedMsg: "个人画像已保存",
    placeholder: "记录你的称呼、背景、长期目标与沟通偏好...",
  },
  {
    key: "persona",
    label: "persona.md",
    title: "人设",
    savedMsg: "AI 人设已保存",
    placeholder: "定义 AI 助手的角色定位、沟通语气与行为边界...",
  },
  {
    key: "memory",
    label: "memory.md",
    title: "记忆",
    savedMsg: "全局记忆已保存",
    placeholder: "沉淀跨空间通用的已确认事实、环境约定与决策备忘...",
  },
];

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
  const [testRes, setTestRes] = useState<ProviderTestResult | null>(null);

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
    } finally {
      setSaving(false);
    }
  };

  const runTest = async () => {
    setTesting(true);
    setTestRes(null);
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
      className={`rounded-[16px] bg-[#f5f4ed] border p-5 space-y-3.5 ${
        provider.is_default ? "border-[#141413]" : "border-[#dedcd1]"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          {provider.is_default && <span className="badge-new">DEFAULT</span>}
          {isAdmin && shareMode !== "none" && (
            <span className="inline-flex items-center gap-1 font-mono-label text-[10px] px-2 h-[20px] rounded-[4px] bg-[#141413] text-[#faf9f5]">
              <Share2 className="w-2.5 h-2.5" />
              <span>
                {shareMode === "all"
                  ? "SHARED · ALL"
                  : `SHARED · ${sharedUserIds.length} USERS`}
              </span>
            </span>
          )}
          <span className="text-[16px] font-bold text-[#141413] truncate">{provider.name}</span>
          <span className="code-chip">{PROTOCOL_LABEL[provider.protocol]}</span>
        </div>
        <div className="flex items-center gap-1.5">
          {!provider.is_default && (
            <button type="button" onClick={() => save(true)} className="btn-small">
              设为默认
            </button>
          )}
          <button
            type="button"
            onClick={async () => {
              if (!confirm(`删除服务商「${provider.name}」？`)) return;
              await api.deleteProvider(provider.id);
              await onDeleted();
            }}
            className="btn-icon"
            title="删除"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {provider.reachability_hint && (
        <div className="text-[12px] text-[#5e5d59] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3 py-2">
          {provider.reachability_hint}
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="显示名称"
          className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
        />
        <input
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          placeholder="Base URL"
          className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
        />
        <input
          value={fastModel}
          onChange={(e) => setFastModel(e.target.value)}
          placeholder="Fast 模型（摘要/测连）"
          className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
        />
        <input
          value={strongModel}
          onChange={(e) => setStrongModel(e.target.value)}
          placeholder="Strong 模型（主对话/派生）"
          className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
        />
      </div>

      {isAdmin && (
        <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 font-mono-label text-[10.5px] text-[#5e5d59]">
              <Share2 className="w-3 h-3 text-[#141413]" />
              <span>API 共享设置（管理员）</span>
            </span>
            <select
              value={shareMode}
              onChange={(e) => setShareMode(e.target.value as ShareModeType)}
              className="h-[30px] px-2.5 text-[12px] rounded-[6px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413]"
            >
              <option value="none">不共享（仅自己使用）</option>
              <option value="all">共享给所有 / 新用户</option>
              <option value="selected">共享给指定用户</option>
            </select>
          </div>
          {shareMode === "selected" && (
            <div className="pt-1">
              {shareableUsers.length === 0 ? (
                <div className="text-[12px] text-[#87867f]">
                  暂无普通成员，生成邀请码让朋友注册后可在此勾选。
                </div>
              ) : (
                <div className="flex flex-wrap gap-1.5">
                  {shareableUsers.map((u) => {
                    const checked = sharedUserIds.includes(u.id);
                    return (
                      <label
                        key={u.id}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[12px] border cursor-pointer transition-colors ${
                          checked
                            ? "bg-[#141413] text-[#faf9f5] border-[#141413]"
                            : "bg-[#f5f4ed] text-[#141413] border-[#dedcd1]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleSharedUser(u.id)}
                          className="sr-only"
                        />
                        <span>{u.display_name || u.username}</span>
                        <span className={`font-mono text-[10.5px] ${checked ? "opacity-75" : "text-[#87867f]"}`}>
                          @{u.username}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
            </div>
          )}
          <div className="text-[11.5px] text-[#87867f]">
            被共享成员无自有配置时自动使用此 API 并受各自额度限制；密钥仅在服务端调用，绝不下发前端；成员自有配置优先。
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <input
          type="password"
          autoComplete="new-password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          placeholder={
            provider.has_api_key
              ? `已加密保存 (${provider.api_key_masked})，留空保留`
              : provider.protocol === "ollama"
              ? "Ollama 通常无需 Key，可选填"
              : "输入 API Key（Fernet 加密落库）"
          }
          className="flex-1 min-w-[200px] h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
        />
        <button type="button" disabled={saving} onClick={() => save()} className="btn-secondary">
          <Save className="w-3.5 h-3.5" />
          <span>保存</span>
        </button>
        <button type="button" disabled={testing} onClick={runTest} className="btn-primary">
          {testing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
          <span>测试连接</span>
        </button>
      </div>

      {testRes && (
        <div
          className={`text-[12.5px] rounded-[8px] px-3.5 py-2.5 flex items-start gap-2 ${
            testRes.ok
              ? "bg-[#141413] text-[#faf9f5]"
              : "bg-[#e8e6dc] border border-[#c2c0b6] text-[#141413]"
          }`}
        >
          {testRes.ok ? (
            <Check className="w-4 h-4 shrink-0 mt-0.5" />
          ) : (
            <X className="w-4 h-4 shrink-0 mt-0.5" />
          )}
          <div className="min-w-0">
            {testRes.ok
              ? `连接成功（${testRes.latency_ms} ms · ${testRes.model}）：${testRes.reply_preview}`
              : `连接失败：${testRes.error_detail}`}
            {testRes.hint && <div className="mt-1 opacity-85">{testRes.hint}</div>}
          </div>
        </div>
      )}
    </div>
  );
}

export function SettingsPanel({ settings, currentUser, onRefresh, onLogout }: Props) {
  const isAdmin = currentUser?.role === "admin";
  const selfUserId = currentUser?.user_id || currentUser?.id || "";

  const [sftSaving, setSftSaving] = useState(false);
  const [sftExporting, setSftExporting] = useState<"openai" | "sharegpt" | null>(null);
  const [sftOnlyTools, setSftOnlyTools] = useState(false);
  const [searchProvider, setSearchProvider] = useState<SearchProviderType>("auto");
  const [searchKey, setSearchKey] = useState("");
  const [searxngUrl, setSearxngUrl] = useState("");
  const [feishuWebhook, setFeishuWebhook] = useState("");
  const [feishuSecret, setFeishuSecret] = useState("");
  const [barkUrl, setBarkUrl] = useState("");
  const [activeMemoryDoc, setActiveMemoryDoc] = useState<MemoryDocKey>("profile");
  const [memoryDocs, setMemoryDocs] = useState<Record<MemoryDocKey, string>>({
    profile: "",
    persona: "",
    memory: "",
  });
  const memoryDirtyRef = useRef<Record<MemoryDocKey, boolean>>({
    profile: false,
    persona: false,
    memory: false,
  });
  const [savingMemoryDoc, setSavingMemoryDoc] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [notifyTestMsg, setNotifyTestMsg] = useState<string | null>(null);
  const [showAddProv, setShowAddProv] = useState(false);
  const [newProv, setNewProv] = useState({
    name: "",
    protocol: "openai" as ProtocolType,
    base_url: "https://api.openai.com/v1",
    api_key: "",
    fast_model: "gpt-4o-mini",
    strong_model: "gpt-4o",
  });
  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");

  // Credential Vault state
  const [vaultItems, setVaultItems] = useState<VaultCredentialItem[]>([]);
  const [vaultLoading, setVaultLoading] = useState(false);
  const [vaultError, setVaultError] = useState<string | null>(null);
  const [showAddVault, setShowAddVault] = useState(false);
  const [newVault, setNewVault] = useState({
    label: "",
    domain: "",
    username: "",
    secret: "",
    notes: "",
  });
  const [savingVault, setSavingVault] = useState(false);

  // PC Companion Bridge & Cloud Connectors 2-tab state
  const [integrationTab, setIntegrationTab] = useState<IntegrationTabKey>("connectors");
  const [connectors, setConnectors] = useState<ConnectorRecord[]>([]);
  const [connectorCatalog, setConnectorCatalog] = useState<ConnectorCatalogItem[]>([]);
  const [connectorsLoading, setConnectorsLoading] = useState(false);
  const [connectorsError, setConnectorsError] = useState<string | null>(null);
  const [connectorNotice, setConnectorNotice] = useState<{
    text: string;
    linkUrl?: string;
    linkLabel?: string;
  } | null>(null);
  const [showAddConnector, setShowAddConnector] = useState(false);
  const [savingConnector, setSavingConnector] = useState(false);
  const [busyConnectorId, setBusyConnectorId] = useState<string | null>(null);
  const [feishuBotCfg, setFeishuBotCfg] = useState<FeishuBotConfigResponse | null>(null);
  const [feishuBotOpen, setFeishuBotOpen] = useState(false);
  const [feishuBotSaving, setFeishuBotSaving] = useState(false);
  const [feishuBotVerToken, setFeishuBotVerToken] = useState("");
  const [feishuBotEncKey, setFeishuBotEncKey] = useState("");
  const [feishuBotOpenIds, setFeishuBotOpenIds] = useState("");
  const [feishuBotConnId, setFeishuBotConnId] = useState("");
  const [newConnector, setNewConnector] = useState({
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

  const [bridgeStatus, setBridgeStatus] = useState<BridgeStatusResponse | null>(null);
  const [bridgeLoading, setBridgeLoading] = useState(false);
  const [bridgeError, setBridgeError] = useState<string | null>(null);
  const [rotatedToken, setRotatedToken] = useState<BridgeTokenResponse | null>(null);
  const [rotatingToken, setRotatingToken] = useState(false);
  const [disconnectingBridge, setDisconnectingBridge] = useState(false);
  const [copiedCmd, setCopiedCmd] = useState(false);

  // Admin Invite Codes & Users state
  const [invites, setInvites] = useState<InviteCodeItem[]>([]);
  const [managedUsers, setManagedUsers] = useState<ManagedUserItem[]>([]);
  const [adminLoading, setAdminLoading] = useState(false);
  const [adminError, setAdminError] = useState<string | null>(null);
  const [adminNotice, setAdminNotice] = useState<string | null>(null);
  const [newInviteLabel, setNewInviteLabel] = useState("");
  const [newInviteMaxUses, setNewInviteMaxUses] = useState(1);
  const [newInviteExpiresDays, setNewInviteExpiresDays] = useState(7);
  const [creatingInvite, setCreatingInvite] = useState(false);
  const [copiedInviteId, setCopiedInviteId] = useState<string | null>(null);
  const [busyInviteId, setBusyInviteId] = useState<string | null>(null);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [editingQuotaUserId, setEditingQuotaUserId] = useState<string | null>(null);
  const [quotaDraftValue, setQuotaDraftValue] = useState("3.00");
  const [quotaDraftUnlimited, setQuotaDraftUnlimited] = useState(false);
  const [expandedUsageUserId, setExpandedUsageUserId] = useState<string | null>(null);
  const [usageLogsByUser, setUsageLogsByUser] = useState<Record<string, UsageLogItem[]>>({});
  const [loadingUsageUserId, setLoadingUsageUserId] = useState<string | null>(null);

  const loadAdminData = useCallback(async () => {
    if (!isAdmin) return;
    setAdminLoading(true);
    setAdminError(null);
    try {
      const [invRes, usrRes] = await Promise.all([api.listInvites(), api.listUsers()]);
      setInvites(invRes.invites || []);
      setManagedUsers(usrRes.users || []);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "加载邀请码与用户列表失败");
    } finally {
      setAdminLoading(false);
    }
  }, [isAdmin]);

  const loadVault = useCallback(async () => {
    setVaultLoading(true);
    setVaultError(null);
    try {
      const res = await api.getVaultCredentials();
      setVaultItems(res.credentials || []);
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "加载凭据保险箱失败");
    } finally {
      setVaultLoading(false);
    }
  }, []);

  const loadConnectors = useCallback(async () => {
    setConnectorsLoading(true);
    setConnectorsError(null);
    try {
      const [res, botRes] = await Promise.all([
        api.listConnectors(),
        api.getFeishuBotConfig().catch(() => null),
      ]);
      setConnectors(res.connectors || []);
      setConnectorCatalog(res.catalog || []);
      if (botRes) {
        setFeishuBotCfg(botRes);
        setFeishuBotOpenIds((botRes.allowed_open_ids || []).join(", "));
        setFeishuBotConnId(botRes.connector_id || "");
      }
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "加载云端连接器失败");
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
      setBridgeError(err instanceof Error ? err.message : "加载 PC Companion 状态失败");
    } finally {
      setBridgeLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadVault();
    void loadConnectors();
    void loadBridge();
  }, [loadVault, loadConnectors, loadBridge]);

  useEffect(() => {
    if (isAdmin) {
      void loadAdminData();
    } else {
      setInvites([]);
      setManagedUsers([]);
    }
  }, [isAdmin, loadAdminData]);

  useEffect(() => {
    if (!settings) return;
    setSearchProvider(settings.search_provider);
    setSearxngUrl(settings.searxng_base_url);
    setFeishuWebhook(settings.feishu_webhook_url);
    setMemoryDocs((prev) => ({
      profile: memoryDirtyRef.current.profile ? prev.profile : settings.profile_md ?? "",
      persona: memoryDirtyRef.current.persona ? prev.persona : settings.persona_md ?? "",
      memory: memoryDirtyRef.current.memory ? prev.memory : settings.global_memory_md ?? "",
    }));
  }, [settings]);

  if (!settings) {
    return (
      <div className="h-full flex items-center justify-center font-mono-label text-[12px] text-[#87867f]">
        LOADING SETTINGS...
      </div>
    );
  }

  const toggleSftSetting = async (patch: {
    sft_logging_enabled?: boolean;
    sft_redact_pii?: boolean;
  }) => {
    setSftSaving(true);
    try {
      await api.updateSettings(patch);
      await onRefresh();
      setStatusMsg(
        patch.sft_logging_enabled !== undefined
          ? patch.sft_logging_enabled
            ? "已开启标准 SFT 轨迹落盘"
            : "已关闭标准 SFT 轨迹落盘"
          : patch.sft_redact_pii
          ? "已开启隐私 PII 自动脱敏"
          : "已关闭隐私 PII 脱敏（密钥仍强制脱敏）"
      );
      setTimeout(() => setStatusMsg(null), 2500);
    } catch (err) {
      setStatusMsg(err instanceof Error ? `更新失败：${err.message}` : "更新轨迹设置失败");
    } finally {
      setSftSaving(false);
    }
  };

  const handleExportSft = async (fmt: "openai" | "sharegpt") => {
    setSftExporting(fmt);
    try {
      await api.downloadSftExport(fmt, {
        only_succeeded: true,
        only_with_tools: sftOnlyTools,
      });
      setStatusMsg(`已导出 ${fmt.toUpperCase()} 格式 SFT JSONL`);
      setTimeout(() => setStatusMsg(null), 2500);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "导出失败");
    } finally {
      setSftExporting(null);
    }
  };

  const saveGeneral = async () => {
    try {
      await api.updateSettings({
        search_provider: searchProvider,
        ...(searchKey.trim() ? { search_api_key: searchKey.trim() } : {}),
        searxng_base_url: searxngUrl,
        feishu_webhook_url: feishuWebhook,
        ...(feishuSecret.trim() ? { feishu_secret: feishuSecret.trim() } : {}),
        ...(barkUrl.trim() ? { bark_url: barkUrl.trim() } : {}),
      });
      setSearchKey("");
      setFeishuSecret("");
      setBarkUrl("");
      await onRefresh();
      setStatusMsg("系统设置已保存");
      setTimeout(() => setStatusMsg(null), 2500);
    } catch (err) {
      setStatusMsg(err instanceof Error ? `保存失败：${err.message}` : "保存系统设置失败");
    }
  };

  const addProvider = async (e: FormEvent) => {
    e.preventDefault();
    if (!newProv.name.trim()) return;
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
  };

  const testNotify = async () => {
    setNotifyTestMsg("发送中...");
    try {
      const res = await api.testNotifications();
      setNotifyTestMsg(
        res.ok
          ? "测试通知已发出，请查看飞书 / Bark"
          : `未发送成功：${res.errors.join("; ") || "尚未配置 Webhook / Bark"}`
      );
    } catch (err) {
      setNotifyTestMsg(err instanceof Error ? err.message : "测试失败");
    }
  };

  const changePw = async (e: FormEvent) => {
    e.preventDefault();
    try {
      await api.changePassword(curPw, newPw);
      setCurPw("");
      setNewPw("");
      setStatusMsg("登录口令已更新");
      setTimeout(() => setStatusMsg(null), 2500);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : "口令修改失败");
    }
  };

  const handleCreateInvite = async (e: FormEvent) => {
    e.preventDefault();
    const maxUses = Math.max(1, Math.min(1000, Math.round(newInviteMaxUses || 1)));
    const expiresDays = Math.max(1, Math.min(365, Math.round(newInviteExpiresDays || 7)));
    setCreatingInvite(true);
    setAdminError(null);
    setAdminNotice(null);
    try {
      const created = await api.createInvite({
        ...(newInviteLabel.trim() ? { label: newInviteLabel.trim() } : {}),
        max_uses: maxUses,
        expires_days: expiresDays,
      });
      setNewInviteLabel("");
      setNewInviteMaxUses(1);
      setNewInviteExpiresDays(7);
      await loadAdminData();
      setAdminNotice(`已生成邀请码 ${created.code}`);
      setTimeout(() => setAdminNotice(null), 3500);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "生成邀请码失败");
    } finally {
      setCreatingInvite(false);
    }
  };

  const handleCopyInviteLink = async (inv: InviteCodeItem) => {
    const link = `${window.location.origin}/?invite=${encodeURIComponent(inv.code)}`;
    try {
      await navigator.clipboard.writeText(link);
      setCopiedInviteId(inv.id);
      setAdminError(null);
      setTimeout(() => setCopiedInviteId((cur) => (cur === inv.id ? null : cur)), 2000);
    } catch {
      setAdminError(`剪贴板写入失败，请手动复制邀请链接：${link}`);
    }
  };

  const handleRevokeInvite = async (inv: InviteCodeItem) => {
    if (!confirm(`确认撤销邀请码「${inv.code}」？撤销后将不可用于注册。`)) return;
    setBusyInviteId(inv.id);
    setAdminError(null);
    setAdminNotice(null);
    try {
      await api.deleteInvite(inv.id);
      await loadAdminData();
      setAdminNotice(`已撤销邀请码 ${inv.code}`);
      setTimeout(() => setAdminNotice(null), 2500);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "撤销邀请码失败");
    } finally {
      setBusyInviteId(null);
    }
  };

  const handleToggleUserEnabled = async (user: ManagedUserItem) => {
    const nextEnabled = !user.enabled;
    if (!nextEnabled && !confirm(`确认停用账户「${user.username}」？停用后该用户当前登录将立即失效。`)) {
      return;
    }
    setBusyUserId(user.id);
    setAdminError(null);
    setAdminNotice(null);
    try {
      await api.setUserEnabled(user.id, nextEnabled);
      await loadAdminData();
      setAdminNotice(`${nextEnabled ? "已启用" : "已停用"}账户 ${user.username}`);
      setTimeout(() => setAdminNotice(null), 2500);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "更新用户状态失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const openQuotaEditor = (user: ManagedUserItem) => {
    if (editingQuotaUserId === user.id) {
      setEditingQuotaUserId(null);
      return;
    }
    setEditingQuotaUserId(user.id);
    setQuotaDraftUnlimited(user.unlimited);
    setQuotaDraftValue(user.quota_cny !== null ? user.quota_cny.toFixed(2) : "3.00");
  };

  const handleSaveUserQuota = async (user: ManagedUserItem) => {
    setBusyUserId(user.id);
    setAdminError(null);
    setAdminNotice(null);
    try {
      if (quotaDraftUnlimited) {
        await api.updateUser(user.id, { unlimited_quota: true });
      } else {
        const parsed = Number(quotaDraftValue);
        if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100000) {
          setAdminError("请输入有效的额度金额（0 ~ 100000 元）");
          return;
        }
        await api.updateUser(user.id, { quota_cny: parsed, unlimited_quota: false });
      }
      setEditingQuotaUserId(null);
      await loadAdminData();
      setAdminNotice(
        quotaDraftUnlimited
          ? `已将 ${user.username} 设为不限额`
          : `已将 ${user.username} 额度调整为 ¥${Number(quotaDraftValue).toFixed(2)}`
      );
      setTimeout(() => setAdminNotice(null), 2500);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "调整用户额度失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleResetUserUsage = async (user: ManagedUserItem) => {
    if (!confirm(`确认重置成员「${user.username}」的已用额度（当前已用 ¥${(user.used_cny || 0).toFixed(4)}）？历史用量日志仍会保留。`)) {
      return;
    }
    setBusyUserId(user.id);
    setAdminError(null);
    setAdminNotice(null);
    try {
      await api.resetUserUsage(user.id);
      await loadAdminData();
      setAdminNotice(`已重置 ${user.username} 的已用额度`);
      setTimeout(() => setAdminNotice(null), 2500);
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "重置已用额度失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleToggleUserUsageLogs = async (user: ManagedUserItem) => {
    if (expandedUsageUserId === user.id) {
      setExpandedUsageUserId(null);
      return;
    }
    setExpandedUsageUserId(user.id);
    setLoadingUsageUserId(user.id);
    setAdminError(null);
    try {
      const res = await api.getUserUsage(user.id, 30);
      setUsageLogsByUser((prev) => ({ ...prev, [user.id]: res.logs || [] }));
    } catch (err) {
      setAdminError(err instanceof Error ? err.message : "加载用户用量明细失败");
    } finally {
      setLoadingUsageUserId(null);
    }
  };

  const addVaultCredential = async (e: FormEvent) => {
    e.preventDefault();
    if (!newVault.label.trim() || !newVault.secret.trim()) return;
    setSavingVault(true);
    setVaultError(null);
    try {
      await api.createVaultCredential({
        label: newVault.label.trim(),
        domain: newVault.domain.trim(),
        username: newVault.username.trim(),
        secret: newVault.secret,
        notes: newVault.notes.trim(),
      });
      setNewVault({ label: "", domain: "", username: "", secret: "", notes: "" });
      setShowAddVault(false);
      await loadVault();
      setStatusMsg("凭据已加密存入保险箱");
      setTimeout(() => setStatusMsg(null), 2500);
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "添加凭据失败");
    } finally {
      setSavingVault(false);
    }
  };

  const removeVaultCredential = async (item: VaultCredentialItem) => {
    if (!confirm(`确认从保险箱删除凭据「${item.label}」？`)) return;
    setVaultError(null);
    try {
      await api.deleteVaultCredential(item.id);
      await loadVault();
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "删除凭据失败");
    }
  };

  const catalogItems =
    connectorCatalog.length > 0 ? connectorCatalog : FALLBACK_CONNECTOR_CATALOG;
  const activeCatalogItem =
    catalogItems.find((item) => item.provider === newConnector.provider) ?? catalogItems[0];

  const selectConnectorProvider = (providerKey: string) => {
    const meta = catalogItems.find((item) => item.provider === providerKey) ?? catalogItems[0];
    const nextAuthKind: ConnectorAuthKind = meta.auth_kinds.includes("api_token")
      ? "api_token"
      : meta.auth_kinds[0] ?? "oauth2_pkce";
    setNewConnector({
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
    setBusyConnectorId(connectorId);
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
        setConnectorsError("服务端返回的 OAuth 授权地址无效（仅允许 http/https）");
        return;
      }
      const win = window.open(safeUrl, "_blank", "noopener,noreferrer");
      setConnectorNotice({
        text: win
          ? "已在新标签页打开 OAuth 2.1 PKCE 授权页面，完成授权后请点击刷新状态。"
          : "浏览器阻止了弹窗，请手动点击下方链接完成 OAuth 授权。",
        linkUrl: safeUrl,
        linkLabel: "打开授权页面",
      });
      await loadConnectors();
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "启动 OAuth 授权失败");
    } finally {
      setBusyConnectorId(null);
    }
  };

  const handleCreateConnector = async (e: FormEvent) => {
    e.preventDefault();
    const label = newConnector.label.trim();
    if (!label) return;
    if (
      newConnector.auth_kind === "api_token" &&
      newConnector.provider === "feishu" &&
      !newConnector.api_token.trim() &&
      !(newConnector.app_id.trim() && newConnector.app_secret.trim())
    ) {
      setConnectorsError("请填写飞书 App ID 与 App Secret，或直接填写 Tenant Access Token。");
      return;
    }
    setSavingConnector(true);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      const scopes = newConnector.scopes
        .split(/[\s,]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await api.createConnector({
        provider: newConnector.provider,
        label,
        auth_kind: newConnector.auth_kind,
        ...(newConnector.base_url.trim() ? { base_url: newConnector.base_url.trim() } : {}),
        ...(newConnector.api_token.trim() ? { api_token: newConnector.api_token.trim() } : {}),
        ...(newConnector.app_id.trim() ? { app_id: newConnector.app_id.trim() } : {}),
        ...(newConnector.app_secret.trim() ? { app_secret: newConnector.app_secret.trim() } : {}),
        ...(newConnector.client_id.trim() ? { client_id: newConnector.client_id.trim() } : {}),
        ...(newConnector.client_secret.trim()
          ? { client_secret: newConnector.client_secret.trim() }
          : {}),
        ...(scopes.length > 0 ? { scopes } : {}),
      });
      setNewConnector((prev) => ({
        ...prev,
        label: "",
        api_token: "",
        app_id: "",
        app_secret: "",
        client_id: "",
        client_secret: "",
      }));
      setShowAddConnector(false);
      await loadConnectors();

      if (newConnector.auth_kind === "oauth2_pkce") {
        await handleLaunchOAuth(created.id);
      } else {
        setConnectorNotice({
          text: `已保存连接器「${created.label}」，可点击「测试」验证连通性。`,
        });
      }
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "添加连接器失败");
    } finally {
      setSavingConnector(false);
    }
  };

  const saveFeishuBotConfig = async (e: FormEvent) => {
    e.preventDefault();
    setFeishuBotSaving(true);
    setConnectorsError(null);
    setConnectorNotice(null);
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
      setConnectorNotice({ text: "已保存飞书双向私聊机器人回调配置。" });
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : "保存飞书机器人回调配置失败");
    } finally {
      setFeishuBotSaving(false);
    }
  };

  const handleTestConnector = async (item: ConnectorRecord) => {
    setBusyConnectorId(item.id);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      const res = await api.testConnector(item.id);
      await loadConnectors();
      setConnectorNotice({
        text: `${res.ok ? "测试成功" : "测试未通过"} · ${item.label}：${res.message}`,
      });
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : `测试「${item.label}」失败`);
    } finally {
      setBusyConnectorId(null);
    }
  };

  const handleDeleteConnector = async (item: ConnectorRecord) => {
    if (!confirm(`确认断开并删除连接器「${item.label}」？`)) return;
    setBusyConnectorId(item.id);
    setConnectorsError(null);
    setConnectorNotice(null);
    try {
      await api.deleteConnector(item.id);
      await loadConnectors();
      setConnectorNotice({ text: `已断开连接器「${item.label}」` });
    } catch (err) {
      setConnectorsError(err instanceof Error ? err.message : `断开「${item.label}」失败`);
    } finally {
      setBusyConnectorId(null);
    }
  };

  const handleRotateBridgeToken = async () => {
    if (
      bridgeStatus?.has_token &&
      !confirm("重置配对 Token 将使旧 Token 立即失效，确定生成新 Token？")
    ) {
      return;
    }
    setRotatingToken(true);
    setBridgeError(null);
    try {
      const res = await api.rotateBridgeToken();
      setRotatedToken(res);
      setCopiedCmd(false);
      await loadBridge();
    } catch (err) {
      setBridgeError(err instanceof Error ? err.message : "生成配对 Token 失败");
    } finally {
      setRotatingToken(false);
    }
  };

  const handleDisconnectBridge = async () => {
    if (!confirm("确定断开当前在线的 PC Companion 会话？")) return;
    setDisconnectingBridge(true);
    setBridgeError(null);
    try {
      await api.disconnectBridge();
      await loadBridge();
      setStatusMsg("已断开 PC Companion 连接");
      setTimeout(() => setStatusMsg(null), 2500);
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
      setBridgeError("浏览器剪贴板写入失败，请手动复制上方命令");
    }
  };

  return (
    <div className="h-full overflow-y-auto bg-[#faf9f5] px-5 sm:px-8 py-6 pb-12">
      <div className="max-w-[820px] mx-auto space-y-8">
        <div className="pb-4 border-b border-[#dedcd1] flex flex-wrap items-end justify-between gap-3">
          <div className="min-w-0">
            <div className="font-mono-label text-[11px] text-[#87867f]">
              BYOK · SEARCH · NOTIFICATIONS · PROFILE
            </div>
            <h2 className="text-[24px] font-bold text-[#141413] mt-1">系统设置</h2>
            <p className="font-serif-editorial text-[14px] text-[#5e5d59] mt-0.5">
              全部密钥经 Fernet 加密存储于 SQLite，接口读取一律脱敏掩码返回。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            {currentUser && (
              <div
                className="inline-flex items-center gap-2 h-[36px] px-3 rounded-full bg-[#f5f4ed] border border-[#dedcd1]"
                title={`@${currentUser.username}`}
              >
                <span className="text-[13px] font-medium text-[#141413] max-w-[160px] truncate">
                  {currentUser.display_name || currentUser.username}
                </span>
                <span
                  className={
                    currentUser.role === "admin"
                      ? "badge-new !h-[18px] !px-1.5 !text-[10px]"
                      : "font-mono-label text-[10px] px-1.5 h-[18px] inline-flex items-center rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]"
                  }
                >
                  {currentUser.role === "admin" ? "ADMIN" : "USER"}
                </span>
              </div>
            )}
            <button type="button" onClick={onLogout} className="btn-secondary">
              <LogOut className="w-3.5 h-3.5" />
              <span>退出登录</span>
            </button>
          </div>
        </div>

        {statusMsg && (
          <div className="bg-[#141413] text-[#faf9f5] rounded-[8px] px-4 py-2.5 text-[13px]">
            {statusMsg}
          </div>
        )}

        {/* User API Quota & Shared Provider Status */}
        {settings.quota && (
          <section className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-6 space-y-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Coins className="w-3.5 h-3.5 text-[#141413]" />
                <span className="font-mono-label text-[11px] text-[#141413]">
                  API QUOTA · 共享额度与用量
                </span>
              </div>
              <div className="flex items-center gap-1.5">
                {settings.quota.unlimited ? (
                  <span className="badge-new">UNLIMITED</span>
                ) : settings.quota.exceeded ? (
                  <span className="font-mono-label text-[10px] px-2 h-[20px] inline-flex items-center rounded-[4px] bg-[#141413] text-[#faf9f5]">
                    QUOTA EXHAUSTED
                  </span>
                ) : (
                  <span className="font-mono text-[12px] text-[#5e5d59]">
                    剩余 ¥{(settings.quota.remaining_cny ?? 0).toFixed(4)} / ¥
                    {(settings.quota.quota_cny ?? 0).toFixed(2)}
                  </span>
                )}
              </div>
            </div>

            {!settings.quota.unlimited && (
              <>
                <div className="h-[4px] bg-[#e8e6dc] overflow-hidden">
                  <div
                    className="h-full bg-[#141413] transition-all"
                    style={{
                      width: `${Math.min(
                        100,
                        settings.quota.quota_cny && settings.quota.quota_cny > 0
                          ? (settings.quota.used_cny / settings.quota.quota_cny) * 100
                          : settings.quota.exceeded
                          ? 100
                          : 0
                      )}%`,
                    }}
                  />
                </div>
                <div className="grid grid-cols-3 gap-2.5">
                  <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                    <div className="font-mono-label text-[10px] text-[#87867f]">已用额度</div>
                    <div className="font-mono text-[16px] font-bold text-[#141413] mt-0.5">
                      ¥{settings.quota.used_cny.toFixed(4)}
                    </div>
                  </div>
                  <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                    <div className="font-mono-label text-[10px] text-[#87867f]">剩余额度</div>
                    <div className="font-mono text-[16px] font-bold text-[#141413] mt-0.5">
                      ¥{(settings.quota.remaining_cny ?? 0).toFixed(4)}
                    </div>
                  </div>
                  <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                    <div className="font-mono-label text-[10px] text-[#87867f]">总额度</div>
                    <div className="font-mono text-[16px] font-bold text-[#141413] mt-0.5">
                      ¥{(settings.quota.quota_cny ?? 0).toFixed(2)}
                    </div>
                  </div>
                </div>
              </>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#5e5d59]">
              <span>
                {settings.quota.unlimited
                  ? "管理员 / 不限额账户 · 仅统计用量，不拦截调用。"
                  : "按 DeepSeek 官方峰谷价（工作日 9-12 / 14-18 高峰，其余半价）折算人民币计费。"}
              </span>
              <span className="font-mono text-[11.5px] text-[#87867f]">
                今日 ¥{settings.quota.today_cost_cny.toFixed(4)} · 累计{" "}
                {settings.quota.total_calls} 次 / {settings.quota.total_tokens.toLocaleString()} tok
              </span>
            </div>

            {settings.quota.exceeded && (
              <div className="rounded-[8px] bg-[#e8e6dc] border border-[#c2c0b6] border-l-2 border-l-[#141413] px-3.5 py-2 text-[12.5px] text-[#141413]">
                共享 API 额度已用完，请联系管理员调整额度或重置已用；你也可以在下方配置自己的 API Key（自有配置优先，不消耗共享额度）。
              </div>
            )}

            {settings.shared_provider?.available && (
              <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5 text-[12.5px] text-[#141413] flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <span className="font-semibold">
                    {settings.shared_provider.using_shared
                      ? "当前正在使用管理员共享 API："
                      : "管理员已共享 API（当前优先使用你的自有配置）："}
                  </span>
                  <span>{settings.shared_provider.name}</span>
                  {settings.shared_provider.strong_model && (
                    <span className="font-mono text-[11.5px] text-[#5e5d59] ml-1.5">
                      ({settings.shared_provider.fast_model} / {settings.shared_provider.strong_model})
                    </span>
                  )}
                </div>
                <span className="font-mono-label text-[10px] px-2 h-[20px] inline-flex items-center rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]">
                  {settings.shared_provider.using_shared ? "SHARED ACTIVE" : "OWN KEY PRIORITY"}
                </span>
              </div>
            )}
          </section>
        )}
        {/* BYOK Providers */}
        <section className="space-y-4">
          <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between">
            <span className="font-mono-label text-[12px] text-[#141413]">
              {String(settings.providers.length).padStart(2, "0")}{" "}
              <span className="text-[#87867f]">BYOK PROVIDERS</span>
            </span>
            <button type="button" onClick={() => setShowAddProv((v) => !v)} className="btn-small">
              <Plus className="w-3.5 h-3.5" />
              <span>添加服务商</span>
            </button>
          </div>

          {showAddProv && (
            <form
              onSubmit={addProvider}
              className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-5 space-y-3"
            >
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <input
                  value={newProv.name}
                  onChange={(e) => setNewProv({ ...newProv, name: e.target.value })}
                  placeholder="名称，如 硅基流动 / 火山豆包"
                  className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <select
                  value={newProv.protocol}
                  onChange={(e) => setNewProv({ ...newProv, protocol: e.target.value as ProtocolType })}
                  className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                >
                  <option value="openai">OpenAI 兼容</option>
                  <option value="anthropic">Anthropic Claude</option>
                  <option value="ollama">Ollama (本地/隧道)</option>
                </select>
                <input
                  value={newProv.base_url}
                  onChange={(e) => setNewProv({ ...newProv, base_url: e.target.value })}
                  placeholder="Base URL"
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  type="password"
                  autoComplete="new-password"
                  value={newProv.api_key}
                  onChange={(e) => setNewProv({ ...newProv, api_key: e.target.value })}
                  placeholder="API Key"
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  value={newProv.fast_model}
                  onChange={(e) => setNewProv({ ...newProv, fast_model: e.target.value })}
                  placeholder="Fast 模型"
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  value={newProv.strong_model}
                  onChange={(e) => setNewProv({ ...newProv, strong_model: e.target.value })}
                  placeholder="Strong 模型"
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                {newProv.protocol === "ollama" ? (
                  <span className="text-[12px] text-[#5e5d59]">
                    通过 PC Companion 隧道调用个人电脑 Ollama 时，Base URL 可填{" "}
                    <span className="code-chip">bridge://ollama</span>
                  </span>
                ) : (
                  <span />
                )}
                <div className="flex justify-end gap-2">
                  <button type="button" onClick={() => setShowAddProv(false)} className="btn-small">
                    取消
                  </button>
                  <button type="submit" className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]">
                    创建
                  </button>
                </div>
              </div>
            </form>
          )}

          <div className="space-y-4">
            {settings.providers.map((p) => (
              <ProviderCard
                key={p.id}
                provider={p}
                isAdmin={isAdmin}
                shareableUsers={managedUsers.filter((u) => u.role !== "admin")}
                onSaved={onRefresh}
                onDeleted={onRefresh}
              />
            ))}
          </div>
        </section>

        {/* Mini Sentinel Credential Vault */}
        <section className="space-y-4">
          <div className="pb-2.5 border-b border-[#dedcd1] flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <Shield className="w-3.5 h-3.5 text-[#141413] shrink-0" />
              <span className="font-mono-label text-[12px] text-[#141413] truncate">
                {String(vaultItems.length).padStart(2, "0")}{" "}
                <span className="text-[#87867f]">MINI SENTINEL · CREDENTIAL VAULT</span>
              </span>
            </div>
            <button
              type="button"
              onClick={() => setShowAddVault((v) => !v)}
              className="btn-small shrink-0"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>新增凭据</span>
            </button>
          </div>

          <p className="font-serif-editorial text-[14px] text-[#5e5d59]">
            Fernet 加密保存网站/API 账号与密钥，列表仅展示脱敏掩码；Agent 每次调用均受 Sentinel L2 审批门控保护。
          </p>

          {vaultError && (
            <div className="text-[12.5px] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3.5 py-2.5 text-[#141413]">
              {vaultError}
            </div>
          )}

          {showAddVault && (
            <form
              onSubmit={addVaultCredential}
              className="bg-[#f5f4ed] border border-[#dedcd1] rounded-[16px] p-5 space-y-3"
            >
              <div className="font-mono-label text-[11px] text-[#5e5d59]">
                NEW VAULT CREDENTIAL · ENCRYPTED AT REST
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <input
                  value={newVault.label}
                  onChange={(e) => setNewVault({ ...newVault, label: e.target.value })}
                  placeholder="凭据名称（必填），如 GitHub PAT / 教务系统"
                  required
                  className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  value={newVault.domain}
                  onChange={(e) => setNewVault({ ...newVault, domain: e.target.value })}
                  placeholder="适用域名/服务（可选），如 github.com"
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  value={newVault.username}
                  onChange={(e) => setNewVault({ ...newVault, username: e.target.value })}
                  autoComplete="username"
                  placeholder="用户名 / 账号（可选）"
                  className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
                <input
                  type="password"
                  autoComplete="new-password"
                  value={newVault.secret}
                  onChange={(e) => setNewVault({ ...newVault, secret: e.target.value })}
                  placeholder="密码 / Token / Secret（必填）"
                  required
                  className="h-[36px] px-3 text-[13px] font-mono rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
                />
              </div>
              <input
                value={newVault.notes}
                onChange={(e) => setNewVault({ ...newVault, notes: e.target.value })}
                placeholder="用途备注（可选，Agent 可见，请勿在此填密钥）"
                className="w-full h-[36px] px-3 text-[13px] rounded-[8px] bg-[#faf9f5] border border-[#dedcd1]"
              />
              <div className="flex justify-end gap-2">
                <button type="button" onClick={() => setShowAddVault(false)} className="btn-small">
                  取消
                </button>
                <button
                  type="submit"
                  disabled={savingVault || !newVault.label.trim() || !newVault.secret.trim()}
                  className="btn-primary !h-[28px] !px-4 !text-[13px] !rounded-[8px]"
                >
                  {savingVault ? "加密保存中..." : "加密存入"}
                </button>
              </div>
            </form>
          )}

          {vaultLoading && vaultItems.length === 0 ? (
            <div className="py-4 font-mono-label text-[11px] text-[#87867f]">
              LOADING CREDENTIAL VAULT...
            </div>
          ) : vaultItems.length === 0 ? (
            <div className="rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] px-4 py-4 text-[13px] text-[#5e5d59]">
              凭据保险箱暂无记录。
            </div>
          ) : (
            <div className="border-t border-[#dedcd1]">
              {vaultItems.map((item) => (
                <div
                  key={item.id}
                  className="py-3.5 border-b border-[#dedcd1] flex items-start justify-between gap-3"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <KeyRound className="w-3.5 h-3.5 text-[#141413] shrink-0" />
                      <span className="text-[14px] font-semibold text-[#141413]">{item.label}</span>
                      {item.domain && <span className="code-chip">{item.domain}</span>}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[12px] text-[#5e5d59]">
                      {item.username_masked && (
                        <span>
                          账号：<span className="font-mono text-[#141413]">{item.username_masked}</span>
                        </span>
                      )}
                      {item.has_secret && (
                        <span>
                          密钥：<span className="font-mono text-[#141413]">{item.secret_masked}</span>
                        </span>
                      )}
                    </div>
                    {item.notes && <div className="text-[12.5px] text-[#5e5d59]">{item.notes}</div>}
                  </div>
                  <button
                    type="button"
                    onClick={() => removeVaultCredential(item)}
                    className="btn-icon shrink-0"
                    title="删除凭据"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Cloud Connectors & PC Companion (Compact 2-Tab Card) */}
        <section className="space-y-3.5">
          <div className="pb-2.5 border-b border-[#dedcd1] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              {integrationTab === "connectors" ? (
                <Link2 className="w-3.5 h-3.5 text-[#141413] shrink-0" />
              ) : (
                <Laptop className="w-3.5 h-3.5 text-[#141413] shrink-0" />
              )}
              <span className="font-mono-label text-[12px] text-[#141413] truncate">
                {integrationTab === "connectors"
                  ? "CLOUD CONNECTORS · 云端连接器"
                  : "PC COMPANION · 本机隔离浏览器"}
              </span>
            </div>
            <div
              className="flex flex-wrap items-center gap-1.5"
              role="tablist"
              aria-label="连接器与本机浏览器切换"
            >
              <button
                type="button"
                role="tab"
                aria-selected={integrationTab === "connectors"}
                onClick={() => setIntegrationTab("connectors")}
                className={integrationTab === "connectors" ? "nav-pill-active" : "nav-pill"}
              >
                云端连接器（OAuth / API）
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={integrationTab === "companion"}
                onClick={() => setIntegrationTab("companion")}
                className={integrationTab === "companion" ? "nav-pill-active" : "nav-pill"}
              >
                本机隔离浏览器（PC Companion）
              </button>
            </div>
          </div>

          {integrationTab === "connectors" ? (
            <div className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-mono-label text-[10.5px] text-[#5e5d59]">
                    {String(connectors.length).padStart(2, "0")} CONNECTED · ZERO BROWSER RAM · SENTINEL L2
                  </div>
                  <p className="font-serif-editorial text-[13.5px] text-[#5e5d59] mt-0.5">
                    接入 GitHub、Notion、飞书或通用 OAuth2；全部 Token 经 Fernet 加密存储，写操作均须审批。
                  </p>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => loadConnectors()}
                    className="btn-icon"
                    title="刷新连接器状态"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${connectorsLoading ? "animate-spin" : ""}`} />
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setShowAddConnector((v) => !v);
                      setConnectorsError(null);
                    }}
                    className="btn-small"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    <span>添加连接器</span>
                  </button>
                </div>
              </div>

              {connectorsError && (
                <div className="text-[12.5px] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3.5 py-2 text-[#141413]">
                  {connectorsError}
                </div>
              )}

              {connectorNotice && (
                <div className="text-[12.5px] bg-[#faf9f5] border border-[#c2c0b6] rounded-[8px] px-3.5 py-2 text-[#141413] flex flex-wrap items-center justify-between gap-2">
                  <span>{connectorNotice.text}</span>
                  {connectorNotice.linkUrl && (
                    <a
                      href={connectorNotice.linkUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 font-mono text-[11.5px] underline underline-offset-2 text-[#141413] shrink-0"
                    >
                      <span>{connectorNotice.linkLabel || "打开链接"}</span>
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                </div>
              )}

              {showAddConnector && (
                <form
                  onSubmit={handleCreateConnector}
                  className="rounded-[12px] bg-[#faf9f5] border border-[#dedcd1] p-4 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-mono-label text-[10.5px] text-[#5e5d59]">
                      NEW CONNECTOR · {activeCatalogItem.name.toUpperCase()}
                    </span>
                    {activeCatalogItem.token_help_url && newConnector.auth_kind === "api_token" && (
                      <a
                        href={activeCatalogItem.token_help_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 font-mono text-[11px] text-[#5e5d59] hover:text-[#141413] underline underline-offset-2"
                      >
                        <span>获取凭据</span>
                        <ExternalLink className="w-3 h-3" />
                      </a>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <select
                      value={newConnector.provider}
                      onChange={(e) => selectConnectorProvider(e.target.value)}
                      className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                    >
                      {catalogItems.map((item) => (
                        <option key={item.provider} value={item.provider}>
                          {item.name}（{item.provider}）
                        </option>
                      ))}
                    </select>

                    <input
                      value={newConnector.label}
                      onChange={(e) =>
                        setNewConnector((prev) => ({ ...prev, label: e.target.value }))
                      }
                      placeholder={`显示名称，如：我的 ${activeCatalogItem.name}`}
                      required
                      className="h-[34px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                    />
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {activeCatalogItem.auth_kinds.map((kind) => (
                        <button
                          key={kind}
                          type="button"
                          onClick={() =>
                            setNewConnector((prev) => ({ ...prev, auth_kind: kind }))
                          }
                          className={
                            newConnector.auth_kind === kind
                              ? "nav-pill-active !h-[26px] !px-2.5 !text-[11.5px] font-mono"
                              : "nav-pill !h-[26px] !px-2.5 !text-[11.5px] font-mono"
                          }
                        >
                          {kind === "api_token" ? "API Token" : "OAuth 2.1 PKCE"}
                        </button>
                      ))}
                    </div>
                    <span className="text-[11.5px] text-[#87867f] truncate max-w-full">
                      {activeCatalogItem.description}
                    </span>
                  </div>

                  {newConnector.auth_kind === "api_token" ? (
                    newConnector.provider === "feishu" ? (
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        <input
                          value={newConnector.app_id}
                          onChange={(e) =>
                            setNewConnector((prev) => ({ ...prev, app_id: e.target.value }))
                          }
                          placeholder="飞书 App ID（cli_...）"
                          className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                        />
                        <input
                          type="password"
                          autoComplete="new-password"
                          value={newConnector.app_secret}
                          onChange={(e) =>
                            setNewConnector((prev) => ({ ...prev, app_secret: e.target.value }))
                          }
                          placeholder="飞书 App Secret（加密保存）"
                          className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                        />
                        <input
                          type="password"
                          autoComplete="new-password"
                          value={newConnector.api_token}
                          onChange={(e) =>
                            setNewConnector((prev) => ({ ...prev, api_token: e.target.value }))
                          }
                          placeholder="或直接填写 Tenant Access Token（可选）"
                          className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] sm:col-span-2"
                        />
                      </div>
                    ) : (
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={newConnector.api_token}
                        onChange={(e) =>
                          setNewConnector((prev) => ({ ...prev, api_token: e.target.value }))
                        }
                        placeholder={
                          newConnector.provider === "github"
                            ? "GitHub Personal Access Token (ghp_... / github_pat_...)"
                            : newConnector.provider === "notion"
                            ? "Notion Internal Integration Token (ntn_... / secret_...)"
                            : "输入 API Token（Fernet 加密保存）"
                        }
                        required
                        className="w-full h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                    )
                  ) : (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <input
                        value={newConnector.client_id}
                        onChange={(e) =>
                          setNewConnector((prev) => ({ ...prev, client_id: e.target.value }))
                        }
                        placeholder="OAuth Client ID（必填）"
                        required
                        className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={newConnector.client_secret}
                        onChange={(e) =>
                          setNewConnector((prev) => ({ ...prev, client_secret: e.target.value }))
                        }
                        placeholder="OAuth Client Secret（可选，PKCE 可留空）"
                        className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                      <input
                        value={newConnector.scopes}
                        onChange={(e) =>
                          setNewConnector((prev) => ({ ...prev, scopes: e.target.value }))
                        }
                        placeholder="Scopes（逗号分隔，如 repo, notifications）"
                        className="h-[34px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] sm:col-span-2"
                      />
                    </div>
                  )}

                  <input
                    value={newConnector.base_url}
                    onChange={(e) =>
                      setNewConnector((prev) => ({ ...prev, base_url: e.target.value }))
                    }
                    placeholder={
                      activeCatalogItem.default_base_url ||
                      "自定义 Base URL（https://...，经 SSRF 校验）"
                    }
                    className="w-full h-[34px] px-3 text-[12.5px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                  />

                  {(activeCatalogItem.read_actions.length > 0 ||
                    activeCatalogItem.write_actions.length > 0) && (
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[#5e5d59]">
                      <span className="font-mono-label text-[10px] text-[#87867f]">READ</span>
                      {activeCatalogItem.read_actions.map((act) => (
                        <span key={`r-${act}`} className="code-chip !text-[11px]">
                          {act}
                        </span>
                      ))}
                      {activeCatalogItem.write_actions.length > 0 && (
                        <>
                          <span className="font-mono-label text-[10px] text-[#87867f] ml-1.5">
                            WRITE (L2)
                          </span>
                          {activeCatalogItem.write_actions.map((act) => (
                            <span
                              key={`w-${act}`}
                              className="font-mono text-[11px] px-1.5 py-0.5 rounded-[4px] bg-[#141413] text-[#faf9f5]"
                            >
                              {act}
                            </span>
                          ))}
                        </>
                      )}
                    </div>
                  )}

                  <div className="flex justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => setShowAddConnector(false)}
                      className="btn-small"
                    >
                      取消
                    </button>
                    <button
                      type="submit"
                      disabled={savingConnector || !newConnector.label.trim()}
                      className="btn-primary !h-[28px] !px-4 !text-[12.5px] !rounded-[8px]"
                    >
                      {savingConnector ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : newConnector.auth_kind === "oauth2_pkce" ? (
                        <ExternalLink className="w-3.5 h-3.5" />
                      ) : (
                        <Save className="w-3.5 h-3.5" />
                      )}
                      <span>
                        {newConnector.auth_kind === "oauth2_pkce" ? "保存并启动 OAuth" : "保存连接器"}
                      </span>
                    </button>
                  </div>
                </form>
              )}

              {connectorsLoading && connectors.length === 0 ? (
                <div className="py-3 font-mono-label text-[11px] text-[#87867f]">
                  LOADING CONNECTORS...
                </div>
              ) : connectors.length === 0 ? (
                <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-4 py-3 text-[13px] text-[#5e5d59]">
                  尚未连接云端账号。点击「添加连接器」可接入 GitHub PAT、Notion Token、飞书应用或 OAuth 2.1 PKCE 服务。
                </div>
              ) : (
                <div className="border-t border-[#dedcd1] divide-y divide-[#dedcd1]">
                  {connectors.map((item) => {
                    const statusMeta = CONNECTOR_STATUS_META[item.status] ?? {
                      label: item.status.toUpperCase(),
                      isActive: false,
                    };
                    const accountLabel = summarizeAccountMeta(item.account_meta);
                    const isBusy = busyConnectorId === item.id;
                    return (
                      <div
                        key={item.id}
                        className="py-3 flex flex-wrap items-start justify-between gap-3"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            {statusMeta.isActive ? (
                              <span className="badge-new">{statusMeta.label}</span>
                            ) : (
                              <span className="font-mono-label text-[10px] px-2 py-0.5 rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]">
                                {statusMeta.label}
                              </span>
                            )}
                            <span className="text-[14px] font-semibold text-[#141413]">
                              {item.label}
                            </span>
                            <span className="code-chip !text-[11px]">
                              {item.provider.toUpperCase()}
                            </span>
                            <span className="font-mono-label text-[10px] text-[#87867f]">
                              {item.auth_kind === "oauth2_pkce" ? "OAUTH2 PKCE" : "API TOKEN"}
                            </span>
                          </div>
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-[#5e5d59]">
                            {item.has_access_token && item.token_masked && (
                              <span>
                                Token:{" "}
                                <span className="font-mono text-[#141413]">{item.token_masked}</span>
                              </span>
                            )}
                            {!item.has_access_token && item.token_masked && (
                              <span className="font-mono text-[#87867f]">{item.token_masked}</span>
                            )}
                            {accountLabel && <span>账号: {accountLabel}</span>}
                            {item.base_url && (
                              <span className="font-mono text-[11px] text-[#87867f] truncate max-w-[260px]">
                                {item.base_url}
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="flex items-center gap-1.5 shrink-0">
                          {item.auth_kind === "oauth2_pkce" &&
                            (item.status === "pending_oauth" || item.status === "expired") && (
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => handleLaunchOAuth(item.id)}
                                className="btn-small"
                              >
                                <ExternalLink className="w-3 h-3" />
                                <span>授权</span>
                              </button>
                            )}
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleTestConnector(item)}
                            className="btn-small"
                          >
                            {isBusy ? (
                              <Loader2 className="w-3 h-3 animate-spin" />
                            ) : (
                              <Check className="w-3 h-3" />
                            )}
                            <span>测试</span>
                          </button>
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => handleDeleteConnector(item)}
                            className="btn-small"
                          >
                            <Unplug className="w-3 h-3" />
                            <span>断开</span>
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* Compact Feishu Two-Way Bot Callback Settings */}
              <div className="border-t border-[#dedcd1] pt-3">
                <button
                  type="button"
                  onClick={() => setFeishuBotOpen((v) => !v)}
                  className="w-full flex items-center justify-between gap-2 text-left py-1"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono-label text-[11px] text-[#141413]">
                      FEISHU TWO-WAY DM BOT
                    </span>
                    {feishuBotCfg?.configured ? (
                      <span className="badge-new">ENABLED</span>
                    ) : (
                      <span className="font-mono-label text-[10px] px-1.5 py-0.5 rounded-[4px] bg-[#e8e6dc] text-[#5e5d59]">
                        UNCONFIGURED
                      </span>
                    )}
                    <span className="text-[12px] text-[#5e5d59]">
                      飞书机器人私聊事件回调（个人 open_id 白名单）
                    </span>
                  </div>
                  <span className="font-mono text-[11px] text-[#87867f]">
                    {feishuBotOpen ? "收起" : "配置"}
                  </span>
                </button>

                {feishuBotOpen && (
                  <form
                    onSubmit={saveFeishuBotConfig}
                    className="mt-3 rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] p-4 space-y-2.5"
                  >
                    <div className="text-[11.5px] text-[#5e5d59] font-mono break-all">
                      请求网址（Event Callback URL）：
                      <span className="text-[#141413] select-all ml-1">
                        {feishuBotCfg?.callback_url_hint || "正在加载当前账户回调地址..."}
                      </span>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={feishuBotVerToken}
                        onChange={(e) => setFeishuBotVerToken(e.target.value)}
                        placeholder={
                          feishuBotCfg?.has_verification_token
                            ? `Verification Token (${feishuBotCfg.verification_token_masked})，留空保留`
                            : "飞书 Verification Token（必填）"
                        }
                        className="h-[34px] px-3 text-[12.5px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                      <input
                        type="password"
                        autoComplete="new-password"
                        value={feishuBotEncKey}
                        onChange={(e) => setFeishuBotEncKey(e.target.value)}
                        placeholder={
                          feishuBotCfg?.has_encrypt_key
                            ? `Encrypt Key (${feishuBotCfg.encrypt_key_masked})，留空保留`
                            : "Encrypt Key（可选，建议开启加密）"
                        }
                        className="h-[34px] px-3 text-[12.5px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <input
                        value={feishuBotOpenIds}
                        onChange={(e) => setFeishuBotOpenIds(e.target.value)}
                        placeholder="本人 open_id 白名单（如 ou_xxx，必填防他人触发）"
                        className="h-[34px] px-3 text-[12.5px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      />
                      <select
                        value={feishuBotConnId}
                        onChange={(e) => setFeishuBotConnId(e.target.value)}
                        className="h-[34px] px-3 text-[12.5px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
                      >
                        <option value="">自动选用已连接的飞书连接器回发</option>
                        {connectors
                          .filter((c) => c.provider === "feishu")
                          .map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.label}（{c.id}）
                            </option>
                          ))}
                      </select>
                    </div>
                    <div className="flex justify-end pt-0.5">
                      <button
                        type="submit"
                        disabled={feishuBotSaving}
                        className="btn-primary !h-[28px] !px-4 !text-[12.5px] !rounded-[8px]"
                      >
                        <Save className="w-3.5 h-3.5" />
                        <span>保存回调配置</span>
                      </button>
                    </div>
                  </form>
                )}
              </div>
            </div>
          ) : (
            <div className="space-y-3">
              {bridgeError && (
                <div className="text-[12.5px] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3.5 py-2.5 text-[#141413]">
                  {bridgeError}
                </div>
              )}

              <div className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 min-w-0">
                    {bridgeStatus?.connected ? (
                      <span className="badge-new">ONLINE</span>
                    ) : (
                      <span className="font-mono-label text-[10px] px-2 py-0.5 rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]">
                        OFFLINE
                      </span>
                    )}
                    <span className="text-[15px] font-bold text-[#141413] truncate">
                      {bridgeStatus?.connected
                        ? bridgeStatus.device_name || "已连接个人电脑"
                        : "尚未连接个人电脑守护进程"}
                    </span>
                    {bridgeStatus?.os && <span className="code-chip">{bridgeStatus.os}</span>}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={() => loadBridge()}
                      className="btn-icon"
                      title="刷新联动桥状态"
                    >
                      <RefreshCw
                        className={`w-3.5 h-3.5 ${bridgeLoading ? "animate-spin" : ""}`}
                      />
                    </button>
                    <button
                      type="button"
                      disabled={rotatingToken}
                      onClick={handleRotateBridgeToken}
                      className="btn-small"
                    >
                      {rotatingToken ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <KeyRound className="w-3.5 h-3.5" />
                      )}
                      <span>重置配对 Token</span>
                    </button>
                    {bridgeStatus?.connected && (
                      <button
                        type="button"
                        disabled={disconnectingBridge}
                        onClick={handleDisconnectBridge}
                        className="btn-small"
                      >
                        {disconnectingBridge ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Unplug className="w-3.5 h-3.5" />
                        )}
                        <span>断开连接</span>
                      </button>
                    )}
                  </div>
                </div>

                {(() => {
                  const caps = bridgeStatus?.capabilities || [];
                  const hasBrowserIsolated =
                    caps.includes("browser_isolated") || Boolean(bridgeStatus?.browser_ready);
                  const takeoverActive = Boolean(bridgeStatus?.takeover_active);
                  const displayCaps = [...caps];
                  if (hasBrowserIsolated && !displayCaps.includes("browser_isolated")) {
                    displayCaps.unshift("browser_isolated");
                  }
                  if (takeoverActive && !displayCaps.includes("takeover_active")) {
                    displayCaps.push("takeover_active");
                  }
                  if (displayCaps.length === 0 && !bridgeStatus?.last_heartbeat_at) {
                    return null;
                  }
                  return (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {displayCaps.length > 0 && (
                          <span className="font-mono-label text-[10px] text-[#87867f] mr-1">
                            CAPABILITIES
                          </span>
                        )}
                        {displayCaps.map((cap) => {
                          const isHighlighted =
                            cap === "browser_isolated" || cap === "takeover_active";
                          return (
                            <span
                              key={cap}
                              className={
                                isHighlighted
                                  ? "font-mono text-[11px] px-2 py-0.5 rounded-[4px] bg-[#141413] text-[#faf9f5] border border-[#141413]"
                                  : "code-chip !text-[11.5px]"
                              }
                            >
                              {cap}
                            </span>
                          );
                        })}
                        {bridgeStatus?.connected && bridgeStatus.browser_ready === false && (
                          <span className="font-mono-label text-[10px] px-2 py-0.5 rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]">
                            BROWSER STANDBY
                          </span>
                        )}
                      </div>
                      <span className="font-mono-label text-[10px] text-[#87867f]">
                        {bridgeStatus?.has_token
                          ? `TOKEN ${bridgeStatus.token_masked}`
                          : "NO PAIRING TOKEN"}
                      </span>
                    </div>
                  );
                })()}

                {bridgeStatus?.last_heartbeat_at && (
                  <div className="font-mono-label text-[10px] text-[#87867f]">
                    LAST HEARTBEAT · {bridgeStatus.last_heartbeat_at}
                  </div>
                )}

                {rotatedToken && (
                  <div className="rounded-[12px] bg-[#141413] text-[#faf9f5] border border-[#3d3d3a] p-4 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono-label text-[10px] text-[#b0aea5]">
                        NEW PAIRING TOKEN · SHOWN ONCE
                      </span>
                      <span className="font-mono-label text-[10px] text-[#87867f]">
                        {rotatedToken.token_masked}
                      </span>
                    </div>
                    <div className="font-mono text-[12.5px] break-all text-[#faf9f5]">
                      {rotatedToken.token}
                    </div>
                  </div>
                )}

                <div className="space-y-2 pt-2 border-t border-[#dedcd1]">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono-label text-[10px] text-[#5e5d59]">
                      ONE-LINE STARTUP COMMAND
                    </span>
                    <button type="button" onClick={handleCopyCommand} className="btn-small">
                      {copiedCmd ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                      <span>{copiedCmd ? "已复制" : "复制命令"}</span>
                    </button>
                  </div>
                  <pre className="rounded-[8px] bg-[#141413] text-[#faf9f5] border border-[#3d3d3a] px-3.5 py-2.5 font-mono text-[12px] overflow-x-auto m-0">
                    {companionCommand}
                  </pre>
                  <div className="text-[12.5px] text-[#141413] leading-[1.55]">
                    密码、短信、验证码与支付全程由你在本机隔离 Chrome 完成，云端不保存明文 Cookie。
                  </div>
                  <div className="text-[12px] text-[#5e5d59] leading-[1.5]">
                    也可在上方「BYOK PROVIDERS」新增 Ollama 服务商并将 Base URL 设为{" "}
                    <span className="code-chip !text-[11px]">bridge://ollama</span>
                    ，经加密隧道调用本机模型。
                  </div>
                </div>
              </div>
            </div>
          )}
        </section>

        {/* Search & Push */}
        <section className="space-y-5">
          <div className="pb-2.5 border-b border-[#dedcd1] font-mono-label text-[12px] text-[#141413]">
            WEB RESEARCH & NOTIFICATIONS
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <select
              value={searchProvider}
              onChange={(e) => setSearchProvider(e.target.value as SearchProviderType)}
              className="h-[38px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
            >
              <option value="auto">自动跟随当前模型（推荐，不跨模型借用 Key）</option>
              <option value="deepseek">DeepSeek 官方搜索（¥5/千次，复用 DeepSeek Key）</option>
              <option value="zhipu">智谱 BigModel 搜索（search_std，¥10/千次，复用智谱 Key）</option>
              <option value="bocha">博查 Bocha（国内直连，约 ¥36/千次）</option>
              <option value="tavily">Tavily</option>
              <option value="searxng">自建 SearXNG</option>
            </select>
            {searchProvider === "searxng" ? (
              <input
                value={searxngUrl}
                onChange={(e) => setSearxngUrl(e.target.value)}
                placeholder="https://your-searxng.example.com"
                className="h-[38px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
              />
            ) : (
              <input
                type="password"
                autoComplete="new-password"
                disabled={searchProvider === "auto"}
                value={searchKey}
                onChange={(e) => setSearchKey(e.target.value)}
                placeholder={
                  searchProvider === "auto"
                    ? "跟随当前默认模型（Ollama/其他模型需手动选搜索源或用 web_fetch）"
                    : searchProvider === "deepseek"
                    ? settings.has_search_key
                      ? `已单独保存 (${settings.search_key_masked})，留空保留`
                      : "留空自动复用上方 DeepSeek API Key（可选填专用 Key）"
                    : searchProvider === "zhipu"
                    ? settings.has_search_key
                      ? `已单独保存 (${settings.search_key_masked})，留空保留`
                      : "留空自动复用上方智谱 API Key（可选填专用 Key）"
                    : settings.has_search_key
                    ? `已保存 (${settings.search_key_masked})，留空保留`
                    : "输入联网搜索 API Key"
                }
                className="h-[38px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] disabled:opacity-60 disabled:cursor-not-allowed"
              />
            )}
          </div>

          <div className="space-y-2.5 pt-2 border-t border-[#dedcd1]">
            <div className="flex items-center justify-between">
              <span className="text-[14px] font-semibold text-[#141413]">
                飞书 Webhook & iOS Bark 推送
              </span>
              <button type="button" onClick={testNotify} className="btn-small">
                <Send className="w-3 h-3" />
                <span>测试推送</span>
              </button>
            </div>
            <input
              value={feishuWebhook}
              onChange={(e) => setFeishuWebhook(e.target.value)}
              placeholder="飞书群自定义机器人 Webhook URL"
              className="w-full h-[38px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
            />
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
              <input
                type="password"
                autoComplete="new-password"
                value={feishuSecret}
                onChange={(e) => setFeishuSecret(e.target.value)}
                placeholder={
                  settings.has_feishu_secret
                    ? `飞书签名密钥已保存 (${settings.feishu_secret_masked})`
                    : "飞书签名密钥（可选）"
                }
                className="h-[38px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
              />
              <input
                type="password"
                autoComplete="new-password"
                value={barkUrl}
                onChange={(e) => setBarkUrl(e.target.value)}
                placeholder={
                  settings.has_bark_url
                    ? `iOS Bark 已保存 (${settings.bark_url_masked})`
                    : "iOS Bark 推送 URL（可选）"
                }
                className="h-[38px] px-3 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
              />
            </div>
            {notifyTestMsg && <div className="text-[13px] text-[#5e5d59]">{notifyTestMsg}</div>}
          </div>

          <div className="flex justify-end">
            <button type="button" onClick={saveGeneral} className="btn-primary">
              <Save className="w-3.5 h-3.5" />
              <span>保存全局配置</span>
            </button>
          </div>
        </section>

        {/* SFT Trajectory Logging & Dataset Export */}
        <section className="space-y-4">
          <div className="pb-2.5 border-b border-[#dedcd1] flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Database className="w-3.5 h-3.5 text-[#141413] shrink-0" />
              <span className="font-mono-label text-[12px] text-[#141413]">
                SFT TRAJECTORY LOGGING · 微调轨迹落盘
              </span>
            </div>
            <span
              className={
                settings.sft_logging_enabled
                  ? "badge-new"
                  : "font-mono-label text-[10px] px-2 py-0.5 rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]"
              }
            >
              {settings.sft_logging_enabled ? "RECORDING ON" : "OFF"}
            </span>
          </div>

          <div className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-5 space-y-4">
            <p className="font-serif-editorial text-[14px] text-[#5e5d59] leading-[1.6]">
              开启后，每轮完整对话及工具调用轨迹（含 <span className="code-chip">tools</span>、
              <span className="code-chip">tool_calls</span> 与工具返回结果）会按日追加落盘到{" "}
              <span className="code-chip">data/sft_logs/YYYY-MM-DD.jsonl</span>，随时导出为 OpenAI / Unsloth
              或 LLaMA-Factory (ShareGPT) 标准 SFT 数据集。若对外开放网站，请先在隐私政策中取得用户授权。
            </p>

            <div className="flex flex-wrap items-center gap-2.5">
              <button
                type="button"
                disabled={sftSaving}
                onClick={() =>
                  toggleSftSetting({ sft_logging_enabled: !settings.sft_logging_enabled })
                }
                className={settings.sft_logging_enabled ? "btn-primary" : "btn-secondary"}
              >
                {sftSaving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : null}
                <span>{settings.sft_logging_enabled ? "关闭轨迹落盘" : "开启轨迹落盘"}</span>
              </button>

              <button
                type="button"
                disabled={sftSaving}
                onClick={() => toggleSftSetting({ sft_redact_pii: !(settings.sft_redact_pii ?? true) })}
                className="btn-small !h-[36px] !px-3.5"
              >
                <Shield className="w-3.5 h-3.5" />
                <span>
                  隐私 PII 脱敏：{settings.sft_redact_pii ?? true ? "已开启" : "已关闭（密钥仍强制脱敏）"}
                </span>
              </button>
            </div>

            {settings.sft_stats && (
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-1">
                <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                  <div className="font-mono-label text-[10px] text-[#87867f]">TOTAL</div>
                  <div className="font-mono text-[18px] font-bold text-[#141413] mt-0.5">
                    {settings.sft_stats.total_records}
                  </div>
                </div>
                <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                  <div className="font-mono-label text-[10px] text-[#87867f]">SUCCEEDED</div>
                  <div className="font-mono text-[18px] font-bold text-[#141413] mt-0.5">
                    {settings.sft_stats.succeeded_records}
                  </div>
                </div>
                <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                  <div className="font-mono-label text-[10px] text-[#87867f]">WITH TOOLS</div>
                  <div className="font-mono text-[18px] font-bold text-[#141413] mt-0.5">
                    {settings.sft_stats.tool_records}
                  </div>
                </div>
                <div className="rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] px-3.5 py-2.5">
                  <div className="font-mono-label text-[10px] text-[#87867f]">LOG SIZE</div>
                  <div className="font-mono text-[18px] font-bold text-[#141413] mt-0.5">
                    {(settings.sft_stats.total_bytes / 1024).toFixed(1)} KB
                  </div>
                </div>
              </div>
            )}

            <div className="pt-2 border-t border-[#dedcd1] flex flex-wrap items-center justify-between gap-2.5">
              <label className="inline-flex items-center gap-2 text-[12.5px] text-[#5e5d59] cursor-pointer">
                <input
                  type="checkbox"
                  checked={sftOnlyTools}
                  onChange={(e) => setSftOnlyTools(e.target.checked)}
                  className="accent-[#141413]"
                />
                <span>仅导出含工具调用的轨迹（推荐用于 Tool-Calling 专项微调）</span>
              </label>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={sftExporting !== null}
                  onClick={() => handleExportSft("openai")}
                  className="btn-small"
                >
                  {sftExporting === "openai" ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Download className="w-3.5 h-3.5" />
                  )}
                  <span>导出 OpenAI JSONL</span>
                </button>
                <button
                  type="button"
                  disabled={sftExporting !== null}
                  onClick={() => handleExportSft("sharegpt")}
                  className="btn-small"
                >
                  {sftExporting === "sharegpt" ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Download className="w-3.5 h-3.5" />
                  )}
                  <span>导出 ShareGPT (LLaMA-Factory)</span>
                </button>
              </div>
            </div>
          </div>
        </section>

        {/* Memory Docs: Profile / Persona / Global Memory */}
        <section className="space-y-3">
          <div className="pb-2.5 border-b border-[#dedcd1] flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono-label text-[12px] text-[#141413]">
              MEMORY DOCS · 画像 / 人设 / 记忆
            </span>
            <button
              type="button"
              disabled={savingMemoryDoc}
              onClick={async () => {
                const docKey = activeMemoryDoc;
                const content = memoryDocs[docKey] ?? "";
                const tabMeta =
                  MEMORY_DOC_TABS.find((t) => t.key === docKey) ?? MEMORY_DOC_TABS[0];
                setSavingMemoryDoc(true);
                try {
                  if (docKey === "profile") {
                    await api.updateProfile(content);
                  } else if (docKey === "persona") {
                    await api.updatePersona(content);
                  } else {
                    await api.updateGlobalMemory(content);
                  }
                  memoryDirtyRef.current[docKey] = false;
                  await onRefresh();
                  setStatusMsg(tabMeta.savedMsg);
                  setTimeout(() => setStatusMsg(null), 2500);
                } catch (err) {
                  setStatusMsg(err instanceof Error ? `保存失败：${err.message}` : "保存失败");
                } finally {
                  setSavingMemoryDoc(false);
                }
              }}
              className="btn-small"
            >
              {savingMemoryDoc ? "保存中..." : "保存"}
            </button>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5" role="tablist" aria-label="记忆文档切换">
              {MEMORY_DOC_TABS.map((tab) => {
                const active = activeMemoryDoc === tab.key;
                return (
                  <button
                    key={tab.key}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    title={tab.title}
                    onClick={() => setActiveMemoryDoc(tab.key)}
                    className={active ? "nav-pill-active font-mono" : "nav-pill font-mono"}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>
            <span className="font-mono text-[11px] text-[#87867f] truncate max-w-full">
              {settings.memory_files_dir
                ? `${settings.memory_files_dir.replace(/[\\/]+$/, "")}/*.md`
                : "data/memory/*.md"}
            </span>
          </div>
          <textarea
            rows={7}
            value={memoryDocs[activeMemoryDoc] ?? ""}
            onChange={(e) => {
              const value = e.target.value;
              setMemoryDocs((prev) => ({ ...prev, [activeMemoryDoc]: value }));
              memoryDirtyRef.current[activeMemoryDoc] = true;
            }}
            placeholder={
              (MEMORY_DOC_TABS.find((t) => t.key === activeMemoryDoc) ?? MEMORY_DOC_TABS[0])
                .placeholder
            }
            className="w-full text-[13px] font-mono leading-[1.6] p-4 rounded-[12px] bg-[#f5f4ed] border border-[#dedcd1] text-[#141413] focus:outline-none focus:bg-[#faf9f5] focus:border-[#141413]"
          />
        </section>

        {/* Admin-Only Invite Codes & Users Management */}
        {isAdmin && (
          <section className="space-y-4">
            <div className="pb-2.5 border-b border-[#dedcd1] flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <Users className="w-3.5 h-3.5 text-[#141413] shrink-0" />
                <span className="font-mono-label text-[12px] text-[#141413] truncate">
                  INVITE CODES & USERS · 邀请码与成员管理
                </span>
              </div>
              <button
                type="button"
                onClick={() => void loadAdminData()}
                className="btn-icon shrink-0"
                title="刷新邀请码与用户列表"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${adminLoading ? "animate-spin" : ""}`} />
              </button>
            </div>

            <div className="rounded-[16px] bg-[#f5f4ed] border border-[#dedcd1] p-5 space-y-5">
              {adminError && (
                <div
                  role="alert"
                  className="text-[12.5px] bg-[#e8e6dc] border border-[#c2c0b6] border-l-2 border-l-[#141413] rounded-[8px] px-3.5 py-2 text-[#141413]"
                >
                  {adminError}
                </div>
              )}

              {adminNotice && (
                <div className="text-[12.5px] bg-[#141413] text-[#faf9f5] rounded-[8px] px-3.5 py-2">
                  {adminNotice}
                </div>
              )}

              {/* Invite Codes */}
              <div className="space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 font-mono-label text-[11px] text-[#5e5d59]">
                    <Ticket className="w-3.5 h-3.5" />
                    <span>{String(invites.length).padStart(2, "0")} INVITE CODES</span>
                  </span>
                </div>

                <form
                  onSubmit={handleCreateInvite}
                  className="grid grid-cols-1 sm:grid-cols-12 gap-2 items-end rounded-[10px] bg-[#faf9f5] border border-[#dedcd1] p-3"
                >
                  <div className="sm:col-span-5">
                    <label
                      htmlFor="invite-label"
                      className="block font-mono-label text-[10px] text-[#87867f] mb-1"
                    >
                      LABEL
                    </label>
                    <input
                      id="invite-label"
                      type="text"
                      value={newInviteLabel}
                      onChange={(e) => setNewInviteLabel(e.target.value)}
                      placeholder="备注标签（可选）"
                      className="w-full h-[34px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] focus:outline-none focus:border-[#141413]"
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label
                      htmlFor="invite-max-uses"
                      className="block font-mono-label text-[10px] text-[#87867f] mb-1"
                    >
                      MAX USES
                    </label>
                    <input
                      id="invite-max-uses"
                      type="number"
                      min={1}
                      max={1000}
                      value={newInviteMaxUses}
                      onChange={(e) => setNewInviteMaxUses(Number(e.target.value) || 1)}
                      className="w-full h-[34px] px-2.5 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] focus:outline-none focus:border-[#141413]"
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label
                      htmlFor="invite-days"
                      className="block font-mono-label text-[10px] text-[#87867f] mb-1"
                    >
                      DAYS
                    </label>
                    <input
                      id="invite-days"
                      type="number"
                      min={1}
                      max={365}
                      value={newInviteExpiresDays}
                      onChange={(e) => setNewInviteExpiresDays(Number(e.target.value) || 7)}
                      className="w-full h-[34px] px-2.5 text-[13px] font-mono rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1] focus:outline-none focus:border-[#141413]"
                    />
                  </div>
                  <div className="sm:col-span-3">
                    <button
                      type="submit"
                      disabled={creatingInvite}
                      className="btn-primary w-full !h-[34px] !px-3 !text-[12.5px] !rounded-[8px]"
                    >
                      {creatingInvite ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Plus className="w-3.5 h-3.5" />
                      )}
                      <span>生成邀请码</span>
                    </button>
                  </div>
                </form>

                {invites.length === 0 ? (
                  <div className="text-[12.5px] text-[#87867f] py-2">
                    {adminLoading ? "加载邀请码中..." : "暂无邀请码，点击上方按钮即可生成。"}
                  </div>
                ) : (
                  <div className="border-t border-[#dedcd1] divide-y divide-[#dedcd1]">
                    {invites.map((inv) => {
                      const isExpired = Boolean(
                        inv.expires_at && new Date(inv.expires_at).getTime() <= Date.now()
                      );
                      const isExhausted = inv.used_count >= inv.max_uses;
                      const isActive = inv.enabled && !isExpired && !isExhausted;
                      const statusLabel = !inv.enabled
                        ? "REVOKED"
                        : isExpired
                        ? "EXPIRED"
                        : isExhausted
                        ? "EXHAUSTED"
                        : "ACTIVE";

                      return (
                        <div
                          key={inv.id}
                          className="py-2.5 flex flex-wrap items-center justify-between gap-2"
                        >
                          <div className="min-w-0 flex flex-wrap items-center gap-2">
                            <span className="code-chip !text-[12px] select-all">{inv.code}</span>
                            <span
                              className={
                                isActive
                                  ? "badge-new !h-[18px] !px-1.5 !text-[10px]"
                                  : "font-mono-label text-[10px] px-1.5 h-[18px] inline-flex items-center rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]"
                              }
                            >
                              {statusLabel}
                            </span>
                            {inv.label && (
                              <span className="text-[12.5px] text-[#141413] truncate max-w-[180px]">
                                {inv.label}
                              </span>
                            )}
                            <span className="font-mono text-[11.5px] text-[#5e5d59]">
                              {inv.used_count}/{inv.max_uses}
                            </span>
                            <span className="font-mono text-[11px] text-[#87867f]">
                              {inv.expires_at ? `到期 ${inv.expires_at.slice(0, 10)}` : "长期有效"}
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5 shrink-0">
                            <button
                              type="button"
                              onClick={() => void handleCopyInviteLink(inv)}
                              className="btn-small"
                              title="复制注册邀请链接"
                            >
                              {copiedInviteId === inv.id ? (
                                <Check className="w-3 h-3" />
                              ) : (
                                <Copy className="w-3 h-3" />
                              )}
                              <span>{copiedInviteId === inv.id ? "已复制" : "复制链接"}</span>
                            </button>
                            {inv.enabled && (
                              <button
                                type="button"
                                disabled={busyInviteId === inv.id}
                                onClick={() => void handleRevokeInvite(inv)}
                                className="btn-small"
                              >
                                {busyInviteId === inv.id ? (
                                  <Loader2 className="w-3 h-3 animate-spin" />
                                ) : (
                                  <Trash2 className="w-3 h-3" />
                                )}
                                <span>撤销</span>
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* Registered Users */}
              <div className="space-y-2.5 pt-3 border-t border-[#dedcd1]">
                <div className="font-mono-label text-[11px] text-[#5e5d59]">
                  {String(managedUsers.length).padStart(2, "0")} REGISTERED USERS · 用量与额度管理
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left">
                    <thead>
                      <tr className="border-b border-[#dedcd1]">
                        <th className="py-2 pr-3 font-mono-label text-[10px] text-[#87867f] font-normal">
                          USER
                        </th>
                        <th className="py-2 pr-3 font-mono-label text-[10px] text-[#87867f] font-normal">
                          API
                        </th>
                        <th className="py-2 pr-3 font-mono-label text-[10px] text-[#87867f] font-normal text-right">
                          USAGE
                        </th>
                        <th className="py-2 pr-3 font-mono-label text-[10px] text-[#87867f] font-normal text-right">
                          QUOTA (CNY)
                        </th>
                        <th className="py-2 text-right font-mono-label text-[10px] text-[#87867f] font-normal">
                          ACTIONS
                        </th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#dedcd1]">
                      {managedUsers.map((u) => {
                        const isProtected = u.id === "usr_admin" || u.id === selfUserId;
                        const isEditingQuota = editingQuotaUserId === u.id;
                        const isExpandedLogs = expandedUsageUserId === u.id;
                        const userLogs = usageLogsByUser[u.id] || [];
                        return (
                          <Fragment key={u.id}>
                            <tr className="text-[13px] text-[#141413]">
                              <td
                                className="py-2.5 pr-3 whitespace-nowrap"
                                title={
                                  u.last_login_at
                                    ? `上次登录：${u.last_login_at.replace("T", " ").slice(0, 16)}`
                                    : "尚未登录"
                                }
                              >
                                <div className="flex items-center gap-1.5">
                                  <span className="font-mono text-[12.5px] font-medium">
                                    {u.username}
                                  </span>
                                  <span
                                    className={
                                      u.role === "admin"
                                        ? "badge-new !h-[18px] !px-1.5 !text-[10px]"
                                        : "font-mono-label text-[10px] px-1.5 h-[18px] inline-flex items-center rounded-[4px] bg-[#e8e6dc] border border-[#c2c0b6] text-[#5e5d59]"
                                    }
                                  >
                                    {u.role === "admin" ? "ADMIN" : "USER"}
                                  </span>
                                </div>
                                {u.display_name && u.display_name !== u.username && (
                                  <div className="text-[11.5px] text-[#87867f]">
                                    {u.display_name}
                                  </div>
                                )}
                              </td>
                              <td className="py-2.5 pr-3 whitespace-nowrap">
                                <span className="font-mono-label text-[10px] px-1.5 h-[18px] inline-flex items-center rounded-[4px] bg-[#faf9f5] border border-[#dedcd1] text-[#5e5d59]">
                                  {u.has_own_api_key ? "自有 KEY" : "共享 / 未配"}
                                </span>
                              </td>
                              <td className="py-2.5 pr-3 font-mono text-[11.5px] text-[#5e5d59] text-right whitespace-nowrap">
                                <div>今日 {(u.today_tokens || 0).toLocaleString()} tok</div>
                                <div className="text-[10.5px] text-[#87867f]">
                                  累计 {u.total_calls || 0} 次 · {(u.total_tokens || 0).toLocaleString()} tok
                                </div>
                              </td>
                              <td className="py-2.5 pr-3 font-mono text-[12px] text-right whitespace-nowrap">
                                {u.unlimited ? (
                                  <div>
                                    <span className="text-[#141413]">不限额</span>
                                    <div className="text-[10.5px] text-[#87867f]">
                                      累计 ¥{(u.lifetime_cost_cny || 0).toFixed(4)}
                                    </div>
                                  </div>
                                ) : (
                                  <div>
                                    <div className="text-[#141413]">
                                      ¥{(u.used_cny || 0).toFixed(4)} / ¥
                                      {(u.quota_cny ?? 0).toFixed(2)}
                                    </div>
                                    <div className="text-[10.5px] text-[#87867f]">
                                      {u.exceeded ? (
                                        <span className="text-[#141413] font-semibold">已用完</span>
                                      ) : (
                                        `剩余 ¥${(u.remaining_cny ?? 0).toFixed(4)}`
                                      )}
                                    </div>
                                  </div>
                                )}
                              </td>
                              <td className="py-2.5 text-right whitespace-nowrap">
                                <div className="inline-flex items-center gap-1">
                                  {u.role !== "admin" && (
                                    <>
                                      <button
                                        type="button"
                                        disabled={busyUserId === u.id}
                                        onClick={() => openQuotaEditor(u)}
                                        className="btn-small !h-[26px] !px-2 !text-[11px]"
                                      >
                                        调额
                                      </button>
                                      <button
                                        type="button"
                                        disabled={busyUserId === u.id}
                                        onClick={() => void handleResetUserUsage(u)}
                                        title="将已用额度清零"
                                        className="btn-small !h-[26px] !px-2 !text-[11px]"
                                      >
                                        <RotateCcw className="w-3 h-3" />
                                        <span>重置</span>
                                      </button>
                                    </>
                                  )}
                                  <button
                                    type="button"
                                    onClick={() => void handleToggleUserUsageLogs(u)}
                                    className="btn-small !h-[26px] !px-2 !text-[11px]"
                                  >
                                    {isExpandedLogs ? "收起" : "明细"}
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isProtected || busyUserId === u.id}
                                    onClick={() => void handleToggleUserEnabled(u)}
                                    title={isProtected ? "无法停用当前管理员账户" : undefined}
                                    className={`${
                                      u.enabled ? "btn-small" : "btn-small-dark"
                                    } !h-[26px] !px-2.5 !text-[11px] disabled:opacity-45 disabled:cursor-not-allowed`}
                                  >
                                    {busyUserId === u.id ? (
                                      <Loader2 className="w-3 h-3 animate-spin" />
                                    ) : null}
                                    <span>{u.enabled ? "启用中" : "已停用"}</span>
                                  </button>
                                </div>
                              </td>
                            </tr>
                            {isEditingQuota && (
                              <tr key={`${u.id}-quota-edit`} className="bg-[#faf9f5]">
                                <td colSpan={5} className="px-3 py-2.5">
                                  <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div className="flex flex-wrap items-center gap-2">
                                      <span className="font-mono-label text-[10.5px] text-[#5e5d59]">
                                        调整 {u.username} 额度：
                                      </span>
                                      <input
                                        type="number"
                                        min={0}
                                        max={100000}
                                        step={0.5}
                                        disabled={quotaDraftUnlimited}
                                        value={quotaDraftValue}
                                        onChange={(e) => setQuotaDraftValue(e.target.value)}
                                        className="w-[96px] h-[30px] px-2 text-[12.5px] font-mono rounded-[6px] bg-[#f5f4ed] border border-[#dedcd1] disabled:opacity-45"
                                      />
                                      <span className="text-[12px] text-[#5e5d59]">元</span>
                                      {[3, 5, 10, 20].map((preset) => (
                                        <button
                                          key={preset}
                                          type="button"
                                          onClick={() => {
                                            setQuotaDraftUnlimited(false);
                                            setQuotaDraftValue(preset.toFixed(2));
                                          }}
                                          className="btn-small !h-[24px] !px-2 !text-[11px]"
                                        >
                                          ¥{preset}
                                        </button>
                                      ))}
                                      <label className="inline-flex items-center gap-1.5 text-[12px] text-[#141413] cursor-pointer ml-1">
                                        <input
                                          type="checkbox"
                                          checked={quotaDraftUnlimited}
                                          onChange={(e) => setQuotaDraftUnlimited(e.target.checked)}
                                          className="accent-[#141413]"
                                        />
                                        <span>不限额</span>
                                      </label>
                                    </div>
                                    <div className="flex items-center gap-1.5">
                                      <button
                                        type="button"
                                        onClick={() => setEditingQuotaUserId(null)}
                                        className="btn-small !h-[28px] !px-2.5 !text-[11.5px]"
                                      >
                                        取消
                                      </button>
                                      <button
                                        type="button"
                                        disabled={busyUserId === u.id}
                                        onClick={() => void handleSaveUserQuota(u)}
                                        className="btn-primary !h-[28px] !px-3 !text-[11.5px] !rounded-[6px]"
                                      >
                                        保存额度
                                      </button>
                                    </div>
                                  </div>
                                </td>
                              </tr>
                            )}
                            {isExpandedLogs && (
                              <tr key={`${u.id}-logs`} className="bg-[#faf9f5]">
                                <td colSpan={5} className="px-3 py-2.5">
                                  {loadingUsageUserId === u.id ? (
                                    <div className="text-[12px] text-[#87867f] font-mono">
                                      加载用量明细中...
                                    </div>
                                  ) : userLogs.length === 0 ? (
                                    <div className="text-[12px] text-[#87867f]">
                                      暂无调用计费记录。
                                    </div>
                                  ) : (
                                    <div className="space-y-1 max-h-[200px] overflow-y-auto">
                                      <div className="font-mono-label text-[10px] text-[#87867f] mb-1">
                                        RECENT USAGE LOGS（最近 {userLogs.length} 条）
                                      </div>
                                      {userLogs.map((log) => (
                                        <div
                                          key={log.id}
                                          className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] font-mono text-[#5e5d59] py-1 border-b border-[#e8e6dc] last:border-b-0"
                                        >
                                          <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="text-[#87867f]">
                                              {log.created_at.replace("T", " ").slice(0, 19)}
                                            </span>
                                            <span className="text-[#141413]">{log.model}</span>
                                            <span className="px-1 rounded bg-[#e8e6dc] text-[10px]">
                                              {log.is_peak ? "高峰" : "低谷"}·{log.pricing_tier.toUpperCase()}
                                            </span>
                                            {log.is_shared && (
                                              <span className="px-1 rounded bg-[#141413] text-[#faf9f5] text-[10px]">
                                                共享
                                              </span>
                                            )}
                                          </div>
                                          <div>
                                            <span>
                                              in:{log.prompt_tokens}
                                              {log.prompt_cache_hit_tokens > 0
                                                ? `(hit:${log.prompt_cache_hit_tokens})`
                                                : ""}{" "}
                                              out:{log.completion_tokens}
                                            </span>
                                            <span className="ml-2 text-[#141413] font-semibold">
                                              ¥{log.cost_cny.toFixed(6)}
                                            </span>
                                          </div>
                                        </div>
                                      ))}
                                    </div>
                                  )}
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        );
                      })}
                      {managedUsers.length === 0 && (
                        <tr>
                          <td
                            colSpan={5}
                            className="py-3 text-[12.5px] text-[#87867f]"
                          >
                            {adminLoading ? "加载用户列表中..." : "暂无成员记录"}
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          </section>
        )}

        {/* Password Change */}
        <form onSubmit={changePw} className="space-y-3">
          <div className="pb-2.5 border-b border-[#dedcd1] font-mono-label text-[12px] text-[#141413]">
            {isAdmin ? "ADMIN PASSCODE" : "ACCOUNT PASSCODE"}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            <input
              type="password"
              autoComplete="current-password"
              value={curPw}
              onChange={(e) => setCurPw(e.target.value)}
              placeholder="当前口令"
              className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
            />
            <input
              type="password"
              autoComplete="new-password"
              value={newPw}
              onChange={(e) => setNewPw(e.target.value)}
              placeholder="新口令（至少 6 位）"
              className="h-[36px] px-3 text-[13px] rounded-[8px] bg-[#f5f4ed] border border-[#dedcd1]"
            />
            <button
              type="submit"
              disabled={!curPw || newPw.length < 6}
              className="btn-primary w-full"
            >
              更新口令
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
