import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setTokenSource } from "./client";
import { ChatStreamError, streamChat } from "./chat";
import { json, sse, stubApi } from "@/test/apiStub";

const STREAM = "POST /api/v1/chatbot/chat/stream";

beforeEach(() => {
  setTokenSource((kind) => (kind === "session" ? "session-tok" : "user-tok"));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/**
 * A stream that sends `first` and then stays silent: the body never closes, so
 * only the idle timeout or a caller abort can end the read.
 */
function silentAfter(first: unknown) {
  return () =>
    new Response(
      new ReadableStream<Uint8Array>({
        async start(controller) {
          const encoder = new TextEncoder();
          controller.enqueue(
            encoder.encode(`data: ${JSON.stringify(first)}\n\n`),
          );
          await new Promise<never>(() => {});
        },
      }),
      { headers: { "Content-Type": "text/event-stream" } },
    );
}

describe("streamChat", () => {
  it("accumulates the streamed tokens and resolves with the full answer", async () => {
    const { calls } = stubApi({
      [STREAM]: sse([
        { content: "You're traveling to ", done: false },
        { content: "**Lebanon**.", done: false },
        { content: "", done: true },
      ]),
    });

    const seen: string[] = [];
    const full = await streamChat("where am I going?", {
      onToken: (soFar) => seen.push(soFar),
    });

    expect(full).toBe("You're traveling to **Lebanon**.");
    // Tokens arrive incrementally, and each callback carries the text so far.
    expect(seen).toEqual([
      "You're traveling to ",
      "You're traveling to **Lebanon**.",
    ]);
    const send = calls.find((c) => c.path === "/api/v1/chatbot/chat/stream");
    expect(send?.json).toEqual({
      messages: [{ role: "user", content: "where am I going?" }],
    });
    expect(send?.headers.Authorization).toBe("Bearer session-tok");
  });

  it("rejects with ChatStreamError when the stream ends on a non-empty done chunk", async () => {
    // The app's /chat/stream reports a failure once the stream has started by
    // sending the raw exception string as the final done-chunk
    // (apps/api/app/api/v1/chatbot.py). That raw text must not reach the UI.
    stubApi({
      [STREAM]: sse([
        { content: "partly answ", done: false },
        {
          content:
            "failed to get llm response after trying all models: llm call timed out",
          done: true,
        },
      ]),
    });

    await expect(streamChat("hi", { onToken: () => {} })).rejects.toThrow(
      ChatStreamError,
    );
    try {
      await streamChat("hi", { onToken: () => {} });
    } catch (error) {
      expect(error).toBeInstanceOf(ChatStreamError);
      expect((error as ChatStreamError).raw).toContain(
        "failed to get llm response",
      );
    }
  });

  it("rejects with an ApiError when the endpoint fails before the stream starts", async () => {
    stubApi({
      [STREAM]: json(500, { detail: "stream_chat_request_failed" }),
    });

    await expect(streamChat("hi", { onToken: () => {} })).rejects.toMatchObject(
      { name: "ApiError", status: 500 },
    );
  });

  it("gives up with a timeout when the stream goes silent", async () => {
    const { fetchMock } = stubApi({
      [STREAM]: silentAfter({ content: "first", done: false }),
    });

    const started = Date.now();
    await expect(
      streamChat("hi", { onToken: () => {}, idleTimeoutMs: 50 }),
    ).rejects.toMatchObject({ name: "ApiError", code: "timeout" });
    // The idle budget, not the silence, ended it.
    expect(Date.now() - started).toBeLessThan(500);
    expect(fetchMock).toHaveBeenCalled();
  });

  it("does not treat a caller abort as a failure", async () => {
    stubApi({ [STREAM]: silentAfter({ content: "x", done: false }) });

    const controller = new AbortController();
    const pending = streamChat("hi", {
      onToken: () => {},
      signal: controller.signal,
    });
    setTimeout(() => controller.abort(), 20);
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  });
});
