/**
 * Mock mode (`VITE_DEMO_MODE=mock`, WEB-13): the fixture responses of journeys J1–J5, replayed as a small state
 * machine so the demo runs with no backend and no LLM. It is the on-stage fallback and the backend-free target of the
 * CI end-to-end run; the badge shows the fixture source on every page while it is active.
 *
 * **State machine.** Each account is one of two personas:
 *
 * - a new account (J1–J4): `empty` → `berlin` (a message mentioning Berlin) → `paris` (one mentioning Paris), and
 *   Forget returns it to `empty`, past included;
 * - Layla (`layla.demo@example.com`, J5): her seeded memory with one held claim, readable by id until she confirms it
 *   (then it is a known fact) or denies it (then it is gone).
 *
 * Every transition is timestamped, so Time Travel (`/timeline`, `/changes`) answers from what was believed at the asked
 * instant, exactly as the engine does: at the Paris message's marker (its send time) the account still lived in Berlin.
 *
 * **Chat.** The scripted demo messages get scripted replies ("Where do I live?" answers from the step in force after the
 * move, so it names Paris once the Paris message has landed; on Layla's account it answers from her seeded memory, and
 * a city message there does not acknowledge a move that did not happen); anything else gets the `MOCK_REPLY` fallback.
 * `/chatbot/chat/stream` streams the new reply word by word. `/chatbot/chat` returns the session's complete history.
 * Every message is recorded as an episode with the instant it landed, like the engine's `ingest_episode`: an account's
 * conversation record is its actual turns (Layla's seeded record is extended, not replaced), and Time Travel filters it
 * by the asked instant.
 *
 * **State lives in `sessionStorage`**, like the real session (`chronamind.auth`): the handlers run in the page, and a
 * navigation reloads the page, so module state alone would forget the conversation between two journeys.
 *
 * Any email and password sign in. Nothing here is sent anywhere: the service worker answers every `/api` call.
 */
import { http, HttpResponse, type JsonBodyType } from "msw";
import type {
  ChatMessage,
  ConstraintOut,
  ExportPayload,
  MemoryItem,
  MemoryView,
} from "@/api/types";
import { fixtures, LAYLA_EMAIL, LAYLA_HELD_CLAIM_ID } from "./fixtures";

type Step =
  "empty" | "berlin" | "paris" | "layla" | "layla-confirmed" | "layla-denied";

/** A chat message plus the instant (ms) it landed; Time Travel filters turns by it. Never sent to the app. */
interface StoredTurn extends ChatMessage {
  at: number;
}

interface Account {
  /** The memory step in force, with the instant (ms) each step began; the first entry is the account's creation. */
  steps: { at: number; step: Step }[];
  /** Chat history per chat session token. */
  sessions: Record<string, StoredTurn[]>;
  /** Dissent/export state for the memory inspector demo routes. */
  constraints: ConstraintOut[];
  exports: Record<string, ExportPayload>;
}

interface MockState {
  accounts: Record<string, Account>;
  sessionCount: number;
}

export const MOCK_STATE_KEY = "chronamind.mock.state";
export const MOCK_REPLY = "Demo reply.";

/**
 * The scripted demo messages get a plausible answer; anything else gets the
 * fallback. The question is answered from the step in force *after* the move,
 * so "Where do I live?" names Paris once the Paris message has landed. On
 * Layla's account it answers from her seeded memory, and a city message does
 * not acknowledge a move the state machine did not make.
 */
function replyFor(text: string, before: Step, after: Step): string {
  if (/where.*(live|reside)/i.test(text)) {
    if (after === "paris")
      return "You told me you moved to Paris last week — so you live in Paris.";
    if (after === "berlin") return "You told me you live in Berlin.";
    if (after.startsWith("layla")) return "You told me you moved to Cairo.";
    return "I don't know where you live yet.";
  }
  if (/Paris|باريس/i.test(text) && before !== after && after === "paris")
    return "Got it — you now live in Paris.";
  if (/Berlin|برلين/i.test(text) && before === "empty" && after === "berlin")
    return "Noted — you live in Berlin.";
  return MOCK_REPLY;
}
const USER_TOKEN = "mock-user:";
const SESSION_TOKEN = "mock-session:";

function load(): MockState {
  try {
    const raw = sessionStorage.getItem(MOCK_STATE_KEY);
    if (raw) return JSON.parse(raw) as MockState;
  } catch {
    // unreadable state starts fresh
  }
  return { accounts: {}, sessionCount: 0 };
}

function save(state: MockState): void {
  try {
    sessionStorage.setItem(MOCK_STATE_KEY, JSON.stringify(state));
  } catch {
    // storage blocked: the mock still answers, it only forgets on reload
  }
}

function account(state: MockState, email: string): Account {
  const key = email.toLowerCase();
  state.accounts[key] ??= {
    steps: [{ at: 0, step: key === LAYLA_EMAIL ? "layla" : "empty" }],
    sessions: {},
    constraints: [],
    exports: {},
  };
  const acc = state.accounts[key];
  // Older sessionStorage snapshots are still usable after a hot reload.
  acc.constraints ??= [];
  acc.exports ??= {};
  return acc;
}

function stepAt(acc: Account, at: number): Step {
  let current = acc.steps[0].step;
  for (const entry of acc.steps) {
    if (entry.at <= at) current = entry.step;
  }
  return current;
}

function moveTo(acc: Account, step: Step): void {
  if (acc.steps[acc.steps.length - 1].step !== step) {
    acc.steps.push({ at: Date.now(), step });
  }
}

const VIEWS: Record<Step, MemoryView> = {
  empty: fixtures.memoryEmpty,
  berlin: fixtures.memoryAfterBerlin,
  paris: fixtures.memoryAfterParis,
  layla: fixtures.laylaMemory,
  "layla-confirmed": fixtures.laylaMemoryConfirmed,
  "layla-denied": fixtures.laylaMemory,
};

const SECTIONS = [
  "known_facts",
  "hypotheses",
  "procedures",
  "conflicts",
  "conversation",
] as const;

function itemsOf(view: MemoryView): MemoryItem[] {
  return SECTIONS.flatMap((section) => view[section]);
}

/** An item readable by id in this step: everything listed, plus Layla's held claim while it is held. */
function findItem(
  step: Step,
  id: string,
  acc?: Account,
): MemoryItem | undefined {
  if (step === "layla" && id === LAYLA_HELD_CLAIM_ID) {
    return fixtures.laylaHeldClaim;
  }
  const listed = itemsOf(VIEWS[step]).find((item) => item.id === id);
  if (listed) return listed;
  return acc
    ? conversationOf(acc, step).find((item) => item.id === id)
    : undefined;
}

/** One episode per recorded turn, like the engine's `ingest_episode` (every message, user or assistant). */
function episodeItem(id: string, content: string): MemoryItem {
  return {
    id,
    kind: "episode",
    lifecycle: "observed",
    channel: "facts",
    content,
    verification: "none",
    label: null,
    support_summary: "",
    bound: null,
    conflict_sides: [],
    sources: [
      {
        readable: true,
        source_type: "external",
        derivation_type: "primary",
        ref: "app://session/mock",
      },
    ],
  };
}

/**
 * Every recorded turn of the account, oldest session first. The id is
 * (session order, position in session), so a turn keeps its id no matter what
 * later happens in another session.
 */
function turnsOf(acc: Account): { at: number; id: string; content: string }[] {
  return Object.entries(acc.sessions).flatMap(([, history], sessionOrder) =>
    history.map((turn, index) => ({
      at: turn.at,
      id: `mock-episode-${sessionOrder + 1}-${index + 1}`,
      content: turn.content,
    })),
  );
}

/**
 * The conversation record as it stood at `at`. The engine records every message
 * of a session as an episode, so an account with chat history shows its actual
 * turns — a question like "Where do I live?" is in the record, never under
 * Known facts. Layla's seeded record comes first and is extended, not replaced,
 * by her turns; an account with no turns shows only its (empty) fixture record.
 */
function conversationOf(
  acc: Account,
  step: Step,
  at = Date.now(),
): MemoryItem[] {
  const seeded = step.startsWith("layla") ? VIEWS[step].conversation : [];
  const turns = turnsOf(acc).filter((turn) => turn.at <= at);
  if (turns.length === 0) return seeded;
  return [
    ...seeded,
    ...turns.map((turn) => episodeItem(turn.id, turn.content)),
  ];
}

function bearer(request: Request, prefix: string): string | null {
  const header = request.headers.get("Authorization") ?? "";
  const token = header.replace(/^Bearer\s+/i, "");
  return token.startsWith(prefix) ? token : null;
}

function emailOf(token: string, prefix: string): string {
  const rest = token.slice(prefix.length);
  return decodeURIComponent(
    prefix === SESSION_TOKEN ? rest.slice(rest.indexOf(":") + 1) : rest,
  );
}

function json(body: JsonBodyType, status = 200) {
  return HttpResponse.json(body, { status });
}

function unauthorized() {
  return json(
    { detail: { code: "invalid_token", detail: "Session expired" } },
    401,
  );
}

function notFound() {
  return json({ detail: { code: "not_found" } }, 404);
}

/**
 * The reply as server-sent events, the same frames the app's `streamChat`
 * reads from the real route: word-sized `data:` chunks while the reply is
 * "generated", then the empty done-chunk. The small gap between chunks is what
 * makes the mock demo show the reply growing instead of appearing at once.
 */
function sseReply(text: string): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    async start(controller) {
      for (const chunk of text.match(/\S+\s*/g) ?? []) {
        controller.enqueue(
          encoder.encode(
            `data: ${JSON.stringify({ content: chunk, done: false })}\n\n`,
          ),
        );
        await new Promise((resolve) => setTimeout(resolve, 40));
      }
      controller.enqueue(
        encoder.encode(
          `data: ${JSON.stringify({ content: "", done: true })}\n\n`,
        ),
      );
      controller.close();
    },
  });
  return new HttpResponse(stream, {
    headers: { "Content-Type": "text/event-stream" },
  });
}

/** The signed-in account (user token), or `null` for a missing or foreign token. */
function signedIn(request: Request): { state: MockState; acc: Account } | null {
  const token = bearer(request, USER_TOKEN);
  if (!token) return null;
  const state = load();
  return { state, acc: account(state, emailOf(token, USER_TOKEN)) };
}

function token(accessToken: string) {
  return { ...fixtures.authLogin, access_token: accessToken };
}

function changesBetween(acc: Account, start: number, end: number) {
  const before = stepAt(acc, start);
  const after = stepAt(acc, end);
  const moved = before !== "paris" && after === "paris";
  return {
    ...fixtures.changesBerlinParis,
    start: new Date(start).toISOString(),
    end: new Date(end).toISOString(),
    changes: moved ? fixtures.changesBerlinParis.changes : [],
  };
}

function chatHistory(turns: StoredTurn[]) {
  return json({
    messages: turns.map(({ role, content }) => ({ role, content })),
  });
}

async function answerChat(request: Request, streaming: boolean) {
  const session = bearer(request, SESSION_TOKEN);
  if (!session) return unauthorized();
  const { messages } = (await request.json()) as { messages: ChatMessage[] };
  const text = messages.at(-1)?.content ?? "";
  const state = load();
  const acc = account(state, emailOf(session, SESSION_TOKEN));
  const before = stepAt(acc, Date.now());
  if (before === "empty" && /Berlin|برلين/i.test(text)) moveTo(acc, "berlin");
  if (
    (before === "empty" || before === "berlin") &&
    /Paris|باريس/i.test(text)
  ) {
    moveTo(acc, "paris");
  }
  const now = Date.now();
  // Both turns are recorded when the request lands, before the first token
  // streams out, exactly like the engine's episode write after a reply.
  const reply = replyFor(text, before, stepAt(acc, now));
  acc.sessions[session] = [
    ...(acc.sessions[session] ?? []),
    { role: "user", content: text, at: now },
    { role: "assistant", content: reply, at: now },
  ] satisfies StoredTurn[];
  save(state);
  return streaming ? sseReply(reply) : chatHistory(acc.sessions[session]);
}

const MEMORY = "/api/v1/memory";

export const handlers = [
  http.get("/health", () => json({ status: "up" })),
  http.get(`${MEMORY}/health`, () => json(fixtures.health)),

  http.post("/api/v1/auth/register", async ({ request }) => {
    const { email } = (await request.json()) as { email: string };
    const state = load();
    if (email.toLowerCase() in state.accounts) {
      // the app's answer for a taken email (apps/api/app/api/v1/auth.py)
      return json({ detail: "Email already registered" }, 400);
    }
    account(state, email);
    save(state);
    return json({
      ...fixtures.authRegister,
      email,
      token: token(USER_TOKEN + encodeURIComponent(email)),
    });
  }),

  http.post("/api/v1/auth/login", async ({ request }) => {
    const email = String((await request.formData()).get("email") ?? "");
    const state = load();
    account(state, email);
    save(state);
    return json(token(USER_TOKEN + encodeURIComponent(email)));
  }),

  http.post("/api/v1/auth/session", ({ request }) => {
    const user = bearer(request, USER_TOKEN);
    if (!user) return unauthorized();
    const state = load();
    const email = emailOf(user, USER_TOKEN);
    state.sessionCount += 1;
    const session = `${SESSION_TOKEN}${state.sessionCount}:${encodeURIComponent(email)}`;
    account(state, email).sessions[session] = [];
    save(state);
    return json({
      ...fixtures.authSession,
      session_id: `demo-session-${state.sessionCount}`,
      token: token(session),
    });
  }),

  http.get("/api/v1/chatbot/messages", ({ request }) => {
    const session = bearer(request, SESSION_TOKEN);
    if (!session) return unauthorized();
    const acc = account(load(), emailOf(session, SESSION_TOKEN));
    // the send time is mock-internal; the API message is role and content only
    return chatHistory(acc.sessions[session] ?? []);
  }),

  http.post("/api/v1/chatbot/chat", ({ request }) =>
    answerChat(request, false),
  ),
  http.post("/api/v1/chatbot/chat/stream", ({ request }) =>
    answerChat(request, true),
  ),

  http.get(`${MEMORY}/`, ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const step = stepAt(user.acc, Date.now());
    const view = VIEWS[step];
    return json({ ...view, conversation: conversationOf(user.acc, step) });
  }),

  http.post(`${MEMORY}/search`, async ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const { text } = (await request.json()) as { text: string };
    const needle = text.toLowerCase();
    const step = stepAt(user.acc, Date.now());
    const view = VIEWS[step];
    const match = (items: MemoryItem[]) =>
      items.filter((item) => item.content.toLowerCase().includes(needle));
    return json({
      ...view,
      known_facts: match(view.known_facts),
      hypotheses: match(view.hypotheses),
      procedures: match(view.procedures),
      conflicts: match(view.conflicts),
      conversation: match(conversationOf(user.acc, step)),
    });
  }),

  http.get(`${MEMORY}/timeline`, ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const at = new URL(request.url).searchParams.get("at") ?? "";
    const instant = Date.parse(at);
    const step = stepAt(user.acc, instant);
    const view = VIEWS[step];
    return json({
      request_id: view.request_id,
      at,
      beliefs: [...view.known_facts, ...view.hypotheses, ...view.conflicts],
      conversation: conversationOf(user.acc, step, instant),
    });
  }),

  http.get(`${MEMORY}/changes`, ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const params = new URL(request.url).searchParams;
    return json(
      changesBetween(
        user.acc,
        Date.parse(params.get("start") ?? ""),
        Date.parse(params.get("end") ?? ""),
      ),
    );
  }),

  http.post(`${MEMORY}/forget`, ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    // an erasure removes the past too: Time Travel to before it finds nothing
    user.acc.steps = [{ at: 0, step: "empty" }];
    user.acc.sessions = {};
    user.acc.constraints = [];
    user.acc.exports = {};
    save(user.state);
    return json(fixtures.forget);
  }),

  http.get(`${MEMORY}/constraints`, ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const includeLifted =
      new URL(request.url).searchParams.get("include_lifted") === "true";
    const constraints = includeLifted
      ? user.acc.constraints
      : user.acc.constraints.filter(
          (constraint) => constraint.lifted_at === null,
        );
    return json({ request_id: fixtures.memoryEmpty.request_id, constraints });
  }),

  http.post(`${MEMORY}/:id/dissent`, async ({ request, params }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const id = String(params.id);
    const item = findItem(stepAt(user.acc, Date.now()), id, user.acc);
    if (!item) return notFound();
    const body = (await request.json().catch(() => ({}))) as { note?: string };
    const constraintId = `mock-constraint-${id}`;
    const existing = user.acc.constraints.find(
      (constraint) => constraint.constraint_id === constraintId,
    );
    const dissentedAt = new Date().toISOString();
    if (!existing) {
      user.acc.constraints.push({
        constraint_id: constraintId,
        scope_path: "/u/mock/",
        predicate_key: `mock:${id}`,
        method_family: "abstraction",
        dissented_at: dissentedAt,
        lifted_at: null,
        lift_evidence_version_id: null,
        reason: body.note?.trim() || "Demo dissent",
      });
      save(user.state);
    } else if (existing.lifted_at !== null) {
      existing.dissented_at = dissentedAt;
      existing.lifted_at = null;
      existing.lift_evidence_version_id = null;
      existing.reason = body.note?.trim() || existing.reason;
      save(user.state);
    }
    return json({
      request_id: fixtures.memoryEmpty.request_id,
      id,
      effect: "dissented",
      recorded_at: new Date().toISOString(),
      deleted_versions: null,
      deletion_epoch: null,
      dependents: null,
    });
  }),

  http.post(
    `${MEMORY}/constraints/:constraint_id/lift`,
    async ({ request, params }) => {
      const user = signedIn(request);
      if (!user) return unauthorized();
      const constraint = user.acc.constraints.find(
        (entry) => entry.constraint_id === String(params.constraint_id),
      );
      if (!constraint || constraint.lifted_at !== null) {
        return json({ detail: { code: "not_found" } }, 404);
      }
      const body = (await request.json()) as { evidence_artifact_id: string };
      constraint.lifted_at = new Date().toISOString();
      constraint.lift_evidence_version_id = body.evidence_artifact_id;
      save(user.state);
      return json({
        request_id: fixtures.memoryEmpty.request_id,
        id: constraint.constraint_id,
        effect: "lifted",
        recorded_at: constraint.lifted_at,
        deleted_versions: null,
        deletion_epoch: null,
        dependents: null,
      });
    },
  ),

  http.post(`${MEMORY}/export`, async ({ request }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const snapshotId = `mock-snapshot-${Date.now()}`;
    const step = stepAt(user.acc, Date.now());
    const view = VIEWS[step];
    const artifactIds = [
      ...new Set([
        ...itemsOf(view).map((item) => item.id),
        ...conversationOf(user.acc, step).map((item) => item.id),
      ]),
    ];
    const payload: ExportPayload = {
      request_id: fixtures.memoryEmpty.request_id,
      snapshot_id: snapshotId,
      captured_at: new Date().toISOString(),
      captured_epoch: 1,
      manifest_digest: `mock-digest-${snapshotId}`,
      scope_paths: ["/u/mock/"],
      artifact_count: artifactIds.length,
      artifact_ids: artifactIds,
    };
    user.acc.exports[snapshotId] = payload;
    save(user.state);
    return json({
      request_id: payload.request_id,
      snapshot_id: payload.snapshot_id,
      captured_at: payload.captured_at,
      captured_epoch: payload.captured_epoch,
      manifest_digest: payload.manifest_digest,
      scope_paths: payload.scope_paths,
      artifact_count: payload.artifact_count,
      created: true,
    });
  }),

  http.get(`${MEMORY}/export/:snapshot_id`, ({ request, params }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const payload = user.acc.exports[String(params.snapshot_id)];
    return payload ? json(payload) : notFound();
  }),

  http.get(`${MEMORY}/:id/provenance`, ({ request, params }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const id = String(params.id);
    const item = findItem(stepAt(user.acc, Date.now()), id, user.acc);
    if (!item) return notFound();
    // one edge from the record's own source, so the drawer never shows a
    // source the record did not declare
    return json({
      request_id: fixtures.provenanceParis.request_id,
      id,
      depth: 1,
      depth_limited: false,
      edges: item.sources.slice(0, 1).map((source) => ({ depth: 1, source })),
    });
  }),

  http.post(`${MEMORY}/:id/adjudicate`, async ({ request, params }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const { decision } = (await request.json()) as { decision: string };
    if (
      params.id !== LAYLA_HELD_CLAIM_ID ||
      stepAt(user.acc, Date.now()) !== "layla"
    ) {
      return json({ detail: { code: "precondition_failed" } }, 409);
    }
    moveTo(
      user.acc,
      decision === "confirm" ? "layla-confirmed" : "layla-denied",
    );
    save(user.state);
    return json({
      ...fixtures.laylaAdjudicate,
      effect: decision === "confirm" ? "asserted" : "retired",
    });
  }),

  http.get(`${MEMORY}/:id`, ({ request, params }) => {
    const user = signedIn(request);
    if (!user) return unauthorized();
    const item = findItem(
      stepAt(user.acc, Date.now()),
      String(params.id),
      user.acc,
    );
    if (!item) return notFound();
    return json({ ...item, request_id: fixtures.itemParis.request_id });
  }),
];
