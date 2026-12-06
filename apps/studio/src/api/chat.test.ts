import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setTokenSource, setUnauthorizedHandler } from "./client";
import { ChatStreamError, streamChat } from "./chat";
import { json, sse, stubApi } from "@/test/apiStub";

const STREAM = "POST /api/v1/chatbot/chat/stream";

beforeEach(() => {
  setTokenSource((kind) => (kind === "session" ? "session-tok" : "user-tok"));
});

afterEach(() => {
  setUnauthorizedHandler(() => {});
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
  it.each(["headers", "error body"])(
    "bounds a stalled %s",
    async (phase) => {
      const fetchMock = vi.fn(() =>
        phase === "headers"
          ? new Promise<Response>(() => {})
          : Promise.resolve(
              new Response(new ReadableStream(), { status: 500 }),
            ),
      );
      vi.stubGlobal("fetch", fetchMock);
      await expect(
        streamChat("hi", { onToken: vi.fn(), idleTimeoutMs: 20 }),
      ).rejects.toMatchObject({ code: "timeout" });
    },
    500,
  );

  it.each([
    [401, false, 1],
    [422, true, 1],
    [422, false, 0],
  ] as const)(
    "applies auth expiration for %i, challenge %s",
    async (status, challenged, expected) => {
      const expire = vi.fn();
      setUnauthorizedHandler(expire);
      vi.stubGlobal(
        "fetch",
        vi.fn().mockResolvedValue(
          new Response(null, {
            status,
            headers: challenged ? { "WWW-Authenticate": "Bearer" } : {},
          }),
        ),
      );
      await expect(
        streamChat("hi", { onToken: vi.fn() }),
      ).rejects.toMatchObject({ status });
      expect(expire).toHaveBeenCalledTimes(expected);
    },
  );

  it("uses the terminal error code even with empty content", async () => {
    stubApi({
      [STREAM]: sse([{ content: "", done: true, error: "chat_stream_failed" }]),
    });
    await expect(streamChat("hi", { onToken: vi.fn() })).rejects.toMatchObject({
      raw: "chat_stream_failed",
    });
  });

  it("rejects EOF after a partial reply", async () => {
    stubApi({ [STREAM]: sse([{ content: "partial", done: false }]) });
    await expect(streamChat("hi", { onToken: vi.fn() })).rejects.toBeInstanceOf(
      ChatStreamError,
    );
  });

  it("reads CRLF frames split across chunks", async () => {
    const parts = [
      'data: {"content":"hi","done":false}\r\n\r',
      '\ndata: {"content":"","done":true}\r\n\r\n',
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          new ReadableStream({
            start(controller) {
              for (const part of parts)
                controller.enqueue(new TextEncoder().encode(part));
              controller.close();
            },
          }),
        ),
      ),
    );
    await expect(streamChat("hi", { onToken: vi.fn() })).resolves.toBe("hi");
  });

  it("skips the request when already cancelled", async () => {
    const { fetchMock } = stubApi({ [STREAM]: sse([]) });
    await expect(
      streamChat("hi", { onToken: vi.fn(), signal: AbortSignal.abort() }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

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
