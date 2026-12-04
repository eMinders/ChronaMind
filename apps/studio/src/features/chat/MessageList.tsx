import type { ChatMessage } from "@/api/types";
import { cn } from "@/lib/utils";
import { Markdown } from "./Markdown";

export interface MessageListProps {
  messages: ChatMessage[];
  /** The message being sent, shown until the reply is committed. */
  pendingText?: string | null;
  /**
   * The in-flight assistant reply, text so far. `null` means still thinking
   * (no tokens yet, show the dots); a string is rendered as markdown and grows
   * as tokens stream in.
   */
  streamingText?: string | null;
}

export function MessageList({
  messages,
  pendingText,
  streamingText,
}: MessageListProps) {
  const visible = messages.filter((m) => m.role !== "system");
  if (visible.length === 0 && !pendingText) {
    return (
      <p className="py-10 text-center text-sm text-muted-foreground">
        Say something about yourself, then watch the memory panel. Try a
        suggestion below.
      </p>
    );
  }
  return (
    <ol
      role="log"
      aria-label="Conversation"
      aria-live="polite"
      className="flex flex-col gap-3"
    >
      {visible.map((message, index) => (
        <Bubble key={index} role={message.role} content={message.content} />
      ))}
      {pendingText ? (
        <>
          <Bubble role="user" content={pendingText} />
          <StreamingBubble text={streamingText ?? null} />
        </>
      ) : null}
    </ol>
  );
}

/**
 * The assistant's bubble while a reply is being sent: thinking dots until the
 * first token, then the reply as it streams in. It is the same
 * `assistant-message` a finished reply becomes, so a reply is counted once,
 * from the moment it starts.
 */
function StreamingBubble({ text }: { text: string | null }) {
  return (
    <li
      data-testid="assistant-message"
      className="self-start max-w-[85%] rounded-lg rounded-bl-sm border border-border bg-card px-3 py-2 text-sm leading-relaxed text-foreground"
    >
      <span className="sr-only">Assistant: </span>
      {text ? <Markdown dir="auto" content={text} /> : <ThinkingDots />}
    </li>
  );
}

function ThinkingDots() {
  return (
    <span
      role="status"
      aria-label="The assistant is thinking"
      className="flex items-center gap-1 text-muted-foreground"
    >
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot" />
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot [animation-delay:150ms]" />
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot [animation-delay:300ms]" />
    </span>
  );
}

function Bubble({
  role,
  content,
}: {
  role: ChatMessage["role"];
  content: string;
}) {
  const mine = role === "user";
  return (
    <li
      data-testid={mine ? "user-message" : "assistant-message"}
      className={cn(
        "max-w-[85%] rounded-lg px-3 py-2 text-sm leading-relaxed",
        mine
          ? "self-end whitespace-pre-wrap rounded-br-sm bg-primary text-primary-foreground shadow-sm"
          : "self-start rounded-bl-sm border border-border bg-card text-foreground",
      )}
    >
      <span className="sr-only">{mine ? "You: " : "Assistant: "}</span>
      {mine ? (
        // The user's own words are never markdown: no surprise formatting,
        // no interpretation of what they typed.
        <span dir="auto">{content}</span>
      ) : (
        <Markdown dir="auto" content={content} />
      )}
    </li>
  );
}
