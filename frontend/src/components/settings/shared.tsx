import { useEffect, useRef, useState } from "react";
import { Check, ChevronRight } from "lucide-react";

/** Two-step destructive action button: first click arms for 3s, second click confirms. */
export function ConfirmButton({
  label,
  confirmLabel = "确认？",
  onConfirm,
  disabled,
  icon,
  className = "",
}: {
  label: string;
  confirmLabel?: string;
  onConfirm: () => void | Promise<void>;
  disabled?: boolean;
  icon?: React.ReactNode;
  className?: string;
}) {
  const [armed, setArmed] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current) window.clearTimeout(timer.current);
    },
    []
  );

  const handleClick = () => {
    if (armed) {
      if (timer.current) window.clearTimeout(timer.current);
      setArmed(false);
      void onConfirm();
      return;
    }
    setArmed(true);
    timer.current = window.setTimeout(() => setArmed(false), 3000);
  };

  return (
    <button
      type="button"
      disabled={disabled}
      onClick={handleClick}
      className={`${armed ? "btn-danger !text-danger !border-danger" : "btn-ghost"} ${className}`.trim()}
    >
      {!armed && icon}
      <span>{armed ? confirmLabel : label}</span>
    </button>
  );
}

/** Small inline "已保存" feedback that fades out automatically. */
export function SavedBadge({ visible, label = "已保存" }: { visible: boolean; label?: string }) {
  if (!visible) return null;
  return (
    <span className="anim-fade inline-flex items-center gap-1 text-[12.5px] text-ok">
      <Check className="h-3.5 w-3.5" />
      <span>{label}</span>
    </span>
  );
}

/** Hook returning [flag, trigger] for a 2-second saved indicator. */
export function useSavedFlash(durationMs = 2000): [boolean, () => void] {
  const [shown, setShown] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current) window.clearTimeout(timer.current);
    },
    []
  );

  const flash = () => {
    if (timer.current) window.clearTimeout(timer.current);
    setShown(true);
    timer.current = window.setTimeout(() => setShown(false), durationMs);
  };

  return [shown, flash];
}

/** Quiet collapsible disclosure for technical or optional details. */
export function MoreInfo({
  summary = "了解更多",
  children,
}: {
  summary?: string;
  children: React.ReactNode;
}) {
  return (
    <details className="group text-[12.5px] text-subtle">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1 select-none text-subtle transition-colors hover:text-ink [&::-webkit-details-marker]:hidden">
        <ChevronRight className="h-3.5 w-3.5 transition-transform group-open:rotate-90" />
        <span>{summary}</span>
      </summary>
      <div className="mt-2 space-y-1.5 rounded-[10px] border border-line bg-oat/70 px-3.5 py-2.5 leading-[1.6] text-muted">
        {children}
      </div>
    </details>
  );
}

/** Compact inline notice or error strip. */
export function InlineAlert({
  tone = "error",
  children,
}: {
  tone?: "error" | "info";
  children: React.ReactNode;
}) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`rounded-[8px] border px-3.5 py-2 text-[12.5px] leading-[1.55] ${
        tone === "error"
          ? "border-line-strong border-l-2 border-l-danger bg-oat-strong text-ink"
          : "border-line bg-oat text-muted"
      }`}
    >
      {children}
    </div>
  );
}
