import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  exportMemory,
  getConstraints,
  liftConstraint,
  MEMORY_LIST_LIMIT,
  listMemory,
  searchMemory,
  serveExport,
} from "@/api/memory";
import { messageFor } from "@/api/errors";
import { useAuth } from "@/auth/context";
import { SlowMemoryNotice } from "@/components/SlowMemoryNotice";
import { MemoryItemRow } from "@/components/MemoryItemRow";
import { Button } from "@/components/ui/button";
import { MemoryDrawer, type Decision } from "@/features/memory/MemoryDrawer";

const sections = [
  ["known_facts", "Known facts"],
  ["hypotheses", "Hypotheses"],
  ["procedures", "Procedures"],
  ["conflicts", "Conflicts"],
  ["conversation", "Conversation record"],
] as const;

export function Memory() {
  const { auth } = useAuth();
  return auth ? <Explorer key={auth.email} userKey={auth.email} /> : null;
}

function Explorer({ userKey }: { userKey: string }) {
  const { id } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const heading = useRef<HTMLHeadingElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const [section, setSection] =
    useState<(typeof sections)[number][0]>("known_facts");
  const [input, setInput] = useState("");
  const [debounced, setDebounced] = useState("");
  const [requestedDecision, setRequestedDecision] = useState<Decision>();
  const [notice, setNotice] = useState("");
  const [exporting, setExporting] = useState(false);
  const [selectedConstraint, setSelectedConstraint] = useState<string>();
  const [lifting, setLifting] = useState(false);
  const term = input.trim();
  const valid = term.length >= 2 && term.length <= 300;
  const searching = valid && term === debounced;
  const root = ["memory", userKey];

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term), 300);
    return () => clearTimeout(timer);
  }, [term]);

  const list = useQuery({
    queryKey: root,
    queryFn: ({ signal }) => listMemory(MEMORY_LIST_LIMIT, signal),
  });
  const matches = useQuery({
    queryKey: [...root, "search", term],
    queryFn: ({ signal }) => searchMemory(term, signal),
    enabled: searching,
  });
  const constraints = useQuery({
    queryKey: [...root, "constraints"],
    queryFn: ({ signal }) => getConstraints(false, signal),
  });
  const query = searching ? matches : list;
  const view =
    valid && !searching ? undefined : query.isError ? undefined : query.data;
  const total = view
    ? sections.reduce((sum, [key]) => sum + view[key].length, 0)
    : 0;

  function open(itemId: string, decision?: Decision) {
    opener.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    setNotice("");
    setRequestedDecision(decision);
    void navigate("/memory/" + encodeURIComponent(itemId));
  }

  function close(missing: boolean) {
    setRequestedDecision(undefined);
    if (missing) void queryClient.invalidateQueries({ queryKey: root });
    void navigate("/memory", { replace: true });
  }

  async function downloadExport() {
    setExporting(true);
    setNotice("");
    try {
      const manifest = await exportMemory();
      const served = await serveExport(manifest.snapshot_id);
      const exportJson = JSON.stringify(
        {
          notice:
            "Identifier-only export. Use the memory inspector to inspect each authorized artifact.",
          manifest,
          served,
        },
        null,
        2,
      );
      const url = URL.createObjectURL(
        new Blob([exportJson], { type: "application/json" }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = "chronamind-memory-identifiers.json";
      link.click();
      URL.revokeObjectURL(url);
      setNotice(
        `Export downloaded: ${served.artifact_ids.length} authorized identifiers.`,
      );
    } catch (failure) {
      setNotice(messageFor(failure));
    } finally {
      setExporting(false);
    }
  }

  async function liftSelectedConstraint() {
    if (!selectedConstraint || lifting) return;
    const evidence = window.prompt(
      "Enter the ID of fresh grounded evidence already in your memory:",
    );
    if (!evidence?.trim()) return;
    setLifting(true);
    try {
      await liftConstraint(selectedConstraint, evidence.trim());
      setNotice("Selected dissent lifted using fresh evidence.");
      setSelectedConstraint(undefined);
      await constraints.refetch();
      await queryClient.invalidateQueries({ queryKey: root });
    } catch (failure) {
      setNotice(messageFor(failure));
    } finally {
      setLifting(false);
    }
  }

  return (
    <section className="space-y-5">
      <header className="space-y-1">
        <h1
          ref={heading}
          tabIndex={-1}
          className="text-2xl font-semibold tracking-tight"
        >
          Memory Explorer
        </h1>
        <p className="text-sm text-muted-foreground">
          What the engine holds about you, grouped by category.
        </p>
        <Button
          variant="outline"
          disabled={exporting}
          onClick={() => void downloadExport()}
        >
          {exporting ? "Preparing export…" : "Export my memory"}
        </Button>
      </header>
      <section
        aria-label="Dissent constraints"
        className="space-y-2 rounded-lg border border-border p-3"
      >
        <h2 className="font-medium">Dissent constraints</h2>
        <p className="text-sm text-muted-foreground">
          These are active requests not to re-derive an inference. Select one
          explicitly before providing fresh evidence to lift it.
        </p>
        {constraints.isLoading ? (
          <p role="status">Loading constraints…</p>
        ) : constraints.isError ? (
          <div role="alert" className="space-y-2 text-sm">
            <p>Could not load dissent constraints.</p>
            <Button
              variant="outline"
              disabled={constraints.isFetching}
              onClick={() => void constraints.refetch()}
            >
              {constraints.isFetching ? "Retrying…" : "Retry"}
            </Button>
          </div>
        ) : constraints.data?.constraints.length ? (
          <>
            <div className="space-y-2">
              {constraints.data.constraints.map((constraint) => (
                <label
                  key={constraint.constraint_id}
                  className="block rounded border border-border p-2 text-sm"
                >
                  <input
                    type="radio"
                    name="memory-constraint"
                    className="me-2"
                    checked={selectedConstraint === constraint.constraint_id}
                    onChange={() =>
                      setSelectedConstraint(constraint.constraint_id)
                    }
                  />
                  <strong>{constraint.predicate_key}</strong> ·{" "}
                  {constraint.method_family}
                  <span className="block text-muted-foreground">
                    {constraint.scope_path} · {constraint.reason}
                  </span>
                </label>
              ))}
            </div>
            <Button
              disabled={!selectedConstraint || lifting}
              onClick={() => void liftSelectedConstraint()}
            >
              {lifting
                ? "Lifting…"
                : "Lift selected dissent with fresh evidence"}
            </Button>
          </>
        ) : (
          <p className="text-sm">No active dissent constraints.</p>
        )}
      </section>
      <div className="space-y-2">
        <label htmlFor="memory-search" className="block text-sm font-medium">
          Search memory
        </label>
        <input
          id="memory-search"
          type="search"
          maxLength={300}
          value={input}
          onChange={(event) => {
            const value = event.target.value;
            if (value.trim() !== term) setDebounced("");
            setInput(value);
          }}
          className="w-full max-w-lg rounded-lg border border-input bg-background px-3 py-2"
        />
        {term.length === 1 && (
          <p className="text-sm">Type at least 2 characters</p>
        )}
      </div>
      <div
        role="tablist"
        aria-label="Memory categories"
        className="flex flex-wrap gap-2"
      >
        {sections.map(([key, label], index) => (
          <Button
            key={key}
            role="tab"
            id={"memory-tab-" + key}
            aria-controls="memory-results"
            aria-selected={section === key}
            tabIndex={section === key ? 0 : -1}
            onKeyDown={(event) => {
              const last = sections.length - 1;
              const next =
                event.key === "Home"
                  ? 0
                  : event.key === "End"
                    ? last
                    : event.key === "ArrowRight"
                      ? (index + 1) % sections.length
                      : event.key === "ArrowLeft"
                        ? (index + last) % sections.length
                        : undefined;
              if (next === undefined) return;
              event.preventDefault();
              const nextKey = sections[next][0];
              setSection(nextKey);
              document.getElementById("memory-tab-" + nextKey)?.focus();
            }}
            variant={section === key ? "default" : "outline"}
            onClick={() => setSection(key)}
          >
            {label}
            {view ? ` (${view[key].length})` : ""}
          </Button>
        ))}
      </div>
      {!id && query.isFetching && (
        <SlowMemoryNotice key={searching ? term : ""} />
      )}
      {notice && !id && <p role="status">{notice}</p>}
      <div
        id="memory-results"
        role="tabpanel"
        aria-labelledby={"memory-tab-" + section}
      >
        {valid && !searching ? (
          <p role="status">Searching…</p>
        ) : query.isError ? (
          <div role="alert" className="space-y-2">
            <p>{messageFor(query.error)}</p>
            <Button variant="outline" onClick={() => void query.refetch()}>
              Retry
            </Button>
          </div>
        ) : !view ? (
          <p role="status">Loading memory…</p>
        ) : (
          <div className="space-y-2">
            {!searching && total >= MEMORY_LIST_LIMIT && (
              <p>Showing the first 500</p>
            )}
            {view[section].length === 0 && (
              <p>{searching ? "No matches" : "No items in this category."}</p>
            )}
            {view[section].map((item) => (
              <div key={item.id} className="space-y-2">
                <MemoryItemRow item={item} onOpen={open} />
                {section === "conflicts" &&
                  item.kind === "claim" &&
                  item.lifecycle === "contested" && (
                    <div className="flex gap-2">
                      <Button
                        variant="outline"
                        onClick={() => open(item.id, "confirm")}
                      >
                        Confirm
                      </Button>
                      <Button
                        variant="outline"
                        onClick={() => open(item.id, "deny")}
                      >
                        Deny
                      </Button>
                    </div>
                  )}
              </div>
            ))}
          </div>
        )}
      </div>
      {id && (
        <MemoryDrawer
          key={id}
          id={id}
          userKey={userKey}
          requestedDecision={requestedDecision}
          onClose={close}
          onNotice={setNotice}
          notice={notice}
          onForget={<Link to="/forget">Forget everything about me</Link>}
          restoreFocus={() => {
            if (opener.current?.isConnected) opener.current.focus();
            else heading.current?.focus();
            opener.current = null;
          }}
        />
      )}
    </section>
  );
}
