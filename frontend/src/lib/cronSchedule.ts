export type ScheduleFrequency = "daily" | "weekly" | "monthly";

export interface ScheduleState {
  frequency: ScheduleFrequency;
  hour: number; // 0-23
  minute: number; // 0-59
  weekdays: number[]; // cron dow: 0=Sun, 1=Mon, ..., 6=Sat
  monthDay: number; // 1-31
}

export const WEEKDAY_OPTIONS: ReadonlyArray<{ value: number; short: string; label: string }> = [
  { value: 1, short: "一", label: "星期一" },
  { value: 2, short: "二", label: "星期二" },
  { value: 3, short: "三", label: "星期三" },
  { value: 4, short: "四", label: "星期四" },
  { value: 5, short: "五", label: "星期五" },
  { value: 6, short: "六", label: "星期六" },
  { value: 0, short: "日", label: "星期日" },
];

const WEEK_NAME: Record<number, string> = {
  0: "日",
  1: "一",
  2: "二",
  3: "三",
  4: "四",
  5: "五",
  6: "六",
};

const DOW_NAMES: Record<string, number> = {
  sun: 0,
  mon: 1,
  tue: 2,
  wed: 3,
  thu: 4,
  fri: 5,
  sat: 6,
};

const DISPLAY_ORDER = [1, 2, 3, 4, 5, 6, 0];

function clampInt(n: number, min: number, max: number): number {
  if (!Number.isFinite(n)) return min;
  return Math.min(max, Math.max(min, Math.floor(n)));
}

export function pad2(n: number): string {
  return String(clampInt(n, 0, 99)).padStart(2, "0");
}

function normalizeDowNumber(n: number): number | null {
  if (!Number.isInteger(n)) return null;
  if (n === 7) return 0;
  if (n >= 0 && n <= 6) return n;
  return null;
}

function parseDowAtom(raw: string): number | null {
  const s = raw.trim().toLowerCase();
  if (!s) return null;
  if (/^\d+$/.test(s)) {
    return normalizeDowNumber(Number(s));
  }
  if (s in DOW_NAMES) {
    return DOW_NAMES[s];
  }
  return null;
}

/**
 * Parse a cron day-of-week field (e.g. "1,3,5", "1-5", "0,6", "mon,wed,fri")
 * into sorted unique numbers in [0..6] (0 = Sunday).
 * Returns null if the expression contains wildcards, steps, or invalid tokens.
 */
export function parseDowField(raw: string): number[] | null {
  const trimmed = raw.trim();
  if (!trimmed || trimmed === "*" || trimmed.includes("/")) return null;
  const result = new Set<number>();
  for (const part of trimmed.split(",")) {
    if (!part) return null;
    if (part.includes("-")) {
      const bounds = part.split("-");
      if (bounds.length !== 2) return null;
      const start = parseDowAtom(bounds[0]);
      const end = parseDowAtom(bounds[1]);
      if (start === null || end === null) return null;
      // Handle both normal ascending ranges (1-5) and Sun-end ranges like 5-7 (where 7 -> 0)
      const rawEndNum = /^\d+$/.test(bounds[1].trim()) ? Number(bounds[1].trim()) : end;
      const rawStartNum = /^\d+$/.test(bounds[0].trim()) ? Number(bounds[0].trim()) : start;
      if (rawEndNum === 7 && rawStartNum <= 7) {
        for (let d = rawStartNum; d <= 7; d++) {
          result.add(d === 7 ? 0 : d);
        }
      } else if (start <= end) {
        for (let d = start; d <= end; d++) {
          result.add(d);
        }
      } else {
        return null;
      }
    } else {
      const single = parseDowAtom(part);
      if (single === null) return null;
      result.add(single);
    }
  }
  if (result.size === 0) return null;
  return Array.from(result).sort((a, b) => a - b);
}

/**
 * Build a 5-field cron expression from the intuitive schedule picker state:
 * - daily HH:MM -> "MM HH * * *"
 * - weekly (e.g. Mon/Wed/Fri) HH:MM -> "MM HH * * 1,3,5"
 * - monthly day N HH:MM -> "MM HH N * *"
 */
export function buildCronFromSchedule(state: ScheduleState): string {
  const m = clampInt(state.minute, 0, 59);
  const h = clampInt(state.hour, 0, 23);

  if (state.frequency === "daily") {
    return `${m} ${h} * * *`;
  }

  if (state.frequency === "weekly") {
    const cleanDays = Array.from(
      new Set(
        state.weekdays
          .map((d) => normalizeDowNumber(d))
          .filter((d): d is number => d !== null)
      )
    ).sort((a, b) => a - b);
    const days = cleanDays.length > 0 ? cleanDays : [1];
    return `${m} ${h} * * ${days.join(",")}`;
  }

  const dom = clampInt(state.monthDay, 1, 31);
  return `${m} ${h} ${dom} * *`;
}

/**
 * Reverse-parse a 5-field cron expression back into ScheduleState when it maps
 * cleanly to daily / weekly / monthly. Returns null for custom cron expressions
 * such as "0 *\/6 * * *" or invalid expressions.
 */
export function parseCronToSchedule(expr?: string | null): ScheduleState | null {
  if (!expr) return null;
  const parts = expr.trim().split(/\s+/);
  if (parts.length !== 5) return null;
  const [mStr, hStr, domStr, monStr, dowStr] = parts;

  if (!/^\d+$/.test(mStr) || !/^\d+$/.test(hStr)) return null;
  const minute = Number(mStr);
  const hour = Number(hStr);
  if (minute < 0 || minute > 59 || hour < 0 || hour > 23) return null;
  if (monStr !== "*") return null;

  // Daily: MM HH * * *
  if (domStr === "*" && dowStr === "*") {
    return {
      frequency: "daily",
      hour,
      minute,
      weekdays: [1, 3, 5],
      monthDay: 1,
    };
  }

  // Weekly: MM HH * * <dow>
  if (domStr === "*" && dowStr !== "*") {
    const weekdays = parseDowField(dowStr);
    if (!weekdays) return null;
    return {
      frequency: "weekly",
      hour,
      minute,
      weekdays,
      monthDay: 1,
    };
  }

  // Monthly: MM HH N * *
  if (dowStr === "*" && /^\d+$/.test(domStr)) {
    const monthDay = Number(domStr);
    if (monthDay < 1 || monthDay > 31) return null;
    return {
      frequency: "monthly",
      hour,
      minute,
      weekdays: [1, 3, 5],
      monthDay,
    };
  }

  return null;
}

/** Human-friendly Chinese cron description; falls back to the raw expression. */
export function describeCron(expr?: string | null): string {
  if (!expr) return "";
  const trimmed = expr.trim();
  const p = trimmed.split(/\s+/);
  if (p.length !== 5) return trimmed;
  const [m, h, dom, mon, dow] = p;

  const isPlainTime = /^\d+$/.test(m) && /^\d+$/.test(h) && Number(m) <= 59 && Number(h) <= 23;
  const timeStr = isPlainTime ? `${pad2(Number(h))}:${pad2(Number(m))}` : null;

  if (mon === "*") {
    if (dom === "*") {
      if (dow === "*") {
        if (timeStr) return `每天 ${timeStr}`;
        if (m === "0" && /^\*\/\d+$/.test(h)) return `每 ${h.slice(2)} 小时`;
        if (/^\*\/\d+$/.test(m) && h === "*") return `每 ${m.slice(2)} 分钟`;
        if (m === "0" && h === "*") return "每小时整点";
      } else if (timeStr) {
        const days = parseDowField(dow);
        if (days) {
          if (days.length === 7) return `每天 ${timeStr}`;
          const key = days.join(",");
          if (key === "1,2,3,4,5") return `工作日 ${timeStr}`;
          if (key === "0,6") return `周末 ${timeStr}`;
          const ordered = DISPLAY_ORDER.filter((d) => days.includes(d));
          if (ordered.length === 1) {
            return `每周${WEEK_NAME[ordered[0]]} ${timeStr}`;
          }
          return `每周${ordered.map((d) => WEEK_NAME[d]).join("、")} ${timeStr}`;
        }
      }
    } else if (dow === "*" && /^\d+$/.test(dom) && timeStr) {
      const dayNum = Number(dom);
      if (dayNum >= 1 && dayNum <= 31) {
        return `每月 ${dayNum} 号 ${timeStr}`;
      }
    }
  }

  return trimmed;
}
