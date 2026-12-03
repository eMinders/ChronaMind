import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getHistory, sendMessage } from "@/api/chat";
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
  return auth ? <ChatScreen session={auth} /> : null;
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

  const send = useMutation({
    mutationFn: (text: string) => sendMessage(text),
    onSuccess: (messages: ChatMessage[]) => {
      queryClient.setQueryData(historyKey, messages);
      setDraft("");
      setReplyCount((count) => count + 1);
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
    setDraft(text); // a failed send keeps the text in the box
    send.mutate(text);
  }

  const timedOut =
    send.error instanceof ApiError && send.error.code === "timeout";
  // The chat route answers a failed send with a 5xx carrying the raw server
  // text ("failed to get llm response after trying all models: …"). Show a
  // plain sentence instead. An outage (isGatewayOutage, the same rule
  // messageFor uses) is not an assistant failure, so it keeps the network
  // message even when a proxy put its own sentence in the body.
  const replyFailed =
    send.error instanceof ApiError &&
    !isGatewayOutage(send.error) &&
    send.error.status >= 500 &&
    send.error.status < 600 &&
    send.error.detail !== null;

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
            messages={history.data ?? []}
            pendingText={send.isPending ? send.variables : null}
          />
        </div>

        <SlowNotice
          visible={slow && send.isPending}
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
