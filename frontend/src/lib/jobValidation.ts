export const JOB_NAME_MAX = 120;
export const JOB_PROMPT_MAX = 4000;
export const JOB_CRON_MIN = 5;
export const JOB_CRON_MAX = 80;
export const JOB_TOKENS_MIN = 2000;
export const JOB_TOKENS_MAX = 100000;
export const JOB_TOKENS_DEFAULT = 20000;

export interface JobFieldErrors {
  name?: string;
  prompt?: string;
  cron_expr?: string;
  notify_channels?: string;
}

export interface ValidatedJobPayload {
  name: string;
  prompt: string;
  cron_expr: string;
  max_tokens_per_run: number;
}

export type JobValidationResult =
  | { ok: true; data: ValidatedJobPayload }
  | { ok: false; errors: JobFieldErrors; message: string };

const MONTH_NAMES: Record<string, number> = {
  jan: 1,
  feb: 2,
  mar: 3,
  apr: 4,
  may: 5,
  jun: 6,
  jul: 7,
  aug: 8,
  sep: 9,
  oct: 10,
  nov: 11,
  dec: 12,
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

const CRON_SEGMENTS: ReadonlyArray<{
  label: string;
  min: number;
  max: number;
  names?: Record<string, number>;
}> = [
  { label: "分", min: 0, max: 59 },
  { label: "时", min: 0, max: 23 },
  { label: "日", min: 1, max: 31 },
  { label: "月", min: 1, max: 12, names: MONTH_NAMES },
  { label: "周", min: 0, max: 7, names: DOW_NAMES },
];

function parseCronAtom(raw: string, min: number, max: number, names?: Record<string, number>): number | null {
  if (!raw) return null;
  if (/^\d+$/.test(raw)) {
    const n = Number(raw);
    return n >= min && n <= max ? n : null;
  }
  if (names) {
    const mapped = names[raw.toLowerCase()];
    if (mapped !== undefined && mapped >= min && mapped <= max) return mapped;
  }
  return null;
}

function isValidCronSegment(segment: string, min: number, max: number, names?: Record<string, number>): boolean {
  if (!segment) return false;
  const items = segment.split(",");
  for (const item of items) {
    if (!item) return false;
    const slashParts = item.split("/");
    if (slashParts.length > 2) return false;
    const [rangePart, stepPart] = slashParts;
    if (stepPart !== undefined) {
      if (!/^\d+$/.test(stepPart)) return false;
      const step = Number(stepPart);
      if (step < 1 || step > max - min + 1) return false;
    }
    if (rangePart === "*") {
      continue;
    }
    if (rangePart.includes("-")) {
      const dashParts = rangePart.split("-");
      if (dashParts.length !== 2) return false;
      const start = parseCronAtom(dashParts[0], min, max, names);
      const end = parseCronAtom(dashParts[1], min, max, names);
      if (start === null || end === null || start > end) return false;
      continue;
    }
    const single = parseCronAtom(rangePart, min, max, names);
    if (single === null) return false;
  }
  return true;
}

export function clampJobMaxTokens(value: number | string | null | undefined): number {
  const num = typeof value === "number" ? value : Number(String(value ?? "").trim());
  if (!Number.isFinite(num)) return JOB_TOKENS_DEFAULT;
  return Math.min(JOB_TOKENS_MAX, Math.max(JOB_TOKENS_MIN, Math.round(num)));
}

export function validateCronExpr(raw: string): { ok: true; value: string } | { ok: false; error: string } {
  const trimmed = (raw || "").trim();
  if (!trimmed) {
    return { ok: false, error: "请填写执行规则，例如 0 8 * * *（每天早 8 点）" };
  }
  if (/[^\x20-\x7E]/.test(trimmed)) {
    return {
      ok: false,
      error: "执行规则格式不对：请使用英文半角 5 段 Cron 表达式（不含中文或全角字符），例如 0 8 * * *",
    };
  }
  if (trimmed.length > JOB_CRON_MAX) {
    return { ok: false, error: `执行规则不能超过 ${JOB_CRON_MAX} 个字符` };
  }
  const parts = trimmed.split(/\s+/);
  if (parts.length !== 5) {
    return {
      ok: false,
      error: "执行规则格式不对：需为 5 段 Cron 表达式（分 时 日 月 周，空格分隔），例如 0 8 * * *",
    };
  }
  const normalized = parts.join(" ");
  if (normalized.length < JOB_CRON_MIN || normalized.length > JOB_CRON_MAX) {
    return {
      ok: false,
      error: `执行规则长度需在 ${JOB_CRON_MIN}–${JOB_CRON_MAX} 个字符之间，例如 0 8 * * *`,
    };
  }
  for (let i = 0; i < CRON_SEGMENTS.length; i++) {
    const seg = CRON_SEGMENTS[i];
    if (!isValidCronSegment(parts[i], seg.min, seg.max, seg.names)) {
      return {
        ok: false,
        error: `执行规则格式不对：「${seg.label}」段（${parts[i]}）无效，示例：0 8 * * *`,
      };
    }
  }
  return { ok: true, value: normalized };
}

export function validateJobInput(input: {
  name: string;
  prompt: string;
  cron_expr: string;
  max_tokens_per_run: number | string | null | undefined;
  notify_channels?: readonly string[];
}): JobValidationResult {
  const errors: JobFieldErrors = {};
  const cleanName = (input.name || "").trim();
  const cleanPrompt = (input.prompt || "").trim();

  if (!cleanName) {
    errors.name = "请填写任务名称";
  } else if (cleanName.length > JOB_NAME_MAX) {
    errors.name = `任务名称不能超过 ${JOB_NAME_MAX} 字（当前 ${cleanName.length} 字）`;
  }

  if (!cleanPrompt) {
    errors.prompt = "请填写任务内容";
  } else if (cleanPrompt.length > JOB_PROMPT_MAX) {
    errors.prompt = `任务内容不能超过 ${JOB_PROMPT_MAX} 字（当前 ${cleanPrompt.length} 字）`;
  }

  const cronCheck = validateCronExpr(input.cron_expr);
  if (!cronCheck.ok) {
    errors.cron_expr = cronCheck.error;
  }

  if (input.notify_channels !== undefined && input.notify_channels.length === 0) {
    errors.notify_channels = "请至少选择一个通知渠道";
  }

  const messages = [errors.name, errors.cron_expr, errors.prompt, errors.notify_channels].filter(
    Boolean
  ) as string[];
  if (messages.length > 0 || !cronCheck.ok) {
    return { ok: false, errors, message: messages.join("；") };
  }

  return {
    ok: true,
    data: {
      name: cleanName,
      prompt: cleanPrompt,
      cron_expr: cronCheck.value,
      max_tokens_per_run: clampJobMaxTokens(input.max_tokens_per_run),
    },
  };
}
