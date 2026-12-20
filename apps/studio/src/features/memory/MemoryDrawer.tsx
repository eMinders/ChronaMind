import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState, type ReactNode } from "react";
import { ApiError } from "@/api/client";
import { messageFor } from "@/api/errors";
import {
  adjudicate,
  deleteMemory,
  dissent,
  getConstraints,
  getMemoryItem,
  getProvenance,
  liftConstraint,
} from "@/api/memory";
import type { MemoryItem, MemoryKind } from "@/api/types";
import { ChannelBadge } from "@/components/ChannelBadge";
import { showsChannelBadge } from "@/components/memoryItemDisplay";
import { LifecycleBadge } from "@/components/LifecycleBadge";
import { SlowMemoryNotice } from "@/components/SlowMemoryNotice";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogTitle,
} from "@/components/ui/dialog";

export type Decision = "confirm" | "deny";
const MAX_DEPTH = 8;

/** The drawer's wording for an item's kind (the API's values are machine names). */
const KIND_LABEL: Record<MemoryKind, string> = {
  episode: "Conversation",
  claim: "Claim",
  procedure: "Procedure",
  abstraction: "Abstraction",
};

/**
 * The drawer's wording for a recorded verification state. "none" (the only
 * value a grounded item carries) and anything unrecognised get no label: the
 * drawer shows the kind alone rather than a machine value.
 */
const VERIFICATION_LABEL: Record<string, string | undefined> = {
  unverified: "Unverified",
  verified: "Verified",
  refuted: "Refuted",
};

/** The item's kind and, when a verification is recorded, its state — in words. */
function KindVerification({
  kind,
  verification,
}: {
  kind: MemoryKind;
  verification: string;
}) {
  // hasOwn, not `in` or `[]`: verification is an API string, and a prototype
  // key such as "constructor" must resolve to no label, not to a function.
  const label = Object.hasOwn(VERIFICATION_LABEL, verification)
    ? VERIFICATION_LABEL[verification]
    : undefined;
  return (
    <span className="text-sm">
      {KIND_LABEL[kind]}
      {label ? ` · ${label}` : null}
    </span>
  );
}

interface Props {
  id: string;
  userKey: string;
  requestedDecision?: Decision;
  onClose: (missing: boolean) => void;
  onNotice: (text: string) => void;
  notice: string;
  onForget: ReactNode;
  restoreFocus: () => void;
}

export function MemoryDrawer({
  id,
  userKey,
  requestedDecision,
  onClose,
  onNotice,
  notice,
  onForget,
  restoreFocus,
}: Props) {
  const client = useQueryClient();
  const root = ["memory", userKey];
  const item = useQuery({
    queryKey: [...root, "item", id],
    queryFn: ({ signal }) => getMemoryItem(id, signal),
    refetchOnMount: "always",
  });
  const missing = item.error instanceof ApiError && item.error.status === 404;
  const current =
    item.isError || !item.isFetchedAfterMount ? undefined : item.data;
  const contested =
    current?.kind === "claim" && current.lifecycle === "contested";
  const [now] = useState(() => Date.now());
  const expired = Boolean(
    current?.bound && new Date(current.bound.expires_at).getTime() <= now,
  );
  const [depth, setDepth] = useState(1);
  const provenance = useQuery({
    queryKey: [...root, "provenance", id, depth],
    queryFn: ({ signal }) => getProvenance(id, depth, signal),
    enabled: Boolean(current),
  });
  const constraints = useQuery({
    queryKey: [...root, "constraints"],
    queryFn: ({ signal }) => getConstraints(false, signal),
    enabled: current?.channel === "hypotheses",
  });
  const [decision, setDecision] = useState(requestedDecision);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const [error, setError] = useState("");
  const noteId = useId();

  async function submit() {
    if (!decision || !contested || pending.current || item.isFetching) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await adjudicate(id, decision, note.trim());
      onNotice(
        decision === "confirm"
          ? "Confirmed — now a known fact"
          : "Denied — retired",
      );
    } catch (failure) {
      if (
        failure instanceof ApiError &&
        failure.status === 409 &&
        failure.code === "precondition_failed"
      ) {
        setError("This item is no longer contested");
      } else {
        setError(messageFor(failure));
      }
    } finally {
      // A lost response may have committed. Refresh the authorized item before
      // permitting another write, and discard cached list/search/provenance results.
      await client.invalidateQueries({ queryKey: root });
      pending.current = false;
      setBusy(false);
      setDecision(undefined);
      setNote("");
    }
  }

  async function rejectHypothesis() {
    if (!current || current.channel !== "hypotheses" || pending.current) return;
    if (
      !window.confirm(
        "Reject this inferred hypothesis? It will not be silently re-derived.",
      )
    )
      return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await dissent(id);
      onNotice(
        "Dissent recorded. New evidence is required before reconsideration.",
      );
    } catch (failure) {
      setError(messageFor(failure));
    } finally {
      await client.invalidateQueries({ queryKey: root });
      pending.current = false;
      setBusy(false);
    }
  }

  async function removeMemory() {
    if (!current || pending.current) return;
    if (!window.confirm("Delete this memory and its dependent inferences?"))
      return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await deleteMemory("memory", id);
      onNotice("Memory deleted.");
      onClose(true);
    } catch (failure) {
      setError(messageFor(failure));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  async function reconsiderWithEvidence() {
    const constraint = constraints.data?.constraints[0];
    if (!constraint) {
      setError("No active dissent is available to lift.");
      return;
    }
    const evidence = window.prompt(
      "Enter the ID of fresh grounded evidence already in your memory:",
    );
    if (!evidence?.trim() || pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await liftConstraint(String(constraint.constraint_id), evidence.trim());
      onNotice(
        "Dissent lifted using fresh evidence. The engine may reconsider it.",
      );
      await client.invalidateQueries({ queryKey: root });
    } catch (failure) {
      setError(messageFor(failure));
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !pending.current) onClose(missing);
      }}
    >
      <DialogContent
        className="top-0 right-0 left-auto h-dvh max-w-xl translate-x-0 translate-y-0 content-start overflow-y-auto rounded-none"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          restoreFocus();
        }}
      >
        <DialogTitle>Memory detail</DialogTitle>
        <DialogDescription>
          See what the memory engine recorded and where it came from.
        </DialogDescription>
        {(item.isFetching || provenance.isFetching) && (
          <SlowMemoryNotice key={id} />
        )}
        {notice && <p role="status">{notice}</p>}
        {error && <p role="alert">{error}</p>}
        {missing ? (
          <p role="status">
            Not found or not yours (deleted, or never existed)
          </p>
        ) : item.isError ? (
          <div role="alert">
            <p>{messageFor(item.error)}</p>
            <Button variant="outline" onClick={() => void item.refetch()}>
              Retry
            </Button>
          </div>
        ) : current ? (
          <>
            <div className="flex flex-wrap gap-2">
              {showsChannelBadge(current) ? (
                <ChannelBadge channel={current.channel} />
              ) : null}
              <LifecycleBadge lifecycle={current.lifecycle} />
              <KindVerification
                kind={current.kind}
                verification={current.verification}
              />
            </div>
            <p className="text-sm text-muted-foreground">
              {current.channel === "hypotheses"
                ? "Inferred by the memory engine; it is not a stated fact."
                : current.channel === "facts"
                  ? "Stated or directly recorded; shown separately from inferences."
                  : "Recorded memory context; inspect its sources before relying on it."}
            </p>
            <p dir="auto" className="whitespace-pre-wrap break-words">
              {current.content}
            </p>
            {current.label && <p>{current.label}</p>}
            {current.support_summary && <p>{current.support_summary}</p>}
            {current.channel === "hypotheses" && (
              <aside className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
                <strong>Inferred hypothesis.</strong> This is a model-derived
                possibility, separate from known facts.
                {current.bound && (
                  <p>
                    Evidence bound: {current.bound.support_count}/
                    {current.bound.opportunity_count}; expires{" "}
                    {current.bound.expires_at}.
                  </p>
                )}
                {expired && (
                  <p className="font-medium">
                    This abstraction is expired. Confirm fresh grounded evidence
                    before it can be reconsidered.
                  </p>
                )}
              </aside>
            )}
            <h3 className="font-medium">Sources</h3>
            {provenance.isError ? (
              <div role="alert">
                <p>{messageFor(provenance.error)}</p>
                <Button
                  variant="outline"
                  onClick={() => void provenance.refetch()}
                >
                  Retry sources
                </Button>
              </div>
            ) : !provenance.data ? (
              <p role="status">Loading sources…</p>
            ) : (
              <>
                {provenance.data.edges.length ? (
                  <ul className="space-y-3">
                    {provenance.data.edges.map((edge, index) => (
                      <li key={index} className="break-all text-sm">
                        <Source source={edge.source} item={current} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>No sources returned.</p>
                )}
                {provenance.data.depth_limited && depth < MAX_DEPTH && (
                  <Button variant="outline" onClick={() => setDepth(depth + 1)}>
                    Show one level deeper
                  </Button>
                )}
              </>
            )}
            {contested && (
              <div className="flex gap-2">
                <Button
                  disabled={busy || item.isFetching}
                  onClick={() => setDecision("confirm")}
                >
                  Confirm
                </Button>
                <Button
                  disabled={busy || item.isFetching}
                  variant="destructive"
                  onClick={() => setDecision("deny")}
                >
                  Deny
                </Button>
              </div>
            )}
            {current.channel === "hypotheses" && (
              <div className="flex gap-2">
                <Button
                  disabled={busy}
                  variant="outline"
                  onClick={() => void rejectHypothesis()}
                >
                  Dissent
                </Button>
                <Button
                  disabled={busy || constraints.isFetching}
                  variant="outline"
                  onClick={() => void reconsiderWithEvidence()}
                >
                  Lift with fresh evidence
                </Button>
                <Button
                  disabled={busy}
                  variant="destructive"
                  onClick={() => void removeMemory()}
                >
                  Delete
                </Button>
              </div>
            )}
            {current.channel !== "hypotheses" && (
              <Button
                disabled={busy}
                variant="destructive"
                onClick={() => void removeMemory()}
              >
                Delete this memory
              </Button>
            )}
          </>
        ) : (
          <p role="status">Loading memory item…</p>
        )}
        <footer className="text-sm underline">{onForget}</footer>
        <Dialog
          open={Boolean(decision && contested && !item.isFetching) || busy}
          onOpenChange={(open) => {
            if (!open && !pending.current) {
              setDecision(undefined);
              setNote("");
            }
          }}
        >
          <DialogContent>
            <DialogTitle>
              {decision === "confirm"
                ? "Confirm this claim?"
                : "Deny this claim?"}
            </DialogTitle>
            <DialogDescription>
              {decision === "confirm"
                ? "This becomes a known fact."
                : "This is retired and no longer shown."}
            </DialogDescription>
            <blockquote dir="auto" className="break-words border-l-2 pl-3">
              {current?.content}
            </blockquote>
            <label htmlFor={noteId}>Note (optional)</label>
            <textarea
              id={noteId}
              maxLength={500}
              value={note}
              disabled={busy}
              className="rounded-lg border border-input bg-background p-2"
              onChange={(event) => setNote(event.target.value)}
            />
            <DialogFooter>
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setDecision(undefined);
                  setNote("");
                }}
              >
                Cancel
              </Button>
              <Button
                disabled={busy || item.isFetching}
                onClick={() => void submit()}
              >
                {decision === "confirm" ? "Confirm claim" : "Deny claim"}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </DialogContent>
    </Dialog>
  );
}

function Source({
  source,
  item,
}: {
  source: MemoryItem["sources"][number];
  item: MemoryItem;
}) {
  if (!source.readable) return <p>A source in a scope you can’t read</p>;
  if (source.ref.startsWith("app://session/")) {
    return (
      <>
        <p>
          {item.kind === "claim"
            ? "From your own message in a chat"
            : "From a turn in your chat"}
        </p>
        {item.kind === "claim" && (
          <p>The stored text is your message, word for word.</p>
        )}
      </>
    );
  }
  return (
    <p>
      {source.source_type ?? "source"} ({source.derivation_type}){" "}
      <span>{source.ref}</span>
    </p>
  );
}
