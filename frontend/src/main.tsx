import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App";

const OIL_BTN_SELECTOR = ".btn-secondary, .btn-light, .btn-small, .btn-ghost, .btn-icon";
const updateOilBtnOrigin = (e: PointerEvent) => {
  if (e.pointerType === "touch") return;
  const btn = (e.target as Element | null)?.closest<HTMLElement>(OIL_BTN_SELECTOR);
  if (!btn) return;
  const rect = btn.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  btn.style.setProperty("--mx", `${((e.clientX - rect.left) / rect.width) * 100}%`);
  btn.style.setProperty("--my", `${((e.clientY - rect.top) / rect.height) * 100}%`);
};
document.addEventListener("pointerover", updateOilBtnOrigin, { passive: true });
document.addEventListener("pointermove", updateOilBtnOrigin, { passive: true });

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>
);
