import type {
  ActivityResponse,
  ArtifactItem,
  AuthSessionResponse,
  AuthStatusResponse,
  AuthUser,
  BridgeStatusResponse,
  BridgeTokenResponse,
  ChatMessage,
  ConnectorOAuthStartResponse,
  ConnectorRecord,
  ConnectorsResponse,
  ConnectorTestResponse,
  CreateConnectorPayload,
  FeishuBotConfigResponse,
  FeishuBotConfigUpdatePayload,
  InviteCodeItem,
  LLMProviderItem,
  ManagedUserItem,
  ProgressSnapshot,
  ProtocolType,
  ProviderTestResult,
  ReminderItem,
  ScheduledJobItem,
  SettingsResponse,
  ShareModeType,
  SpaceAppResponse,
  SpaceAppSaveResponse,
  SpaceItem,
  UserUsageLogsResponse,
  VaultCredentialItem,
} from "./types";

const BASE_URL = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") || "";
const TOKEN_KEY = "mini_muse_jwt";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null): void {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const headers = new Headers(init.headers || {});
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const resp = await fetch(`${BASE_URL}${path}`, { ...init, headers });
  if (!resp.ok) {
    let detail = `请求失败 (HTTP ${resp.status})`;
    try {
      const json = await resp.json();
      if (json?.detail) detail = String(json.detail);
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(detail, resp.status);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  authStatus: () => request<AuthStatusResponse>("/api/auth/status"),
  login: (password: string, username?: string) =>
    request<AuthSessionResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({
        password,
        ...(username?.trim() ? { username: username.trim() } : {}),
      }),
    }),
  register: (payload: {
    username: string;
    password: string;
    display_name?: string;
    invite_code: string;
  }) =>
    request<AuthSessionResponse>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({
        username: payload.username.trim(),
        password: payload.password,
        ...(payload.display_name?.trim() ? { display_name: payload.display_name.trim() } : {}),
        invite_code: payload.invite_code.trim(),
      }),
    }),
  getMe: () => request<AuthUser>("/api/auth/me"),
  me: () => request<AuthUser>("/api/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    request<{ ok: boolean }>("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),
  listInvites: () => request<{ invites: InviteCodeItem[] }>("/api/auth/invites"),
  createInvite: (payload: { label?: string; max_uses?: number; expires_days?: number }) =>
    request<InviteCodeItem>("/api/auth/invites", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteInvite: (id: string) =>
    request<{ ok: boolean }>(`/api/auth/invites/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  listUsers: () => request<{ users: ManagedUserItem[] }>("/api/auth/users"),
  updateUser: (
    id: string,
    payload: {
      enabled?: boolean;
      quota_cny?: number;
      unlimited_quota?: boolean;
      reset_usage?: boolean;
    }
  ) =>
    request<ManagedUserItem>(`/api/auth/users/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  setUserEnabled: (id: string, enabled: boolean) =>
    request<ManagedUserItem>(`/api/auth/users/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  resetUserUsage: (id: string) =>
    request<ManagedUserItem>(`/api/auth/users/${encodeURIComponent(id)}/reset-usage`, {
      method: "POST",
    }),
  getUserUsage: (id: string, limit = 50) =>
    request<UserUsageLogsResponse>(
      `/api/auth/users/${encodeURIComponent(id)}/usage?limit=${encodeURIComponent(String(limit))}`
    ),

  getMessages: (spaceId: string | null) =>
    request<{ messages: ChatMessage[] }>(
      `/api/messages?space_id=${encodeURIComponent(spaceId || "main")}&limit=120`
    ),
  sendChat: (payload: {
    content: string;
    space_id: string | null;
    attachment_ids?: string[];
    provider_id?: string | null;
  }) =>
    request<{ task_id: string; message: ChatMessage }>("/api/chat/send", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getSpaces: () => request<{ spaces: SpaceItem[] }>("/api/spaces"),
  getSpace: (id: string) => request<SpaceItem>(`/api/spaces/${encodeURIComponent(id)}`),
  createSpace: (payload: { name: string; description?: string; icon?: string }) =>
    request<SpaceItem>("/api/spaces", { method: "POST", body: JSON.stringify(payload) }),
  promoteSpace: (payload: { topic_hint: string; suggested_name?: string; source_msg_id?: string }) =>
    request<{
      space: SpaceItem;
      synced_messages: number;
      synced_artifacts: ArtifactItem[];
      synced_reminders: ReminderItem[];
    }>("/api/spaces/promote", { method: "POST", body: JSON.stringify(payload) }),
  updateSpace: (
    id: string,
    payload: {
      name?: string;
      description?: string;
      icon?: string;
      status?: "active" | "archived";
      board?: Record<string, unknown>;
      memory_md?: string;
    }
  ) =>
    request<SpaceItem>(`/api/spaces/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteSpace: (id: string) =>
    request<{ ok: boolean }>(`/api/spaces/${encodeURIComponent(id)}`, { method: "DELETE" }),
  getSpaceImportTemplate: (requirement = "") =>
    request<{ schema_version: string; supported_formats: string[]; prompt_template: string }>(
      `/api/spaces/import-template${requirement.trim() ? `?requirement=${encodeURIComponent(requirement.trim())}` : ""}`
    ),
  importSpaceFromText: (payload: {
    content: string;
    filename?: string;
    space_name?: string;
    target_space_id?: string | null;
  }) =>
    request<{
      space: SpaceItem;
      mode: "created" | "updated";
      imported_format: string;
      created_artifacts: number;
      created_reminders: number;
      has_app: boolean;
      warnings: string[];
    }>("/api/spaces/import", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  importSpaceFromFile: async (
    file: File,
    opts?: { space_name?: string; target_space_id?: string | null }
  ) => {
    const fd = new FormData();
    fd.append("file", file);
    if (opts?.space_name?.trim()) fd.append("space_name", opts.space_name.trim());
    if (opts?.target_space_id) fd.append("target_space_id", opts.target_space_id);
    const token = getToken();
    const resp = await fetch("/api/spaces/import-file", {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    });
    if (!resp.ok) {
      let detail = `导入失败 (${resp.status})`;
      try {
        const j = await resp.json();
        if (j?.detail) detail = String(j.detail);
      } catch {
        // ignore
      }
      throw new ApiError(detail, resp.status);
    }
    return resp.json() as Promise<{
      space: SpaceItem;
      mode: "created" | "updated";
      imported_format: string;
      created_artifacts: number;
      created_reminders: number;
      has_app: boolean;
      warnings: string[];
    }>;
  },
  exportSpacePackage: async (spaceId: string, slug: string, format: "html" | "json" = "html") => {
    const token = getToken();
    const resp = await fetch(
      `/api/spaces/${encodeURIComponent(spaceId)}/export?format=${encodeURIComponent(format)}`,
      { headers: token ? { Authorization: `Bearer ${token}` } : {} }
    );
    if (!resp.ok) throw new ApiError(`导出空间失败 (${resp.status})`, resp.status);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${slug || spaceId}.muse-space.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  getSpaceApp: (spaceId: string) =>
    request<SpaceAppResponse>(`/api/spaces/${encodeURIComponent(spaceId)}/app`),
  saveSpaceApp: (spaceId: string, html: string) =>
    request<SpaceAppSaveResponse>(`/api/spaces/${encodeURIComponent(spaceId)}/app`, {
      method: "PUT",
      body: JSON.stringify({ html }),
    }),

  getArtifacts: (spaceId?: string) => {
    const qs = spaceId ? `?space_id=${encodeURIComponent(spaceId)}` : "";
    return request<{ artifacts: ArtifactItem[] }>(`/api/artifacts${qs}`);
  },
  getArtifact: (id: string) => request<ArtifactItem>(`/api/artifacts/${encodeURIComponent(id)}`),
  createArtifact: (payload: { title: string; content: string; space_id?: string | null; summary?: string }) =>
    request<ArtifactItem>("/api/artifacts", { method: "POST", body: JSON.stringify(payload) }),
  updateArtifact: (
    id: string,
    payload: { title?: string; content?: string; summary?: string; space_id?: string | null; move_to_main?: boolean }
  ) =>
    request<ArtifactItem>(`/api/artifacts/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  uploadArtifact: (file: File, spaceId?: string | null) => {
    const form = new FormData();
    form.append("file", file);
    if (spaceId) form.append("space_id", spaceId);
    return request<ArtifactItem>("/api/artifacts/upload", { method: "POST", body: form });
  },
  deleteArtifact: (id: string) =>
    request<{ ok: boolean }>(`/api/artifacts/${encodeURIComponent(id)}`, { method: "DELETE" }),
  downloadArtifactFile: async (id: string, filename: string) => {
    const token = getToken();
    const resp = await fetch(`${BASE_URL}/api/artifacts/${encodeURIComponent(id)}/download`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new ApiError(`下载失败 (HTTP ${resp.status})`, resp.status);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  getReminders: () => request<{ reminders: ReminderItem[] }>("/api/reminders"),
  createReminder: (payload: {
    title: string;
    detail?: string;
    trigger_at: string;
    kind?: "once" | "cron";
    cron_expr?: string | null;
    space_id?: string | null;
  }) =>
    request<ReminderItem>("/api/reminders", { method: "POST", body: JSON.stringify(payload) }),
  updateReminder: (id: string, payload: Record<string, unknown>) =>
    request<ReminderItem>(`/api/reminders/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteReminder: (id: string) =>
    request<{ ok: boolean }>(`/api/reminders/${encodeURIComponent(id)}`, { method: "DELETE" }),

  getJobs: () => request<{ jobs: ScheduledJobItem[] }>("/api/jobs"),
  createJob: (payload: {
    name: string;
    prompt: string;
    cron_expr: string;
    space_id?: string | null;
    notify_on_change_only?: boolean;
    max_tokens_per_run?: number;
    max_steps?: number;
  }) =>
    request<ScheduledJobItem>("/api/jobs", { method: "POST", body: JSON.stringify(payload) }),
  updateJob: (id: string, payload: Record<string, unknown>) =>
    request<ScheduledJobItem>(`/api/jobs/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  runJobNow: (id: string) =>
    request<{ job: ScheduledJobItem; run: Record<string, unknown> }>(
      `/api/jobs/${encodeURIComponent(id)}/run`,
      { method: "POST" }
    ),
  deleteJob: (id: string) =>
    request<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),

  getActivity: () => request<ActivityResponse>("/api/activity"),
  resolveApproval: (id: string, decision: "approve" | "reject") =>
    request<{ ok: boolean }>(`/api/approvals/${encodeURIComponent(id)}/resolve`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  getSettings: () => request<SettingsResponse>("/api/settings"),
  updateSettings: (payload: Record<string, unknown>) =>
    request<SettingsResponse>("/api/settings", { method: "PUT", body: JSON.stringify(payload) }),
  updateProfile: (content: string) =>
    request<{ ok: boolean }>("/api/settings/profile", { method: "PUT", body: JSON.stringify({ content }) }),
  updatePersona: (content: string) =>
    request<{ ok: boolean }>("/api/settings/persona", { method: "PUT", body: JSON.stringify({ content }) }),
  updateGlobalMemory: (content: string) =>
    request<{ ok: boolean }>("/api/settings/memory", { method: "PUT", body: JSON.stringify({ content }) }),
  createProvider: (payload: {
    name: string;
    protocol: ProtocolType;
    base_url: string;
    api_key?: string;
    fast_model: string;
    strong_model: string;
    is_default?: boolean;
    share_mode?: ShareModeType;
    shared_user_ids?: string[];
  }) =>
    request<LLMProviderItem>("/api/settings/providers", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateProvider: (id: string, payload: Record<string, unknown>) =>
    request<LLMProviderItem>(`/api/settings/providers/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteProvider: (id: string) =>
    request<{ ok: boolean }>(`/api/settings/providers/${encodeURIComponent(id)}`, { method: "DELETE" }),
  testProvider: (id: string) =>
    request<ProviderTestResult>(`/api/settings/providers/${encodeURIComponent(id)}/test`, {
      method: "POST",
    }),
  testNotifications: () =>
    request<{ ok: boolean; errors: string[]; results: Record<string, unknown> }>(
      "/api/settings/notifications/test",
      { method: "POST" }
    ),
  downloadSftExport: async (
    format: "openai" | "sharegpt",
    opts?: { only_succeeded?: boolean; only_with_tools?: boolean; include_reasoning?: boolean }
  ) => {
    const token = getToken();
    const params = new URLSearchParams({
      format,
      only_succeeded: String(opts?.only_succeeded ?? true),
      only_with_tools: String(opts?.only_with_tools ?? false),
      include_reasoning: String(opts?.include_reasoning ?? false),
    });
    const resp = await fetch(`/api/settings/sft-export?${params.toString()}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new ApiError(`导出 SFT 数据集失败 (${resp.status})`, resp.status);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `mini-muse-sft-${format}.jsonl`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  getProgress: () => request<ProgressSnapshot>("/api/progress"),
  archiveProgressPlan: () =>
    request<ProgressSnapshot>("/api/progress/archive", { method: "POST" }),
  toggleProgressLesson: (id: string) =>
    request<ProgressSnapshot>(`/api/progress/lessons/${encodeURIComponent(id)}`, {
      method: "PATCH",
    }),
  deleteProgressLesson: (id: string) =>
    request<ProgressSnapshot>(`/api/progress/lessons/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  clearResolvedLessons: () =>
    request<ProgressSnapshot>("/api/progress/lessons/clear-resolved", { method: "POST" }),

  getVaultCredentials: () =>
    request<{ credentials: VaultCredentialItem[] }>("/api/vault"),
  createVaultCredential: (payload: {
    label: string;
    domain?: string;
    username?: string;
    secret: string;
    notes?: string;
    space_id?: string | null;
  }) =>
    request<VaultCredentialItem>("/api/vault", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteVaultCredential: (id: string) =>
    request<{ ok: boolean }>(`/api/vault/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  getBridgeStatus: () => request<BridgeStatusResponse>("/api/bridge/status"),
  rotateBridgeToken: () =>
    request<BridgeTokenResponse>("/api/bridge/token", {
      method: "POST",
    }),
  disconnectBridge: () =>
    request<{ ok: boolean }>("/api/bridge/disconnect", {
      method: "POST",
    }),

  listConnectors: () => request<ConnectorsResponse>("/api/connectors"),
  createConnector: (payload: CreateConnectorPayload) =>
    request<ConnectorRecord>("/api/connectors", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testConnector: (id: string) =>
    request<ConnectorTestResponse>(`/api/connectors/${encodeURIComponent(id)}/test`, {
      method: "POST",
    }),
  startConnectorOAuth: (id: string) =>
    request<ConnectorOAuthStartResponse>(`/api/connectors/${encodeURIComponent(id)}/oauth/start`, {
      method: "POST",
    }),
  deleteConnector: (id: string) =>
    request<{ ok: boolean; deleted_id: string }>(`/api/connectors/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),
  getFeishuBotConfig: () => request<FeishuBotConfigResponse>("/api/connectors/feishu/bot-config"),
  updateFeishuBotConfig: (payload: FeishuBotConfigUpdatePayload) =>
    request<FeishuBotConfigResponse>("/api/connectors/feishu/bot-config", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
};

export async function subscribeTaskStream(
  taskId: string,
  onEvent: (event: string, data: Record<string, unknown>) => void,
  signal?: AbortSignal
): Promise<void> {
  const token = getToken();
  const resp = await fetch(`${BASE_URL}/api/tasks/${encodeURIComponent(taskId)}/stream`, {
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      Accept: "text/event-stream",
    },
    signal,
  });
  if (!resp.ok || !resp.body) {
    throw new ApiError(`SSE 连接失败 (HTTP ${resp.status})`, resp.status);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() || "";

    for (const chunk of chunks) {
      const lines = chunk.split("\n");
      let event = "message";
      const dataLines: string[] = [];
      for (const line of lines) {
        if (line.startsWith(":") || !line.trim()) continue;
        if (line.startsWith("event:")) {
          event = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (!dataLines.length) continue;
      try {
        const parsed = JSON.parse(dataLines.join("\n"));
        onEvent(event, parsed);
      } catch {
        // skip malformed SSE chunk
      }
    }
  }
}
