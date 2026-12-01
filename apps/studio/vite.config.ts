import { readFileSync } from "node:fs";
import { loadEnv } from "vite";
import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const app = { target: "http://127.0.0.1:8000", changeOrigin: false };
const proxy = { "/api": app, "/health": app };

export default defineConfig(({ mode }) => {
  const mock =
    mode === "mock" || loadEnv(mode, process.cwd()).VITE_DEMO_MODE === "mock";
  const manifest = mock
    ? JSON.parse(
        readFileSync(
          new URL("./src/mocks/fixtures/manifest.json", import.meta.url),
          "utf8",
        ),
      )
    : null;
  if (mock && !["synthesized", "recorded"].includes(manifest.source))
    throw new Error("Unknown demo fixture source");
  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
    },
    // `vite build --mode mock` (npm run build:mock, WEB-13) is the recorded-rehearsal bundle: the API is answered by the
    // mock service worker. Set here rather than in an env file so the same command works on every platform.
    define: mock
      ? {
          "import.meta.env.VITE_DEMO_MODE": JSON.stringify("mock"),
          "import.meta.env.VITE_FIXTURE_SOURCE": JSON.stringify(
            manifest.source,
          ),
          "import.meta.env.VITE_FIXTURE_MODEL": JSON.stringify(
            manifest.model_source ?? "unspecified",
          ),
        }
      : {},
    server: { port: 5173, strictPort: true, proxy },
    preview: { port: 4173, strictPort: true, proxy },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});
