/** The mock state machine (WEB-13), driven through its handlers without a browser. */
import { getResponse } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import type { MemoryView, TimelineView } from "@/api/types";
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

async function say(chat: string, content: string): Promise<void> {
  await call("/api/v1/chatbot/chat", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${chat}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ messages: [{ role: "user", content }] }),
  });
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
});
