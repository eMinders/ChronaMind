import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { App } from "./App";
import { applyTheme, readTheme } from "./theme/theme";

// Apply the stored theme before the first render so the document matches the
// pre-paint script in index.html.
applyTheme(readTheme());

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Root element #root not found");
}
const root = rootElement;

function render(): void {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

// Mock mode (WEB-13): the service worker must answer before the first request, so it starts before the first render.
// In a live build this branch is removed, and the mocks and their fixtures are not in the bundle.
if (import.meta.env.VITE_DEMO_MODE === "mock") {
  void import("./mocks/browser")
    .then(({ startMockWorker }) => startMockWorker())
    .then(render, (error: unknown) => {
      // never a blank page: a service worker needs a secure context (https, or localhost)
      root.textContent =
        "Demo data could not start: open this page on localhost or over https. (" +
        String(error) +
        ")";
    });
} else {
  render();
}
