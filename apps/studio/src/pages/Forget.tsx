import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { useId, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError } from "@/api/client";
import { messageFor } from "@/api/errors";
import { MEMORY_LIST_LIMIT, listMemory } from "@/api/memory";
import { useAuth, type AuthSession } from "@/auth/context";
import { ErrorBanner } from "@/components/ErrorBanner";
import { SlowMemoryNotice } from "@/components/SlowMemoryNotice";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { CONFIRM_WORD, sectionCounts } from "@/features/forget/forgetHelpers";
import { ReceiptCard } from "@/features/forget/ReceiptCard";
import { useConfirmWord, useForget } from "@/features/forget/useForget";

export function Forget() {
  const { auth } = useAuth();
  return auth ? <ForgetScreen session={auth} /> : null;
}

function ForgetScreen({ session }: { session: AuthSession }) {
  const navigate = useNavigate();
  const confirmInputId = useId();
  const { typed, setTyped, confirmed } = useConfirmWord();

  const memoryQuery = useQuery({
    queryKey: ["memory", session.email],
    queryFn: ({ signal }) => listMemory(MEMORY_LIST_LIMIT, signal),
  });

  const forget = useForget(session.email, () => setTyped(""));

  const counts = memoryQuery.data ? sectionCounts(memoryQuery.data) : null;
  const errorCode =
    forget.error instanceof ApiError ? forget.error.code : undefined;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!confirmed || forget.isPending) {
      return;
    }
    forget.mutate();
  }

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Forget me</h1>
        <p className="text-sm text-muted-foreground">
          Erase every memory item stored for your account and clear all chat
          sessions.
        </p>
      </header>

      {forget.isPending || memoryQuery.isFetching ? (
        <SlowMemoryNotice key={forget.isPending ? "erase" : "counts"} />
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>What will be erased</CardTitle>
          <CardDescription>
            Counts currently stored in the memory engine for your account.
            Memory content is not shown here.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {memoryQuery.isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading current counts…
            </p>
          ) : null}

          {memoryQuery.error ? (
            <ErrorBanner
              title="Could not load current memory counts"
              message={messageFor(memoryQuery.error)}
              onRetry={() => memoryQuery.refetch()}
              retryLabel="Retry"
            />
          ) : null}

          {counts ? (
            <section aria-label="What will be erased">
              <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                {counts.map((section) => (
                  <div
                    key={section.key}
                    className="rounded-md border border-border bg-muted/20 px-3 py-2"
                  >
                    <dt className="text-xs text-muted-foreground">
                      {section.label}
                    </dt>
                    <dd
                      data-testid={`count-${section.key}`}
                      className="mt-1 font-mono text-lg font-semibold text-foreground"
                    >
                      {section.count}
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          ) : null}

          <Alert variant="warning">
            <div className="flex items-start gap-2.5">
              <AlertTriangle
                aria-hidden="true"
                className="mt-0.5 size-4 shrink-0 text-amber-700"
              />
              <div className="space-y-1">
                <AlertTitle>This action cannot be undone</AlertTitle>
                <AlertDescription>
                  This also clears your chat history, so the assistant cannot
                  read it back from the conversation.
                </AlertDescription>
              </div>
            </div>
          </Alert>
        </CardContent>
      </Card>

      {forget.error ? (
        <ErrorBanner
          title="Could not erase memory"
          message={messageFor(forget.error)}
          code={errorCode}
        />
      ) : null}

      {forget.sessionError ? (
        <ErrorBanner
          title="Could not start a fresh chat session"
          message={messageFor(forget.sessionError)}
          onRetry={() => void forget.retryNewSession()}
          retryLabel="Start fresh session"
        />
      ) : null}

      {forget.data && !forget.error ? (
        <ReceiptCard
          result={forget.data}
          sessionReady={!forget.sessionError}
          onRetry={() => forget.mutate()}
          onAskAgain={() => navigate("/chat")}
        />
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle>Confirm erasure</CardTitle>
          <CardDescription>
            This erases all memory and chat history for this account.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={onSubmit} className="space-y-4">
            <div className="space-y-1.5">
              <label
                htmlFor={confirmInputId}
                className="block text-sm font-medium text-foreground"
              >
                Type{" "}
                <span className="font-mono font-semibold">{CONFIRM_WORD}</span>{" "}
                to confirm
              </label>
              <input
                id={confirmInputId}
                type="text"
                value={typed}
                onChange={(event) => setTyped(event.target.value)}
                disabled={forget.isPending}
                autoComplete="off"
                spellCheck={false}
                placeholder={CONFIRM_WORD}
                className="w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-sm text-foreground shadow-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50"
              />
            </div>

            <Button
              type="submit"
              variant="destructive"
              disabled={!confirmed || forget.isPending}
            >
              {forget.isPending ? "Erasing…" : "Erase all memory"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
