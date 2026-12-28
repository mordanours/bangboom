import { type ComponentPropsWithoutRef, useCallback, useLayoutEffect, useRef, useState } from "react";

interface ThumbRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export function SegmentedControl({
  className = "",
  children,
  ...rest
}: ComponentPropsWithoutRef<"div">) {
  const containerRef = useRef<HTMLDivElement>(null);
  const prevThumbRef = useRef<ThumbRect | null>(null);
  const [thumb, setThumb] = useState<ThumbRect | null>(null);
  const [animate, setAnimate] = useState(false);

  const measure = useCallback((allowAnimate: boolean) => {
    const el = containerRef.current;
    if (!el) return;
    const active = el.querySelector<HTMLButtonElement>(
      ':scope > button[aria-selected="true"], :scope > button[aria-pressed="true"]'
    );
    if (!active || active.offsetWidth === 0 || active.offsetHeight === 0) {
      if (prevThumbRef.current !== null) {
        prevThumbRef.current = null;
        setThumb(null);
      }
      return;
    }

    const next: ThumbRect = {
      left: active.offsetLeft,
      top: active.offsetTop,
      width: active.offsetWidth,
      height: active.offsetHeight,
    };

    const prev = prevThumbRef.current;
    if (
      prev &&
      prev.left === next.left &&
      prev.top === next.top &&
      prev.width === next.width &&
      prev.height === next.height
    ) {
      return;
    }

    const shouldAnimate = allowAnimate && prev !== null;
    prevThumbRef.current = next;
    setAnimate(shouldAnimate);
    setThumb(next);
  }, []);

  useLayoutEffect(() => {
    measure(true);
  });

  useLayoutEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const onResize = () => measure(false);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(onResize);
      ro.observe(el);
    }
    window.addEventListener("resize", onResize, { passive: true });
    let cancelled = false;
    document.fonts?.ready.then(() => {
      if (!cancelled) onResize();
    });

    return () => {
      cancelled = true;
      ro?.disconnect();
      window.removeEventListener("resize", onResize);
    };
  }, [measure]);

  return (
    <div
      ref={containerRef}
      className={`seg${thumb ? " seg-has-thumb" : ""}${className ? ` ${className}` : ""}`}
      {...rest}
    >
      {thumb && (
        <span
          aria-hidden="true"
          className={`seg-thumb${animate ? " seg-thumb-anim" : ""}`}
          style={{
            top: `${thumb.top}px`,
            width: `${thumb.width}px`,
            height: `${thumb.height}px`,
            transform: `translateX(${thumb.left}px)`,
          }}
        />
      )}
      {children}
    </div>
  );
}
