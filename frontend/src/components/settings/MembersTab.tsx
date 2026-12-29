import { FormEvent, Fragment, useCallback, useEffect, useState } from "react";
import { Check, Copy, Loader2, Plus, RefreshCw, RotateCcw, Ticket, Trash2 } from "lucide-react";
import { api } from "../../lib/api";
import { formatAgo, formatTokens, formatWhen } from "../../lib/format";
import type { InviteCodeItem, ManagedUserItem, UsageLogItem } from "../../lib/types";
import { ConfirmButton, InlineAlert, SavedBadge, useSavedFlash } from "./shared";

const QUOTA_PRESETS = [3, 5, 10, 20];
const EXPIRY_SHORTCUT_DAYS = [7, 30];

function getBeijingTodayStr(): string {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(new Date());
    const y = parts.find((p) => p.type === "year")?.value;
    const m = parts.find((p) => p.type === "month")?.value;
    const d = parts.find((p) => p.type === "day")?.value;
    if (y && m && d) return `${y}-${m}-${d}`;
  } catch {
    // fallback below
  }
  return new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
}

function addDaysToYmd(ymd: string, days: number): string {
  const [y, m, d] = ymd.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
}

export function MembersTab({ selfUserId }: { selfUserId: string }) {
  const [invites, setInvites] = useState<InviteCodeItem[]>([]);
  const [users, setUsers] = useState<ManagedUserItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [createdBadge, flashCreated] = useSavedFlash();
  const [memberSaved, flashMemberSaved] = useSavedFlash();

  const [showCreate, setShowCreate] = useState(false);
  const [label, setLabel] = useState("");
  const [maxUses, setMaxUses] = useState(1);
  const [expiresDays, setExpiresDays] = useState("7");
  const [accessDays, setAccessDays] = useState("");
  const [creating, setCreating] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [busyInviteId, setBusyInviteId] = useState<string | null>(null);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);

  // Quota & expiry editor & usage log state
  const [editingQuotaUserId, setEditingQuotaUserId] = useState<string | null>(null);
  const [quotaDraftValue, setQuotaDraftValue] = useState("3.00");
  const [quotaDraftUnlimited, setQuotaDraftUnlimited] = useState(false);
  const [editingExpiryUserId, setEditingExpiryUserId] = useState<string | null>(null);
  const [expiryDraftDate, setExpiryDraftDate] = useState("");
  const [expiryDraftPermanent, setExpiryDraftPermanent] = useState(true);
  const [expandedUsageUserId, setExpandedUsageUserId] = useState<string | null>(null);
  const [usageLogsByUser, setUsageLogsByUser] = useState<Record<string, UsageLogItem[]>>({});
  const [loadingUsageUserId, setLoadingUsageUserId] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [invRes, usrRes] = await Promise.all([api.listInvites(), api.listUsers()]);
      setInvites(invRes.invites || []);
      setUsers(usrRes.users || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载成员与邀请码失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleCreateInvite = async (e: FormEvent) => {
    e.preventDefault();
    const uses = Math.max(1, Math.min(100, Math.round(maxUses || 1)));
    let parsedExpiresDays: number | null = null;
    if (expiresDays.trim()) {
      const n = Number(expiresDays.trim());
      if (!Number.isInteger(n) || n < 1 || n > 365) {
        setError("注册截止天数需为 1 ~ 365 的整数，或留空表示长期可注册");
        return;
      }
      parsedExpiresDays = n;
    }
    let parsedAccessDays: number | null = null;
    if (accessDays.trim()) {
      const n = Number(accessDays.trim());
      if (!Number.isInteger(n) || n < 1 || n > 3650) {
        setError("注册后可用天数需为 1 ~ 3650 的整数，或留空");
        return;
      }
      parsedAccessDays = n;
    }
    setCreating(true);
    setError(null);
    try {
      await api.createInvite({
        ...(label.trim() ? { label: label.trim() } : {}),
        max_uses: uses,
        expires_days: parsedExpiresDays,
        access_days: parsedAccessDays,
      });
      setLabel("");
      setMaxUses(1);
      setExpiresDays("7");
      setAccessDays("");
      setShowCreate(false);
      await loadData();
      flashCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成邀请码失败");
    } finally {
      setCreating(false);
    }
  };

  const handleCopyInviteLink = async (inv: InviteCodeItem) => {
    const link = `${window.location.origin}/?invite=${encodeURIComponent(inv.code)}`;
    try {
      await navigator.clipboard.writeText(link);
      setCopiedId(inv.id);
      setTimeout(() => setCopiedId((cur) => (cur === inv.id ? null : cur)), 2000);
    } catch {
      setError(`剪贴板不可用，请手动复制：${link}`);
    }
  };

  const handleRevokeInvite = async (inv: InviteCodeItem) => {
    setBusyInviteId(inv.id);
    setError(null);
    try {
      await api.deleteInvite(inv.id);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "撤销失败");
    } finally {
      setBusyInviteId(null);
    }
  };

  const handleSetUserEnabled = async (user: ManagedUserItem, nextEnabled: boolean) => {
    setBusyUserId(user.id);
    setError(null);
    try {
      await api.setUserEnabled(user.id, nextEnabled);
      await loadData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新成员状态失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const openQuotaEditor = (user: ManagedUserItem) => {
    setEditingExpiryUserId(null);
    if (editingQuotaUserId === user.id) {
      setEditingQuotaUserId(null);
      return;
    }
    setEditingQuotaUserId(user.id);
    setQuotaDraftUnlimited(user.unlimited);
    setQuotaDraftValue(user.quota_cny !== null ? user.quota_cny.toFixed(2) : "3.00");
  };

  const openExpiryEditor = (user: ManagedUserItem) => {
    setEditingQuotaUserId(null);
    if (editingExpiryUserId === user.id) {
      setEditingExpiryUserId(null);
      return;
    }
    setEditingExpiryUserId(user.id);
    setExpiryDraftPermanent(!user.access_expires_at);
    setExpiryDraftDate(user.access_expires_at ? user.access_expires_at.slice(0, 10) : "");
  };

  const handleQuickExtendExpiry = (days: number) => {
    const today = getBeijingTodayStr();
    const base =
      !expiryDraftPermanent && expiryDraftDate && expiryDraftDate >= today
        ? expiryDraftDate
        : today;
    setExpiryDraftPermanent(false);
    setExpiryDraftDate(addDaysToYmd(base, days));
  };

  const handleSaveUserQuota = async (user: ManagedUserItem) => {
    setBusyUserId(user.id);
    setError(null);
    try {
      if (quotaDraftUnlimited) {
        await api.updateUser(user.id, { unlimited_quota: true });
      } else {
        const parsed = Number(quotaDraftValue);
        if (!Number.isFinite(parsed) || parsed < 0 || parsed > 100000) {
          setError("请输入有效的额度金额（0 ~ 100000 元）");
          return;
        }
        await api.updateUser(user.id, { quota_cny: parsed, unlimited_quota: false });
      }
      setEditingQuotaUserId(null);
      await loadData();
      flashMemberSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "调整额度失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleSaveUserExpiry = async (user: ManagedUserItem) => {
    if (!expiryDraftPermanent && !expiryDraftDate.trim()) {
      setError("请选择到期日期，或勾选「长期有效」");
      return;
    }
    setBusyUserId(user.id);
    setError(null);
    try {
      await api.updateUser(user.id, {
        access_expires_at: expiryDraftPermanent ? null : expiryDraftDate.trim(),
      });
      setEditingExpiryUserId(null);
      await loadData();
      flashMemberSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新有效期失败");
    } finally {
      setBusyUserId(null);
    }
  };

  const handleResetUserUsage = async (user: ManagedUserItem) => {
    setBusyUserId(user.id);
    setError(null);
    try {
      await api.resetUserUsage(user.id);
      await loadData();
      flashMemberSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "重置已用额度失败");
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
    setError(null);
    try {
      const res = await api.getUserUsage(user.id, 30);
      setUsageLogsByUser((prev) => ({ ...prev, [user.id]: res.logs || [] }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载用量明细失败");
    } finally {
      setLoadingUsageUserId(null);
    }
  };

  return (
    <div className="space-y-8">
      {error && <InlineAlert>{error}</InlineAlert>}

      {/* Invite Codes */}
      <section className="space-y-3.5">
        <div className="section-head">
          <span className="name">
            邀请码
            {invites.length > 0 && <span className="count">{invites.length}</span>}
          </span>
          <div className="flex items-center gap-1.5">
            <SavedBadge visible={createdBadge} label="已生成" />
            <button
              type="button"
              onClick={() => void loadData()}
              className="btn-icon"
              aria-label="刷新"
              title="刷新"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button type="button" onClick={() => setShowCreate((v) => !v)} className="btn-small">
              <Plus className="h-3.5 w-3.5" />
              <span>生成</span>
            </button>
          </div>
        </div>

        {showCreate && (
          <form
            onSubmit={handleCreateInvite}
            className="anim-rise space-y-3 rounded-[14px] border border-line bg-oat p-4"
          >
            <div className="grid grid-cols-1 items-end gap-2.5 sm:grid-cols-12">
              <div className="sm:col-span-4">
                <label htmlFor="invite-label" className="field-label">
                  备注（可选）
                </label>
                <input
                  id="invite-label"
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="如：给朋友试用"
                  className="field !bg-canvas"
                />
              </div>
              <div className="sm:col-span-2">
                <label htmlFor="invite-uses" className="field-label">
                  可用次数
                </label>
                <input
                  id="invite-uses"
                  type="number"
                  min={1}
                  max={100}
                  value={maxUses}
                  onChange={(e) => setMaxUses(Number(e.target.value) || 1)}
                  className="field num !bg-canvas"
                />
              </div>
              <div className="sm:col-span-3">
                <label htmlFor="invite-expires-days" className="field-label">
                  注册截止（天）
                </label>
                <input
                  id="invite-expires-days"
                  type="number"
                  min={1}
                  max={365}
                  value={expiresDays}
                  onChange={(e) => setExpiresDays(e.target.value)}
                  placeholder="留空不限"
                  className="field num !bg-canvas"
                />
              </div>
              <div className="sm:col-span-3">
                <label htmlFor="invite-access-days" className="field-label">
                  注册后可用（天）
                </label>
                <input
                  id="invite-access-days"
                  type="number"
                  min={1}
                  max={3650}
                  value={accessDays}
                  onChange={(e) => setAccessDays(e.target.value)}
                  placeholder="留空长期/同截止"
                  className="field num !bg-canvas"
                />
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="hint">
                留空「注册后可用」：有注册截止时沿用截止日，两者皆空则账号长期有效。
              </p>
              <div className="flex shrink-0 justify-end gap-1.5">
                <button type="button" onClick={() => setShowCreate(false)} className="btn-ghost">
                  取消
                </button>
                <button type="submit" disabled={creating} className="btn-primary !px-3.5">
                  {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "生成"}
                </button>
              </div>
            </div>
          </form>
        )}

        {loading && invites.length === 0 ? (
          <div className="space-y-2 py-2">
            <div className="skeleton h-10 w-full" />
            <div className="skeleton h-10 w-full" />
          </div>
        ) : invites.length === 0 ? (
          <div className="empty">
            <div className="icon">
              <Ticket className="h-4 w-4" />
            </div>
            <div className="title">暂无邀请码</div>
          </div>
        ) : (
          <div className="border-t border-line">
            {invites.map((inv) => {
              const isExpired = Boolean(
                inv.expires_at && new Date(inv.expires_at).getTime() <= Date.now()
              );
              const isExhausted = inv.used_count >= inv.max_uses;
              const status = !inv.enabled
                ? { label: "已撤销", dot: "" }
                : isExpired
                ? { label: "已过期", dot: "" }
                : isExhausted
                ? { label: "已用尽", dot: "is-warn" }
                : { label: "可用", dot: "is-ok" };

              return (
                <div key={inv.id} className="list-row">
                  <span className={`dot ${status.dot}`} title={status.label} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="code-chip select-all text-[12px]">{inv.code}</span>
                      {inv.label && <span className="truncate text-[13px] text-ink">{inv.label}</span>}
                    </div>
                    <div className="mt-0.5 text-[12px] text-subtle">
                      {status.label} · 已用{" "}
                      <span className="num">
                        {inv.used_count}/{inv.max_uses}
                      </span>{" "}
                      ·{" "}
                      {inv.expires_at ? (
                        <>
                          注册截止 <span className="num">{inv.expires_at.slice(0, 10)}</span>
                        </>
                      ) : (
                        "注册截止 长期"
                      )}{" "}
                      ·{" "}
                      {inv.access_days !== null && inv.access_days !== undefined ? (
                        <>
                          注册后可用 <span className="num">{inv.access_days}</span> 天
                        </>
                      ) : inv.expires_at ? (
                        "注册后可用 同截止日"
                      ) : (
                        "注册后可用 长期"
                      )}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void handleCopyInviteLink(inv)}
                      className="btn-ghost"
                      title="复制注册链接"
                    >
                      {copiedId === inv.id ? (
                        <Check className="h-3.5 w-3.5 text-ok" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                      <span>{copiedId === inv.id ? "已复制" : "链接"}</span>
                    </button>
                    {inv.enabled && (
                      <div data-reveal>
                        <ConfirmButton
                          label="撤销"
                          confirmLabel="确认撤销？"
                          disabled={busyInviteId === inv.id}
                          icon={<Trash2 className="h-3.5 w-3.5" />}
                          onConfirm={() => handleRevokeInvite(inv)}
                        />
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Registered Users & Quota Management */}
      <section className="space-y-3">
        <div className="section-head">
          <span className="name">
            成员与额度
            {users.length > 0 && <span className="count">{users.length}</span>}
          </span>
          <SavedBadge visible={memberSaved} label="已更新" />
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-line text-[12px] text-subtle">
                <th className="py-2 pr-3 font-medium">成员</th>
                <th className="py-2 pr-3 font-medium">密钥</th>
                <th className="py-2 pr-3 text-right font-medium">用量</th>
                <th className="py-2 pr-3 text-right font-medium">额度</th>
                <th className="py-2 pr-3 font-medium">有效期</th>
                <th className="py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {users.map((u) => {
                const isProtected = u.id === "usr_admin" || u.id === selfUserId;
                const busy = busyUserId === u.id;
                const isEditingQuota = editingQuotaUserId === u.id;
                const isEditingExpiry = editingExpiryUserId === u.id;
                const isExpandedLogs = expandedUsageUserId === u.id;
                const userLogs = usageLogsByUser[u.id] || [];
                const expiryDateStr = u.access_expires_at ? u.access_expires_at.slice(0, 10) : "";

                return (
                  <Fragment key={u.id}>
                    <tr className="text-[13px] text-ink">
                      <td
                        className="py-2.5 pr-3 whitespace-nowrap"
                        title={u.last_login_at ? `上次登录 ${formatAgo(u.last_login_at)}` : "尚未登录"}
                      >
                        <div className="flex items-center gap-1.5">
                          <span className="num text-[13px] font-medium">{u.username}</span>
                          <span className={u.role === "admin" ? "chip is-solid" : "chip"}>
                            {u.role === "admin" ? "管理员" : "成员"}
                          </span>
                        </div>
                        {u.display_name && u.display_name !== u.username && (
                          <div className="text-[11.5px] text-subtle">{u.display_name}</div>
                        )}
                      </td>

                      <td className="py-2.5 pr-3 whitespace-nowrap">
                        <span className="chip">{u.has_own_api_key ? "自有" : "共享"}</span>
                      </td>

                      <td className="num py-2.5 pr-3 text-right text-[12px] text-muted whitespace-nowrap">
                        <div>今日 {formatTokens(u.today_tokens || 0)}</div>
                        <div className="text-[11px] text-subtle">
                          累计 {u.total_calls || 0} 次 · {formatTokens(u.total_tokens || 0)}
                        </div>
                      </td>

                      <td className="num py-2.5 pr-3 text-right text-[12px] whitespace-nowrap">
                        {u.unlimited ? (
                          <div>
                            <span className="text-ink">不限额</span>
                            <div className="text-[11px] text-subtle">
                              累计 ¥{(u.lifetime_cost_cny || 0).toFixed(4)}
                            </div>
                          </div>
                        ) : (
                          <div>
                            <div className="text-ink">
                              ¥{(u.used_cny || 0).toFixed(4)} / ¥{(u.quota_cny ?? 0).toFixed(2)}
                            </div>
                            <div className="text-[11px] text-subtle">
                              {u.exceeded ? (
                                <span className="font-medium text-danger">已用完</span>
                              ) : (
                                `剩 ¥${(u.remaining_cny ?? 0).toFixed(4)}`
                              )}
                            </div>
                          </div>
                        )}
                      </td>

                      <td className="py-2.5 pr-3 text-[12px] whitespace-nowrap">
                        {u.role === "admin" || !u.access_expires_at ? (
                          <span className="text-muted">长期有效</span>
                        ) : u.access_expired ? (
                          <div>
                            <span className="inline-flex items-center gap-1.5 font-medium text-danger">
                              <span className="dot is-danger" />
                              已到期
                            </span>
                            {expiryDateStr && (
                              <div className="num text-[11px] text-subtle">{expiryDateStr}</div>
                            )}
                          </div>
                        ) : (
                          <div>
                            <div className="num text-ink">到期 {expiryDateStr}</div>
                            <div className="text-[11px] text-subtle">
                              {u.access_remaining_days === 0 ? (
                                <span className="text-warn">今日到期</span>
                              ) : u.access_remaining_days !== null &&
                                u.access_remaining_days <= 3 ? (
                                <span className="text-warn">
                                  剩余 {u.access_remaining_days} 天
                                </span>
                              ) : u.access_remaining_days !== null ? (
                                `剩余 ${u.access_remaining_days} 天`
                              ) : null}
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
                                disabled={busy}
                                onClick={() => openQuotaEditor(u)}
                                className="btn-ghost !h-[26px] !px-2 !text-[12px]"
                              >
                                调额
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => openExpiryEditor(u)}
                                className="btn-ghost !h-[26px] !px-2 !text-[12px]"
                              >
                                期限
                              </button>
                              <ConfirmButton
                                label="重置"
                                confirmLabel="确认清零？"
                                disabled={busy}
                                icon={<RotateCcw className="h-3 w-3" />}
                                className="!h-[26px] !px-2 !text-[12px]"
                                onConfirm={() => handleResetUserUsage(u)}
                              />
                            </>
                          )}
                          <button
                            type="button"
                            onClick={() => void handleToggleUserUsageLogs(u)}
                            className="btn-ghost !h-[26px] !px-2 !text-[12px]"
                          >
                            {isExpandedLogs ? "收起" : "明细"}
                          </button>
                          {isProtected ? (
                            <span className="inline-flex items-center gap-1 px-1.5 text-[12px] text-subtle">
                              <span className="dot is-ok" />
                              当前
                            </span>
                          ) : u.enabled ? (
                            <ConfirmButton
                              label="停用"
                              confirmLabel="确认停用？"
                              disabled={busy}
                              className="!h-[26px] !px-2 !text-[12px]"
                              onConfirm={() => handleSetUserEnabled(u, false)}
                            />
                          ) : (
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleSetUserEnabled(u, true)}
                              className="btn-small !h-[26px] !px-2.5 !text-[12px]"
                            >
                              {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : "启用"}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>

                    {isEditingQuota && (
                      <tr className="bg-oat">
                        <td colSpan={6} className="px-3 py-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[12.5px] text-muted">
                                {u.username} 额度：
                              </span>
                              <input
                                type="number"
                                min={0}
                                max={100000}
                                step={0.5}
                                disabled={quotaDraftUnlimited}
                                value={quotaDraftValue}
                                onChange={(e) => setQuotaDraftValue(e.target.value)}
                                className="field num !min-h-[30px] !w-[92px] !bg-canvas !px-2 text-[12.5px] disabled:opacity-45"
                              />
                              <span className="text-[12px] text-muted">元</span>
                              {QUOTA_PRESETS.map((preset) => (
                                <button
                                  key={preset}
                                  type="button"
                                  onClick={() => {
                                    setQuotaDraftUnlimited(false);
                                    setQuotaDraftValue(preset.toFixed(2));
                                  }}
                                  className="nav-pill !h-[24px] !px-2 !text-[11.5px]"
                                >
                                  ¥{preset}
                                </button>
                              ))}
                              <label className="ml-1 inline-flex cursor-pointer items-center gap-1.5 text-[12px] text-ink">
                                <input
                                  type="checkbox"
                                  checked={quotaDraftUnlimited}
                                  onChange={(e) => setQuotaDraftUnlimited(e.target.checked)}
                                  className="accent-ink"
                                />
                                <span>不限额</span>
                              </label>
                            </div>
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => setEditingQuotaUserId(null)}
                                className="btn-ghost !h-[28px]"
                              >
                                取消
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleSaveUserQuota(u)}
                                className="btn-primary !h-[28px] !rounded-[8px] !px-3 !text-[12.5px]"
                              >
                                保存
                              </button>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}

                    {isEditingExpiry && (
                      <tr className="bg-oat">
                        <td colSpan={6} className="px-3 py-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[12.5px] text-muted">
                                {u.username} 有效期：
                              </span>
                              <input
                                type="date"
                                aria-label={`${u.username} 到期日期`}
                                disabled={expiryDraftPermanent}
                                value={expiryDraftDate}
                                onChange={(e) => {
                                  setExpiryDraftPermanent(false);
                                  setExpiryDraftDate(e.target.value);
                                }}
                                className="field num !min-h-[30px] !w-[146px] !bg-canvas !px-2 text-[12.5px] disabled:opacity-45"
                              />
                              {EXPIRY_SHORTCUT_DAYS.map((days) => (
                                <button
                                  key={days}
                                  type="button"
                                  onClick={() => handleQuickExtendExpiry(days)}
                                  className="nav-pill !h-[24px] !px-2 !text-[11.5px]"
                                  title={`续期 ${days} 天`}
                                >
                                  +{days} 天
                                </button>
                              ))}
                              <label className="ml-1 inline-flex cursor-pointer items-center gap-1.5 text-[12px] text-ink">
                                <input
                                  type="checkbox"
                                  checked={expiryDraftPermanent}
                                  onChange={(e) => setExpiryDraftPermanent(e.target.checked)}
                                  className="accent-ink"
                                />
                                <span>长期有效</span>
                              </label>
                            </div>
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => setEditingExpiryUserId(null)}
                                className="btn-ghost !h-[28px]"
                              >
                                取消
                              </button>
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleSaveUserExpiry(u)}
                                className="btn-primary !h-[28px] !rounded-[8px] !px-3 !text-[12.5px]"
                              >
                                {busy ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  "保存"
                                )}
                              </button>
                            </div>
                          </div>
                          <div className="hint mt-1.5">
                            按北京时间计算，到期日当天仍可用，次日 00:00 起暂停共享额度。
                          </div>
                        </td>
                      </tr>
                    )}

                    {isExpandedLogs && (
                      <tr className="bg-oat">
                        <td colSpan={6} className="px-3 py-2.5">
                          {loadingUsageUserId === u.id ? (
                            <div className="space-y-1.5 py-1">
                              <div className="skeleton h-4 w-full" />
                              <div className="skeleton h-4 w-3/4" />
                            </div>
                          ) : userLogs.length === 0 ? (
                            <div className="hint">暂无调用计费记录</div>
                          ) : (
                            <div className="max-h-[200px] space-y-1 overflow-y-auto">
                              <div className="label mb-1">最近 {userLogs.length} 条调用</div>
                              {userLogs.map((log) => (
                                <div
                                  key={log.id}
                                  className="num flex flex-wrap items-center justify-between gap-2 border-b border-line py-1 text-[11.5px] text-muted last:border-b-0"
                                >
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="text-subtle">{formatWhen(log.created_at)}</span>
                                    <span className="text-ink">{log.model}</span>
                                    <span className="chip !h-[18px] !text-[10.5px]">
                                      {log.is_peak ? "高峰" : "低谷"} · {log.pricing_tier}
                                    </span>
                                    {log.is_shared && (
                                      <span className="chip is-solid !h-[18px] !text-[10.5px]">
                                        共享
                                      </span>
                                    )}
                                  </div>
                                  <div>
                                    <span>
                                      入 {log.prompt_tokens}
                                      {log.prompt_cache_hit_tokens > 0
                                        ? ` (命中 ${log.prompt_cache_hit_tokens})`
                                        : ""}{" "}
                                      · 出 {log.completion_tokens}
                                    </span>
                                    <span className="ml-2 font-medium text-ink">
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
              {users.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-4 text-[13px] text-subtle">
                    {loading ? "载入中..." : "暂无成员"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
