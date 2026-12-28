import { FormEvent, useEffect, useState } from "react";
import { ArrowRight, Lock, UserPlus } from "lucide-react";
import { api, setToken } from "../lib/api";
import type { AuthUser } from "../lib/types";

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
    <div className="app-shell flex flex-col justify-between bg-[#faf9f5] text-[#141413]">
      {/* Minimal editorial header */}
      <header className="shrink-0 h-16 px-6 md:px-12 flex items-center justify-between border-b border-[#dedcd1]">
        <span className="font-sans-ui text-sm font-bold tracking-[0.22em] text-[#141413]">
          BANGBOOM
        </span>
        <span className="font-mono-label text-[11px] text-[#87867f]">
          {registrationMode === "invite_only"
            ? "INVITE-ONLY WORKSPACE · UTC+8"
            : "PRIVATE WORKSPACE · UTC+8"}
        </span>
      </header>

      {/* Main editorial split */}
      <main className="flex-1 overflow-y-auto flex items-center justify-center px-6 py-10">
        <div className="w-full max-w-[940px] grid grid-cols-1 md:grid-cols-12 gap-10 md:gap-12 items-center">
          {/* Left: Signature Anthropic sans-to-serif Hero Statement */}
          <div className="md:col-span-7 space-y-5">
            <div className="flex items-center gap-2.5">
              <span className="related-dots">···</span>
              <span className="font-mono-label text-[11px] text-[#5e5d59]">
                PERSONAL CLOUD AGENT
              </span>
            </div>

            <h1 className="text-[28px] sm:text-[34px] leading-[1.28] tracking-[-0.41px] text-[#141413]">
              <span className="font-sans-ui font-semibold">BangBoom. </span>
              <span className="font-serif-editorial font-normal">
                常驻云端的个人数字管家，以主对话为日常入口，按需派生独立隔离的专注空间。
              </span>
            </h1>

            <div className="pt-2 border-t border-[#dedcd1] grid grid-cols-3 gap-4">
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">ISOLATION</div>
                <div className="text-[13px] text-[#141413] mt-0.5">多租户数据隔离</div>
              </div>
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">GATEWAY</div>
                <div className="text-[13px] text-[#141413] mt-0.5">BYOK 三协议</div>
              </div>
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">SENTINEL</div>
                <div className="text-[13px] text-[#141413] mt-0.5">L2 高危审批</div>
              </div>
            </div>
          </div>

          {/* Right: Oat editorial auth card */}
          <div className="md:col-span-5 bg-[#f5f4ed] rounded-[16px] p-7 sm:p-8 border border-[#dedcd1] space-y-5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <span className="badge-new">AUTH</span>
                <span className="text-[13px] text-[#5e5d59] truncate">
                  {tab === "login" ? "账户登录" : "邀请码注册"}
                </span>
              </div>
              {tab === "login" ? (
                <Lock className="w-4 h-4 text-[#5e5d59] shrink-0" />
              ) : (
                <UserPlus className="w-4 h-4 text-[#5e5d59] shrink-0" />
              )}
            </div>

            {/* 2-tab pill toggle */}
            <div
              role="tablist"
              aria-label="登录或邀请码注册"
              className="grid grid-cols-2 gap-1 p-1 rounded-full bg-[#e8e6dc] border border-[#dedcd1]"
            >
              <button
                type="button"
                role="tab"
                aria-selected={tab === "login"}
                onClick={() => switchTab("login")}
                className={`h-[30px] rounded-full text-[13px] transition-colors cursor-pointer ${
                  tab === "login"
                    ? "bg-[#141413] text-[#faf9f5] font-medium"
                    : "text-[#5e5d59] hover:text-[#141413]"
                }`}
              >
                登录
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === "register"}
                onClick={() => switchTab("register")}
                className={`h-[30px] rounded-full text-[13px] transition-colors cursor-pointer ${
                  tab === "register"
                    ? "bg-[#141413] text-[#faf9f5] font-medium"
                    : "text-[#5e5d59] hover:text-[#141413]"
                }`}
              >
                邀请码注册
              </button>
            </div>

            {tab === "login" ? (
              <>
                {usingDefaultPassword && (
                  <div className="border-t border-b border-[#c2c0b6] py-3 text-[13px] leading-[1.5] text-[#5e5d59]">
                    本地开发默认管理员口令为 <span className="code-chip">muse123456</span>
                    ，进入后请在系统设置中替换。
                  </div>
                )}

                <form onSubmit={handleLogin} className="space-y-3.5">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="login-username"
                      className="block font-mono-label text-[11px] text-[#5e5d59]"
                    >
                      USERNAME
                    </label>
                    <input
                      id="login-username"
                      type="text"
                      autoComplete="username"
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      placeholder="用户名（管理员可留空）"
                      className="w-full h-[38px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[14px] text-[#141413] placeholder:text-[#87867f] focus:outline-none focus:border-[#141413]"
                    />
                  </div>

                  <div className="space-y-1.5">
                    <label
                      htmlFor="login-password"
                      className="block font-mono-label text-[11px] text-[#5e5d59]"
                    >
                      PASSCODE
                    </label>
                    <input
                      id="login-password"
                      type="password"
                      autoFocus
                      autoComplete="current-password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="输入登录口令"
                      className="w-full h-[38px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[14px] text-[#141413] placeholder:text-[#87867f] focus:outline-none focus:border-[#141413]"
                    />
                  </div>

                  {error && (
                    <div
                      role="alert"
                      className="text-[13px] text-[#141413] bg-[#e8e6dc] border border-[#c2c0b6] border-l-2 border-l-[#141413] rounded-[8px] px-3 py-2"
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
                    <ArrowRight className="w-4 h-4" />
                  </button>
                </form>
              </>
            ) : (
              <form onSubmit={handleRegister} className="space-y-3">
                {detectedInvite && (
                  <div className="font-mono-label text-[10.5px] text-[#5e5d59] border-t border-b border-[#c2c0b6] py-2">
                    INVITE LINK DETECTED · 已自动填入邀请码
                  </div>
                )}

                <div className="space-y-1">
                  <label
                    htmlFor="reg-invite"
                    className="block font-mono-label text-[11px] text-[#5e5d59]"
                  >
                    INVITE CODE
                  </label>
                  <input
                    id="reg-invite"
                    type="text"
                    autoComplete="off"
                    value={inviteCode}
                    onChange={(e) => setInviteCode(e.target.value)}
                    placeholder="邀请码"
                    className="w-full h-[36px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] font-mono text-[13px] text-[#141413] placeholder:text-[#87867f] placeholder:font-sans focus:outline-none focus:border-[#141413]"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="reg-username"
                    className="block font-mono-label text-[11px] text-[#5e5d59]"
                  >
                    USERNAME
                  </label>
                  <input
                    id="reg-username"
                    type="text"
                    autoComplete="username"
                    autoFocus={Boolean(detectedInvite)}
                    value={regUsername}
                    onChange={(e) => setRegUsername(e.target.value)}
                    placeholder="用户名（3-32位字母/数字/._-）"
                    className="w-full h-[36px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] font-mono text-[13px] text-[#141413] placeholder:text-[#87867f] placeholder:font-sans focus:outline-none focus:border-[#141413]"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="reg-display-name"
                    className="block font-mono-label text-[11px] text-[#5e5d59]"
                  >
                    DISPLAY NAME
                  </label>
                  <input
                    id="reg-display-name"
                    type="text"
                    autoComplete="nickname"
                    value={displayName}
                    onChange={(e) => setDisplayName(e.target.value)}
                    placeholder="昵称（可选）"
                    className="w-full h-[36px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[13.5px] text-[#141413] placeholder:text-[#87867f] focus:outline-none focus:border-[#141413]"
                  />
                </div>

                <div className="space-y-1">
                  <label
                    htmlFor="reg-password"
                    className="block font-mono-label text-[11px] text-[#5e5d59]"
                  >
                    PASSCODE
                  </label>
                  <input
                    id="reg-password"
                    type="password"
                    autoComplete="new-password"
                    value={regPassword}
                    onChange={(e) => setRegPassword(e.target.value)}
                    placeholder="设置登录密码（至少6位）"
                    className="w-full h-[36px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[13.5px] text-[#141413] placeholder:text-[#87867f] focus:outline-none focus:border-[#141413]"
                  />
                </div>

                {error && (
                  <div
                    role="alert"
                    className="text-[13px] text-[#141413] bg-[#e8e6dc] border border-[#c2c0b6] border-l-2 border-l-[#141413] rounded-[8px] px-3 py-2"
                  >
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={!canSubmitRegister}
                  className="btn-primary w-full justify-between"
                >
                  <span>{loading ? "正在创建账户..." : "注册并进入工作台"}</span>
                  <ArrowRight className="w-4 h-4" />
                </button>
              </form>
            )}
          </div>
        </div>
      </main>

      {/* Near-black closing band per DESIGN.md */}
      <footer className="shrink-0 bg-[#141413] text-[#87867f] px-6 md:px-12 py-4 flex items-center justify-between text-[12px]">
        <span className="font-mono-label text-[11px] text-[#faf9f5]">BANGBOOM</span>
        <span className="font-mono-label text-[11px] text-[#87867f]">
          WARM IVORY · ZERO CHROME · SELF-HOSTED
        </span>
      </footer>
    </div>
  );
}
