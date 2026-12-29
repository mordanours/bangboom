import { FormEvent, useCallback, useEffect, useState } from "react";
import { KeyRound, Loader2, Plus, ShieldCheck, Terminal, Trash2 } from "lucide-react";
import { api } from "../../lib/api";
import { formatWhen } from "../../lib/format";
import type { SpaceActionGrantItem, VaultCredentialItem } from "../../lib/types";
import { APPROVAL_ACTION_LABEL } from "../ApprovalActionCard";
import { ConfirmButton, InlineAlert, MoreInfo, SavedBadge, useSavedFlash } from "./shared";

export function SecurityTab() {
  const [grants, setGrants] = useState<SpaceActionGrantItem[]>([]);
  const [grantTtlDays, setGrantTtlDays] = useState<number>(7);
  const [grantsLoading, setGrantsLoading] = useState(true);
  const [grantsError, setGrantsError] = useState<string | null>(null);
  const [revokingGrantId, setRevokingGrantId] = useState<string | null>(null);
  const [grantRevokedFlash, flashGrantRevoked] = useSavedFlash();

  const [vaultItems, setVaultItems] = useState<VaultCredentialItem[]>([]);
  const [vaultLoading, setVaultLoading] = useState(true);
  const [vaultError, setVaultError] = useState<string | null>(null);
  const [showAddVault, setShowAddVault] = useState(false);
  const [savingVault, setSavingVault] = useState(false);
  const [vaultSaved, flashVaultSaved] = useSavedFlash();
  const [newVault, setNewVault] = useState({
    label: "",
    domain: "",
    username: "",
    secret: "",
    notes: "",
  });

  const [curPw, setCurPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [savingPw, setSavingPw] = useState(false);
  const [pwError, setPwError] = useState<string | null>(null);
  const [pwSaved, flashPwSaved] = useSavedFlash();

  const loadGrants = useCallback(async () => {
    setGrantsLoading(true);
    setGrantsError(null);
    try {
      const res = await api.getApprovalGrants();
      setGrants(res.grants || []);
      if (typeof res.ttl_days === "number" && res.ttl_days > 0) {
        setGrantTtlDays(res.ttl_days);
      }
    } catch (err) {
      setGrantsError(err instanceof Error ? err.message : "加载授权列表失败");
    } finally {
      setGrantsLoading(false);
    }
  }, []);

  const loadVault = useCallback(async () => {
    setVaultLoading(true);
    setVaultError(null);
    try {
      const res = await api.getVaultCredentials();
      setVaultItems(res.credentials || []);
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "加载凭据失败");
    } finally {
      setVaultLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadGrants();
    void loadVault();
  }, [loadGrants, loadVault]);

  const revokeGrant = async (id: string) => {
    setGrantsError(null);
    setRevokingGrantId(id);
    try {
      await api.revokeApprovalGrant(id);
      setGrants((prev) => prev.filter((item) => item.id !== id));
      flashGrantRevoked();
    } catch (err) {
      setGrantsError(err instanceof Error ? err.message : "撤销授权失败");
      await loadGrants();
    } finally {
      setRevokingGrantId(null);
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
      flashVaultSaved();
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "保存凭据失败");
    } finally {
      setSavingVault(false);
    }
  };

  const removeVaultCredential = async (id: string) => {
    setVaultError(null);
    try {
      await api.deleteVaultCredential(id);
      await loadVault();
    } catch (err) {
      setVaultError(err instanceof Error ? err.message : "删除凭据失败");
    }
  };

  const changePw = async (e: FormEvent) => {
    e.preventDefault();
    if (!curPw || newPw.length < 6) return;
    setSavingPw(true);
    setPwError(null);
    try {
      await api.changePassword(curPw, newPw);
      setCurPw("");
      setNewPw("");
      flashPwSaved();
    } catch (err) {
      setPwError(err instanceof Error ? err.message : "修改失败");
    } finally {
      setSavingPw(false);
    }
  };

  return (
    <div className="space-y-8">
      {/* Sandbox Auto-Approval Grants */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">
            沙箱自动放行授权
            {grants.length > 0 && <span className="count">{grants.length}</span>}
          </span>
          <SavedBadge visible={grantRevokedFlash} label="已撤销" />
        </div>

        <p className="hint">
          批准云端沙箱时选择自动放行，对应空间或主对话 {grantTtlDays} 天内后续任务免重复审批；凭据、个人电脑命令与删除操作仍始终逐次确认。
        </p>

        <MoreInfo summary="授权范围与安全边界说明">
          <p>
            仅云端沙箱（<code>run_cloud_sandbox</code>）支持按空间/主对话范围自动放行，且沙箱本身运行在隔离临时目录、云盘文档只读挂载。
          </p>
          <p>
            授权默认 {grantTtlDays} 天后自动过期，也可随时在此点击「撤销」，撤销后下次调用云端沙箱将立即重新弹出审批。
          </p>
        </MoreInfo>

        {grantsError && <InlineAlert>{grantsError}</InlineAlert>}

        {grantsLoading && grants.length === 0 ? (
          <div className="space-y-2 py-2">
            <div className="skeleton h-11 w-full" />
          </div>
        ) : grants.length === 0 ? (
          <div className="empty">
            <div className="icon">
              <ShieldCheck className="h-4 w-4" />
            </div>
            <div className="title">暂无生效中的沙箱自动放行授权</div>
          </div>
        ) : (
          <div className="border-t border-line">
            {grants.map((grant) => {
              const actionLabel =
                APPROVAL_ACTION_LABEL[grant.action_type] || grant.action_type;
              const metaParts = [
                grant.granted_at ? `授权于 ${formatWhen(grant.granted_at)}` : null,
                grant.expires_at ? `有效期至 ${formatWhen(grant.expires_at)}` : "长期有效",
              ].filter(Boolean);
              return (
                <div key={grant.id} className="list-row">
                  <Terminal className="h-4 w-4 shrink-0 text-subtle" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[14px] font-medium text-ink">
                        {grant.space_name}
                      </span>
                      <span className="chip">
                        {grant.scope_type === "space" ? "空间" : "主对话会话"}
                      </span>
                      <span className="chip">{actionLabel}</span>
                    </div>
                    {metaParts.length > 0 && (
                      <div className="mt-0.5 truncate text-[12px] text-subtle">
                        {metaParts.join(" · ")}
                      </div>
                    )}
                  </div>
                  <div className="shrink-0">
                    <ConfirmButton
                      label="撤销"
                      confirmLabel="确认撤销？"
                      disabled={revokingGrantId === grant.id}
                      icon={<Trash2 className="h-3.5 w-3.5" />}
                      onConfirm={() => revokeGrant(grant.id)}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Credential Vault */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">
            凭据保险箱
            {vaultItems.length > 0 && <span className="count">{vaultItems.length}</span>}
          </span>
          <div className="flex items-center gap-2">
            <SavedBadge visible={vaultSaved} />
            <button type="button" onClick={() => setShowAddVault((v) => !v)} className="btn-small">
              <Plus className="h-3.5 w-3.5" />
              <span>新增</span>
            </button>
          </div>
        </div>

        <p className="hint">加密保存网站或接口密钥，助手每次使用前均需你审批。</p>

        <MoreInfo summary="安全存储说明">
          <p>所有密钥与 Token 均经 Fernet 加密存入本地 SQLite，接口读取只返回脱敏掩码，不会写入对话上下文或日志。</p>
        </MoreInfo>

        {vaultError && <InlineAlert>{vaultError}</InlineAlert>}

        {showAddVault && (
          <form
            onSubmit={addVaultCredential}
            className="anim-rise space-y-3 rounded-[14px] border border-line bg-oat p-4"
          >
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <div>
                <label className="field-label">名称</label>
                <input
                  value={newVault.label}
                  onChange={(e) => setNewVault({ ...newVault, label: e.target.value })}
                  placeholder="如 教务系统 / 服务令牌"
                  required
                  className="field !bg-canvas"
                />
              </div>
              <div>
                <label className="field-label">适用域名（可选）</label>
                <input
                  value={newVault.domain}
                  onChange={(e) => setNewVault({ ...newVault, domain: e.target.value })}
                  placeholder="github.com"
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
              <div>
                <label className="field-label">账号（可选）</label>
                <input
                  value={newVault.username}
                  onChange={(e) => setNewVault({ ...newVault, username: e.target.value })}
                  autoComplete="username"
                  placeholder="用户名或邮箱"
                  className="field !bg-canvas"
                />
              </div>
              <div>
                <label className="field-label">密码或密钥</label>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={newVault.secret}
                  onChange={(e) => setNewVault({ ...newVault, secret: e.target.value })}
                  placeholder="必填，加密保存"
                  required
                  className="field num !bg-canvas text-[13px]"
                />
              </div>
            </div>
            <div>
              <label className="field-label">用途备注（可选）</label>
              <input
                value={newVault.notes}
                onChange={(e) => setNewVault({ ...newVault, notes: e.target.value })}
                placeholder="助手可见，请勿填写密钥本身"
                className="field !bg-canvas"
              />
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setShowAddVault(false)} className="btn-ghost">
                取消
              </button>
              <button
                type="submit"
                disabled={savingVault || !newVault.label.trim() || !newVault.secret.trim()}
                className="btn-primary"
              >
                {savingVault ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                <span>保存</span>
              </button>
            </div>
          </form>
        )}

        {vaultLoading && vaultItems.length === 0 ? (
          <div className="space-y-2 py-2">
            <div className="skeleton h-11 w-full" />
            <div className="skeleton h-11 w-full" />
          </div>
        ) : vaultItems.length === 0 ? (
          <div className="empty">
            <div className="icon">
              <KeyRound className="h-4 w-4" />
            </div>
            <div className="title">暂无凭据</div>
            <button type="button" onClick={() => setShowAddVault(true)} className="btn-small mt-1">
              <Plus className="h-3.5 w-3.5" />
              <span>新增凭据</span>
            </button>
          </div>
        ) : (
          <div className="border-t border-line">
            {vaultItems.map((item) => {
              const metaParts = [
                item.username_masked ? `账号 ${item.username_masked}` : null,
                item.has_secret ? `密钥 ${item.secret_masked}` : null,
                item.notes || null,
              ].filter(Boolean);
              return (
                <div key={item.id} className="list-row">
                  <KeyRound className="h-4 w-4 shrink-0 text-subtle" />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[14px] font-medium text-ink">{item.label}</span>
                      {item.domain && <span className="chip num">{item.domain}</span>}
                    </div>
                    {metaParts.length > 0 && (
                      <div className="mt-0.5 truncate text-[12px] text-subtle">
                        {metaParts.join(" · ")}
                      </div>
                    )}
                  </div>
                  <div data-reveal className="shrink-0">
                    <ConfirmButton
                      label="删除"
                      confirmLabel="确认删除？"
                      icon={<Trash2 className="h-3.5 w-3.5" />}
                      onConfirm={() => removeVaultCredential(item.id)}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Password Change */}
      <section className="space-y-4">
        <div className="section-head">
          <span className="name">登录口令</span>
          <SavedBadge visible={pwSaved} label="口令已更新" />
        </div>

        {pwError && <InlineAlert>{pwError}</InlineAlert>}

        <form onSubmit={changePw} className="grid grid-cols-1 gap-3 sm:grid-cols-3 sm:items-end">
          <div>
            <label htmlFor="cur-pw" className="field-label">
              当前口令
            </label>
            <input
              id="cur-pw"
              type="password"
              autoComplete="current-password"
              value={curPw}
              onChange={(e) => setCurPw(e.target.value)}
              placeholder="输入当前口令"
              className="field"
            />
          </div>
          <div>
            <label htmlFor="new-pw" className="field-label">
              新口令
            </label>
            <input
              id="new-pw"
              type="password"
              autoComplete="new-password"
              value={newPw}
              onChange={(e) => setNewPw(e.target.value)}
              placeholder="至少 6 位"
              className="field"
            />
          </div>
          <button
            type="submit"
            disabled={savingPw || !curPw || newPw.length < 6}
            className="btn-primary w-full"
          >
            {savingPw ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
            <span>更新口令</span>
          </button>
        </form>
      </section>
    </div>
  );
}
