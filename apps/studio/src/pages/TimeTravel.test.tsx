import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { memoryItem, memoryView } from "@/api/samples";
import { AuthProvider } from "@/auth/AuthProvider";
import { AUTH_STORAGE_KEY, sessionStore } from "@/auth/sessionStore";
import { recordMarker } from "@/features/chat/turnMarkers";
import {
  toInstant,
  toLocalDateTimeInput,
} from "@/features/time-travel/useTimeTravel";
import { json, stubApi, type StubCall } from "@/test/apiStub";
import { TimeTravel } from "./TimeTravel";

const SESSION = {
  email: "me@example.com",
  userToken: "user-tok",
  sessionToken: "session-tok",
  sessionId: "s-1",
};

const BERLIN_FACT = memoryItem({
  id: "v-berlin",
  kind: "claim",
  lifecycle: "asserted",
  channel: "facts",
  content: "I live in Berlin",
});

const PARIS_FACT = memoryItem({
  id: "v-paris",
  kind: "claim",
  lifecycle: "asserted",
  channel: "facts",
  content: "I moved to Paris last week",
});

const NOW_VIEW = memoryView({
  known_facts: [PARIS_FACT],
});

function renderTimeTravel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/time"]}>
        <AuthProvider>
          <Routes>
            <Route path="/time" element={<TimeTravel />} />
            <Route path="/memory/:id" element={<h1>Memory item detail</h1>} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  sessionStorage.clear();
  sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(SESSION));
  sessionStore.reload();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("TimeTravel", () => {
  it("shows the required belief-time header and has no question box", async () => {
    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
    });

    renderTimeTravel();

    expect(
      screen.getByRole("heading", { name: "Time Travel", level: 1 }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Everything the engine believed at this instant, as recorded then. Belief time comes from the database clock.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(
      await screen.findByText("I moved to Paris last week"),
    ).toBeInTheDocument();
  });

  it("shows only a datetime-local picker when the user has no markers", async () => {
    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
    });

    renderTimeTravel();

    const dateInput = screen.getByLabelText(/instant/i);
    expect(dateInput).toHaveAttribute("type", "datetime-local");
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.queryAllByTestId("marker-tick")).toHaveLength(0);
    expect(
      await screen.findByText("I moved to Paris last week"),
    ).toBeInTheDocument();
  });

  it("renders a slider from first marker minus 1 minute to now with hoverable marker ticks", async () => {
    const firstAt = new Date(
      Math.floor(Date.now() / 60_000) * 60_000 - 5 * 60_000,
    );
    const secondAt = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "I live in Berlin", firstAt);
    recordMarker(SESSION.email, "I moved to Paris last week", secondAt);

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t1",
        at: toInstant(secondAt),
        beliefs: [BERLIN_FACT],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c1",
        start: toInstant(secondAt),
        end: toInstant(new Date()),
        changes: [
          {
            outcome: "changed",
            previous: [BERLIN_FACT],
            current: [PARIS_FACT],
          },
        ],
      }),
    });

    const beforeRender = Date.now();
    renderTimeTravel();
    const afterRender = Date.now();

    const slider = screen.getByRole("slider");
    expect(Number(slider.getAttribute("min"))).toBe(firstAt.getTime() - 60_000);
    const maxVal = Number(slider.getAttribute("max"));
    expect(maxVal).toBeGreaterThanOrEqual(beforeRender);
    expect(maxVal).toBeLessThanOrEqual(afterRender + 1000);

    // datetime-local is still available alongside the slider.
    expect(screen.getByLabelText(/instant/i)).toHaveAttribute(
      "type",
      "datetime-local",
    );

    const ticks = screen.getAllByTestId("marker-tick");
    expect(ticks).toHaveLength(2);
    expect(ticks[0]).toHaveAttribute("title", "I live in Berlin");
    expect(ticks[1]).toHaveAttribute("title", "I moved to Paris last week");

    const user = userEvent.setup();
    await user.hover(ticks[0]);
    expect(screen.getByRole("tooltip")).toHaveTextContent("I live in Berlin");

    await user.click(ticks[0]);
    const input = screen.getByLabelText<HTMLInputElement>(/instant/i);
    expect(new Date(input.value).getTime()).toBe(
      new Date(toLocalDateTimeInput(firstAt)).getTime(),
    );
  });

  it("refuses a future instant with the exact message and sends no timeline or changes request", async () => {
    const { calls } = stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
    });

    renderTimeTravel();
    await screen.findByText("I moved to Paris last week");

    const future = new Date(Date.now() + 2 * 60 * 60_000);
    const input = screen.getByLabelText(/instant/i);
    fireEvent.change(input, {
      target: { value: toLocalDateTimeInput(future) },
    });

    expect(
      await screen.findByText("Pick a time that is not in the future"),
    ).toBeInTheDocument();
    expect(
      calls.filter(
        (c) =>
          c.path.startsWith("/api/v1/memory/timeline") ||
          c.path.startsWith("/api/v1/memory/changes"),
      ),
    ).toHaveLength(0);
  });

  it("shows Berlin in Believed then, Paris in Believed now, and the router outcome word in Changes at the Paris marker", async () => {
    const berlinAt = new Date(Date.now() - 4 * 60_000);
    const parisAt = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "I live in Berlin", berlinAt);
    recordMarker(SESSION.email, "I moved to Paris last week", parisAt);

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t",
        at: toInstant(parisAt),
        beliefs: [BERLIN_FACT],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(parisAt),
        end: toInstant(new Date()),
        changes: [
          {
            outcome: "changed",
            previous: [BERLIN_FACT],
            current: [PARIS_FACT],
          },
        ],
      }),
    });

    renderTimeTravel();

    const believedThen = screen.getByRole("region", { name: "Believed then" });
    expect(
      await within(believedThen).findByText("I live in Berlin"),
    ).toBeInTheDocument();
    expect(
      within(believedThen).queryByText("I moved to Paris last week"),
    ).not.toBeInTheDocument();

    const believedNow = screen.getByRole("region", { name: "Believed now" });
    expect(
      await within(believedNow).findByText("I moved to Paris last week"),
    ).toBeInTheDocument();

    const changes = screen.getByRole("region", { name: "Changes" });
    expect(await within(changes).findByText("changed")).toBeInTheDocument();
    expect(within(changes).getByText("I live in Berlin")).toBeInTheDocument();
    expect(
      within(changes).getByText("I moved to Paris last week"),
    ).toBeInTheDocument();
  });

  it("lists conversation turns in the changes apart from facts, never as facts", async () => {
    const parisAt = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "I moved to Paris last week", parisAt);
    const userTurn = memoryItem({
      id: "e-turn",
      kind: "episode",
      lifecycle: "observed",
      channel: "facts",
      content: "Turn: I moved to Paris last week",
    });
    const assistantReply = memoryItem({
      id: "e-reply",
      kind: "episode",
      lifecycle: "observed",
      channel: "facts",
      content: "That's a big change!",
    });

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t",
        at: toInstant(parisAt),
        beliefs: [BERLIN_FACT],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(parisAt),
        end: toInstant(new Date()),
        changes: [
          { outcome: "added", previous: [], current: [PARIS_FACT] },
          { outcome: "added", previous: [], current: [assistantReply] },
          { outcome: "added", previous: [], current: [userTurn] },
        ],
      }),
    });

    renderTimeTravel();

    const beliefChanges = await screen.findByTestId("belief-changes");
    expect(
      within(beliefChanges).getByText("I moved to Paris last week"),
    ).toBeInTheDocument();
    expect(
      within(beliefChanges).queryByText("That's a big change!"),
    ).not.toBeInTheDocument();
    expect(
      within(beliefChanges).queryByText("Turn: I moved to Paris last week"),
    ).not.toBeInTheDocument();
    expect(within(beliefChanges).getAllByRole("listitem")).toHaveLength(1);

    const record = screen.getByTestId("changes-conversation-record");
    expect(
      within(record).getByText("Conversation record (2)"),
    ).toBeInTheDocument();
    expect(
      within(record).getByText("That's a big change!"),
    ).toBeInTheDocument();
    expect(
      within(record).getByText("Turn: I moved to Paris last week"),
    ).toBeInTheDocument();
  });

  it("says no belief changed when the window holds only conversation turns", async () => {
    const at = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "Hello", at);
    const turn = memoryItem({
      id: "e-hello",
      kind: "episode",
      lifecycle: "observed",
      channel: "facts",
      content: "Hello",
    });

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t",
        at: toInstant(at),
        beliefs: [],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(at),
        end: toInstant(new Date()),
        changes: [{ outcome: "added", previous: [], current: [turn] }],
      }),
    });

    renderTimeTravel();

    const changes = screen.getByRole("region", { name: "Changes" });
    expect(
      await within(changes).findByText(
        "No belief changes between that time and now.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("belief-changes")).not.toBeInTheDocument();
    expect(
      within(screen.getByTestId("changes-conversation-record")).getByText(
        "Hello",
      ),
    ).toBeInTheDocument();
  });

  it("shows 'Nothing was believed yet at that time' before the first marker", async () => {
    const berlinAt = new Date(Date.now() - 3 * 60_000);
    recordMarker(SESSION.email, "I live in Berlin", berlinAt);

    const beforeFirst = new Date(berlinAt.getTime() - 60_000);
    const beforeFirstIso = toInstant(beforeFirst);

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": (call: StubCall) => {
        const at = new URL(call.path, "http://localhost").searchParams.get(
          "at",
        );
        if (at === beforeFirstIso) {
          return json(200, {
            request_id: "req-empty",
            at: beforeFirstIso,
            beliefs: [],
            conversation: [],
          });
        }
        return json(200, {
          request_id: "req-full",
          at: toInstant(berlinAt),
          beliefs: [BERLIN_FACT],
          conversation: [],
        });
      },
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: beforeFirstIso,
        end: toInstant(new Date()),
        changes: [],
      }),
    });

    renderTimeTravel();
    const believedThen = screen.getByRole("region", { name: "Believed then" });
    expect(
      await within(believedThen).findByText("I live in Berlin"),
    ).toBeInTheDocument();

    const slider = screen.getByRole("slider");
    fireEvent.change(slider, {
      target: { value: String(beforeFirst.getTime()) },
    });

    expect(
      await within(believedThen).findByText(
        "Nothing was believed yet at that time",
      ),
    ).toBeInTheDocument();
  });

  it("shows the router's 422 validation message and keeps the page usable", async () => {
    let failFirst = true;
    const firstPast = new Date(Date.now() - 5 * 60_000);
    const secondPast = new Date(Date.now() - 10 * 60_000);

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": () => {
        if (failFirst) {
          failFirst = false;
          return json(422, {
            detail: { code: "validation_error", detail: "at_in_future" },
          });
        }
        return json(200, {
          request_id: "req-ok",
          at: toInstant(secondPast),
          beliefs: [BERLIN_FACT],
          conversation: [],
        });
      },
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(secondPast),
        end: toInstant(new Date()),
        changes: [],
      }),
    });

    renderTimeTravel();
    const input = screen.getByLabelText(/instant/i);
    fireEvent.change(input, {
      target: { value: toLocalDateTimeInput(firstPast) },
    });

    expect(
      await screen.findByText("That request isn't valid (at in future)."),
    ).toBeInTheDocument();

    // Picker stays usable and selecting another instant recovers cleanly.
    fireEvent.change(input, {
      target: { value: toLocalDateTimeInput(secondPast) },
    });

    const believedThen = screen.getByRole("region", { name: "Believed then" });
    expect(
      await within(believedThen).findByText("I live in Berlin"),
    ).toBeInTheDocument();
  });

  it("navigates to the memory item detail route when clicking a belief", async () => {
    const parisAt = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "I moved to Paris last week", parisAt);

    stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t",
        at: toInstant(parisAt),
        beliefs: [BERLIN_FACT],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(parisAt),
        end: toInstant(new Date()),
        changes: [],
      }),
    });

    renderTimeTravel();
    const believedThen = screen.getByRole("region", { name: "Believed then" });
    const row = await within(believedThen).findByTestId("memory-item");

    await userEvent.setup().click(row);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: "Memory item detail" }),
      ).toBeInTheDocument();
    });
  });

  it("defers timeline and changes queries while dragging the slider until release", async () => {
    const firstAt = new Date(Date.now() - 5 * 60_000);
    const secondAt = new Date(Date.now() - 2 * 60_000);
    recordMarker(SESSION.email, "I live in Berlin", firstAt);
    recordMarker(SESSION.email, "I moved to Paris last week", secondAt);

    const { calls } = stubApi({
      "GET /api/v1/memory/": json(200, NOW_VIEW),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-t",
        at: toInstant(secondAt),
        beliefs: [BERLIN_FACT],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-c",
        start: toInstant(secondAt),
        end: toInstant(new Date()),
        changes: [],
      }),
    });

    renderTimeTravel();
    const believedThen = screen.getByRole("region", { name: "Believed then" });
    await within(believedThen).findByText("I live in Berlin");

    const countQueries = () =>
      calls.filter(
        (c) =>
          c.path.startsWith("/api/v1/memory/timeline") ||
          c.path.startsWith("/api/v1/memory/changes"),
      ).length;

    const initialCount = countQueries();
    const slider = screen.getByRole("slider");
    const finalMs = firstAt.getTime() - 30_000;

    fireEvent.pointerDown(slider);
    for (let step = 1; step <= 4; step += 1) {
      fireEvent.change(slider, {
        target: { value: String(firstAt.getTime() - step * 5_000) },
      });
    }
    fireEvent.change(slider, { target: { value: String(finalMs) } });

    expect(countQueries()).toBe(initialCount);

    fireEvent.pointerUp(slider);

    await waitFor(() => {
      expect(countQueries()).toBe(initialCount + 2);
    });
    const lastTimeline = [...calls]
      .reverse()
      .find((c) => c.path.startsWith("/api/v1/memory/timeline"));
    expect(lastTimeline?.path).toBe(
      `/api/v1/memory/timeline?at=${encodeURIComponent(toInstant(new Date(finalMs)))}`,
    );
  });
});
