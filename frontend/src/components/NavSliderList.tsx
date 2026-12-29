import {
  type ComponentPropsWithoutRef,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

export type NavSliderOrientation = "vertical" | "horizontal";

export interface NavSliderListProps extends ComponentPropsWithoutRef<"div"> {
  orientation?: NavSliderOrientation;
  /** Optional key reflecting external active state; triggers measurement when changed. */
  activeKey?: string | number | null;
  /** Extra classes applied to the sliding window frame (e.g. pill radius override). */
  thumbClassName?: string;
}

interface SliderRect {
  left: number;
  top: number;
  width: number;
  height: number;
  containerWidth: number;
  containerHeight: number;
}

const ACTIVE_ITEM_SELECTOR =
  'button[aria-current="true"], button[aria-current="page"], button[aria-selected="true"], button[aria-pressed="true"], a[aria-current="true"], a[aria-current="page"]';

/**
 * Computes `target`'s layout offset relative to `container`'s padding box using
 * offsetTop / offsetLeft / offsetHeight / offsetWidth, walking offsetParent
 * chains so nested item wrappers (e.g. a row with an auxiliary chevron button)
 * still measure accurately. Falls back to getBoundingClientRect if needed.
 */
function measureRelativeRect(
  container: HTMLElement,
  target: HTMLElement
): { left: number; top: number; width: number; height: number } {
  let left = 0;
  let top = 0;
  let node: HTMLElement | null = target;
  let reachedContainer = false;

  while (node && node !== container) {
    left += node.offsetLeft;
    top += node.offsetTop;
    const parent = node.offsetParent as HTMLElement | null;
    if (parent === container) {
      reachedContainer = true;
      break;
    }
    if (!parent) break;
    left += parent.clientLeft;
    top += parent.clientTop;
    node = parent;
  }

  if (reachedContainer) {
    return {
      left,
      top,
      width: target.offsetWidth,
      height: target.offsetHeight,
    };
  }

  const cRect = container.getBoundingClientRect();
  const tRect = target.getBoundingClientRect();
  return {
    left: tRect.left - cRect.left - container.clientLeft + container.scrollLeft,
    top: tRect.top - cRect.top - container.clientTop + container.scrollTop,
    width: target.offsetWidth || tRect.width,
    height: target.offsetHeight || tRect.height,
  };
}

export function NavSliderList({
  orientation = "vertical",
  activeKey,
  thumbClassName = "",
  className = "",
  children,
  ...rest
}: NavSliderListProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const prevRectRef = useRef<SliderRect | null>(null);
  const [rect, setRect] = useState<SliderRect | null>(null);
  const [animate, setAnimate] = useState(false);

  const measure = useCallback((allowAnimate: boolean) => {
    const el = containerRef.current;
    if (!el) return;

    const active = el.querySelector<HTMLElement>(ACTIVE_ITEM_SELECTOR);
    if (!active || active.offsetWidth === 0 || active.offsetHeight === 0) {
      if (prevRectRef.current !== null) {
        prevRectRef.current = null;
        setAnimate(false);
        setRect(null);
      }
      return;
    }

    const itemRect = measureRelativeRect(el, active);
    const containerWidth = Math.max(el.clientWidth, el.scrollWidth);
    const containerHeight = Math.max(el.clientHeight, el.scrollHeight);

    if (containerWidth === 0 || containerHeight === 0) {
      if (prevRectRef.current !== null) {
        prevRectRef.current = null;
        setAnimate(false);
        setRect(null);
      }
      return;
    }

    const next: SliderRect = {
      left: itemRect.left,
      top: itemRect.top,
      width: itemRect.width,
      height: itemRect.height,
      containerWidth,
      containerHeight,
    };

    const prev = prevRectRef.current;
    if (
      prev &&
      prev.left === next.left &&
      prev.top === next.top &&
      prev.width === next.width &&
      prev.height === next.height &&
      prev.containerWidth === next.containerWidth &&
      prev.containerHeight === next.containerHeight
    ) {
      return;
    }

    const positionChanged =
      prev !== null &&
      (prev.left !== next.left ||
        prev.top !== next.top ||
        prev.width !== next.width ||
        prev.height !== next.height);
    const shouldAnimate = allowAnimate && positionChanged;

    prevRectRef.current = next;
    setAnimate(shouldAnimate);
    setRect(next);
  }, []);

  // Re-measure synchronously after every render so external state changes
  // (e.g. jumping to settings/members or switching views outside the nav)
  // always move the slider to the active item.
  void activeKey;
  useLayoutEffect(() => {
    measure(true);
  });

  useLayoutEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const onLayoutResize = () => measure(false);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(onLayoutResize);
      ro.observe(el);
    }

    window.addEventListener("resize", onLayoutResize, { passive: true });
    let cancelled = false;
    document.fonts?.ready.then(() => {
      if (!cancelled) onLayoutResize();
    });

    return () => {
      cancelled = true;
      ro?.disconnect();
      window.removeEventListener("resize", onLayoutResize);
    };
  }, [measure]);

  // Square oil-texture.jpg (512x512): scale to ~190% width in vertical mode
  // (or >= full container height when tall/large font), and cover cleanly in
  // horizontal mode so the entire nav list sits on a single stationary canvas
  // without tiling seams.
  const texBgSize = rect
    ? orientation === "vertical"
      ? Math.ceil(Math.max(rect.containerWidth * 1.9, rect.containerHeight * 1.05))
      : Math.ceil(Math.max(rect.containerWidth * 1.35, rect.containerHeight * 1.9))
    : 0;

  return (
    <div
      ref={containerRef}
      data-orientation={orientation}
      className={`nav-slider-list${rect ? " nav-slider-has-thumb" : ""}${
        className ? ` ${className}` : ""
      }`}
      {...rest}
    >
      {rect && (
        <span
          aria-hidden="true"
          className={`nav-slider-thumb${animate ? " nav-slider-anim" : ""}${
            thumbClassName ? ` ${thumbClassName}` : ""
          }`}
          style={{
            width: `${rect.width}px`,
            height: `${rect.height}px`,
            transform: `translate3d(${rect.left}px, ${rect.top}px, 0)`,
          }}
        >
          <span
            className={`nav-slider-thumb-tex${animate ? " nav-slider-anim" : ""}`}
            style={{
              width: `${rect.containerWidth}px`,
              height: `${rect.containerHeight}px`,
              transform: `translate3d(${-rect.left}px, ${-rect.top}px, 0)`,
              backgroundSize: `100% 100%, ${texBgSize}px ${texBgSize}px`,
            }}
          />
        </span>
      )}
      {children}
    </div>
  );
}
