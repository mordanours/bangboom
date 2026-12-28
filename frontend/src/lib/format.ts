/** Shared, human-friendly formatters. Prefer these over ad-hoc slice()/replace("T"," ") strings. */

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso.includes("T") || iso.includes(" ") ? iso.replace(" ", "T") : iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

const pad = (n: number) => String(n).padStart(2, "0");
const hhmm = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
const dayStart = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
const DAY = 86_400_000;

/** Absolute but friendly: 今天 14:30 / 明天 09:00 / 12月28日 14:30 / 2025年3月2日 */
export function formatWhen(iso: string | null | undefined, now: Date = new Date()): string {
  const d = parse(iso);
  if (!d) return "";
  const diffDays = Math.round((dayStart(d) - dayStart(now)) / DAY);
  if (diffDays === 0) return `今天 ${hhmm(d)}`;
  if (diffDays === 1) return `明天 ${hhmm(d)}`;
  if (diffDays === -1) return `昨天 ${hhmm(d)}`;
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日 ${hhmm(d)}`;
  return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
}

/** Relative past: 刚刚 / 3 分钟前 / 2 小时前 / 昨天 / 12月28日 */
export function formatAgo(iso: string | null | undefined, now: Date = new Date()): string {
  const d = parse(iso);
  if (!d) return "";
  const sec = Math.round((now.getTime() - d.getTime()) / 1000);
  if (sec < 45) return "刚刚";
  if (sec < 3600) return `${Math.max(1, Math.round(sec / 60))} 分钟前`;
  if (sec < 86_400 && dayStart(d) === dayStart(now)) return `${Math.round(sec / 3600)} 小时前`;
  const diffDays = Math.round((dayStart(now) - dayStart(d)) / DAY);
  if (diffDays === 1) return "昨天";
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日`;
  return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
}

/** 14:30 only */
export function formatClock(iso: string | null | undefined): string {
  const d = parse(iso);
  return d ? hhmm(d) : "";
}

export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** 25519 -> 2.6 万 ; 5000000 -> 500 万 ; 1200 -> 1,200 */
export function formatTokens(n: number): string {
  if (!Number.isFinite(n)) return "0";
  if (n >= 100_000_000) return `${(n / 100_000_000).toFixed(1).replace(/\.0$/, "")} 亿`;
  if (n >= 10_000) return `${(n / 10_000).toFixed(1).replace(/\.0$/, "")} 万`;
  return n.toLocaleString("zh-CN");
}

/** 75 -> 01:15 ; 3700 -> 1:01:40 */
export function formatDuration(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`;
}

/** 12 -> 12s ; 75 -> 1分15秒 ; 3700 -> 1小时1分 */
export function formatElapsedSec(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  if (m < 60) return `${m}分${pad(r)}秒`;
  const h = Math.floor(m / 60);
  return `${h}小时${m % 60}分`;
}

/** Compute elapsed seconds between ISO start timestamp and optional ISO end timestamp (or nowMs). */
export function elapsedSecondsBetween(
  startIso: string | null | undefined,
  endIso?: string | null,
  nowMs: number = Date.now()
): number | null {
  const start = parse(startIso);
  if (!start) return null;
  const end = endIso ? parse(endIso) : null;
  const endMs = end ? end.getTime() : nowMs;
  return Math.max(0, Math.floor((endMs - start.getTime()) / 1000));
}
