import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import * as memoryApi from "@/api/memory";
import { AppRoutes } from "@/App";
import { sessionStore } from "@/auth/sessionStore";
import { json, stubApi } from "@/test/apiStub";

const empty = {
  known_facts: [],
  hypotheses: [],
  procedures: [],
  conflicts: [],
  conversation: [],
};
const claim = {
  id: "claim-1",
  kind: "claim",
  channel: "conflicts",
  lifecycle: "contested",
  verification: "unverified",
  content: "I might switch to a vegetarian diet",
  sources: [],
  conflict_sides: [],
};

function openExplorer(path = "/memory", signedIn = true) {
  if (signedIn) {
    sessionStore.signIn({
      email: "layla@example.test",
      userToken: "user-token",
      sessionToken: "chat-token",
      sessionId: "s",
    });
  }
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes devMode={false} availability={false} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

afterEach(() => {
  sessionStore.signOut();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("presents the explorer with a page header like the other screens", () => {
  stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, { ...empty }),
  });
  openExplorer();
  const heading = screen.getByRole("heading", { name: "Memory Explorer" });
  expect(heading.className).toContain("tracking-tight");
  expect(
    screen.getByText("What the engine holds about you, grouped by category."),
  ).toBeInTheDocument();
});

it("distinguishes a constraint-read failure from an empty list and retries", async () => {
  let attempts = 0;
  stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, empty),
    "GET /api/v1/memory/constraints": () =>
      ++attempts === 1
        ? json(503, { detail: "unavailable" })
        : json(200, { constraints: [] }),
  });
  openExplorer();
  expect(
    await screen.findByText("Could not load dissent constraints."),
  ).toBeInTheDocument();
  expect(
    screen.queryByText("No active dissent constraints."),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(
    await screen.findByText("No active dissent constraints."),
  ).toBeInTheDocument();
  expect(attempts).toBe(2);
});

it("waits 300 ms for a valid search and keeps the selected tab and search around the drawer", async () => {
  const { calls } = stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, { ...empty, conflicts: [claim] }),
    "POST /api/v1/memory/search": json(200, { ...empty, conflicts: [claim] }),
    "GET /api/v1/memory/claim-1": json(200, claim),
    "GET /api/v1/memory/claim-1/provenance": json(200, {
      edges: [],
      depth_limited: false,
    }),
  });
  openExplorer();
  fireEvent.click(await screen.findByRole("tab", { name: "Conflicts (1)" }));
  const search = screen.getByRole("searchbox");
  vi.useFakeTimers();
  fireEvent.change(search, { target: { value: "v" } });
  expect(screen.getByText("Type at least 2 characters")).toBeInTheDocument();
  await act(() => vi.advanceTimersByTimeAsync(300));
  expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
  fireEvent.change(search, { target: { value: "veg" } });
  await act(() => vi.advanceTimersByTimeAsync(299));
  expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
  await act(() => vi.advanceTimersByTimeAsync(1));
  await act(() => vi.advanceTimersByTimeAsync(50));
  expect(
    screen.getByRole("button", { name: /vegetarian diet/ }),
  ).toBeInTheDocument();
  expect(
    calls.filter((call) => call.method === "POST").map((call) => call.json),
  ).toEqual([{ text: "veg" }]);
  fireEvent.change(search, { target: { value: "vege" } });
  fireEvent.change(search, { target: { value: "veg" } });
  await act(() => vi.advanceTimersByTimeAsync(299));
  expect(calls.filter((call) => call.method === "POST")).toHaveLength(1);
  await act(() => vi.advanceTimersByTimeAsync(1));
  await act(() => vi.advanceTimersByTimeAsync(50));
  expect(calls.filter((call) => call.method === "POST")).toHaveLength(2);
  vi.useRealTimers();
  const refreshedRow = await screen.findByRole("button", {
    name: /vegetarian diet/,
  });
  refreshedRow.focus();
  fireEvent.click(refreshedRow);
  const dialog = await screen.findByRole("dialog", { name: "Memory detail" });
  fireEvent.keyDown(dialog, { key: "Escape" });
  await waitFor(() => expect(refreshedRow).toHaveFocus());
  expect(screen.getByRole("searchbox")).toHaveValue("veg");
  expect(screen.getByRole("tab", { name: "Conflicts (1)" })).toHaveAttribute(
    "aria-selected",
    "true",
  );
});

it("uses authorized detail and provenance and never displays opaque references", async () => {
  const { calls } = stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, empty),
    "GET /api/v1/memory/claim-1": json(200, claim),
    "GET /api/v1/memory/claim-1/provenance": json(200, {
      edges: [
        {
          depth: 1,
          source: { readable: false, ref: "app://session/private-ref" },
        },
      ],
      depth_limited: true,
    }),
  });
  openExplorer("/memory/claim-1");
  const dialog = await screen.findByRole("dialog");
  expect(
    await within(dialog).findByText("A source in a scope you can’t read"),
  ).toBeInTheDocument();
  expect(within(dialog).queryByText(/private-ref/)).not.toBeInTheDocument();
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Show one level deeper" }),
  );
  await waitFor(() =>
    expect(calls.some((call) => call.path.endsWith("provenance?depth=2"))).toBe(
      true,
    ),
  );
  expect(
    calls.find((call) => call.path.endsWith("/claim-1"))?.headers.Authorization,
  ).toBe("Bearer user-token");
});

it.each([
  ["none", null],
  ["unverified", "Unverified"],
  ["verified", "Verified"],
  ["refuted", "Refuted"],
  // An Object.prototype key: must stay label-less, not render a function.
  ["constructor", null],
])(
  "the drawer shows a claim's verification '%s' in words, not raw",
  async (verification, label) => {
    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, empty),
      "GET /api/v1/memory/claim-1": json(200, { ...claim, verification }),
      "GET /api/v1/memory/claim-1/provenance": json(200, {
        edges: [],
        depth_limited: false,
      }),
    });
    openExplorer("/memory/claim-1");
    const dialog = await screen.findByRole("dialog", {
      name: "Memory detail",
    });
    await within(dialog).findByText(claim.content); // the item has loaded
    if (label) {
      expect(within(dialog).getByText(`Claim · ${label}`)).toBeInTheDocument();
    } else {
      // "none" (no verification record) and unrecognised values: the drawer
      // shows the kind only.
      expect(within(dialog).getByText("Claim")).toBeInTheDocument();
    }
    expect(within(dialog).queryByText(/claim · /)).not.toBeInTheDocument();
  },
);

it("the drawer calls a conversation turn a Conversation, not an episode", async () => {
  stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, empty),
    "GET /api/v1/memory/ep-1": json(200, {
      ...claim,
      id: "ep-1",
      kind: "episode",
      channel: "none",
      lifecycle: "observed",
      verification: "none",
    }),
    "GET /api/v1/memory/ep-1/provenance": json(200, {
      edges: [],
      depth_limited: false,
    }),
  });
  openExplorer("/memory/ep-1");
  const dialog = await screen.findByRole("dialog", { name: "Memory detail" });
  await within(dialog).findByText(claim.content); // the item has loaded
  expect(within(dialog).getByText("Conversation")).toBeInTheDocument();
  expect(within(dialog).queryByText(/episode/)).not.toBeInTheDocument();
});

it("the drawer shows no channel badge for a conversation turn, so it cannot read as a fact", async () => {
  stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, empty),
    // A turn arrives with channel "facts": the API moves episodes from the
    // facts channel into conversation (apps/api memory_view.py).
    "GET /api/v1/memory/ep-1": json(200, {
      ...claim,
      id: "ep-1",
      kind: "episode",
      channel: "facts",
      lifecycle: "observed",
      verification: "none",
    }),
    "GET /api/v1/memory/ep-1/provenance": json(200, {
      edges: [],
      depth_limited: false,
    }),
  });
  openExplorer("/memory/ep-1");
  const dialog = await screen.findByRole("dialog", { name: "Memory detail" });
  await within(dialog).findByText(claim.content); // the item has loaded
  expect(within(dialog).getByText("Conversation")).toBeInTheDocument();
  expect(within(dialog).getByText("Observed")).toBeInTheDocument();
  expect(within(dialog).queryByText("Facts")).not.toBeInTheDocument();
});

it("submits only one decision and refreshes the authorized item and Explorer lists", async () => {
  const asserted = { ...claim, channel: "facts", lifecycle: "asserted" };
  let confirmed = false;
  const { calls } = stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": () =>
      json(200, confirmed ? { ...empty, known_facts: [asserted] } : empty),
    "GET /api/v1/memory/claim-1": () => json(200, confirmed ? asserted : claim),
    "GET /api/v1/memory/claim-1/provenance": json(200, {
      edges: [],
      depth_limited: false,
    }),
    "POST /api/v1/memory/claim-1/adjudicate": () => {
      confirmed = true;
      return json(200, { id: claim.id, effect: "asserted" });
    },
  });
  openExplorer("/memory/claim-1");
  fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
  const confirm = await screen.findByRole("dialog", {
    name: "Confirm this claim?",
  });
  fireEvent.change(within(confirm).getByLabelText("Note (optional)"), {
    target: { value: "Yes" },
  });
  const submit = within(confirm).getByRole("button", { name: "Confirm claim" });
  fireEvent.click(submit);
  fireEvent.click(submit);
  expect(
    await screen.findByText("Confirmed — now a known fact"),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(
      screen.queryByRole("button", { name: "Confirm" }),
    ).not.toBeInTheDocument(),
  );
  expect(
    calls.filter((call) => call.method === "POST").map((call) => call.json),
  ).toEqual([{ decision: "confirm", note: "Yes" }]);
  expect(calls.filter((call) => call.path.endsWith("/claim-1"))).toHaveLength(
    2,
  );
});

it.each([
  [409, "precondition_failed", "This item is no longer contested"],
  [502, "engine_unavailable", "The memory engine is unavailable."],
])(
  "reconciles a decision response of HTTP %s before offering another decision",
  async (status, code, expected) => {
    let attempted = false;
    let reads = 0;
    const asserted = { ...claim, channel: "facts", lifecycle: "asserted" };
    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, empty),
      "GET /api/v1/memory/claim-1": () => {
        reads += 1;
        return json(200, attempted ? asserted : claim);
      },
      "GET /api/v1/memory/claim-1/provenance": json(200, {
        edges: [],
        depth_limited: false,
      }),
      "POST /api/v1/memory/claim-1/adjudicate": () => {
        attempted = true;
        return json(status, { detail: { code } });
      },
    });
    openExplorer("/memory/claim-1");
    fireEvent.click(await screen.findByRole("button", { name: "Confirm" }));
    fireEvent.click(
      await screen.findByRole("button", { name: "Confirm claim" }),
    );
    expect(await screen.findByText(expected)).toBeInTheDocument();
    await waitFor(() => expect(reads).toBe(2));
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Confirm" }),
      ).not.toBeInTheDocument(),
    );
  },
);

it("keeps the drawer timer running when the item finishes before its overlapping provenance refresh", async () => {
  const sources = { edges: [], depth_limited: false };
  stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/memory/": json(200, empty),
    "GET /api/v1/memory/claim-1": json(200, claim),
    "GET /api/v1/memory/claim-1/provenance": json(200, sources),
  });
  const client = openExplorer("/memory/claim-1");
  await screen.findByText("No sources returned.");
  let finishItem!: () => void;
  let finishSources!: () => void;
  vi.spyOn(memoryApi, "getMemoryItem").mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finishItem = () =>
          resolve(
            client.getQueryData([
              "memory",
              "layla@example.test",
              "item",
              "claim-1",
            ])!,
          );
      }),
  );
  vi.spyOn(memoryApi, "getProvenance").mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finishSources = () =>
          resolve(
            client.getQueryData([
              "memory",
              "layla@example.test",
              "provenance",
              "claim-1",
              1,
            ])!,
          );
      }),
  );
  vi.useFakeTimers();
  try {
    void client.invalidateQueries({
      queryKey: ["memory", "layla@example.test"],
    });
    await act(() => vi.advanceTimersByTimeAsync(1));
    await act(() => vi.advanceTimersByTimeAsync(9000));
    await act(async () => {
      finishItem();
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(
      screen.queryByText("The memory engine is slow to answer."),
    ).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(
      within(screen.getByRole("dialog")).getByText(
        "The memory engine is slow to answer.",
      ),
    ).toBeInTheDocument();
    await act(async () => {
      finishSources();
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(
      screen.queryByText("The memory engine is slow to answer."),
    ).toBeNull();
  } finally {
    vi.restoreAllMocks();
    vi.useRealTimers();
  }
});
