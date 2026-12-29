export type ProtocolType = "openai" | "anthropic" | "ollama";
export type SearchProviderType = "auto" | "deepseek" | "zhipu" | "bocha" | "tavily" | "searxng";
export type ShareModeType = "none" | "all" | "selected";
export type NotifyChannel = "feishu" | "bark" | "web";

export type AuthRole = "admin" | "user";

export interface AuthUser {
  id: string;
  user_id?: string;
  username: string;
  display_name: string;
  role: AuthRole;
  using_default_password?: boolean;
  access_expires_at?: string | null;
  access_expired?: boolean;
  access_remaining_days?: number | null;
}

export interface AuthStatusResponse {
  using_default_password: boolean;
  registration_mode?: "invite_only";
}

export interface AuthSessionResponse {
  access_token: string;
  token_type: string;
  using_default_password: boolean;
  user: AuthUser;
}

export interface InviteCodeItem {
  id: string;
  code: string;
  label: string;
  max_uses: number;
  used_count: number;
  expires_at: string | null;
  access_days: number | null;
  enabled: boolean;
  created_at: string;
}

export interface ManagedUserItem {
  id: string;
  username: string;
  display_name: string;
  role: AuthRole;
  enabled: boolean;
  created_at: string;
  last_login_at: string | null;
  today_tokens: number;
  quota_cny: number | null;
  used_cny: number;
  remaining_cny: number | null;
  unlimited: boolean;
  exceeded: boolean;
  quota_reset_at: string | null;
  access_expires_at: string | null;
  access_expired: boolean;
  access_remaining_days: number | null;
  total_calls: number;
  total_tokens: number;
  today_cost_cny: number;
  lifetime_cost_cny: number;
  has_own_api_key: boolean;
}

export interface UserQuotaStatus {
  quota_cny: number | null;
  used_cny: number;
  remaining_cny: number | null;
  unlimited: boolean;
  exceeded: boolean;
  quota_reset_at: string | null;
  access_expires_at?: string | null;
  access_expired?: boolean;
  access_remaining_days?: number | null;
  total_calls: number;
  total_tokens: number;
  lifetime_cost_cny: number;
  today_cost_cny: number;
}

export interface SharedProviderPublicInfo {
  available: boolean;
  using_shared: boolean;
  name: string | null;
  protocol: ProtocolType | null;
  fast_model: string | null;
  strong_model: string | null;
}

export interface UsageLogItem {
  id: string;
  user_id: string;
  provider_id: string;
  is_shared: boolean;
  model: string;
  pricing_tier: string;
  fallback_used: boolean;
  is_peak: boolean;
  prompt_tokens: number;
  prompt_cache_hit_tokens: number;
  completion_tokens: number;
  tokens: number;
  cost_usd: number;
  cost_cny: number;
  created_at: string;
}

export interface UserUsageLogsResponse {
  user_id: string;
  quota: UserQuotaStatus;
  logs: UsageLogItem[];
}

export interface MessageAttachment {
  card_type:
    | "artifact_created"
    | "artifact_ref"
    | "reminder_created"
    | "reminder_fired"
    | "reminder_expired"
    | "space_created"
    | "approval_created"
    | "scheduled_job_created"
    | "scheduled_job_ran";
  artifact_id?: string;
  reminder_id?: string;
  job_id?: string;
  space_id?: string;
  approval_id?: string;
  title?: string;
  name?: string;
  summary?: string;
  description?: string;
  detail?: string;
  trigger_at?: string;
  fired_at?: string;
  reason?: string;
  status?: string;
  action_type?: string;
  supports_task_grant?: boolean;
  supports_space_grant?: boolean;
  grant_scope?: ApprovalGrantScope | null;
  synced_messages?: number;
  synced_artifacts?: number;
  synced_reminders?: number;
  size_bytes?: number;
}

export interface ChatMessage {
  id: string;
  space_id: string | null;
  task_id: string | null;
  role: "user" | "assistant" | "system_card";
  content: string;
  attachments: MessageAttachment[];
  model_used?: string | null;
  input_tokens: number;
  output_tokens: number;
  created_at: string;
}

export interface ChecklistItem {
  id: string;
  text: string;
  done: boolean;
}

export interface SpaceBoard {
  checklist?: ChecklistItem[];
  key_facts?: string[];
  app_state?: Record<string, unknown>;
}

export interface SpaceItem {
  id: string;
  slug: string;
  name: string;
  icon: string;
  description: string;
  board: SpaceBoard;
  status: "active" | "archived";
  source_msg_id?: string | null;
  artifact_count: number;
  pending_reminder_count: number;
  memory_md?: string;
  artifacts?: ArtifactItem[];
  reminders?: ReminderItem[];
  created_at: string;
  updated_at: string;
}

export interface ArtifactItem {
  id: string;
  space_id: string | null;
  title: string;
  rel_path: string;
  mime_type: string;
  size_bytes: number;
  summary: string;
  source_type: "agent_generated" | "user_upload" | "web_clip";
  is_text?: boolean;
  content?: string | null;
  truncated?: boolean;
  created_at: string;
  updated_at: string;
}

export interface ReminderItem {
  id: string;
  space_id: string | null;
  artifact_id: string | null;
  title: string;
  detail: string;
  kind: "once" | "cron";
  trigger_at: string;
  cron_expr?: string | null;
  channels: string[];
  status: "pending" | "sent" | "failed" | "cancelled" | "expired";
  retry_count: number;
  last_triggered_at?: string | null;
  last_error?: string | null;
  created_at: string;
}

export interface ToolStep {
  step: number;
  tool: string;
  args?: Record<string, unknown>;
  status: "running" | "done" | "error" | "waiting_approval";
  summary?: string;
  ts?: string;
}

export type ApprovalGrantScope = "space" | "task" | "once";

export interface ResumedTaskItem {
  id: string;
  parent_task_id?: string | null;
  root_task_id?: string | null;
  status: "running" | "waiting_approval" | "succeeded" | "failed" | "cancelled";
  steps: ToolStep[];
  error_text?: string | null;
  token_total: number;
  created_at: string;
  finished_at?: string | null;
  resume_index: number;
}

export interface TaskItem {
  id: string;
  space_id: string | null;
  parent_task_id?: string | null;
  root_task_id?: string | null;
  chain_id?: string;
  chain_task_ids?: string[];
  pending_approval_ids?: string[];
  title: string;
  kind: "chat_agent" | "space_promote" | "scheduled_job";
  status: "running" | "waiting_approval" | "succeeded" | "failed" | "cancelled";
  steps: ToolStep[];
  resumed_tasks?: ResumedTaskItem[];
  latest_activity_at?: string;
  error_text?: string | null;
  token_total: number;
  created_at: string;
  finished_at?: string | null;
}

export interface ActiveChatTask {
  id: string;
  space_id: string | null;
  parent_task_id?: string | null;
  root_task_id?: string | null;
  title: string;
  kind: "chat_agent" | "space_promote" | "scheduled_job";
  status: "running" | "waiting_approval" | "succeeded" | "failed" | "cancelled";
  steps: ToolStep[];
  error_text?: string | null;
  created_at: string;
  finished_at?: string | null;
  live?: boolean;
  message?: ChatMessage | null;
}

export interface ApprovalItem {
  id: string;
  task_id: string;
  space_id: string | null;
  action_type: string;
  risk_reason: string;
  payload: Record<string, unknown>;
  supports_task_grant?: boolean;
  supports_space_grant?: boolean;
  status: "pending" | "approved" | "rejected" | "expired";
  created_at: string;
  resolved_at?: string | null;
}

export interface ScheduledJobItem {
  id: string;
  space_id: string | null;
  name: string;
  prompt: string;
  cron_expr: string;
  next_run_at: string;
  enabled: boolean;
  notify_channels: NotifyChannel[];
  notify_on_change_only: boolean;
  max_tokens_per_run: number;
  max_steps: number;
  last_run_at?: string | null;
  last_status?: string | null;
  last_summary?: string | null;
  last_error?: string | null;
  last_task_id?: string | null;
  last_tokens: number;
  run_count: number;
  created_at: string;
  updated_at: string;
}

export interface ActivityBadgeResponse {
  pending_approvals: number;
  running_tasks: number;
  waiting_approval_tasks: number;
}

export interface ApprovalResolveResult {
  status: "approved" | "rejected" | "expired";
  alreadyResolved?: boolean;
  grantScope?: ApprovalGrantScope | null;
  resumedTaskId?: string | null;
  resumeSkippedReason?: string | null;
}

export interface SpaceActionGrantItem {
  id: string;
  user_id: string;
  space_id: string | null;
  scope_type: "space" | "main";
  space_name: string;
  space_icon?: string | null;
  action_type: string;
  source_approval_id?: string | null;
  granted_at: string;
  expires_at: string | null;
  expired?: boolean;
}

export interface ApprovalGrantsResponse {
  grants: SpaceActionGrantItem[];
  ttl_days: number;
}

export interface ActivityResponse {
  approvals: ApprovalItem[];
  tasks: TaskItem[];
  reminders: ReminderItem[];
  scheduled_jobs?: ScheduledJobItem[];
  counts: {
    pending_approvals: number;
    pending_reminders: number;
    running_tasks: number;
    waiting_approval_tasks?: number;
    active_jobs?: number;
  };
}

export interface LLMProviderItem {
  id: string;
  name: string;
  protocol: ProtocolType;
  base_url: string;
  fast_model: string;
  strong_model: string;
  is_default: boolean;
  enabled: boolean;
  share_mode?: ShareModeType;
  shared_user_ids?: string[];
  has_api_key: boolean;
  api_key_masked: string;
  reachability_hint?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SettingsResponse {
  search_provider: SearchProviderType;
  has_search_key: boolean;
  search_key_masked: string;
  searxng_base_url: string;
  shared_search_enabled?: boolean;
  feishu_webhook_url: string;
  has_feishu_secret: boolean;
  feishu_secret_masked: string;
  has_bark_url: boolean;
  bark_url_masked: string;
  timezone: string;
  today_usage?: {
    date_cst: string;
    input_tokens: number;
    output_tokens: number;
    total_tokens: number;
    tool_steps: number;
    daily_token_cap: number;
  };
  quota?: UserQuotaStatus;
  shared_provider?: SharedProviderPublicInfo;
  sft_logging_enabled?: boolean;
  sft_redact_pii?: boolean;
  sft_stats?: {
    enabled: boolean;
    redact_pii: boolean;
    log_dir: string;
    file_count: number;
    total_records: number;
    succeeded_records: number;
    tool_records: number;
    total_bytes: number;
    models: Record<string, number>;
    tool_counts: Record<string, number>;
  };
  providers: LLMProviderItem[];
  profile_md: string;
  persona_md?: string;
  global_memory_md?: string;
  memory_files_dir?: string;
}

export interface ProviderTestResult {
  ok: boolean;
  latency_ms: number;
  model: string;
  reply_preview: string;
  hint?: string | null;
  error_detail?: string | null;
}

export type ProgressStepStatus = "pending" | "in_progress" | "done" | "failed" | "skipped";

export interface ProgressStep {
  id: number;
  title: string;
  status: ProgressStepStatus;
  summary: string;
  mistake: string;
  lesson: string;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface ProgressMetrics {
  total: number;
  done: number;
  failed: number;
  skipped: number;
  in_progress: number;
  pending: number;
  completed: number;
  percent: number;
  elapsed_sec: number;
}

export interface ProgressPlan {
  id: string;
  space_id: string | null;
  task_id?: string | null;
  title: string;
  goal: string;
  steps: ProgressStep[];
  status: "active" | "archived";
  metrics: ProgressMetrics;
  created_at: string;
  updated_at: string;
  finished_at?: string | null;
}

export interface ProgressLesson {
  id: string;
  space_id: string | null;
  task_title: string;
  step_title: string;
  mistake: string;
  rule: string;
  scope: "project" | "global";
  resolved: boolean;
  created_at: string;
}

export interface RuntimeTaskSnapshot {
  id: string;
  space_id: string | null;
  title: string;
  kind: string;
  status: "running" | "waiting_approval" | "succeeded" | "failed" | "cancelled";
  steps: ToolStep[];
  error_text?: string | null;
  token_total: number;
  created_at: string;
  finished_at?: string | null;
}

export interface ProgressSnapshot {
  active_task: ProgressPlan | null;
  metrics: ProgressMetrics;
  runtime_tasks?: RuntimeTaskSnapshot[];
  history: ProgressPlan[];
  lessons: ProgressLesson[];
  lesson_stats: {
    total: number;
    unresolved: number;
  };
  server_time: string;
}

export interface SpaceAppResponse {
  space_id: string;
  has_app: boolean;
  html: string;
}

export interface SpaceAppSaveResponse {
  ok: boolean;
  space_id: string;
  has_app: boolean;
}

export interface VaultCredentialItem {
  id: string;
  label: string;
  domain: string;
  username_masked: string;
  has_secret: boolean;
  secret_masked: string;
  notes: string;
  space_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface BridgeStatusResponse {
  connected: boolean;
  device_name: string;
  os: string;
  capabilities: string[];
  connected_at: string | null;
  last_heartbeat_at: string | null;
  has_token: boolean;
  token_masked: string;
  browser_ready?: boolean;
  takeover_active?: boolean;
}

export interface BridgeTokenResponse {
  token: string;
  token_masked: string;
  ws_url_hint: string;
}

export type ConnectorAuthKind = "oauth2_pkce" | "api_token";
export type ConnectorStatus = "connected" | "expired" | "revoked" | "pending_oauth";

export interface ConnectorRecord {
  id: string;
  provider: string;
  label: string;
  auth_kind: ConnectorAuthKind;
  base_url: string;
  scopes: string[];
  status: ConnectorStatus;
  account_meta: Record<string, unknown>;
  space_id: string | null;
  has_access_token: boolean;
  token_masked: string;
  created_at: string;
  updated_at: string;
}

export interface ConnectorCatalogItem {
  provider: string;
  name: string;
  auth_kinds: ConnectorAuthKind[];
  description: string;
  default_base_url: string;
  default_scopes: string[];
  read_actions: string[];
  write_actions: string[];
  token_help_url: string;
}

export interface ConnectorsResponse {
  connectors: ConnectorRecord[];
  catalog: ConnectorCatalogItem[];
}

export interface CreateConnectorPayload {
  provider: string;
  label: string;
  auth_kind: ConnectorAuthKind;
  base_url?: string;
  api_token?: string;
  app_id?: string;
  app_secret?: string;
  client_id?: string;
  client_secret?: string;
  scopes?: string[];
  space_id?: string | null;
}

export interface ConnectorTestResponse {
  ok: boolean;
  status: string;
  account_meta: Record<string, unknown>;
  message: string;
}

export interface ConnectorOAuthStartResponse {
  ok: boolean;
  authorize_url: string;
  state: string;
  expires_at: string;
}

export interface FeishuBotConfigResponse {
  configured: boolean;
  has_verification_token: boolean;
  verification_token_masked: string;
  has_encrypt_key: boolean;
  encrypt_key_masked: string;
  allowed_open_ids: string[];
  connector_id: string | null;
  callback_url_hint: string;
}

export interface FeishuBotConfigUpdatePayload {
  verification_token?: string;
  clear_verification_token?: boolean;
  encrypt_key?: string;
  clear_encrypt_key?: boolean;
  allowed_open_ids?: string[] | string;
  connector_id?: string | null;
}

export type ToolPermissionLevel = "L0" | "L1" | "L2";

export interface ToolParameterItem {
  name: string;
  type: string;
  required: boolean;
  description: string;
  default: unknown;
  enum: string[] | null;
}

export interface ToolRegistryItem {
  name: string;
  description: string;
  summary: string;
  raw_description: string;
  category: string;
  permission_level: ToolPermissionLevel;
  permission_note: string;
  params_summary: string;
  parameters: ToolParameterItem[];
  call_count_7d: number;
  success_count_7d: number;
  failed_count_7d: number;
}

export interface ToolTopStatItem {
  tool_name: string;
  category: string;
  permission_level: ToolPermissionLevel;
  total_calls: number;
  success_calls: number;
  failed_calls: number;
  success_rate: number;
  last_called_at: string;
}

export interface ToolMissingStatItem {
  tool_name: string;
  count: number;
  last_called_at: string;
}

export interface ToolCallStats {
  window_days: number;
  scope: "all" | "self";
  total_calls: number;
  success_calls: number;
  failed_calls: number;
  missing_calls: number;
  top_tools: ToolTopStatItem[];
  missing_tools: ToolMissingStatItem[];
}

export interface ToolsOverviewResponse {
  total: number;
  registered_total: number;
  categories: string[];
  tools: ToolRegistryItem[];
  stats: ToolCallStats;
}
