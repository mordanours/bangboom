import { FormEvent, useCallback, useEffect, useState } from "react";
import { Check, Copy, Loader2, Plus, RefreshCw, Ticket, Trash2 } from "lucide-react";
import { api } from "../../lib/api";
import { formatAgo, formatTokens } from "../../lib/format";
import type { InviteCodeItem, ManagedUserItem } from "../../lib/types";
import { ConfirmButton, InlineAlert, SavedBadge, useSavedFlash } from "./shared";

export function MembersTab({ selfUserId }: { selfUserId: string }) {
  const [invites, setInvites] = useState<InviteCodeItem[]>([]);
  const [users, setUsers] = useState<ManagedUserItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [createdBadge, flashCreated] = useSavedFlash();

  const [showCreate, setShowCreate] = useState(false);
  const [label, setLabel] = useState("");
  const [maxUses, setMaxUses] = useState(1);
  const [expiresDays, setExpiresDays] = useState(7);
  const [creating, setCreating] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [busyInviteId, setBusyInviteId] = useState<string | null>(null);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);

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
    const uses = Math.max(1, Math.min(1000, Math.round(maxUses || 1)));
    const days = Math.max(1, Math.min(365, Math.round(expiresDays || 7)));
    setCreating(true);
    setError(null);
    try {
      await api.createInvite({
        ...(label.trim() ? { label: label.trim() } : {}),
        max_uses: uses,
        expires_days: days,
      });
      setLabel("");
      setMaxUses(1);
      setExpiresDays(7);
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
            className="anim-rise grid grid-cols-1 items-end gap-2.5 rounded-[14px] border border-line bg-oat p-4 sm:grid-cols-12"
          >
            <div className="sm:col-span-5">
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
                max={1000}
                value={maxUses}
                onChange={(e) => setMaxUses(Number(e.target.value) || 1)}
                className="field num !bg-canvas"
              />
            </div>
            <div className="sm:col-span-2">
              <label htmlFor="invite-days" className="field-label">
                有效天数
              </label>
              <input
                id="invite-days"
                type="number"
                min={1}
                max={365}
                value={expiresDays}
                onChange={(e) => setExpiresDays(Number(e.target.value) || 7)}
                className="field num !bg-canvas"
              />
            </div>
            <div className="flex justify-end gap-1.5 sm:col-span-3">
              <button type="button" onClick={() => setShowCreate(false)} className="btn-ghost">
                取消
              </button>
              <button type="submit" disabled={creating} className="btn-primary !px-3.5">
                {creating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : "生成"}
              </button>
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
                      · {inv.expires_at ? `到期 ${inv.expires_at.slice(0, 10)}` : "长期有效"}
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

      {/* Registered Users */}
      <section className="space-y-3">
        <div className="section-head">
          <span className="name">
            成员
            {users.length > 0 && <span className="count">{users.length}</span>}
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left">
            <thead>
              <tr className="border-b border-line text-[12px] text-subtle">
                <th className="py-2 pr-3 font-medium">用户名</th>
                <th className="py-2 pr-3 font-medium">昵称</th>
                <th className="py-2 pr-3 font-medium">角色</th>
                <th className="py-2 pr-3 text-right font-medium">今日用量</th>
                <th className="py-2 text-right font-medium">状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {users.map((u) => {
                const isProtected = u.id === "usr_admin" || u.id === selfUserId;
                const busy = busyUserId === u.id;
                return (
                  <tr key={u.id} className="text-[13.5px] text-ink">
                    <td
                      className="num py-2.5 pr-3 text-[13px] whitespace-nowrap"
                      title={u.last_login_at ? `上次登录 ${formatAgo(u.last_login_at)}` : "尚未登录"}
                    >
                      {u.username}
                    </td>
                    <td className="py-2.5 pr-3 text-muted whitespace-nowrap">
                      {u.display_name || "—"}
                    </td>
                    <td className="py-2.5 pr-3 whitespace-nowrap">
                      <span className={u.role === "admin" ? "chip is-solid" : "chip"}>
                        {u.role === "admin" ? "管理员" : "成员"}
                      </span>
                    </td>
                    <td className="num py-2.5 pr-3 text-right text-[12.5px] text-muted whitespace-nowrap">
                      {formatTokens(u.today_tokens || 0)}
                    </td>
                    <td className="py-2.5 text-right whitespace-nowrap">
                      {isProtected ? (
                        <span className="inline-flex items-center gap-1.5 text-[12px] text-subtle">
                          <span className="dot is-ok" />
                          当前
                        </span>
                      ) : u.enabled ? (
                        <ConfirmButton
                          label="停用"
                          confirmLabel="确认停用？"
                          disabled={busy}
                          onConfirm={() => handleSetUserEnabled(u, false)}
                        />
                      ) : (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void handleSetUserEnabled(u, true)}
                          className="btn-small"
                        >
                          {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : "启用"}
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
              {users.length === 0 && (
                <tr>
                  <td colSpan={5} className="py-4 text-[13px] text-subtle">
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
