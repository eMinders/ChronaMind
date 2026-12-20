/** The mock state machine (WEB-13), driven through its handlers without a browser. */
import { getResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import type {
  ConstraintsView,
  ExportManifest,
  ExportPayload,
  MemoryView,
  OperationReceipt,
  TimelineView,
} from "@/api/types";
import { LAYLA_EMAIL, LAYLA_HELD_CLAIM_ID } from "./fixtures";
import { handlers, MOCK_STATE_KEY } from "./handlers";

// relative handler paths are matched against the page origin (jsdom's, here)
const BASE = location.origin;

async function call(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await getResponse(handlers, new Request(BASE + path, init));
  if (!response) throw new Error(`no mock handler for ${path}`);
  return response;
}

async function signIn(email: string): Promise<{ user: string; chat: string }> {
  const form = new URLSearchParams({
    email,
    password: "x",
    grant_type: "password",
  });
  const login = (await (
    await call("/api/v1/auth/login", { method: "POST", body: form })
  ).json()) as {
    access_token: string;
  };
  const user = login.access_token;
  const session = (await (
    await call("/api/v1/auth/session", {
      method: "POST",
      headers: { Authorization: `Bearer ${user}` },
    })
  ).json()) as { token: { access_token: string } };
  return { user, chat: session.token.access_token };
}

/** One frame of the mock's reply stream: a token delta, or the empty done-chunk. */
interface StreamChunk {
  content: string;
  done: boolean;
}

/**
 * Consume a streamed reply the way the app's `streamChat` does: accumulate
 * the deltas until the done-chunk and return the finished reply.
 */
async function streamReply(response: Response): Promise<string> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error("the mock did not stream a body");
  const decoder = new TextDecoder();
  let buffer = "";
  let full = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let separator: number;
    while ((separator = buffer.indexOf("\n\n")) !== -1) {
      const frame = buffer.slice(0, separator);
      buffer = buffer.slice(separator + 2);
      const data = frame
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice("data:".length).trimStart())
        .join("");
      if (!data) continue;
      const chunk = JSON.parse(data) as StreamChunk;
      if (chunk.done) {
        if (chunk.content) throw new Error(chunk.content);
        return full;
      }
      full += chunk.content;
    }
  }
  return full;
}

async function say(chat: string, content: string): Promise<void> {
  const response = await call("/api/v1/chatbot/chat/stream", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${chat}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ messages: [{ role: "user", content }] }),
  });
  await streamReply(response);
}

async function get<T>(user: string, path: string): Promise<T> {
  return (await (
    await call(path, { headers: { Authorization: `Bearer ${user}` } })
  ).json()) as T;
}

const facts = (view: MemoryView) =>
  view.known_facts.map((item) => item.content);

beforeEach(() => sessionStorage.removeItem(MOCK_STATE_KEY));

describe("mock mode state machine", () => {
  it("moves a new account from nothing to Berlin to Paris, and Time Travel sees each step", async () => {
    const { user, chat } = await signIn("demo@example.com");
    expect(facts(await get<MemoryView>(user, "/api/v1/memory/"))).toEqual([]);
    await say(chat, "I live in Berlin");
    const parisSent = new Date(Date.now() + 1);
    await new Promise((resolve) => setTimeout(resolve, 5));
    await say(chat, "I moved to Paris last week");

    expect(facts(await get<MemoryView>(user, "/api/v1/memory/"))).toEqual([
      "I moved to Paris last week",
    ]);
    const then = await get<TimelineView>(
      user,
      `/api/v1/memory/timeline?at=${encodeURIComponent(parisSent.toISOString())}`,
    );
    expect(then.beliefs.map((item) => item.content)).toEqual([
      "I live in Berlin",
    ]);
  });

  it("returns the whole mock session when streaming is disabled", async () => {
    const { chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    const response = await call("/api/v1/chatbot/chat", {
      method: "POST",
      headers: { Authorization: `Bearer ${chat}` },
      body: JSON.stringify({
        messages: [{ role: "user", content: "Where do I live?" }],
      }),
    });
    const history = await response.json();
    expect(history).toEqual(await get(chat, "/api/v1/chatbot/messages"));
    expect(history.messages).toHaveLength(4);
    expect(history.messages.at(-1)).toEqual({
      role: "assistant",
      content: expect.stringContaining("Berlin"),
    });
  });

  it("forgets the present and the past", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    const before = new Date().toISOString();
    await call("/api/v1/memory/forget", {
      method: "POST",
      headers: { Authorization: `Bearer ${user}` },
    });
    expect(facts(await get<MemoryView>(user, "/api/v1/memory/"))).toEqual([]);
    const then = await get<TimelineView>(
      user,
      `/api/v1/memory/timeline?at=${encodeURIComponent(before)}`,
    );
    expect(then.beliefs).toEqual([]);
  });

  it("keeps Layla's held claim out of every list until she confirms it", async () => {
    const { user } = await signIn(LAYLA_EMAIL);
    const listed = await get<MemoryView>(user, "/api/v1/memory/");
    expect(facts(listed)).not.toContain("I might switch to a vegetarian diet");
    const held = await get<{ lifecycle: string }>(
      user,
      `/api/v1/memory/${LAYLA_HELD_CLAIM_ID}`,
    );
    expect(held.lifecycle).toBe("contested");

    await call(`/api/v1/memory/${LAYLA_HELD_CLAIM_ID}/adjudicate`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${user}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ decision: "confirm" }),
    });
    expect(facts(await get<MemoryView>(user, "/api/v1/memory/"))).toContain(
      "I might switch to a vegetarian diet",
    );
  });

  it("refuses a second registration of the same email, like the app", async () => {
    const register = () =>
      call("/api/v1/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: "Demo@example.com", password: "x" }),
      });
    expect((await register()).status).toBe(200);
    expect((await register()).status).toBe(400);
  });

  it("refuses a request without a token, like the app", async () => {
    expect((await call("/api/v1/memory/")).status).toBe(401);
  });

  it("supports memory constraints and identifier-only export in the standalone mock", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    const headers = {
      Authorization: `Bearer ${user}`,
      "Content-Type": "application/json",
    };
    const constraintsPath = "/api/v1/memory/constraints";
    expect(await get<ConstraintsView>(user, constraintsPath)).toEqual({
      request_id: expect.any(String),
      constraints: [],
    });

    const item = (await get<MemoryView>(user, "/api/v1/memory/"))
      .known_facts[0];
    const dissent = await call(`/api/v1/memory/${item.id}/dissent`, {
      method: "POST",
      headers,
      body: JSON.stringify({ note: "Please do not re-derive this." }),
    });
    expect(dissent.status).toBe(200);
    expect(await dissent.json()).toMatchObject<Partial<OperationReceipt>>({
      id: item.id,
      effect: "dissented",
    });

    const active = await get<ConstraintsView>(user, constraintsPath);
    expect(active.constraints).toHaveLength(1);
    const constraint = active.constraints[0];
    expect(constraint).toMatchObject({
      constraint_id: `mock-constraint-${item.id}`,
      reason: "Please do not re-derive this.",
      lifted_at: null,
    });
    const lift = await call(
      `/api/v1/memory/constraints/${constraint.constraint_id}/lift`,
      {
        method: "POST",
        headers,
        body: JSON.stringify({ evidence_artifact_id: item.id }),
      },
    );
    expect(lift.status).toBe(200);
    expect(await lift.json()).toMatchObject<Partial<OperationReceipt>>({
      id: constraint.constraint_id,
      effect: "lifted",
    });
    expect(
      (await get<ConstraintsView>(user, constraintsPath)).constraints,
    ).toEqual([]);

    const redissent = await call(`/api/v1/memory/${item.id}/dissent`, {
      method: "POST",
      headers,
      body: JSON.stringify({ note: "Please keep this dissent active." }),
    });
    expect(redissent.status).toBe(200);
    const redissentedConstraints = await get<ConstraintsView>(
      user,
      constraintsPath,
    );
    expect(redissentedConstraints.constraints).toHaveLength(1);
    expect(redissentedConstraints.constraints[0]).toMatchObject({
      constraint_id: constraint.constraint_id,
      reason: "Please keep this dissent active.",
      lifted_at: null,
      lift_evidence_version_id: null,
    });

    const manifestResponse = await call("/api/v1/memory/export", {
      method: "POST",
      headers,
      body: JSON.stringify({}),
    });
    expect(manifestResponse.status).toBe(200);
    const manifest = (await manifestResponse.json()) as ExportManifest;
    expect(manifest.created).toBe(true);
    expect(manifest.artifact_count).toBeGreaterThan(0);
    const served = await get<ExportPayload>(
      user,
      `/api/v1/memory/export/${manifest.snapshot_id}`,
    );
    expect(served.snapshot_id).toBe(manifest.snapshot_id);
    expect(served.artifact_ids).toContain(item.id);
    expect(served.artifact_count).toBe(served.artifact_ids.length);

    const forget = await call("/api/v1/memory/forget", {
      method: "POST",
      headers,
    });
    expect(forget.status).toBe(200);
    const afterForget = await call(
      `/api/v1/memory/export/${manifest.snapshot_id}`,
      { headers },
    );
    expect(afterForget.status).toBe(404);
  });

  it("answers the demo question from what it believes, and the turn lands in the record", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    await say(chat, "I moved to Paris last week");
    const ask = await call("/api/v1/chatbot/chat/stream", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${chat}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        messages: [{ role: "user", content: "Where do I live?" }],
      }),
    });
    // Checkpoint A, step 5: the answer to "Where do I live?" names Paris.
    expect(await streamReply(ask)).toContain("Paris");

    const view = await get<MemoryView>(user, "/api/v1/memory/");
    const record = view.conversation.map((item) => item.content);
    expect(record).toContain("I live in Berlin");
    expect(record).toContain("I moved to Paris last week");
    expect(record).toContain("Where do I live?");
  });

  it("after forget, a new session's question is in the record and asserts nothing", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    await call("/api/v1/memory/forget", {
      method: "POST",
      headers: { Authorization: `Bearer ${user}` },
    });
    const fresh = await signIn("demo@example.com");
    await say(fresh.chat, "Where do I live?");

    const view = await get<MemoryView>(user, "/api/v1/memory/");
    expect(facts(view)).toEqual([]);
    expect(view.conversation.map((item) => item.content)).toContain(
      "Where do I live?",
    );
  });

  it("keeps Layla's seeded record and appends her new turns to it", async () => {
    const { user, chat } = await signIn(LAYLA_EMAIL);
    await say(chat, "Hello");
    const record = (
      await get<MemoryView>(user, "/api/v1/memory/")
    ).conversation.map((item) => item.content);
    expect(record).toContain("I live in Alexandria");
    expect(record).toContain("Hello");
  });

  it("answers Layla's question from her seeded memory, and a city message does not move it", async () => {
    const { user, chat } = await signIn(LAYLA_EMAIL);
    const ask = await call("/api/v1/chatbot/chat/stream", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${chat}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        messages: [{ role: "user", content: "Where do I live?" }],
      }),
    });
    expect(await streamReply(ask)).toContain("Cairo");

    await say(chat, "I moved to Paris last week");
    const view = await get<MemoryView>(user, "/api/v1/memory/");
    expect(facts(view)).toContain("I moved to Cairo");
    expect(facts(view)).not.toContain("I moved to Paris last week");
  });

  it("Time Travel shows the account's real turns up to the asked instant", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    const between = new Date(Date.now() + 1);
    await new Promise((resolve) => setTimeout(resolve, 5));
    await say(chat, "I moved to Paris last week");

    const then = await get<TimelineView>(
      user,
      `/api/v1/memory/timeline?at=${encodeURIComponent(between.toISOString())}`,
    );
    const record = then.conversation.map((item) => item.content);
    expect(record).toContain("I live in Berlin");
    // the mock's own acknowledgment of the Berlin turn, not the recorded fixture reply
    expect(record).toContain("Noted — you live in Berlin.");
    expect(record).not.toContain("I moved to Paris last week");

    const now = await get<TimelineView>(
      user,
      `/api/v1/memory/timeline?at=${encodeURIComponent(
        new Date().toISOString(),
      )}`,
    );
    expect(now.conversation.map((item) => item.content)).toContain(
      "I moved to Paris last week",
    );
  });

  it("keeps a turn's id stable when an earlier session gets another turn", async () => {
    const { user, chat: first } = await signIn("demo@example.com");
    await say(first, "I live in Berlin");
    const second = await signIn("demo@example.com");
    await say(second.chat, "Where do I live?");
    const before = await get<MemoryView>(user, "/api/v1/memory/");
    await say(first, "I moved to Paris last week");

    for (const item of before.conversation) {
      const again = await get<{ content: string }>(
        user,
        `/api/v1/memory/${item.id}`,
      );
      expect(again.content).toBe(item.content);
    }
  });

  it("shows a generated record's own source in its provenance", async () => {
    const { user, chat } = await signIn("demo@example.com");
    await say(chat, "I live in Berlin");
    const view = await get<MemoryView>(user, "/api/v1/memory/");
    const episode = view.conversation.find(
      (item) => item.content === "I live in Berlin",
    );
    expect(episode).toBeDefined();
    const provenance = await get<{
      edges: { source: { ref: string } }[];
    }>(user, `/api/v1/memory/${episode?.id}/provenance`);
    expect(provenance.edges[0]?.source.ref).toBe(episode?.sources[0].ref);

    // a fixture record keeps the recorded source
    const fact = view.known_facts[0];
    const factProvenance = await get<{
      edges: { source: { ref: string } }[];
    }>(user, `/api/v1/memory/${fact.id}/provenance`);
    expect(factProvenance.edges[0]?.source.ref).toBe(
      "app://session/demo-session",
    );
  });
});
