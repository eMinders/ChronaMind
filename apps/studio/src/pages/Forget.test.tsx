import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as authApi from "@/api/auth";
import * as memoryApi from "@/api/memory";
import { memoryItem, memoryView } from "@/api/samples";
import type { ForgetResult, MemoryView } from "@/api/types";
import { AuthProvider } from "@/auth/AuthProvider";
import { AUTH_STORAGE_KEY, sessionStore } from "@/auth/sessionStore";
import { readMarkers, recordMarker } from "@/features/chat/turnMarkers";
import { Forget } from "@/pages/Forget";
import { json, stubApi, type StubCall } from "@/test/apiStub";

const SESSION = {
  email: "me@example.com",
  userToken: "user-tok",
  sessionToken: "session-tok",
  sessionId: "s-1",
};

const POPULATED_MEMORY = memoryView({
  known_facts: [
    memoryItem({
      id: "v-1",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "I live in Berlin",
    }),
    memoryItem({
      id: "v-2",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "My dog is named Rex",
    }),
  ],
  hypotheses: [
    memoryItem({
      id: "h-1",
      kind: "claim",
      lifecycle: "inferred",
      channel: "hypotheses",
      content: "Prefers dark roast",
    }),
  ],
  procedures: [],
  conflicts: [
    memoryItem({
      id: "c-1",
      kind: "claim",
      lifecycle: "contested",
      channel: "conflicts",
      content: "Conflicting city claim",
    }),
  ],
  conversation: [
    memoryItem({
      id: "ep-1",
      kind: "episode",
      lifecycle: "observed",
      channel: "facts",
      content: "Secret verbatim turn text",
    }),
  ],
});

function renderForget(queryClient?: QueryClient) {
  const client =
    queryClient ??
    new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/forget"]}>
          <AuthProvider>
            <Routes>
              <Route path="/forget" element={<Forget />} />
              <Route path="/chat" element={<h1>Chat destination</h1>} />
            </Routes>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>,
    ),
  };
}

const PASSING_RESULT: ForgetResult = {
  request_id: "11111111-1111-1111-1111-111111111111",
  cleared_chat_sessions: 2,
  failed_chat_sessions: 0,
  receipt: {
    deletion_epoch: 5,
    deleted_versions: 8,
    dependents: 3,
    retired_dependents: 2,
    rederived_dependents: 1,
    deleted_turns: 4,
    deleted_entities: 2,
    deleted_mentions: 6,
  },
  checks: {
    memory_list_empty: true,
    export_artifact_count: 0,
    old_item_not_found: true,
    chat_history_cleared: true,
  },
};

const NEW_SESSION_RESPONSE = {
  session_id: "s-2",
  name: "",
  token: {
    access_token: "session-tok-2",
    token_type: "bearer",
    expires_at: "2099-01-01T00:00:00Z",
  },
};

function forgetApi(
  memory: MemoryView = POPULATED_MEMORY,
  overrides: Record<
    string,
    ReturnType<typeof json> | ((call: StubCall) => ReturnType<typeof json>)
  > = {},
) {
  let currentMemory = memory;
  return stubApi({
    "GET /api/v1/memory/": () => json(200, currentMemory),
    "POST /api/v1/memory/forget": () => {
      currentMemory = memoryView();
      return json(200, PASSING_RESULT);
    },
    "POST /api/v1/auth/session": json(200, NEW_SESSION_RESPONSE),
    ...overrides,
  });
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

describe("Forget slow-engine notice", () => {
  it("keeps double-submit protection without a slow-engine notice while starting the new chat", async () => {
    forgetApi();
    let finishSession!: () => void;
    const session = new Promise<
      Awaited<ReturnType<typeof authApi.createSession>>
    >((resolve) => {
      finishSession = () => resolve(NEW_SESSION_RESPONSE);
    });
    const createSession = vi
      .spyOn(authApi, "createSession")
      .mockReturnValueOnce(session);
    renderForget();
    await screen.findByTestId("count-known_facts");
    fireEvent.change(screen.getByLabelText(/Type DELETE to confirm/i), {
      target: { value: "DELETE" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Erase all memory" }));
    await waitFor(() => expect(createSession).toHaveBeenCalledOnce());
    vi.useFakeTimers();
    try {
      await act(() => vi.advanceTimersByTimeAsync(10_001));
      expect(
        screen.queryByText("The memory engine is slow to answer."),
      ).toBeNull();
      expect(screen.getByRole("button", { name: "Erasing…" })).toBeDisabled();
    } finally {
      vi.useRealTimers();
      await act(async () => finishSession());
    }
  });

  it.each(["listMemory", "forgetEverything"] as const)(
    "times a pending %s request and clears on failure",
    async (method) => {
      forgetApi();
      let reject!: (error: Error) => void;
      const pending = new Promise<never>((_, fail) => {
        reject = fail;
      });
      vi.spyOn(memoryApi, method).mockReturnValueOnce(pending);
      vi.useFakeTimers();
      try {
        renderForget();
        if (method === "forgetEverything") {
          await act(() => vi.advanceTimersByTimeAsync(1));
          fireEvent.change(screen.getByLabelText(/Type DELETE to confirm/i), {
            target: { value: "DELETE" },
          });
          fireEvent.click(
            screen.getByRole("button", { name: "Erase all memory" }),
          );
          await act(() => vi.advanceTimersByTimeAsync(1));
        }
        const notice = "The memory engine is slow to answer.";
        await act(() => vi.advanceTimersByTimeAsync(9_998));
        expect(screen.queryByText(notice)).toBeNull();
        await act(() => vi.advanceTimersByTimeAsync(2));
        expect(screen.getByText(notice)).toBeInTheDocument();
        await act(async () => {
          reject(new Error("engine unavailable"));
          await vi.advanceTimersByTimeAsync(1);
        });
        expect(screen.queryByText(notice)).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    },
  );
});

describe("Forget page before erasure", () => {
  it("shows counts per section without showing memory content, plus the chat-history warning", async () => {
    forgetApi();
    renderForget();

    const summary = await screen.findByRole("region", {
      name: "What will be erased",
    });

    expect(within(summary).getByText("Known facts")).toBeInTheDocument();
    expect(within(summary).getByTestId("count-known_facts")).toHaveTextContent(
      "2",
    );
    expect(within(summary).getByTestId("count-hypotheses")).toHaveTextContent(
      "1",
    );
    expect(within(summary).getByTestId("count-procedures")).toHaveTextContent(
      "0",
    );
    expect(within(summary).getByTestId("count-conflicts")).toHaveTextContent(
      "1",
    );
    expect(within(summary).getByTestId("count-conversation")).toHaveTextContent(
      "1",
    );

    expect(
      screen.getByText(
        "This also clears your chat history, so the assistant cannot read it back from the conversation.",
      ),
    ).toBeInTheDocument();

    // Content-free: stored memory text must never appear on the forget page.
    expect(screen.queryByText(/I live in Berlin/)).not.toBeInTheDocument();
    expect(screen.queryByText(/My dog is named Rex/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Secret verbatim turn text/),
    ).not.toBeInTheDocument();
  });

  it("enables the delete button only when the confirm field contains exactly DELETE", async () => {
    forgetApi();
    renderForget();
    const user = userEvent.setup();

    const input = await screen.findByLabelText(/Type DELETE to confirm/i);
    const deleteButton = screen.getByRole("button", {
      name: "Erase all memory",
    });

    expect(deleteButton).toBeDisabled();

    await user.type(input, "delete");
    expect(deleteButton).toBeDisabled();

    await user.clear(input);
    await user.type(input, "DELET");
    expect(deleteButton).toBeDisabled();

    await user.type(input, "E");
    expect(deleteButton).toBeEnabled();

    await user.type(input, " ");
    expect(deleteButton).toBeDisabled();

    await user.clear(input);
    await user.type(input, "DELETE");
    expect(deleteButton).toBeEnabled();
  });
});

describe("Forget erasure flow", () => {
  it("submits DELETE, renders receipt and checks, clears markers and caches, starts a new session, and opens /chat", async () => {
    recordMarker(SESSION.email, "I live in Berlin");
    const { calls } = forgetApi();
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 60_000 } },
    });
    client.setQueryData(
      ["chat", SESSION.sessionId],
      [{ role: "user", content: "I live in Berlin" }],
    );
    client.setQueryData(["memory", "detail", "v-1"], { id: "v-1" });
    const invalidateSpy = vi.spyOn(client, "invalidateQueries");

    renderForget(client);
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    const receiptRegion = await screen.findByRole("region", {
      name: "Erasure receipt",
    });
    expect(
      within(receiptRegion).getByTestId("receipt-deleted_versions"),
    ).toHaveTextContent("8");
    expect(
      within(receiptRegion).getByTestId("receipt-deletion_epoch"),
    ).toHaveTextContent("5");
    expect(
      within(receiptRegion).getByTestId("receipt-dependents"),
    ).toHaveTextContent("3");
    expect(
      within(receiptRegion).getByTestId("receipt-retired_dependents"),
    ).toHaveTextContent("2");
    expect(
      within(receiptRegion).getByTestId("receipt-rederived_dependents"),
    ).toHaveTextContent("1");
    expect(
      within(receiptRegion).getByTestId("receipt-deleted_turns"),
    ).toHaveTextContent("4");
    expect(
      within(receiptRegion).getByTestId("receipt-deleted_entities"),
    ).toHaveTextContent("2");
    expect(
      within(receiptRegion).getByTestId("receipt-deleted_mentions"),
    ).toHaveTextContent("6");
    expect(
      within(receiptRegion).getByTestId("receipt-cleared_chat_sessions"),
    ).toHaveTextContent("2");

    const checksRegion = screen.getByRole("region", {
      name: "After-erasure checks",
    });
    expect(
      within(checksRegion).getByTestId("check-memory_list_empty"),
    ).toHaveAttribute("data-status", "passed");
    expect(
      within(checksRegion).getByTestId("check-memory_list_empty"),
    ).toHaveTextContent("true");
    expect(
      within(checksRegion).getByTestId("check-export_artifact_count"),
    ).toHaveTextContent("0");
    expect(
      within(checksRegion).getByTestId("check-old_item_not_found"),
    ).toHaveTextContent("true");
    expect(
      within(checksRegion).getByTestId("check-chat_history_cleared"),
    ).toHaveTextContent("true");

    const forgetCall = calls.find((c) => c.path === "/api/v1/memory/forget");
    expect(forgetCall?.json).toEqual({ confirm: "DELETE" });
    expect(forgetCall?.headers.Authorization).toBe("Bearer user-tok");

    await waitFor(() => {
      expect(sessionStore.get().session?.sessionId).toBe("s-2");
      expect(sessionStore.get().session?.sessionToken).toBe("session-tok-2");
    });

    expect(readMarkers(SESSION.email)).toEqual([]);
    expect(client.getQueryData(["chat", SESSION.sessionId])).toBeUndefined();
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["memory"] });
    expect(screen.queryByText(/I live in Berlin/)).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Ask the assistant again" }),
    );
    expect(
      await screen.findByRole("heading", { name: "Chat destination" }),
    ).toBeInTheDocument();
  });

  it("renders zero counts and hides old_item_not_found when the user had no memory", async () => {
    forgetApi(memoryView(), {
      "POST /api/v1/memory/forget": json(200, {
        ...PASSING_RESULT,
        cleared_chat_sessions: 0,
        receipt: {
          deletion_epoch: 1,
          deleted_versions: 0,
          dependents: 0,
          retired_dependents: 0,
          rederived_dependents: 0,
          deleted_turns: 0,
          deleted_entities: 0,
          deleted_mentions: 0,
        },
        checks: {
          memory_list_empty: true,
          export_artifact_count: 0,
          old_item_not_found: null,
          chat_history_cleared: true,
        },
      }),
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    const receiptRegion = await screen.findByRole("region", {
      name: "Erasure receipt",
    });
    expect(
      within(receiptRegion).getByTestId("receipt-deleted_versions"),
    ).toHaveTextContent("0");

    const checksRegion = screen.getByRole("region", {
      name: "After-erasure checks",
    });
    expect(
      within(checksRegion).queryByTestId("check-old_item_not_found"),
    ).not.toBeInTheDocument();
    expect(
      within(checksRegion).queryByText(
        "An item that existed before is now not found",
      ),
    ).not.toBeInTheDocument();
    expect(
      within(checksRegion).getByTestId("check-memory_list_empty"),
    ).toHaveAttribute("data-status", "passed");
    expect(
      within(checksRegion).getByTestId("check-export_artifact_count"),
    ).toHaveAttribute("data-status", "passed");
  });

  it("renders failing checks in red with their actual observed values and never hides or rewrites them", async () => {
    forgetApi(POPULATED_MEMORY, {
      "POST /api/v1/memory/forget": json(200, {
        ...PASSING_RESULT,
        checks: {
          memory_list_empty: false,
          export_artifact_count: 2,
          old_item_not_found: false,
          chat_history_cleared: true,
        },
      }),
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    const checksRegion = await screen.findByRole("region", {
      name: "After-erasure checks",
    });
    const listRow = within(checksRegion).getByTestId("check-memory_list_empty");
    expect(listRow).toHaveAttribute("data-status", "failed");
    expect(listRow).toHaveTextContent("Failed");
    expect(listRow).toHaveTextContent("false");
    expect(listRow.className).toContain("text-destructive");

    const exportRow = within(checksRegion).getByTestId(
      "check-export_artifact_count",
    );
    expect(exportRow).toHaveAttribute("data-status", "failed");
    expect(exportRow).toHaveTextContent("Failed");
    expect(exportRow).toHaveTextContent("2");
    expect(exportRow.className).toContain("text-destructive");

    const oldRow = within(checksRegion).getByTestId("check-old_item_not_found");
    expect(oldRow).toHaveAttribute("data-status", "failed");
    expect(oldRow).toHaveTextContent("Failed");
    expect(oldRow).toHaveTextContent("false");
  });

  it("renders null engine checks as not verified rather than passed", async () => {
    forgetApi(POPULATED_MEMORY, {
      "POST /api/v1/memory/forget": json(200, {
        ...PASSING_RESULT,
        checks: {
          memory_list_empty: null,
          export_artifact_count: null,
          old_item_not_found: null,
          chat_history_cleared: true,
        },
      }),
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    const checksRegion = await screen.findByRole("region", {
      name: "After-erasure checks",
    });
    const listRow = within(checksRegion).getByTestId("check-memory_list_empty");
    expect(listRow).toHaveAttribute("data-status", "unverified");
    expect(listRow).toHaveTextContent("Not verified");
    expect(listRow).not.toHaveTextContent("Passed");
  });
});

describe("Forget error and incomplete-erasure handling", () => {
  it("shows the error banner and renders neither receipt nor checks when the engine host is stopped", async () => {
    recordMarker(SESSION.email, "I live in Berlin");
    forgetApi(POPULATED_MEMORY, {
      "POST /api/v1/memory/forget": json(502, {
        detail: { code: "engine_unavailable", detail: null },
      }),
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not erase memory");
    expect(alert).toHaveTextContent("The memory engine is unavailable.");
    expect(alert).toHaveTextContent("engine_unavailable");

    expect(
      screen.queryByRole("region", { name: "Erasure receipt" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "After-erasure checks" }),
    ).not.toBeInTheDocument();
    expect(sessionStore.get().session?.sessionId).toBe("s-1");
    expect(readMarkers(SESSION.email)).toHaveLength(1);
  });

  it("reports incomplete erasure when chat clearing fails and lets the user retry idempotently", async () => {
    let attempts = 0;
    forgetApi(POPULATED_MEMORY, {
      "POST /api/v1/memory/forget": () => {
        attempts += 1;
        return attempts === 1
          ? json(200, {
              ...PASSING_RESULT,
              cleared_chat_sessions: 1,
              failed_chat_sessions: 1,
              checks: {
                ...PASSING_RESULT.checks,
                chat_history_cleared: false,
              },
            })
          : json(200, {
              ...PASSING_RESULT,
              cleared_chat_sessions: 1,
              failed_chat_sessions: 0,
              receipt: {
                ...PASSING_RESULT.receipt,
                deleted_versions: 0,
              },
              checks: {
                memory_list_empty: true,
                export_artifact_count: 0,
                old_item_not_found: null,
                chat_history_cleared: true,
              },
            });
      },
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    expect(
      await screen.findByText(
        "Not complete: a chat history could not be cleared",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/forgotten/i)).not.toBeInTheDocument();
    expect(
      screen.queryByText("Memory and chat history erased"),
    ).not.toBeInTheDocument();
    expect(
      screen.getByTestId("receipt-failed_chat_sessions"),
    ).toHaveTextContent("1");
    expect(screen.getByTestId("check-chat_history_cleared")).toHaveAttribute(
      "data-status",
      "failed",
    );

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(
      await screen.findByText("Memory and chat history erased"),
    ).toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(screen.getByTestId("check-chat_history_cleared")).toHaveAttribute(
      "data-status",
      "passed",
    );
  });

  it("keeps the receipt visible and offers session retry if starting a fresh chat session fails", async () => {
    let sessionAttempts = 0;
    forgetApi(POPULATED_MEMORY, {
      "POST /api/v1/auth/session": () => {
        sessionAttempts += 1;
        return sessionAttempts === 1
          ? json(500, { detail: "session service unavailable" })
          : json(200, NEW_SESSION_RESPONSE);
      },
    });

    renderForget();
    const user = userEvent.setup();

    await user.type(
      await screen.findByLabelText(/Type DELETE to confirm/i),
      "DELETE",
    );
    await user.click(screen.getByRole("button", { name: "Erase all memory" }));

    expect(
      await screen.findByRole("region", { name: "Erasure receipt" }),
    ).toBeInTheDocument();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not start a fresh chat session");
    expect(alert).toHaveTextContent("session service unavailable");

    expect(
      screen.queryByText(/A fresh chat session is ready\./),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText(
        "Every after-erasure check passed. Start a fresh chat session above before chatting again.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Ask the assistant again" }),
    ).toBeDisabled();

    await user.click(
      screen.getByRole("button", { name: "Start fresh session" }),
    );
    await waitFor(() => {
      expect(sessionStore.get().session?.sessionId).toBe("s-2");
    });
    expect(sessionAttempts).toBe(2);
    expect(
      await screen.findByText(
        "Every after-erasure check passed. A fresh chat session is ready.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Ask the assistant again" }),
    ).toBeEnabled();
  });

  it("does not submit erasure when pressing Enter with an incomplete confirmation word", async () => {
    const { calls } = forgetApi();
    renderForget();
    const user = userEvent.setup();

    const input = await screen.findByLabelText(/Type DELETE to confirm/i);
    await user.type(input, "DELET{Enter}");

    expect(
      calls.filter((call) => call.path === "/api/v1/memory/forget"),
    ).toHaveLength(0);
  });
});
