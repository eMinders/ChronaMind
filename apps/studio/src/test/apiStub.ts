import { vi } from "vitest";

/** One request the stub received, with its body already decoded. */
export interface StubCall {
  method: string;
  path: string;
  headers: Record<string, string>;
  json?: unknown;
  form?: Record<string, string>;
}

type Answer =
  | {
      status: number;
      body: unknown;
      sse?: { events: unknown[]; perEventMs: number };
    }
  | (() => never);
type Routes = Record<string, Answer | ((call: StubCall) => Answer)>;

export function json(status: number, body: unknown): Answer {
  return { status, body };
}

/**
 * A scripted server-sent-events response: each entry is one `data:` payload
 * (the JSON the app will decode), emitted as its own chunk `perEventMs` apart
 * so the incremental path is exercised, not one lump.
 */
export function sse(events: unknown[], perEventMs = 5): Answer {
  return { status: 200, body: null, sse: { events, perEventMs } };
}

function sseStream(
  events: unknown[],
  perEventMs: number,
): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    async start(controller) {
      for (const event of events) {
        controller.enqueue(
          encoder.encode(`data: ${JSON.stringify(event)}\n\n`),
        );
        await new Promise((resolve) => setTimeout(resolve, perEventMs));
      }
      controller.close();
    },
  });
}

/**
 * Replaces `fetch` with a scripted server keyed by `"METHOD /path"` (the query
 * string is ignored). Unknown routes answer 404 so a missing script is loud.
 */
export function stubApi(routes: Routes) {
  const calls: StubCall[] = [];
  const fetchMock = vi.fn(async (path: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const headers = (init.headers ?? {}) as Record<string, string>;
    const call: StubCall = { method, path, headers };
    if (typeof init.body === "string") {
      call.json = JSON.parse(init.body);
    } else if (init.body instanceof URLSearchParams) {
      call.form = Object.fromEntries(init.body.entries());
    }
    calls.push(call);
    const route = routes[`${method} ${path.split("?")[0]}`];
    const answer = typeof route === "function" ? route(call) : route;
    if (answer === undefined) {
      return new Response(JSON.stringify({ detail: "not scripted" }), {
        status: 404,
      });
    }
    // A route may return a fully-formed Response (e.g. a live stream whose
    // body the test controls): pass it through untouched, not re-JSON-wrapped.
    if (answer instanceof Response) {
      return answer;
    }
    if (typeof answer === "function") {
      return answer();
    }
    if (answer.sse) {
      return new Response(sseStream(answer.sse.events, answer.sse.perEventMs), {
        status: answer.status,
        headers: { "Content-Type": "text/event-stream" },
      });
    }
    return new Response(JSON.stringify(answer.body), {
      status: answer.status,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}
