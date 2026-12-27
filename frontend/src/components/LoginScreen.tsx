import { FormEvent, useState } from "react";
import { ArrowRight, Lock } from "lucide-react";
import { api, setToken } from "../lib/api";

interface Props {
  usingDefaultPassword: boolean;
  onSuccess: (usingDefault: boolean) => void;
}

export function LoginScreen({ usingDefaultPassword, onSuccess }: Props) {
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const res = await api.login(password);
      setToken(res.access_token);
      onSuccess(res.using_default_password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "验证失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="app-shell flex flex-col justify-between bg-[#faf9f5] text-[#141413]">
      {/* Minimal editorial header */}
      <header className="shrink-0 h-16 px-6 md:px-12 flex items-center justify-between border-b border-[#dedcd1]">
        <span className="font-sans-ui text-sm font-bold tracking-[0.22em] text-[#141413]">
          MINI-MUSE
        </span>
        <span className="font-mono-label text-[11px] text-[#87867f]">
          PRIVATE WORKSPACE · UTC+8
        </span>
      </header>

      {/* Main editorial split */}
      <main className="flex-1 overflow-y-auto flex items-center justify-center px-6 py-10">
        <div className="w-full max-w-[920px] grid grid-cols-1 md:grid-cols-12 gap-10 md:gap-12 items-center">
          {/* Left: Signature Anthropic sans-to-serif Hero Statement */}
          <div className="md:col-span-7 space-y-5">
            <div className="flex items-center gap-2.5">
              <span className="related-dots">···</span>
              <span className="font-mono-label text-[11px] text-[#5e5d59]">
                PERSONAL CLOUD AGENT
              </span>
            </div>

            <h1 className="text-[28px] sm:text-[34px] leading-[1.28] tracking-[-0.41px] text-[#141413]">
              <span className="font-sans-ui font-semibold">Mini-Muse. </span>
              <span className="font-serif-editorial font-normal">
                常驻云端的个人数字管家，以主对话为日常入口，按需派生专注空间。
              </span>
            </h1>

            <div className="pt-2 border-t border-[#dedcd1] grid grid-cols-3 gap-4">
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">GATEWAY</div>
                <div className="text-[13px] text-[#141413] mt-0.5">BYOK 三协议</div>
              </div>
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">SCHEDULER</div>
                <div className="text-[13px] text-[#141413] mt-0.5">24h 东八区提醒</div>
              </div>
              <div>
                <div className="font-mono-label text-[11px] text-[#87867f]">SENTINEL</div>
                <div className="text-[13px] text-[#141413] mt-0.5">L2 高危审批</div>
              </div>
            </div>
          </div>

          {/* Right: Oat announcement-card unlock panel */}
          <div className="md:col-span-5 bg-[#f5f4ed] rounded-[16px] p-7 sm:p-8 border border-[#dedcd1] space-y-5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <span className="badge-new">AUTH</span>
                <span className="text-[13px] text-[#5e5d59]">单人管理员解锁</span>
              </div>
              <Lock className="w-4 h-4 text-[#5e5d59]" />
            </div>

            {usingDefaultPassword && (
              <div className="border-t border-b border-[#c2c0b6] py-3 text-[13px] leading-[1.5] text-[#5e5d59]">
                本地开发默认口令为 <span className="code-chip">muse123456</span>
                ，进入后请在系统设置或 <span className="code-chip">.env.production</span> 中替换。
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              <div className="space-y-1.5">
                <label className="block font-mono-label text-[11px] text-[#5e5d59]">
                  ADMIN PASSCODE
                </label>
                <input
                  type="password"
                  autoFocus
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="输入管理员口令"
                  className="w-full h-[38px] px-3.5 rounded-[8px] bg-[#faf9f5] border border-[#dedcd1] text-[14px] text-[#141413] focus:outline-none focus:border-[#141413]"
                />
              </div>

              {error && (
                <div className="text-[13px] text-[#141413] bg-[#e8e6dc] border border-[#c2c0b6] rounded-[8px] px-3 py-2">
                  {error}
                </div>
              )}

              <button
                type="submit"
                disabled={loading || !password.trim()}
                className="btn-primary w-full justify-between"
              >
                <span>{loading ? "正在验证..." : "进入工作台"}</span>
                <ArrowRight className="w-4 h-4" />
              </button>
            </form>
          </div>
        </div>
      </main>

      {/* Near-black closing band per DESIGN.md */}
      <footer className="shrink-0 bg-[#141413] text-[#87867f] px-6 md:px-12 py-4 flex items-center justify-between text-[12px]">
        <span className="font-mono-label text-[11px] text-[#faf9f5]">MINI-MUSE</span>
        <span className="font-mono-label text-[11px] text-[#87867f]">
          WARM IVORY · ZERO CHROME · SELF-HOSTED
        </span>
      </footer>
    </div>
  );
}
