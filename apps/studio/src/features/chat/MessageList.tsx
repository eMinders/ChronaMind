import { Check, Copy, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import type { ChatMessage } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Markdown } from "./Markdown";

export interface MessageListProps {
  messages: ChatMessage[];
  pendingText?: string | null;
  streamingText?: string | null;
  onAskAgain?: (prompt: string) => void;
}

export function MessageList({
  messages,
  pendingText,
  streamingText,
  onAskAgain,
}: MessageListProps) {
  const visible = messages.filter((message) => message.role !== "system");
  if (pendingText) {
    visible.push(
      { role: "user", content: pendingText },
      { role: "assistant", content: streamingText ?? "" },
    );
  }
  if (visible.length === 0) {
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
      className="flex flex-col gap-5"
    >
      {visible.map((message, index) => {
        if (message.role === "user") {
          return (
            <li
              key={index}
              data-testid="user-message"
              className="max-w-[85%] self-end whitespace-pre-wrap wrap-anywhere rounded-2xl rounded-br-sm bg-muted px-4 py-2 text-sm leading-relaxed"
            >
              <span className="sr-only">You: </span>
              <span dir="auto">{message.content}</span>
            </li>
          );
        }
        const previous = visible[index - 1];
        const streaming = Boolean(pendingText) && index === visible.length - 1;
        return (
          <li
            key={index}
            data-testid="assistant-message"
            className="group w-full min-w-0 text-sm leading-relaxed text-foreground"
          >
            <span className="sr-only">Assistant: </span>
            {streaming && !message.content ? (
              <ThinkingDots />
            ) : (
              <Markdown dir="auto" content={message.content} />
            )}
            {!streaming && (
              <AnswerActions
                content={message.content}
                disabled={Boolean(pendingText)}
                onAskAgain={
                  previous?.role === "user" && onAskAgain
                    ? () => onAskAgain(previous.content)
                    : undefined
                }
              />
            )}
          </li>
        );
      })}
    </ol>
  );
}

function AnswerActions({
  content,
  disabled,
  onAskAgain,
}: {
  content: string;
  disabled: boolean;
  onAskAgain?: () => void;
}) {
  const [feedback, setFeedback] = useState("");
  useEffect(() => {
    if (!feedback) return;
    const timer = setTimeout(() => setFeedback(""), 3000);
    return () => clearTimeout(timer);
  }, [feedback]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(content);
      setFeedback("Copied");
    } catch {
      setFeedback("Couldn't copy. Select the answer to copy it manually.");
    }
  }

  return (
    <div className="mt-1 flex flex-wrap items-center gap-1 text-muted-foreground [@media(hover:hover)_and_(not_(any-pointer:coarse))]:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100">
      <Button
        type="button"
        size="sm"
        variant="ghost"
        aria-label="Copy answer"
        onClick={copy}
      >
        {feedback === "Copied" ? <Check size={14} /> : <Copy size={14} />} Copy
      </Button>
      {onAskAgain && (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={disabled}
          aria-label="Ask again as a new turn"
          title="Ask again as a new turn"
          onClick={onAskAgain}
        >
          <RotateCcw size={14} />
          Ask again
        </Button>
      )}
      <span aria-live="polite" className="text-xs">
        {feedback}
      </span>
    </div>
  );
}

function ThinkingDots() {
  return (
    <span
      role="status"
      aria-label="The assistant is thinking"
      className="flex h-6 items-center gap-1 text-muted-foreground"
    >
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot" />
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot [animation-delay:150ms]" />
      <span className="size-1.5 rounded-full bg-current motion-safe:animate-think-dot [animation-delay:300ms]" />
    </span>
  );
}
