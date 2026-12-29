import { useEffect, useRef, useState } from "react";

const NON_KEYBOARD_INPUT_TYPES = new Set([
  "button",
  "checkbox",
  "color",
  "file",
  "hidden",
  "image",
  "radio",
  "range",
  "reset",
  "submit",
]);

const BLUR_SETTLE_MS = 140;
const VIEWPORT_CLOSE_FALLBACK_MS = 350;
const ORIENTATION_SETTLE_MS = 260;

function isTextInputElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.getAttribute("inputmode") === "none") return false;
  if (target instanceof HTMLTextAreaElement) {
    return !target.disabled && !target.readOnly;
  }
  if (target instanceof HTMLInputElement) {
    if (target.disabled || target.readOnly) return false;
    const type = (target.type || "text").toLowerCase();
    return !NON_KEYBOARD_INPUT_TYPES.has(type);
  }
  return target.isContentEditable;
}

function getEffectiveVisualHeight(): number {
  const vv = window.visualViewport;
  if (!vv) return window.innerHeight;
  // Normalize pinch-zoom so zoomed viewports do not falsely register as a virtual keyboard.
  return vv.scale > 1.05 ? vv.height * vv.scale : vv.height;
}

function getThresholds(baselineHeight: number): { openPx: number; closePx: number } {
  const openPx = Math.min(160, Math.max(130, Math.round(baselineHeight * 0.18)));
  const closePx = openPx - 30;
  return { openPx, closePx };
}

/**
 * Detects whether a mobile text input / virtual keyboard is currently active.
 * Uses dual detection (`visualViewport` resize + `focusin`/`focusout`) for iOS Safari & PWA:
 * - Reacts immediately on text input `focusin` so the bottom nav hides without waiting for keyboard animation.
 * - Debounces `focusout` to prevent flicker when moving focus between inputs.
 * - Tracks `visualViewport` shrink/restore with hysteresis so:
 *   1) the bottom nav stays hidden while the iOS keyboard finishes dismissing after blur,
 *   2) dismissing the keyboard without blur (e.g. Android back / system dismiss) restores the nav,
 *   3) text inputs inside sandboxed iframes (Space micro-apps) still hide the nav via `visualViewport`.
 * - No-op when `enabled` is false (desktop viewports).
 */
export function useMobileKeyboardOpen(enabled: boolean): boolean {
  const [keyboardOpen, setKeyboardOpen] = useState(false);

  const inputFocusedRef = useRef(false);
  const viewportOpenRef = useRef(false);
  const dismissedByViewportRef = useRef(false);
  const baselineHeightRef = useRef(0);
  const lastWidthRef = useRef(0);
  const blurTimerRef = useRef<number | null>(null);
  const fallbackTimerRef = useRef<number | null>(null);
  const orientationTimerRef = useRef<number | null>(null);

  useEffect(() => {
    if (!enabled || typeof window === "undefined") {
      inputFocusedRef.current = false;
      viewportOpenRef.current = false;
      dismissedByViewportRef.current = false;
      setKeyboardOpen(false);
      return;
    }

    const clearTimer = (ref: { current: number | null }) => {
      if (ref.current !== null) {
        window.clearTimeout(ref.current);
        ref.current = null;
      }
    };

    const syncState = () => {
      const next =
        viewportOpenRef.current ||
        (inputFocusedRef.current && !dismissedByViewportRef.current);
      setKeyboardOpen((prev) => (prev === next ? prev : next));
    };

    const initHeight = Math.max(window.innerHeight, getEffectiveVisualHeight());
    baselineHeightRef.current = initHeight;
    lastWidthRef.current = window.innerWidth;
    inputFocusedRef.current = isTextInputElement(document.activeElement);
    viewportOpenRef.current = false;
    dismissedByViewportRef.current = false;
    syncState();

    const measureViewport = () => {
      const currWidth = window.innerWidth;
      const effectiveVisualHeight = getEffectiveVisualHeight();
      const layoutHeight = window.innerHeight;

      // Guard against an input being unmounted while focused (no focusout fired).
      if (
        inputFocusedRef.current &&
        blurTimerRef.current === null &&
        !isTextInputElement(document.activeElement)
      ) {
        inputFocusedRef.current = false;
        dismissedByViewportRef.current = false;
      }

      // Width changed significantly (orientation change / split view): re-baseline.
      if (Math.abs(currWidth - lastWidthRef.current) > 40) {
        lastWidthRef.current = currWidth;
        baselineHeightRef.current = Math.max(layoutHeight, effectiveVisualHeight);
        viewportOpenRef.current = false;
        dismissedByViewportRef.current = false;
        syncState();
        return;
      }

      // Track the tallest viewport seen (e.g. Safari URL bar collapsing) as baseline.
      const maxNow = Math.max(layoutHeight, effectiveVisualHeight);
      if (maxNow > baselineHeightRef.current) {
        baselineHeightRef.current = maxNow;
      }

      const baseline = baselineHeightRef.current;
      const heightDrop = baseline - effectiveVisualHeight;
      const { openPx, closePx } = getThresholds(baseline);
      const wasViewportOpen = viewportOpenRef.current;

      if (!wasViewportOpen && heightDrop >= openPx) {
        viewportOpenRef.current = true;
        dismissedByViewportRef.current = false;
        clearTimer(fallbackTimerRef);
      } else if (wasViewportOpen && heightDrop <= closePx) {
        viewportOpenRef.current = false;
        clearTimer(fallbackTimerRef);
        // Keyboard explicitly closed while an input kept focus: restore bottom nav.
        if (inputFocusedRef.current) {
          dismissedByViewportRef.current = true;
        }
      }

      // Gently re-sync baseline when idle and layout/visual viewports agree (e.g. Safari bars re-shown).
      if (
        !inputFocusedRef.current &&
        !viewportOpenRef.current &&
        Math.abs(layoutHeight - effectiveVisualHeight) < 20
      ) {
        baselineHeightRef.current = maxNow;
      }

      syncState();
    };

    const handleFocusIn = (e: FocusEvent) => {
      if (!isTextInputElement(e.target)) return;
      clearTimer(blurTimerRef);
      clearTimer(fallbackTimerRef);
      inputFocusedRef.current = true;
      dismissedByViewportRef.current = false;
      syncState();
    };

    const handleFocusOut = (e: FocusEvent) => {
      if (!isTextInputElement(e.target)) return;
      if (isTextInputElement(e.relatedTarget)) return;

      clearTimer(blurTimerRef);
      blurTimerRef.current = window.setTimeout(() => {
        blurTimerRef.current = null;
        if (isTextInputElement(document.activeElement)) {
          inputFocusedRef.current = true;
          return;
        }
        inputFocusedRef.current = false;
        dismissedByViewportRef.current = false;
        measureViewport();

        // On iOS Safari, visualViewport.resize may finish after focusout (or skip the final tick).
        if (viewportOpenRef.current) {
          clearTimer(fallbackTimerRef);
          fallbackTimerRef.current = window.setTimeout(() => {
            fallbackTimerRef.current = null;
            measureViewport();
          }, VIEWPORT_CLOSE_FALLBACK_MS);
        }
      }, BLUR_SETTLE_MS);
    };

    const handleOrientationChange = () => {
      clearTimer(orientationTimerRef);
      orientationTimerRef.current = window.setTimeout(() => {
        orientationTimerRef.current = null;
        lastWidthRef.current = window.innerWidth;
        const effectiveVisualHeight = getEffectiveVisualHeight();
        const maxNow = Math.max(window.innerHeight, effectiveVisualHeight);
        if (!inputFocusedRef.current) {
          baselineHeightRef.current = maxNow;
          viewportOpenRef.current = false;
          dismissedByViewportRef.current = false;
          syncState();
        } else {
          measureViewport();
        }
      }, ORIENTATION_SETTLE_MS);
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState !== "visible") return;
      clearTimer(blurTimerRef);
      clearTimer(fallbackTimerRef);
      inputFocusedRef.current = isTextInputElement(document.activeElement);
      if (!inputFocusedRef.current) {
        dismissedByViewportRef.current = false;
      }
      measureViewport();
    };

    const vv = window.visualViewport;
    vv?.addEventListener("resize", measureViewport);
    window.addEventListener("resize", measureViewport);
    window.addEventListener("orientationchange", handleOrientationChange);
    document.addEventListener("focusin", handleFocusIn, true);
    document.addEventListener("focusout", handleFocusOut, true);
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      clearTimer(blurTimerRef);
      clearTimer(fallbackTimerRef);
      clearTimer(orientationTimerRef);
      vv?.removeEventListener("resize", measureViewport);
      window.removeEventListener("resize", measureViewport);
      window.removeEventListener("orientationchange", handleOrientationChange);
      document.removeEventListener("focusin", handleFocusIn, true);
      document.removeEventListener("focusout", handleFocusOut, true);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [enabled]);

  return enabled ? keyboardOpen : false;
}
