/**
 * Starts the mock service worker (mock mode only). `main.tsx` imports this module only when `VITE_DEMO_MODE` is
 * `mock`, so a live build never contains the fixtures or MSW. Requests that are not API calls (the app's own files)
 * pass through untouched.
 */
import { setupWorker } from "msw/browser";
import { handlers } from "./handlers";

export async function startMockWorker(): Promise<void> {
  await setupWorker(...handlers).start({
    onUnhandledRequest: "bypass",
    quiet: true,
    serviceWorker: { url: "/mockServiceWorker.js" },
  });
}
