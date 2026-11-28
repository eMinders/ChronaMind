import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError } from "@/api/client";
import { useAuth, type AuthSession } from "@/auth/context";
import { EmptyState } from "@/components/EmptyState";
import { ErrorBanner } from "@/components/ErrorBanner";
import { MemoryItemRow } from "@/components/MemoryItemRow";
import { MemorySections } from "@/components/MemorySections";
import { SlowNotice } from "@/components/SlowNotice";
import { readMarkers, type TurnMarker } from "@/features/chat/turnMarkers";
import { ChangesList } from "@/features/time-travel/ChangesList";
import { InstantPicker } from "@/features/time-travel/InstantPicker";
import {
  formatLocalInstant,
  timeTravelErrorMessage,
  useTimeTravel,
} from "@/features/time-travel/useTimeTravel";

const SLOW_QUERY_MS = 5_000;

function sortedMarkersFor(userKey: string): TurnMarker[] {
  return [...readMarkers(userKey)]
    .filter((marker) => Number.isFinite(Date.parse(marker.at)))
    .sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}

function errorCodeOf(error: unknown): string | undefined {
  return error instanceof ApiError ? error.code : undefined;
}

export function TimeTravel() {
  const { auth } = useAuth();
  return auth ? <TimeTravelScreen session={auth} /> : null;
}

function TimeTravelScreen({ session }: { session: AuthSession }) {
  const navigate = useNavigate();
  const [openedAt] = useState(() => new Date());
  const markers = useMemo(
    () => sortedMarkersFor(session.email),
    [session.email],
  );

  const [instant, setInstant] = useState<Date | null>(() => {
    const pastMarkers = markers.filter(
      (marker) => Date.parse(marker.at) <= openedAt.getTime(),
    );
    const latest = pastMarkers[pastMarkers.length - 1];
    return latest ? new Date(latest.at) : null;
  });

  const [slow, setSlow] = useState(false);

  const { then, now, diff, invalid } = useTimeTravel(session.email, instant);
  const isFetching = then.isFetching || now.isFetching || diff.isFetching;

  useEffect(() => {
    if (!isFetching) {
      return undefined;
    }
    const timer = setTimeout(() => setSlow(true), SLOW_QUERY_MS);
    return () => {
      clearTimeout(timer);
      setSlow(false);
    };
  }, [isFetching]);

  function handleInstantChange(next: Date | null) {
    setSlow(false);
    setInstant(next);
  }

  function openItem(id: string) {
    navigate(`/memory/${encodeURIComponent(id)}`);
  }

  const thenBeliefs = then.data
    ? then.data.beliefs.filter((item) => item.kind !== "episode")
    : [];

  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Time Travel</h1>
        <p className="text-sm text-muted-foreground">
          Everything the engine believed at this instant, as recorded then.
          Belief time comes from the database clock.
        </p>
      </header>

      <InstantPicker
        markers={markers}
        instant={instant}
        now={openedAt}
        invalid={invalid}
        onChange={handleInstantChange}
      />

      <SlowNotice
        visible={slow && isFetching}
        message="Still loading belief history — this can take a moment."
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <section aria-label="Believed then" className="space-y-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-base font-semibold tracking-tight">
              Believed then
            </h2>
            {then.data ? (
              <span className="text-xs text-muted-foreground">
                {formatLocalInstant(then.data.at)}
              </span>
            ) : null}
          </div>

          {instant === null ? (
            <EmptyState text="Pick a date and time above to inspect what the engine believed then." />
          ) : invalid ? (
            <EmptyState text="Select an earlier instant to query belief history." />
          ) : then.error ? (
            <ErrorBanner
              title="Couldn't load belief history"
              message={timeTravelErrorMessage(then.error)}
              code={errorCodeOf(then.error)}
              onRetry={() => then.refetch()}
              retryLabel="Retry"
            />
          ) : then.isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading beliefs from that time…
            </p>
          ) : then.data ? (
            <div className="space-y-4">
              {thenBeliefs.length === 0 ? (
                <EmptyState text="Nothing was believed yet at that time" />
              ) : (
                <div className="flex flex-col gap-2">
                  {thenBeliefs.map((item) => (
                    <MemoryItemRow
                      key={item.id}
                      item={item}
                      onOpen={openItem}
                    />
                  ))}
                </div>
              )}

              <details
                data-testid="timeline-conversation-record"
                className="rounded-md border border-border bg-muted/25 p-3"
              >
                <summary className="cursor-pointer list-item text-sm font-semibold tracking-tight text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2">
                  Conversation record ({then.data.conversation.length})
                </summary>
                <p className="mt-1.5 text-xs text-muted-foreground">
                  Verbatim turns recorded by that time. A record of what was
                  said, not facts.
                </p>
                <div className="mt-3 flex flex-col gap-2">
                  {then.data.conversation.length === 0 ? (
                    <EmptyState text="No conversation turns recorded by that time." />
                  ) : (
                    then.data.conversation.map((item) => (
                      <MemoryItemRow
                        key={item.id}
                        item={item}
                        onOpen={openItem}
                      />
                    ))
                  )}
                </div>
              </details>
            </div>
          ) : null}
        </section>

        <section
          aria-label="Believed now"
          className="space-y-3 lg:border-l lg:border-border lg:pl-6"
        >
          <h2 className="text-base font-semibold tracking-tight">
            Believed now
          </h2>

          {now.error ? (
            <ErrorBanner
              title="Memory unavailable"
              message={timeTravelErrorMessage(now.error)}
              code={errorCodeOf(now.error)}
              onRetry={() => now.refetch()}
              retryLabel="Retry"
            />
          ) : now.isLoading ? (
            <p role="status" className="text-sm text-muted-foreground">
              Loading current memory…
            </p>
          ) : now.data ? (
            <MemorySections view={now.data} onOpen={openItem} />
          ) : null}
        </section>
      </div>

      <section
        aria-label="Changes"
        className="space-y-3 border-t border-border pt-6"
      >
        <h2 className="text-base font-semibold tracking-tight">Changes</h2>

        {instant === null ? (
          <EmptyState text="Pick a date and time above to see what changed between then and now." />
        ) : invalid ? (
          <EmptyState text="Select an earlier instant to view changes." />
        ) : diff.error ? (
          <ErrorBanner
            title="Couldn't load changes"
            message={timeTravelErrorMessage(diff.error)}
            code={errorCodeOf(diff.error)}
            onRetry={() => diff.refetch()}
            retryLabel="Retry"
          />
        ) : diff.isLoading ? (
          <p role="status" className="text-sm text-muted-foreground">
            Loading changes…
          </p>
        ) : diff.data ? (
          <ChangesList changesView={diff.data} onOpen={openItem} />
        ) : null}
      </section>
    </div>
  );
}
