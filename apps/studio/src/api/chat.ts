/**
 * Chat routes. They take the **session** token. The server keeps the history
 * (LangGraph checkpointer), so a send carries only the new message.
 *
 * By default Studio talks to `POST /chatbot/chat/stream`: server-sent events of the
 * **new reply only** (the model's tokens), so the answer arrives as it is
 * generated (issue #379) instead of after up to a minute of silence, and the
 * caller appends the reply to the history itself. The non-streaming
 * `POST /chatbot/chat` (which answers with the session's whole message list)
 * is used when streaming is explicitly disabled.
 */
import {
  ApiError,
  errorFrom,
  getToken,
  notifyIfUnauthorized,
  request,
} from "./client";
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

export function sendMessage(
  content: string,
  signal?: AbortSignal,
): Promise<ChatMessage[]> {
  return request<ChatResponse>("/api/v1/chatbot/chat", {
    method: "POST",
    signal,
    auth: "session",
    json: { messages: [{ role: "user", content }] },
    timeoutMs: 90_000, // Allow for the app's 60 s LLM budget.
  }).then((response) => response.messages);
}

/** A failed or incomplete reply. The UI displays a generic message. */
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

export async function streamChat(
  content: string,
  options: StreamChatOptions,
): Promise<string> {
  const { onToken, signal, idleTimeoutMs = STREAM_IDLE_TIMEOUT_MS } = options;
  const controller = new AbortController();
  const cancelled = () =>
    new DOMException("The operation was aborted", "AbortError");
  if (signal?.aborted) throw cancelled();
  const onCancel = () => controller.abort(cancelled());
  signal?.addEventListener("abort", onCancel, { once: true });
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  function armIdle() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(
      () => controller.abort(new ApiError(0, "timeout", null)),
      idleTimeoutMs,
    );
  }
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  const stopped = new Promise<never>((_, reject) =>
    controller.signal.addEventListener(
      "abort",
      () => {
        void reader?.cancel().catch(() => {});
        reject(controller.signal.reason);
      },
      { once: true },
    ),
  );
  try {
    armIdle();
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      "Content-Type": "application/json",
    };
    const token = getToken("session");
    if (token) headers.Authorization = `Bearer ${token}`;
    const response = await Promise.race([
      fetch("/api/v1/chatbot/chat/stream", {
        method: "POST",
        headers,
        body: JSON.stringify({ messages: [{ role: "user", content }] }),
        signal: controller.signal,
      }),
      stopped,
    ]);
    controller.signal.throwIfAborted();
    if (!response.ok) {
      notifyIfUnauthorized(response, "session");
      const payload = await Promise.race([
        response.json().catch(() => null),
        stopped,
      ]);
      controller.signal.throwIfAborted();
      throw errorFrom(response.status, payload);
    }
    reader = response.body?.getReader();
    if (!reader) throw new ApiError(0, "network", null);
    const decoder = new TextDecoder();
    let buffer = "";
    let full = "";
    armIdle();
    for (;;) {
      const read = await reader.read();
      controller.signal.throwIfAborted();
      if (read.done) throw new ChatStreamError("Incomplete reply");
      armIdle();
      buffer += decoder.decode(read.value, { stream: true });
      let separator: RegExpExecArray | null;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        const data = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (!data) continue;
        let chunk;
        try {
          chunk = JSON.parse(data);
        } catch {
          throw new ChatStreamError("Invalid reply frame");
        }
        if (chunk?.error) throw new ChatStreamError(String(chunk.error));
        if (
          typeof chunk?.content !== "string" ||
          typeof chunk.done !== "boolean"
        )
          throw new ChatStreamError("Invalid reply frame");
        if (chunk.done) {
          // Older API versions put an exception string in the terminal content.
          if (chunk.content) throw new ChatStreamError(chunk.content);
          return full;
        }
        full += chunk.content;
        onToken(full);
        controller.signal.throwIfAborted();
      }
    }
  } catch (error) {
    controller.signal.throwIfAborted();
    if (error instanceof ApiError || error instanceof ChatStreamError)
      throw error;
    throw new ApiError(0, "network", null);
  } finally {
    clearTimeout(idleTimer);
    signal?.removeEventListener("abort", onCancel);
    if (reader) {
      void reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
}
