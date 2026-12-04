import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  ChatStreamError,
  getHistory,
  sendMessage,
  streamChat,
} from "@/api/chat";
import { ApiError } from "@/api/client";
import {
  CHAT_REPLY_FAILED_MESSAGE,
  isGatewayOutage,
  messageFor,
} from "@/api/errors";
import type { ChatMessage } from "@/api/types";
import { useAuth, type AuthSession } from "@/auth/context";
import { ErrorBanner } from "@/components/ErrorBanner";
import { SlowNotice } from "@/components/SlowNotice";
import { Composer } from "@/features/chat/Composer";
import { MemoryPanel } from "@/features/chat/MemoryPanel";
import { MessageList } from "@/features/chat/MessageList";
import { recordMarker } from "@/features/chat/turnMarkers";

/** A reply slower than this shows a notice: the model can take up to a minute. */
const SLOW_REPLY_MS = 10_000;

export function Chat() {
  const { auth } = useAuth();
  // RequireAuth keeps signed-out visitors away; this only satisfies the types.
  return auth ? <ChatScreen key={auth.sessionId} session={auth} /> : null;
}

function ChatScreen({ session }: { session: AuthSession }) {
  const queryClient = useQueryClient();
  const historyKey = ["chat", session.sessionId];

  const history = useQuery({
    queryKey: historyKey,
    queryFn: ({ signal }) => getHistory(signal),
  });

  const [draft, setDraft] = useState("");
  const [replyCount, setReplyCount] = useState(0);
  const [slow, setSlow] = useState(false);
  // The streamed reply so far; null until the first token arrives.
  const [streamText, setStreamText] = useState<string | null>(null);

  const activeSend = useRef<AbortController | null>(null);
  useEffect(() => () => activeSend.current?.abort(), []);

  const send = useMutation({
    onMutate: () => ({
      historyAtSend: queryClient.getQueryData<ChatMessage[]>(historyKey),
    }),
    mutationFn: (text: string): Promise<string | ChatMessage[]> => {
      const controller = new AbortController();
      activeSend.current = controller;
      if (import.meta.env.VITE_CHAT_STREAMING === "false") {
        return sendMessage(text, controller.signal);
      }
      return streamChat(text, {
        onToken: setStreamText,
        signal: controller.signal,
      });
    },
    onSettled: () => {
      activeSend.current = null;
    },
    onSuccess: async (reply, text, context) => {
      if (Array.isArray(reply)) {
        await queryClient.cancelQueries({ queryKey: historyKey, exact: true });
        queryClient.setQueryData(historyKey, reply);
      } else if (
        context.historyAtSend === undefined ||
        queryClient.getQueryData(historyKey) !== context.historyAtSend ||
        queryClient.isFetching({ queryKey: historyKey, exact: true })
      ) {
        // An earlier fetch may have started before the server saved this turn.
        await queryClient.cancelQueries({ queryKey: historyKey, exact: true });
        await history.refetch();
      } else {
        queryClient.setQueryData<ChatMessage[]>(
          historyKey,
          (previous) =>
            previous && [
              ...previous,
              { role: "user", content: text },
              { role: "assistant", content: reply },
            ],
        );
      }
      setStreamText(null);
      setDraft("");
      setReplyCount((count) => count + 1);
    },
    onError: () => {
      setStreamText(null);
    },
  });

  useEffect(() => {
    if (!send.isPending) {
      return undefined;
    }
    const timer = setTimeout(() => setSlow(true), SLOW_REPLY_MS);
    return () => clearTimeout(timer);
  }, [send.isPending]);

  /**
   * `retry` resends the same message after a failure. Its Time Travel marker is
   * not recorded again: the first attempt's time is the moment the message was
   * sent, and a timed-out first attempt may already have reached the server.
   */
  function onSend(text: string, retry = false) {
    if (!retry) {
      recordMarker(session.email, text);
    }
    setSlow(false);
    setStreamText(null);
    setDraft(text); // a failed send keeps the text in the box
    send.mutate(text);
  }

  const timedOut =
    send.error instanceof ApiError && send.error.code === "timeout";
  // A failed send shows a plain sentence, never the server's raw text: a
  // mid-stream failure arrives as a ChatStreamError (its raw text is in `raw`),
  // a 5xx before the stream starts as an ApiError. An outage
  // (isGatewayOutage, the same rule messageFor uses) is not an assistant
  // failure, so it keeps the network message even when a proxy put its own
  // sentence in the body.
  const replyFailed =
    send.error instanceof ChatStreamError ||
    (send.error instanceof ApiError &&
      !isGatewayOutage(send.error) &&
      send.error.status >= 500 &&
      send.error.status < 600 &&
      send.error.detail !== null);

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(320px,400px)]">
      <section aria-label="Chat" className="flex min-h-[60vh] flex-col gap-4">
        <h1 className="text-2xl font-semibold tracking-tight">Chat</h1>

        {history.error ? (
          <ErrorBanner
            title="Couldn't load the conversation"
            message={messageFor(history.error)}
            onRetry={() => history.refetch()}
            retryLabel="Retry"
          />
        ) : null}

        <div className="flex-1 overflow-y-auto rounded-lg border border-border bg-muted/20 p-3">
          <MessageList
            messages={
              (send.isPending ? send.context?.historyAtSend : history.data) ??
              []
            }
            pendingText={send.isPending ? send.variables : null}
            streamingText={send.isPending ? streamText : null}
          />
        </div>

        <SlowNotice
          // "Slow" only while still waiting for the first token; once tokens
          // are streaming the user sees progress, and the notice is noise.
          visible={slow && send.isPending && streamText === null}
          message="The assistant is slow to answer. It can take up to a minute."
        />
        {send.error ? (
          <ErrorBanner
            title="No reply"
            message={
              timedOut
                ? `${messageFor(send.error)} Your message may still have reached the assistant: check the conversation before resending.`
                : replyFailed
                  ? CHAT_REPLY_FAILED_MESSAGE
                  : messageFor(send.error)
            }
            onRetry={() => onSend(draft, true)}
            retryLabel="Retry"
          />
        ) : null}

        <Composer
          value={draft}
          onChange={setDraft}
          onSend={onSend}
          disabled={send.isPending}
        />
      </section>

      <aside className="lg:border-l lg:border-border lg:pl-6">
        <MemoryPanel userKey={session.email} replyCount={replyCount} />
      </aside>
    </div>
  );
}
