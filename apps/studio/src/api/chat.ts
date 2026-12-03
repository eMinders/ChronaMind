/**
 * Chat routes. They take the **session** token. The server keeps the history
 * (LangGraph checkpointer), so a send carries only the new message.
 *
 * The Studio talks to `POST /chatbot/chat/stream`: server-sent events of the
 * **new reply only** (the model's tokens), so the answer arrives as it is
 * generated (issue #379) instead of after up to a minute of silence, and the
 * caller appends the reply to the history itself. The non-streaming
 * `POST /chatbot/chat` (which answers with the session's whole message list)
 * is no longer called from here.
 */
import { ApiError, errorFrom, getToken, request } from "./client";
import type { ChatMessage, ChatResponse } from "./types";

/**
 * How long the stream may stay silent before we give up. The app's own LLM
 * budget is 60 s, but a healthy stream emits tokens continuously, so 30 s of
 * nothing means the connection is wedged (the hang streaming exists to fix).
 */
export const STREAM_IDLE_TIMEOUT_MS = 30_000;

export function getHistory(signal?: AbortSignal): Promise<ChatMessage[]> {
  return request<ChatResponse>("/api/v1/chatbot/messages", {
    auth: "session",
    signal,
  }).then((response) => response.messages);
}

/**
 * One server-sent event from `/chat/stream`: a token delta (`done: false`), or
 * the end of the reply. A clean end carries an empty `content`; a failure that
 * happens after the stream has started is signalled by the raw exception string
 * in that final `content` — there is no error marker (issue #380).
 */
interface StreamChunk {
  content: string;
  done: boolean;
}

/**
 * Thrown when `/chat/stream` has started and then fails: the server ends the
 * stream with the raw exception as the final done-chunk. `raw` is that server
 * text, kept for the logs — the UI shows a plain sentence instead.
 */
export class ChatStreamError extends Error {
  readonly raw: string;
  constructor(raw: string) {
    super(raw);
    this.name = "ChatStreamError";
    this.raw = raw;
  }
}

export interface StreamChatOptions {
  /** Called after each token with the reply text so far. */
  onToken: (soFar: string) => void;
  /** The caller's cancel (e.g. an unmount); distinct from the idle timeout. */
  signal?: AbortSignal;
  /** Give up after this much silence. Defaults to STREAM_IDLE_TIMEOUT_MS. */
  idleTimeoutMs?: number;
}

export function streamChat(
  content: string,
  options: StreamChatOptions,
): Promise<string> {
  const { onToken, signal, idleTimeoutMs = STREAM_IDLE_TIMEOUT_MS } = options;

  const headers: Record<string, string> = {
    Accept: "text/event-stream",
    "Content-Type": "application/json",
  };
  const bearer = getToken("session");
  if (bearer) {
    headers.Authorization = `Bearer ${bearer}`;
  }

  // The fetch is torn down through its own controller (real connection). But
  // the decision to stop is made by cancelling the *body reader* directly: a
  // pending read then settles on its own (it never hangs), and the flags below
  // tell an idle timeout apart from a caller cancel — no reliance on how a
  // particular platform surfaces an aborted read.
  const controller = new AbortController();
  let readerRef: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  let idleFired = false;
  let callerAborted = false;
  const onCallerAbort = () => {
    callerAborted = true;
    controller.abort();
    void readerRef?.cancel().catch(() => {});
  };
  signal?.addEventListener("abort", onCallerAbort, { once: true });
  const armIdle = () => {
    if (idleTimer !== undefined) clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {
      idleFired = true;
      controller.abort();
      void readerRef?.cancel().catch(() => {});
    }, idleTimeoutMs);
  };
  const cleanup = () => {
    if (idleTimer !== undefined) clearTimeout(idleTimer);
    signal?.removeEventListener("abort", onCallerAbort);
  };

  return (async () => {
    let response: Response;
    try {
      response = await fetch("/api/v1/chatbot/chat/stream", {
        method: "POST",
        headers,
        body: JSON.stringify({ messages: [{ role: "user", content }] }),
        signal: controller.signal,
      });
    } catch (error) {
      cleanup();
      // A caller cancel before the response arrives is not a failure to report.
      if (signal?.aborted || callerAborted) throw error;
      throw new ApiError(0, "network", null);
    }
    if (signal?.aborted || callerAborted) {
      cleanup();
      throw new DOMException("The operation was aborted", "AbortError");
    }

    // A failure before the stream starts (auth, rate limit, a 500 in the outer
    // handler) is an ordinary HTTP error, not a mid-stream one.
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      cleanup();
      throw errorFrom(response.status, payload);
    }

    const reader = response.body?.getReader();
    if (!reader) {
      cleanup();
      throw new ApiError(0, "network", null);
    }
    readerRef = reader;

    const decoder = new TextDecoder();
    let buffer = "";
    let full = "";
    try {
      armIdle(); // budget for the first token too
      for (;;) {
        let read: ReadableStreamReadResult<Uint8Array>;
        try {
          read = await reader.read();
        } catch (error) {
          // A read rejects only while we are cancelling it (idle/cancel) or on
          // a real mid-stream network failure.
          if (idleFired) throw new ApiError(0, "timeout", null);
          if (callerAborted || signal?.aborted) throw error;
          throw new ApiError(0, "network", null);
        }
        // A cancelled read settles as done; the flags say why before a done is
        // mistaken for a clean end of the reply.
        if (idleFired) throw new ApiError(0, "timeout", null);
        if (callerAborted || signal?.aborted) {
          throw new DOMException("The operation was aborted", "AbortError");
        }
        if (read.done) break;
        armIdle(); // data arrived, the silence budget restarts
        buffer += decoder.decode(read.value, { stream: true });

        // A frame is a `data:` line followed by a blank line; the JSON escapes
        // any newlines in a token, so a frame never spans one.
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
            if (chunk.content) throw new ChatStreamError(chunk.content);
            return full; // a clean end of the reply
          }
          full += chunk.content;
          onToken(full);
        }
      }
      return full; // the stream closed without an explicit end
    } finally {
      cleanup();
    }
  })();
}
