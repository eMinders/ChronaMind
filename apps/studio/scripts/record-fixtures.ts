/**
 * `npm run record-fixtures` (WEB-13): records every API response of journeys J1–J5 from the live stack into
 * `src/mocks/fixtures/`, one JSON file per step plus `manifest.json`. Mock mode (`npm run build:mock`) replays them.
 *
 * Prerequisites: the live stack (`uv run --project apps/api python tools/demo/up.py`) with a working LLM key, run
 * from `apps/studio/`. The script re-seeds Layla itself (`reset.py`, then `seed.py`), and leaves her claim confirmed.
 *
 * Every response is scrubbed before it is written: tokens become `mock-token`, every email `demo@example.com`, every
 * chat-session id `demo-session` (a reference keeps its path after the id).
 * `src/mocks/fixtures.test.ts` fails if anything slips through, and
 * `npm run typecheck` fails if a fixture no longer matches its generated API type.
 */
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { resetAndSeedLayla, STUDIO_DIR } from "../e2e/demoStack.ts";

const APP_URL = process.env.APP_URL ?? "http://127.0.0.1:8000";
const OUT = join(STUDIO_DIR, "src", "mocks", "fixtures");
/** Every response is written here first and copied into OUT only once the whole run succeeds, so a failed run
 * never leaves a mix of recorded and older fixtures. */
const STAGING = mkdtempSync(join(tmpdir(), "chronamind-fixtures-"));
const MEMORY_WAIT_MS = 20_000;
const POLL_MS = 1_500;

interface Recorded {
  step: string;
  method: string;
  path: string;
  status: number;
  recorded_at: string;
}

const manifest: Recorded[] = [];

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

/** Replaces every token, email and chat-session reference in a response with its stable fake. */
export function scrub(value: Json, key = ""): Json {
  if (typeof value === "string") {
    if (key === "access_token") return "mock-token";
    if (key === "session_id") return "demo-session";
    return value
      .replace(/eyJ[\w-]+\.[\w-]+\.[\w-]+/g, "mock-token")
      .replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, "demo@example.com")
      .replace(/app:\/\/session\/[^/"\s]+/g, "app://session/demo-session");
  }
  if (Array.isArray(value)) return value.map((entry) => scrub(entry));
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value).map(([k, v]) => [k, scrub(v, k)]),
    );
  }
  return value;
}

interface CallOptions {
  method?: "GET" | "POST";
  token?: string;
  json?: unknown;
  form?: Record<string, string>;
}

/** A network failure (not an HTTP error) is reported in one readable line; only a GET is retried, once, since a
 * repeated POST (register, chat) could act twice. */
/** The answer of one {@link send}: its status and the decoded body. */
interface Answer {
  ok: boolean;
  status: number;
  json(): Promise<Json>;
}

/**
 * One request on its own connection (`agent: false`), never a kept-alive one. `fetch` reuses an idle socket that
 * uvicorn may already have closed, and the next request then fails with `UND_ERR_SOCKET` ("other side closed"): seen
 * on a POST, which cannot be retried safely. A fresh connection per request cannot meet a closed socket.
 */
function send(
  url: string,
  init: { method: string; headers: Record<string, string>; body?: string },
): Promise<Answer> {
  return new Promise((resolve, reject) => {
    const request = httpRequest(
      url,
      {
        method: init.method,
        headers:
          init.body === undefined
            ? init.headers
            : {
                ...init.headers,
                "Content-Length": String(Buffer.byteLength(init.body)),
              },
        agent: false,
      },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk: Buffer) => chunks.push(chunk));
        response.on("end", () => {
          const status = response.statusCode ?? 0;
          const text = Buffer.concat(chunks).toString("utf8");
          resolve({
            ok: status >= 200 && status < 300,
            status,
            json: () => Promise.resolve(JSON.parse(text) as Json),
          });
        });
        response.on("error", reject);
      },
    );
    request.on("error", (error) =>
      reject(
        new Error(
          `request to ${init.method} ${new URL(url).pathname} failed: ${error.message}`,
          { cause: error },
        ),
      ),
    );
    if (init.body !== undefined) request.write(init.body);
    request.end();
  });
}

/** One API call; with `step`, its scrubbed response is written as `<step>.json`. */
async function call(
  path: string,
  options: CallOptions = {},
  step?: string,
): Promise<Json> {
  const headers: Record<string, string> = { Accept: "application/json" };
  let body: string | undefined;
  if (options.token) headers.Authorization = `Bearer ${options.token}`;
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  } else if (options.form) {
    headers["Content-Type"] = "application/x-www-form-urlencoded";
    body = new URLSearchParams(options.form).toString();
  }
  const method = options.method ?? (body ? "POST" : "GET");
  const response = await send(APP_URL + path, {
    method,
    headers,
    body,
  });
  if (!response.ok) {
    throw new Error(
      `${method} ${path.split("?")[0]} answered HTTP ${response.status}`,
    );
  }
  const payload = (await response.json()) as Json;
  if (step) {
    writeFileSync(
      join(STAGING, `${step}.json`),
      JSON.stringify(scrub(payload), null, 2) + "\n",
    );
    manifest.push({
      step,
      method,
      path: path.split("?")[0],
      status: response.status,
      recorded_at: new Date().toISOString(),
    });
  }
  return payload;
}

type View = Record<
  "known_facts" | "conversation",
  { id: string; content: string }[]
>;

/** Polls the memory list until `done` holds (the app writes memory a few seconds after it answers). */
async function memoryWhen(
  token: string,
  done: (view: View) => boolean,
  step: string,
): Promise<View> {
  const deadline = Date.now() + MEMORY_WAIT_MS;
  for (;;) {
    const view = (await call("/api/v1/memory/?limit=200", {
      token,
    })) as unknown as View;
    if (done(view)) {
      return (await call(
        "/api/v1/memory/?limit=200",
        { token },
        step,
      )) as unknown as View;
    }
    if (Date.now() > deadline)
      throw new Error(`memory did not reach the expected state for ${step}`);
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
  }
}

const has = (view: View, pattern: RegExp) =>
  view.known_facts.some((item) => pattern.test(item.content));

async function main(): Promise<void> {
  const email = `demo-${Date.now()}@example.com`;
  const password = "Demo-Pass-2026!"; // pragma: allowlist secret

  // J1: register, sign in, chat Berlin then Paris; one current fact, both sentences in the record
  await call("/api/v1/memory/health", {}, "health");
  await call(
    "/api/v1/auth/register",
    { json: { email, password } },
    "auth-register",
  );
  const login = (await call(
    "/api/v1/auth/login",
    { form: { email, password, grant_type: "password" } },
    "auth-login",
  )) as { access_token: string };
  const user = login.access_token;
  const session = (await call(
    "/api/v1/auth/session",
    { method: "POST", token: user },
    "auth-session",
  )) as {
    token: { access_token: string };
  };
  const chat = session.token.access_token;
  await memoryWhen(user, () => true, "memory-empty");
  await call("/api/v1/chatbot/chat", {
    token: chat,
    json: { messages: [{ role: "user", content: "I live in Berlin" }] },
  });
  await memoryWhen(user, (view) => has(view, /Berlin/), "memory-after-berlin");
  const parisSent = new Date();
  await call("/api/v1/chatbot/chat", {
    token: chat,
    json: {
      messages: [{ role: "user", content: "I moved to Paris last week" }],
    },
  });
  const paris = await memoryWhen(
    user,
    (view) => has(view, /Paris/) && !has(view, /Berlin/),
    "memory-after-paris",
  );

  // J2: the Paris fact and where it came from
  const parisFact = paris.known_facts.find((item) =>
    /Paris/.test(item.content),
  );
  if (!parisFact) throw new Error("no Paris fact to open");
  const id = encodeURIComponent(parisFact.id);
  await call(`/api/v1/memory/${id}`, { token: user }, "item-paris");
  await call(
    `/api/v1/memory/${id}/provenance?depth=1`,
    { token: user },
    "provenance-paris",
  );

  // J3: what changed between just before the Paris message and now
  const start = new Date(parisSent.getTime() - 1_000).toISOString();
  await call(
    `/api/v1/memory/changes?start=${encodeURIComponent(start)}&end=${encodeURIComponent(new Date().toISOString())}`,
    { token: user },
    "changes-berlin-paris",
  );

  // J4: forget me
  await call(
    "/api/v1/memory/forget",
    { token: user, json: { confirm: "DELETE" } },
    "forget",
  );

  // J5: Layla confirms her held claim
  const layla = resetAndSeedLayla();
  const laylaLogin = (await call("/api/v1/auth/login", {
    form: {
      email: layla.email,
      password: layla.password,
      grant_type: "password",
    },
  })) as { access_token: string };
  const laylaToken = laylaLogin.access_token;
  const claimId = layla.claimPath.slice(layla.claimPath.lastIndexOf("/") + 1);
  await call(
    "/api/v1/memory/?limit=200",
    { token: laylaToken },
    "layla-memory",
  );
  await call(
    `/api/v1/memory/${claimId}`,
    { token: laylaToken },
    "layla-held-claim",
  );
  await call(
    `/api/v1/memory/${claimId}/adjudicate`,
    { token: laylaToken, json: { decision: "confirm" } },
    "layla-adjudicate",
  );
  await call(
    "/api/v1/memory/?limit=200",
    { token: laylaToken },
    "layla-memory-confirmed",
  );

  writeFileSync(
    join(STAGING, "manifest.json"),
    JSON.stringify(
      {
        source: "recorded",
        model_source:
          process.env.DEMO_MODEL_SOURCE === "local_stub"
            ? "local_stub"
            : "unspecified",
        note: `Recorded from the live stack by npm run record-fixtures.`,
        steps: manifest,
      },
      null,
      2,
    ) + "\n",
  );
  mkdirSync(OUT, { recursive: true });
  cpSync(STAGING, OUT, { recursive: true });
  console.log(
    `Recorded ${manifest.length} responses into src/mocks/fixtures/.`,
  );
  console.log(
    "Layla's claim is now confirmed: run tools/demo/reset.py and seed.py before a live demo.",
  );
}

try {
  await main();
} finally {
  rmSync(STAGING, { recursive: true, force: true });
}
