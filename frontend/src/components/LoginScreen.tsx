import { FormEvent, useEffect, useState } from "react";
import { ArrowRight } from "lucide-react";
import { api, setToken } from "../lib/api";
import type { AuthUser } from "../lib/types";
import { SegmentedControl } from "./SegmentedControl";

interface Props {
  usingDefaultPassword: boolean;
  registrationMode?: "invite_only";
  onSuccess: (usingDefault: boolean, user: AuthUser) => void;
}

type AuthTab = "login" | "register";

const USERNAME_RE = /^[a-zA-Z0-9_.-]{3,32}$/;

function readInviteFromUrl(): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get("invite")?.trim() || "";
}

function clearInviteFromUrl(): void {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (!url.searchParams.has("invite")) return;
  url.searchParams.delete("invite");
  const next = `${url.pathname}${url.search}${url.hash}`;
  window.history.replaceState({}, "", next);
}

export function LoginScreen({ usingDefaultPassword, registrationMode, onSuccess }: Props) {
  const [detectedInvite] = useState<string>(() => readInviteFromUrl());
  const [tab, setTab] = useState<AuthTab>(() => (detectedInvite ? "register" : "login"));

  // Login form state
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");

  // Register form state
  const [inviteCode, setInviteCode] = useState(detectedInvite);
  const [regUsername, setRegUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [regPassword, setRegPassword] = useState("");

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const code = readInviteFromUrl();
    if (code) {
      setInviteCode(code);
      setTab("register");
    }
  }, []);

  const switchTab = (next: AuthTab) => {
    setTab(next);
    setError(null);
  };

  const handleLogin = async (e: FormEvent) => {
    e.preventDefault();
    if (!password.trim()) {
      setError("请输入登录口令");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await api.login(password, username.trim() || undefined);
      setToken(res.access_token);
      clearInviteFromUrl();
      onSuccess(res.using_default_password, {
        ...res.user,
        user_id: res.user.user_id || res.user.id,
        using_default_password: res.using_default_password,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "验证失败");
    } finally {
      setLoading(false);
    }
  };

  const handleRegister = async (e: FormEvent) => {
    e.preventDefault();
    const cleanInvite = inviteCode.trim();
    const cleanUser = regUsername.trim();
    const cleanDisplay = displayName.trim();

    if (!cleanInvite) {
      setError("请输入邀请码");
      return;
    }
    if (!USERNAME_RE.test(cleanUser)) {
      setError("用户名需为 3-32 位字母、数字、点、下划线或连字符");
      return;
    }
    if (cleanUser.toLowerCase() === "admin") {
      setError("用户名 admin 为系统保留名，请更换其他用户名");
      return;
    }
    if (regPassword.length < 6) {
      setError("登录密码至少需要 6 位");
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const res = await api.register({
        username: cleanUser,
        password: regPassword,
        display_name: cleanDisplay || undefined,
        invite_code: cleanInvite,
      });
      setToken(res.access_token);
      clearInviteFromUrl();
      onSuccess(false, {
        ...res.user,
        user_id: res.user.user_id || res.user.id,
        using_default_password: false,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "注册失败");
    } finally {
      setLoading(false);
    }
  };

  const canSubmitLogin = !loading && password.trim().length > 0;
  const canSubmitRegister =
    !loading &&
    inviteCode.trim().length > 0 &&
    regUsername.trim().length >= 3 &&
    regPassword.length >= 6;

  return (
    <div className="app-shell flex flex-col justify-between bg-canvas text-ink">
      {/* Minimal header */}
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-line px-6 md:px-12">
        <div className="flex items-center gap-2.5">
          <img
            src="/icons/icon-192.png?v=2"
            alt="B 4 N G B O O M"
            className="h-7 w-7 shrink-0 rounded-[7px] object-contain"
          />
          <span className="font-sans-ui text-[14px] font-extrabold tracking-[0.06em] text-ink">
            B 4 N G B O O M
          </span>
        </div>
        {registrationMode === "invite_only" && <span className="label">仅限邀请注册</span>}
      </header>

      {/* Editorial split */}
      <main className="flex flex-1 items-center justify-center overflow-y-auto px-6 py-10">
        <div className="grid w-full max-w-[920px] grid-cols-1 items-center gap-10 md:grid-cols-12 md:gap-12">
          {/* Left: sans-to-serif statement */}
          <div className="space-y-6 md:col-span-7">
            <h1 className="text-[28px] leading-[1.32] tracking-[-0.4px] text-ink sm:text-[34px]">
              <span className="font-sans-ui font-extrabold">B 4 N G B O O M. </span>
              <span className="font-serif-editorial font-normal">
                常驻云端的个人数字管家，以主对话为日常入口，按需派生独立隔离的专注空间。
              </span>
            </h1>

            <div className="grid grid-cols-3 gap-4 border-t border-line pt-4">
              <div>
                <div className="text-[13.5px] font-medium text-ink">数据隔离</div>
                <div className="hint mt-0.5">多租户独立存储</div>
              </div>
              <div>
                <div className="text-[13.5px] font-medium text-ink">自由模型</div>
                <div className="hint mt-0.5">自带密钥多协议</div>
              </div>
              <div>
                <div className="text-[13.5px] font-medium text-ink">操作审批</div>
                <div className="hint mt-0.5">高危动作需确认</div>
              </div>
            </div>
          </div>

          {/* Right: auth card */}
          <div className="card space-y-5 p-6 sm:p-7 md:col-span-5">
            <div className="flex justify-center">
              <SegmentedControl className="w-full" role="tablist" aria-label="登录或邀请码注册">
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === "login"}
                  onClick={() => switchTab("login")}
                  className="flex-1 !h-[30px]"
                >
                  登录
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={tab === "register"}
                  onClick={() => switchTab("register")}
                  className="flex-1 !h-[30px]"
                >
                  邀请码注册
                </button>
              </SegmentedControl>
            </div>

            {tab === "login" ? (
              <form onSubmit={handleLogin} className="space-y-3.5">
                {usingDefaultPassword && (
                  <div className="rounded-[8px] border border-line bg-canvas px-3 py-2 text-[12.5px] text-muted">
                    本地默认管理员口令为 <span className="code-chip">muse123456</span>，登录后请在设置中修改。
                  </div>
                )}

                <div>
                  <label htmlFor="login-username" className="field-label">
                    用户名
                  </label>
                  <input
                    id="login-username"
                    type="text"
                    autoComplete="username"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="管理员可留空"
                    className="field !bg-canvas"
                  />
                </div>

                <div>
                  <label htmlFor="login-password" className="field-label">
                    登录口令
                  </label>
                  <input
                    id="login-password"
                    type="password"
                    autoFocus
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    placeholder="输入口令"
                    className="field !bg-canvas"
                  />
                </div>

                {error && (
                  <div
                    role="alert"
                    className="rounded-[8px] border border-line-strong border-l-2 border-l-danger bg-oat-strong px-3 py-2 text-[12.5px] text-ink"
                  >
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={!canSubmitLogin}
                  className="btn-primary w-full justify-between"
                >
                  <span>{loading ? "正在验证..." : "进入工作台"}</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
              </form>
            ) : (
              <form onSubmit={handleRegister} className="space-y-3">
                {detectedInvite && (
                  <div className="hint rounded-[8px] border border-line bg-canvas px-3 py-2">
                    已从邀请链接自动填入邀请码
                  </div>
                )}

                <div>
                  <label htmlFor="reg-invite" className="field-label">
                    邀请码
                  </label>
                  <input
                    id="reg-invite"
                    type="text"
                    autoComplete="off"
                    value={inviteCode}
                    onChange={(e) => setInviteCode(e.target.value)}
                    placeholder="输入邀请码"
                    className="field num !bg-canvas text-[13px]"
                  />
                </div>

                <div>
                  <label htmlFor="reg-username" className="field-label">
                    用户名
                  </label>
                  <input
                    id="reg-username"
                    type="text"
                    autoComplete="username"
                    autoFocus={Boolean(detectedInvite)}
                    value={regUsername}
                    onChange={(e) => setRegUsername(e.target.value)}
                    placeholder="3-32 位字母、数字或 . _ -"
                    className="field num !bg-canvas text-[13px]"
                  />
                </div>

                <div>
                  <label htmlFor="reg-display-name" className="field-label">
                    昵称（可选）
                  </label>
                  <input
                    id="reg-display-name"
                    type="text"
                    autoComplete="nickname"
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="显示名称"
                    className="field !bg-canvas"
                  />
                </div>

                <div>
                  <label htmlFor="reg-password" className="field-label">
                    登录口令
                  </label>
                  <input
                    id="reg-password"
                    type="password"
                    autoComplete="new-password"
                    value={regPassword}
                    onChange={(e) => setRegPassword(e.target.value)}
                    placeholder="至少 6 位"
                    className="field !bg-canvas"
                  />
                </div>

                {error && (
                  <div
                    role="alert"
                    className="rounded-[8px] border border-line-strong border-l-2 border-l-danger bg-oat-strong px-3 py-2 text-[12.5px] text-ink"
                  >
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={!canSubmitRegister}
                  className="btn-primary w-full justify-between"
                >
                  <span>{loading ? "正在创建..." : "注册并进入"}</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
              </form>
            )}
          </div>
        </div>
      </main>

      {/* Quiet footer */}
      <footer className="flex shrink-0 items-center justify-between border-t border-line px-6 py-3.5 text-[12px] text-subtle md:px-12">
        <span className="font-sans-ui font-bold">B 4 N G B O O M</span>
        <span>自托管个人工作台</span>
      </footer>
    </div>
  );
}
