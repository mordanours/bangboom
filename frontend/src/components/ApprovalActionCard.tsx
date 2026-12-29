import { useCallback, useRef, useState } from "react";
import { Loader2, Shield } from "lucide-react";
import { formatAgo } from "../lib/format";
import type {
  ApprovalGrantScope,
  ApprovalItem,
  ApprovalResolveResult,
  MessageAttachment,
} from "../lib/types";

export const SPACE_GRANTABLE_ACTION_TYPES = new Set(["run_cloud_sandbox"]);
export const TASK_GRANTABLE_ACTION_TYPES = SPACE_GRANTABLE_ACTION_TYPES;

export const APPROVAL_ACTION_LABEL: Record<string, string> = {
  run_cloud_sandbox: "云端沙箱执行",
  connector_call: "云端连接器写操作",
  pc_browser_act: "本机隔离浏览器敏感操作",
  pc_run_command: "个人电脑命令执行",
  delete_artifact: "删除产物文件",
  use_vault_credential: "使用保险箱凭据",
  credential_use: "使用保险箱凭据",
  request_credential_use: "使用保险箱凭据",
};

export const APPROVAL_STATUS_META: Record<
  "approved" | "rejected" | "expired",
  { label: string; dotCls: string; textCls: string }
> = {
  approved: { label: "已批准", dotCls: "is-ok", textCls: "text-ok" },
  rejected: { label: "已拒绝", dotCls: "is-danger", textCls: "text-danger" },
  expired: { label: "已过期", dotCls: "", textCls: "text-subtle" },
};

const SENSITIVE_KEY_RE =
  /(password|passwd|pwd|secret|token|api[_-]?key|otp|pin|cvv|cvc|card|cookie|authorization|验证码|密码|口令|卡号)/i;
const SENSITIVE_TARGET_RE =
  /(password|passwd|pwd|otp|pin|cvv|cvc|card|secret|token|验证码|密码|口令|银行卡|卡号)/i;

function truncatePreview(text: string, maxLen = 180): string {
  return text.length > maxLen ? `${text.slice(0, maxLen)}…` : text;
}

function sanitizePreviewValue(key: string, value: unknown): unknown {
  if (value === null || value === undefined) return value;
  if (SENSITIVE_KEY_RE.test(key)) {
    return typeof value === "string" && value === "" ? "" : "••••••";
  }
  if (typeof value === "string") {
    return truncatePreview(value, 160);
  }
  if (Array.isArray(value)) {
    return value.slice(0, 8).map((item) => sanitizePreviewValue(key, item));
  }
  if (typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 12)) {
      out[k] = sanitizePreviewValue(k, v);
    }
    return out;
  }
  return value;
}

function sanitizeUrlForPreview(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    for (const key of Array.from(parsed.searchParams.keys())) {
      if (SENSITIVE_KEY_RE.test(key) || /^(code|state|sig|signature|key)$/i.test(key)) {
        parsed.searchParams.set(key, "***");
      }
    }
    return truncatePreview(parsed.toString(), 200);
  } catch {
    return truncatePreview(rawUrl, 200);
  }
}

export function supportsTaskGrant(actionType?: string | null, flag?: boolean): boolean {
  if (typeof flag === "boolean") return flag;
  return Boolean(actionType && TASK_GRANTABLE_ACTION_TYPES.has(actionType));
}

export function getApprovalCardMeta(att: MessageAttachment): { title: string; detail: string } {
  const actionType = att.action_type || "";
  const reason = att.reason || att.detail || att.description || "";
  switch (actionType) {
    case "delete_artifact":
      return { title: att.title ? `删除文档「${att.title}」` : "删除文档", detail: reason };
    case "run_cloud_sandbox":
      return { title: "在云端沙箱运行代码", detail: reason || att.title || "" };
    case "pc_run_command":
      return { title: "在电脑上运行命令", detail: reason || att.title || "" };
    case "use_vault_credential":
      return { title: att.title ? `使用凭据「${att.title}」` : "使用凭据", detail: reason };
    case "connector_call":
      return { title: att.title ? `连接器写操作「${att.title}」` : "云端连接器写操作", detail: reason };
    case "pc_browser_act":
      return { title: att.title ? `隔离浏览器操作「${att.title}」` : "本机隔离浏览器敏感操作", detail: reason };
    default:
      return { title: att.title || APPROVAL_ACTION_LABEL[actionType] || "高风险操作", detail: reason };
  }
}

export function getApprovalItemMeta(apr: ApprovalItem): { title: string; detail: string } {
  const payload = apr.payload || {};
  const reason =
    typeof payload.reason === "string" && payload.reason.trim()
      ? payload.reason.trim()
      : apr.risk_reason || "";
  switch (apr.action_type) {
    case "delete_artifact": {
      const docTitle = typeof payload.title === "string" ? payload.title.trim() : "";
      return { title: docTitle ? `删除文档「${docTitle}」` : "删除文档", detail: reason };
    }
    case "run_cloud_sandbox":
      return { title: "在云端沙箱运行代码", detail: reason };
    case "pc_run_command":
      return { title: "在电脑上运行命令", detail: reason };
    case "use_vault_credential": {
      const label = typeof payload.label === "string" ? payload.label.trim() : "";
      const purpose = typeof payload.purpose === "string" ? payload.purpose.trim() : reason;
      return { title: label ? `使用凭据「${label}」` : "使用凭据", detail: purpose };
    }
    case "connector_call": {
      const label = typeof payload.label === "string" ? payload.label.trim() : "";
      const action = typeof payload.action === "string" ? payload.action.trim() : "";
      const suffix = [label, action].filter(Boolean).join(" · ");
      return { title: suffix ? `连接器写操作「${suffix}」` : "云端连接器写操作", detail: reason };
    }
    case "pc_browser_act":
      return { title: "本机隔离浏览器敏感操作", detail: reason };
    default:
      return {
        title: APPROVAL_ACTION_LABEL[apr.action_type] || "高风险操作",
        detail: reason,
      };
  }
}

export function formatApprovalPayload(apr: ApprovalItem) {
  const payload = apr.payload || {};

  if (apr.action_type === "run_cloud_sandbox") {
    const language = typeof payload.language === "string" ? payload.language : "python";
    const timeoutSec =
      typeof payload.timeout_sec === "number" ? payload.timeout_sec : undefined;
    const code = typeof payload.code === "string" ? payload.code.trim() : "";
    if (!code) return null;
    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-1.5 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="chip num">{language}</span>
          {timeoutSec !== undefined && (
            <span className="num text-[11px] text-subtle">超时 {timeoutSec}s</span>
          )}
        </div>
        <pre className="m-0 num text-[11.5px] leading-[1.45] text-muted max-h-[120px] overflow-auto whitespace-pre-wrap break-all">
          {truncatePreview(code, 500)}
        </pre>
      </div>
    );
  }

  if (apr.action_type === "connector_call") {
    const provider = typeof payload.provider === "string" ? payload.provider : "";
    const label = typeof payload.label === "string" ? payload.label : "";
    const action = typeof payload.action === "string" ? payload.action : "";
    const rawParams = payload.params;
    const sanitizedParams =
      rawParams && typeof rawParams === "object"
        ? sanitizePreviewValue("params", rawParams)
        : rawParams;
    const paramsJson =
      sanitizedParams !== undefined && sanitizedParams !== null
        ? JSON.stringify(sanitizedParams, null, 2)
        : "";

    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-2 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {provider && <span className="chip num">{provider}</span>}
          {label && <span className="font-medium text-ink">{label}</span>}
          {action && <span className="code-chip">{action}</span>}
        </div>
        {paramsJson && paramsJson !== "{}" && (
          <pre className="m-0 num text-[11.5px] leading-[1.5] text-muted max-h-[140px] overflow-auto whitespace-pre-wrap break-all">
            {truncatePreview(paramsJson, 600)}
          </pre>
        )}
      </div>
    );
  }

  if (apr.action_type === "pc_browser_act") {
    const action = typeof payload.action === "string" ? payload.action : "";
    const targetLabel = typeof payload.target_label === "string" ? payload.target_label : "";
    const ref = typeof payload.ref === "string" ? payload.ref : "";
    const direction = typeof payload.direction === "string" ? payload.direction : "";
    const url = typeof payload.url === "string" ? payload.url : "";
    const hasValue =
      payload.value !== undefined && payload.value !== null && String(payload.value) !== "";
    const isSensitiveInput =
      SENSITIVE_TARGET_RE.test(targetLabel) ||
      SENSITIVE_TARGET_RE.test(ref) ||
      SENSITIVE_TARGET_RE.test(action);
    const displayValue = hasValue
      ? isSensitiveInput
        ? "••••••"
        : truncatePreview(String(payload.value), 120)
      : "";

    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-1.5 text-[12px]">
        <div className="flex flex-wrap items-center gap-2">
          {action && <span className="chip num">{action}</span>}
          {(targetLabel || ref) && (
            <span className="text-ink">
              {targetLabel || "目标元素"}
              {ref && <span className="num text-[11px] text-subtle ml-1.5">[{ref}]</span>}
            </span>
          )}
          {direction && <span className="num text-[11px] text-subtle">方向：{direction}</span>}
        </div>
        {url && (
          <div className="num text-[11.5px] text-subtle break-all">
            地址：{sanitizeUrlForPreview(url)}
          </div>
        )}
        {hasValue && (
          <div className="num text-[11.5px] text-muted break-all">内容：{displayValue}</div>
        )}
      </div>
    );
  }

  if (apr.action_type === "pc_run_command") {
    const command = typeof payload.command === "string" ? payload.command.trim() : "";
    const cwd = typeof payload.cwd === "string" ? payload.cwd.trim() : "";
    if (!command) return null;
    return (
      <div className="rounded-[8px] bg-oat border border-line px-3 py-2 space-y-1 text-[12px]">
        {cwd && <div className="num text-[11px] text-subtle break-all">目录：{cwd}</div>}
        <pre className="m-0 num text-[11.5px] leading-[1.45] text-muted max-h-[100px] overflow-auto whitespace-pre-wrap break-all">
          {truncatePreview(command, 400)}
        </pre>
      </div>
    );
  }

  return null;
}

export type ApprovalBusyAction = "approve_task" | "approve_once" | "reject";

export function useApprovalResolver(
  onResolveApproval: (
    id: string,
    decision: "approve" | "reject",
    grantScope?: ApprovalGrantScope
  ) => Promise<ApprovalResolveResult>,
  onResolved?: (
    id: string,
    decision: "approve" | "reject",
    outcome: ApprovalResolveResult
  ) => void
) {
  const [busyActions, setBusyActions] = useState<Record<string, ApprovalBusyAction>>({});
  const [resolvedMap, setResolvedMap] = useState<Record<string, ApprovalResolveResult>>({});
  const [errorMap, setErrorMap] = useState<Record<string, string>>({});
  const inFlightRef = useRef<Set<string>>(new Set());
  const onResolvedRef = useRef(onResolved);
  onResolvedRef.current = onResolved;

  const resolve = useCallback(
    async (
      id: string,
      decision: "approve" | "reject",
      grantScope?: ApprovalGrantScope
    ) => {
      if (inFlightRef.current.has(id)) return;
      inFlightRef.current.add(id);
      const actionKey: ApprovalBusyAction =
        decision === "reject"
          ? "reject"
          : grantScope === "once"
            ? "approve_once"
            : "approve_task";
      setBusyActions((prev) => ({ ...prev, [id]: actionKey }));
      setErrorMap((prev) => {
        if (!(id in prev)) return prev;
        const next = { ...prev };
        delete next[id];
        return next;
      });
      try {
        const outcome = await onResolveApproval(id, decision, grantScope);
        setResolvedMap((prev) => ({ ...prev, [id]: outcome }));
        onResolvedRef.current?.(id, decision, outcome);
      } catch (err) {
        setErrorMap((prev) => ({
          ...prev,
          [id]: err instanceof Error && err.message ? err.message : "操作失败，请稍后重试",
        }));
      } finally {
        inFlightRef.current.delete(id);
        setBusyActions((prev) => {
          const next = { ...prev };
          delete next[id];
          return next;
        });
      }
    },
    [onResolveApproval]
  );

  return {
    busyActions,
    resolvedMap,
    errorMap,
    resolve,
  };
}

interface ApprovalActionCardProps {
  approvalId: string;
  actionType?: string;
  title: string;
  detail?: string;
  createdAt?: string;
  spaceId?: string | null;
  approval?: ApprovalItem | null;
  statusHint?: string;
  grantScopeHint?: ApprovalGrantScope | null;
  supportsTaskGrantFlag?: boolean;
  supportsSpaceGrantFlag?: boolean;
  variant?: "chat" | "detail" | "task";
  busyAction?: ApprovalBusyAction;
  localOutcome?: ApprovalResolveResult;
  errorMessage?: string;
  onResolve: (
    id: string,
    decision: "approve" | "reject",
    grantScope?: ApprovalGrantScope
  ) => void | Promise<void>;
}

function normalizeFinalStatus(
  localOutcome?: ApprovalResolveResult,
  liveStatus?: string,
  statusHint?: string
): "approved" | "rejected" | "expired" | null {
  if (localOutcome?.status) return localOutcome.status;
  const raw = liveStatus || statusHint || "";
  if (raw === "approved" || raw === "succeeded") return "approved";
  if (raw === "rejected") return "rejected";
  if (raw === "expired") return "expired";
  return null;
}

export function ApprovalActionCard({
  approvalId,
  actionType,
  title,
  detail,
  createdAt,
  spaceId,
  approval,
  statusHint,
  grantScopeHint,
  supportsTaskGrantFlag,
  supportsSpaceGrantFlag,
  variant = "chat",
  busyAction,
  localOutcome,
  errorMessage,
  onResolve,
}: ApprovalActionCardProps) {
  const effectiveActionType = approval?.action_type || actionType || "";
  const canSpaceGrant = supportsTaskGrant(
    effectiveActionType,
    approval?.supports_space_grant ??
      approval?.supports_task_grant ??
      supportsSpaceGrantFlag ??
      supportsTaskGrantFlag
  );
  const rawSpaceId = approval?.space_id ?? spaceId ?? null;
  const effectiveSpaceId = rawSpaceId && rawSpaceId !== "main" ? rawSpaceId : null;
  const finalStatus = normalizeFinalStatus(localOutcome, approval?.status, statusHint);
  const statusMeta = finalStatus ? APPROVAL_STATUS_META[finalStatus] : null;
  const busy = Boolean(busyAction);
  const actionLabel =
    APPROVAL_ACTION_LABEL[effectiveActionType] || effectiveActionType || "高风险操作";

  const payloadGrantScope = approval?.payload?.grant_scope;
  const resolvedScope: ApprovalGrantScope | null =
    localOutcome?.grantScope ||
    (payloadGrantScope === "once" ||
    payloadGrantScope === "space" ||
    payloadGrantScope === "task"
      ? payloadGrantScope
      : null) ||
    grantScopeHint ||
    null;

  const grantNote =
    finalStatus === "approved" && canSpaceGrant
      ? resolvedScope === "once"
        ? "仅本次"
        : resolvedScope === "space" || resolvedScope === "task"
          ? effectiveSpaceId
            ? "本空间后续沙箱自动放行"
            : "主对话后续沙箱自动放行"
          : ""
      : "";

  const grantHelperText = effectiveSpaceId
    ? "点「允许（本空间内后续沙箱自动放行）」将在本空间内自动放行后续沙箱执行（7 天有效，可在设置 → 安全中随时撤销）；选「仅本次」仅批准这一次。"
    : "点「允许（本空间内后续沙箱自动放行）」将在当前主对话会话内自动放行后续沙箱执行（7 天有效，可在设置 → 安全中随时撤销）；选「仅本次」仅批准这一次。";

  const actionButtons = (
    <div className="flex flex-wrap items-center justify-end gap-2 shrink-0">
      <button
        type="button"
        disabled={busy}
        onClick={() => void onResolve(approvalId, "reject")}
        className="btn-small"
      >
        {busyAction === "reject" ? (
          <>
            <Loader2 className="w-3 h-3 animate-spin" />
            <span>处理中…</span>
          </>
        ) : (
          "拒绝"
        )}
      </button>
      {canSpaceGrant && (
        <button
          type="button"
          disabled={busy}
          onClick={() => void onResolve(approvalId, "approve", "once")}
          title="仅批准本次执行，后续沙箱调用仍需再次确认"
          className="btn-small"
        >
          {busyAction === "approve_once" ? (
            <>
              <Loader2 className="w-3 h-3 animate-spin" />
              <span>处理中…</span>
            </>
          ) : (
            "仅本次"
          )}
        </button>
      )}
      <button
        type="button"
        disabled={busy}
        onClick={() => void onResolve(approvalId, "approve", canSpaceGrant ? "space" : "once")}
        title={
          canSpaceGrant
            ? effectiveSpaceId
              ? "允许本次执行，并在本空间内自动放行后续沙箱调用（7 天有效，可在设置页撤销）"
              : "允许本次执行，并在主对话会话内自动放行后续沙箱调用（7 天有效，可在设置页撤销）"
            : "允许执行此操作"
        }
        className={`btn-small-dark ${canSpaceGrant ? "!h-auto min-h-[28px] py-1 leading-snug whitespace-normal text-left" : ""}`.trim()}
      >
        {busyAction === "approve_task" || (!canSpaceGrant && busyAction === "approve_once") ? (
          <>
            <Loader2 className="w-3 h-3 animate-spin" />
            <span>处理中…</span>
          </>
        ) : canSpaceGrant ? (
          "允许（本空间内后续沙箱自动放行）"
        ) : (
          "允许"
        )}
      </button>
    </div>
  );

  if (variant === "chat") {
    if (statusMeta) {
      return (
        <div className="flex items-center gap-2 text-[13px] text-subtle min-w-0">
          <span className={`dot ${statusMeta.dotCls}`} />
          <span className="truncate">
            {statusMeta.label}
            {grantNote ? `（${grantNote}）` : ""} · {title}
            {localOutcome?.alreadyResolved ? "（已同步最新状态）" : ""}
          </span>
        </div>
      );
    }

    return (
      <div className="rounded-xl bg-oat border border-line px-4 py-3 space-y-2">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Shield className="w-4 h-4 text-muted shrink-0" aria-hidden />
          <div className="min-w-0 flex-1 basis-48">
            <div className="text-[14px] font-medium text-ink truncate">{title}</div>
            {detail && <div className="text-[12.5px] text-subtle truncate">{detail}</div>}
          </div>
          {actionButtons}
        </div>
        {approval && formatApprovalPayload(approval)}
        {canSpaceGrant && (
          <div className="text-[11.5px] text-subtle pl-7">
            {grantHelperText}
          </div>
        )}
        {errorMessage && (
          <div role="alert" className="text-[12px] text-danger">
            {errorMessage}
          </div>
        )}
      </div>
    );
  }

  if (variant === "task") {
    return (
      <div className="rounded-[10px] bg-oat border border-line px-3 py-2.5 space-y-2">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1 space-y-1">
            <div className="flex items-center gap-1.5 text-[13px] font-medium text-ink">
              <Shield className="w-3.5 h-3.5 text-warn shrink-0" aria-hidden />
              <span className="break-words">{title}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[11.5px] text-subtle">
              <span className="chip">{actionLabel}</span>
              {createdAt && <span>{formatAgo(createdAt)}</span>}
            </div>
          </div>
          {statusMeta ? (
            <span
              className={`inline-flex items-center gap-1.5 text-[12px] font-medium shrink-0 ${statusMeta.textCls}`}
            >
              <span className={`dot ${statusMeta.dotCls}`} />
              <span>{statusMeta.label}</span>
              {grantNote && (
                <span className="text-[11px] font-normal text-subtle">（{grantNote}）</span>
              )}
              {localOutcome?.alreadyResolved && (
                <span className="text-[11px] font-normal text-subtle">（已同步最新状态）</span>
              )}
            </span>
          ) : (
            actionButtons
          )}
        </div>
        {approval && formatApprovalPayload(approval)}
        {!statusMeta && canSpaceGrant && (
          <div className="text-[11.5px] text-subtle">
            {grantHelperText}
          </div>
        )}
        {errorMessage && (
          <div role="alert" className="text-[12px] text-danger">
            {errorMessage}
          </div>
        )}
      </div>
    );
  }

  // variant === "detail" (ActivityHub Todo tab)
  return (
    <div className="py-3 first:pt-0 last:pb-0 space-y-2">
      <div className="text-[14px] font-semibold text-ink">{title}</div>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-subtle">
        <span className="chip">{actionLabel}</span>
        {createdAt && <span>{formatAgo(createdAt)}</span>}
      </div>
      {approval && formatApprovalPayload(approval)}
      {!statusMeta && canSpaceGrant && (
        <div className="text-[11.5px] text-subtle">
          {grantHelperText}
        </div>
      )}
      {errorMessage && (
        <div role="alert" className="text-[12px] text-danger">
          {errorMessage}
        </div>
      )}
      <div className="flex items-center justify-end gap-2">
        {statusMeta ? (
          <span
            className={`inline-flex items-center gap-1.5 text-[12.5px] font-medium ${statusMeta.textCls}`}
          >
            <span className={`dot ${statusMeta.dotCls}`} />
            <span>{statusMeta.label}</span>
            {grantNote && (
              <span className="text-[11.5px] font-normal text-subtle">（{grantNote}）</span>
            )}
            {localOutcome?.alreadyResolved && (
              <span className="text-[11.5px] font-normal text-subtle">（已同步最新状态）</span>
            )}
          </span>
        ) : (
          actionButtons
        )}
      </div>
    </div>
  );
}
