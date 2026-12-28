import { type ReactNode, useEffect, useState } from "react";
import {
  buildCronFromSchedule,
  describeCron,
  pad2,
  parseCronToSchedule,
  WEEKDAY_OPTIONS,
  type ScheduleFrequency,
  type ScheduleState,
} from "../lib/cronSchedule";
import { validateCronExpr } from "../lib/jobValidation";
import { SegmentedControl } from "./SegmentedControl";

export interface SchedulePreset {
  label: string;
  expr: string;
}

interface SchedulePickerProps {
  value: string;
  onChange: (cronExpr: string) => void;
  error?: string;
  presets?: ReadonlyArray<SchedulePreset>;
  /** Optional control rendered right above the collapsed "高级" disclosure (e.g. notify checkbox). */
  beforeAdvanced?: ReactNode;
  /** Extra controls placed inside the same collapsed "高级" disclosure (e.g. token budget). */
  advancedExtra?: ReactNode;
  idPrefix: string;
}

const FREQ_OPTIONS: ReadonlyArray<{ value: ScheduleFrequency; label: string }> = [
  { value: "daily", label: "每天" },
  { value: "weekly", label: "每周" },
  { value: "monthly", label: "每月" },
];

const MONTH_DAYS = Array.from({ length: 31 }, (_, i) => i + 1);

const DEFAULT_DRAFT: ScheduleState = {
  frequency: "daily",
  hour: 8,
  minute: 0,
  weekdays: [1, 3, 5],
  monthDay: 1,
};

export function SchedulePicker({
  value,
  onChange,
  error,
  presets,
  beforeAdvanced,
  advancedExtra,
  idPrefix,
}: SchedulePickerProps) {
  const parsed = parseCronToSchedule(value);
  const isCustomCron = parsed === null;

  // Remember user's last valid picker selections so switching daily -> weekly -> daily preserves preferences.
  const [draft, setDraft] = useState<ScheduleState>(() => parsed ?? DEFAULT_DRAFT);

  useEffect(() => {
    if (!parsed) return;
    setDraft((prev) => ({
      frequency: parsed.frequency,
      hour: parsed.hour,
      minute: parsed.minute,
      weekdays: parsed.frequency === "weekly" ? parsed.weekdays : prev.weekdays,
      monthDay: parsed.frequency === "monthly" ? parsed.monthDay : prev.monthDay,
    }));
  }, [value]);

  const activeSchedule = parsed ?? draft;

  const commitSchedule = (next: ScheduleState) => {
    setDraft(next);
    onChange(buildCronFromSchedule(next));
  };

  const handleFrequencyChange = (frequency: ScheduleFrequency) => {
    commitSchedule({
      ...activeSchedule,
      frequency,
      weekdays: activeSchedule.weekdays.length > 0 ? activeSchedule.weekdays : [1, 3, 5],
      monthDay: activeSchedule.monthDay || 1,
    });
  };

  const handleTimeChange = (rawTime: string) => {
    const match = /^(\d{1,2}):(\d{1,2})$/.exec(rawTime);
    if (!match) return;
    const hour = Number(match[1]);
    const minute = Number(match[2]);
    if (hour < 0 || hour > 23 || minute < 0 || minute > 59) return;
    commitSchedule({
      ...activeSchedule,
      hour,
      minute,
    });
  };

  const toggleWeekday = (day: number) => {
    const cur = activeSchedule.weekdays;
    const exists = cur.includes(day);
    if (exists && cur.length === 1) {
      // Keep at least one weekday selected so the cron expression stays valid.
      return;
    }
    const nextDays = exists ? cur.filter((d) => d !== day) : [...cur, day];
    commitSchedule({
      ...activeSchedule,
      frequency: "weekly",
      weekdays: nextDays,
    });
  };

  const handleMonthDayChange = (day: number) => {
    commitSchedule({
      ...activeSchedule,
      frequency: "monthly",
      monthDay: day,
    });
  };

  const cronValidation = validateCronExpr(value);
  const summaryText = cronValidation.ok ? describeCron(value) : "";
  const timeInputValue = `${pad2(activeSchedule.hour)}:${pad2(activeSchedule.minute)}`;
  const normalizedValue = value.trim().replace(/\s+/g, " ");

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center gap-2.5">
        <SegmentedControl role="group" aria-label="执行频率">
          {FREQ_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              type="button"
              aria-pressed={!isCustomCron && activeSchedule.frequency === opt.value}
              onClick={() => handleFrequencyChange(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </SegmentedControl>

        {!isCustomCron && activeSchedule.frequency === "monthly" && (
          <div className="inline-flex items-center gap-1.5">
            <select
              id={`${idPrefix}-month-day`}
              aria-label="每月几号"
              value={activeSchedule.monthDay}
              onChange={(e) => handleMonthDayChange(Number(e.target.value))}
              className="field num !bg-canvas !w-auto !min-h-[32px] !py-0 !px-2.5 !text-[13px]"
            >
              {MONTH_DAYS.map((d) => (
                <option key={d} value={d}>
                  {d} 号
                </option>
              ))}
            </select>
          </div>
        )}

        {!isCustomCron && (
          <input
            id={`${idPrefix}-time`}
            type="time"
            value={timeInputValue}
            onChange={(e) => handleTimeChange(e.target.value)}
            aria-label="执行时间"
            className="field num !bg-canvas !w-auto !min-h-[32px] !py-0 !px-2.5 !text-[13px]"
          />
        )}

        <span className="hint">
          {error ? null : summaryText ? (
            <>
              {isCustomCron ? `自定义规则：${summaryText}` : summaryText} · 北京时间
            </>
          ) : (
            "北京时间"
          )}
        </span>
      </div>

      {!isCustomCron && activeSchedule.frequency === "weekly" && (
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="选择星期">
          {WEEKDAY_OPTIONS.map((day) => {
            const selected = activeSchedule.weekdays.includes(day.value);
            return (
              <button
                key={day.value}
                type="button"
                aria-pressed={selected}
                aria-label={day.label}
                title={day.label}
                onClick={() => toggleWeekday(day.value)}
                className={`${selected ? "nav-pill-active" : "nav-pill"} !h-7 !px-2.5 !text-[12.5px]`}
              >
                周{day.short}
              </button>
            );
          })}
        </div>
      )}

      {!isCustomCron && activeSchedule.frequency === "monthly" && activeSchedule.monthDay >= 29 && (
        <div className="hint">小月无此日期时当月跳过</div>
      )}

      {presets && presets.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {presets.map((preset) => {
            const active = normalizedValue === preset.expr;
            return (
              <button
                key={preset.expr}
                type="button"
                onClick={() => onChange(preset.expr)}
                className={
                  active
                    ? "nav-pill-active !h-6 !px-2.5 !text-[12px]"
                    : "chip is-outline hover:text-ink"
                }
              >
                {preset.label}
              </button>
            );
          })}
        </div>
      )}

      {error && (
        <div className="text-[12px] text-danger">{error}</div>
      )}

      {beforeAdvanced}

      <details className="text-[13px] text-muted">
        <summary className="cursor-pointer select-none">高级</summary>
        <div className="mt-2.5 space-y-3">
          <div className="max-w-[320px]">
            <label className="field-label" htmlFor={`${idPrefix}-cron-raw`}>
              Cron 表达式
            </label>
            <input
              id={`${idPrefix}-cron-raw`}
              value={value}
              onChange={(e) => onChange(e.target.value)}
              placeholder="分 时 日 月 周，如 0 8 * * *"
              aria-label="Cron 表达式"
              aria-invalid={Boolean(error) || !cronValidation.ok}
              className="field num !bg-canvas"
            />
            {cronValidation.ok ? (
              <div className="hint mt-1">
                {summaryText}
                {isCustomCron ? "（自定义规则）" : ""} · 分 时 日 月 周
              </div>
            ) : (
              <div className="text-[12px] text-danger mt-1">{cronValidation.error}</div>
            )}
          </div>
          {advancedExtra}
        </div>
      </details>
    </div>
  );
}
