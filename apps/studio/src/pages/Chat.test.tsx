import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { memoryItem, memoryView } from "@/api/samples";
import type { MemoryView } from "@/api/types";
import { AppRoutes } from "@/App";
import { AUTH_STORAGE_KEY, sessionStore } from "@/auth/sessionStore";
import { readMarkers } from "@/features/chat/turnMarkers";
import { json, sse, stubApi, type StubCall } from "@/test/apiStub";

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
const BERLIN_TURN = memoryItem({
  id: "ep-1",
  kind: "episode",
  lifecycle: "observed",
  channel: "facts",
  content: "I live in Berlin",
});
const PARIS_TURN = memoryItem({
  id: "ep-2",
  kind: "episode",
  lifecycle: "observed",
  channel: "facts",
  content: "I moved to Paris last week",
});

const BEFORE = memoryView({
  known_facts: [BERLIN_FACT],
  conversation: [BERLIN_TURN],
});
const AFTER = memoryView({
  known_facts: [PARIS_FACT],
  conversation: [BERLIN_TURN, PARIS_TURN],
});

const HISTORY = [
  { role: "user", content: "I live in Berlin" },
  { role: "assistant", content: "Noted, Berlin." },
];

function renderChat() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/chat"]}>
        <AppRoutes devMode={false} availability={false} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

/** A chat API whose memory answers BEFORE until a message is sent, then AFTER. */
function chatApi(
  overrides: Record<
    string,
    ReturnType<typeof json> | ((call: StubCall) => ReturnType<typeof json>)
  > = {},
) {
  let memory: MemoryView = BEFORE;
  return stubApi({
    "GET /api/v1/memory/health": json(200, { engine: "up" }),
    "GET /api/v1/chatbot/messages": json(200, { messages: HISTORY }),
    "GET /api/v1/memory/": () => json(200, memory),
    "POST /api/v1/chatbot/chat/stream": () => {
      memory = AFTER;
      return sse([
        { content: "Got it, ", done: false },
        { content: "Paris.", done: false },
        { content: "", done: true },
      ]);
    },
    ...overrides,
  });
}

beforeEach(() => {
  vi.stubEnv("VITE_CHAT_STREAMING", undefined);
  sessionStorage.clear();
  sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(SESSION));
  sessionStore.reload();
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Chat", () => {
  it.each([401, 422])(
    "expires the stored session after a rejected stream token (%i)",
    async (status) => {
      const { fetchMock } = chatApi();
      renderChat();
      await screen.findByText("Noted, Berlin.");
      fetchMock.mockResolvedValueOnce(
        new Response(null, {
          status,
          headers: { "WWW-Authenticate": "Bearer" },
        }),
      );
      await userEvent
        .setup()
        .click(screen.getByRole("button", { name: "Where do I live?" }));
      await waitFor(() =>
        expect(sessionStore.get()).toEqual({
          session: null,
          signedOutReason: "expired",
        }),
      );
      expect(sessionStorage.getItem(AUTH_STORAGE_KEY)).toBeNull();
    },
  );

  it("cancels the active send when leaving the page", async () => {
    const { fetchMock } = chatApi();
    const page = renderChat();
    await screen.findByText("Noted, Berlin.");
    const cancel = vi.fn();
    fetchMock.mockResolvedValueOnce(
      new Response(new ReadableStream({ cancel })),
    );
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Where do I live?" }));
    page.unmount();
    await waitFor(() => expect(cancel).toHaveBeenCalledOnce());
  });

  it("restores the session's history with the session token", async () => {
    const { calls } = chatApi();
    renderChat();

    expect(await screen.findByText("Noted, Berlin.")).toBeInTheDocument();
    const history = calls.find((c) => c.path === "/api/v1/chatbot/messages");
    expect(history?.headers.Authorization).toBe("Bearer session-tok");
  });

  it("recovers earlier turns after a successful send when loading history failed", async () => {
    let loads = 0;
    chatApi({
      "GET /api/v1/chatbot/messages": () =>
        ++loads === 1
          ? json(500, {})
          : json(200, {
              messages: [
                ...HISTORY,
                { role: "user", content: "Where do I live?" },
                { role: "assistant", content: "Got it, Paris." },
              ],
            }),
    });
    renderChat();
    await screen.findByText("Couldn't load the conversation");
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Where do I live?" }));
    expect(await screen.findByText("Noted, Berlin.")).toBeInTheDocument();
    expect(screen.getAllByText("Got it, Paris.")).toHaveLength(1);
  });

  it("reconciles a history read that finished before the terminal frame", async () => {
    const question = "Where do I live?";
    const latest = [
      ...HISTORY,
      { role: "user", content: question },
      { role: "assistant", content: "Berlin." },
    ];
    let persisted = false;
    let finish!: () => void;
    const { fetchMock } = chatApi({
      "GET /api/v1/chatbot/messages": () =>
        json(200, { messages: persisted ? latest : HISTORY }),
    });
    const { client } = renderChat();
    await screen.findByText("Noted, Berlin.");
    fetchMock.mockResolvedValueOnce(
      new Response(
        new ReadableStream({
          start(controller) {
            const encoder = new TextEncoder();
            controller.enqueue(
              encoder.encode('data: {"content":"Berlin.","done":false}\n\n'),
            );
            finish = () => {
              controller.enqueue(
                encoder.encode('data: {"content":"","done":true}\n\n'),
              );
              controller.close();
            };
          },
        }),
      ),
    );
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: question }));
    persisted = true;
    await act(() =>
      client.refetchQueries({ queryKey: ["chat", SESSION.sessionId] }),
    );
    expect(screen.getAllByText("Berlin.")).toHaveLength(1);
    await act(async () => finish());
    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getAllByText("Berlin.")).toHaveLength(1);
  });

  it("sends only the new message, shows the reply and clears the box", async () => {
    const { calls } = chatApi();
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();

    await user.type(
      screen.getByLabelText("Message"),
      "I moved to Paris last week",
    );
    await user.click(screen.getByRole("button", { name: "Send" }));

    // The reply streams in, then commits; the box clears on success. Wait for
    // that commit before asserting, so we read the stable message, not the
    // transient streaming bubble that becomes it.
    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getByText("Got it, Paris.")).toBeInTheDocument();
    const send = calls.find((c) => c.path === "/api/v1/chatbot/chat/stream");
    expect(send?.json).toEqual({
      messages: [{ role: "user", content: "I moved to Paris last week" }],
    });
    expect(send?.headers.Authorization).toBe("Bearer session-tok");
  });

  it("keeps the draft and retries the original prompt when Ask again fails", async () => {
    const { calls, fetchMock } = chatApi();
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Message"), "A different question");
    fetchMock.mockResolvedValueOnce(
      Response.json({ detail: "unavailable" }, { status: 500 }),
    );
    await user.click(
      screen.getByRole("button", { name: "Ask again as a new turn" }),
    );
    await user.click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(screen.getAllByTestId("assistant-message")).toHaveLength(2),
    );
    await screen.findByText("Got it, Paris.");
    expect(screen.getByText("Noted, Berlin.")).toBeInTheDocument();
    expect(screen.getAllByTestId("user-message")).toHaveLength(2);
    expect(screen.getByLabelText("Message")).toHaveValue(
      "A different question",
    );
    expect(readMarkers(SESSION.email)).toHaveLength(1);
    expect(calls.find((c) => c.path.endsWith("/stream"))?.json).toEqual({
      messages: [{ role: "user", content: "I live in Berlin" }],
    });
  });

  it("uses full server history when streaming is disabled and retries only on request", async () => {
    vi.stubEnv("VITE_CHAT_STREAMING", "false");
    const question = "Where do I live?";
    const { calls, fetchMock } = chatApi({
      "POST /api/v1/chatbot/chat": json(500, { detail: "model failed" }),
    });
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: question }));
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.getByLabelText("Message")).toHaveValue(question);
    expect(calls.filter((call) => call.method === "POST")).toMatchObject([
      {
        path: "/api/v1/chatbot/chat",
        headers: { Authorization: "Bearer session-tok" },
        json: { messages: [{ role: "user", content: question }] },
      },
    ]);

    let finishReply!: (response: Response) => void;
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          finishReply = resolve;
        }),
    );
    await user.click(retry);
    expect(
      screen.getByLabelText("The assistant is thinking"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toBeDisabled();
    finishReply(
      Response.json({
        messages: [
          ...HISTORY,
          { role: "assistant", content: "Previously unseen turn" },
          { role: "user", content: question },
          { role: "assistant", content: "Berlin." },
        ],
      }),
    );
    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getByText("Previously unseen turn")).toBeInTheDocument();
    expect(screen.getAllByText("Noted, Berlin.")).toHaveLength(1);
    expect(screen.getAllByTestId("user-message")).toHaveLength(2);
    expect(readMarkers(SESSION.email)).toHaveLength(1);
  });

  it("one click on a suggestion sends it, and the send time is kept for Time Travel", async () => {
    const { calls } = chatApi();
    renderChat();
    await screen.findByText("Noted, Berlin.");

    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "انتقلت إلى باريس" }));

    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getByText("Got it, Paris.")).toBeInTheDocument();
    const send = calls.find((c) => c.path === "/api/v1/chatbot/chat/stream");
    expect(send?.json).toEqual({
      messages: [{ role: "user", content: "انتقلت إلى باريس" }],
    });
    expect(readMarkers(SESSION.email).map((m) => m.text)).toEqual([
      "انتقلت إلى باريس",
    ]);
  });

  it("a failed reply keeps the typed text and offers Retry", async () => {
    chatApi({
      "POST /api/v1/chatbot/chat/stream": json(500, {
        detail: "llm call timed out",
      }),
    });
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Message"), "Where do I live?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    // A 5xx from the chat route is shown as a plain sentence, not the
    // server's raw text (the old behaviour showed "llm call timed out").
    expect(
      await screen.findByText(
        "The assistant couldn't answer right now. Try again.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("Where do I live?");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("a 5xx reply failure shows a plain sentence, not the server's raw text", async () => {
    chatApi({
      "POST /api/v1/chatbot/chat/stream": json(500, {
        detail:
          "failed to get llm response after trying all models: groq answered 429",
      }),
    });
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Message"), "Where do I live?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByText(
        "The assistant couldn't answer right now. Try again.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/failed to get llm response/),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("Where do I live?");
  });

  it("a mid-stream failure shows a plain sentence, not the raw exception", async () => {
    // The stream starts, then the server ends it with the raw exception as the
    // final done-chunk (there is no error marker; issue #380). That raw text
    // must never reach the user.
    chatApi({
      "POST /api/v1/chatbot/chat/stream": sse([
        { content: "Let me check that ", done: false },
        {
          content:
            "failed to get llm response after trying all models: groq answered 429",
          done: true,
        },
      ]),
    });
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();

    await user.type(screen.getByLabelText("Message"), "Where do I live?");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByText(
        "The assistant couldn't answer right now. Try again.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/failed to get llm response/),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByLabelText("Message")).toHaveValue("Where do I live?");
  });

  it.each([
    [502, null],
    [503, null],
    [502, { detail: "Bad Gateway" }],
  ])(
    "a bare %i on send still says the server can't be reached, not an assistant sentence",
    async (status, body) => {
      chatApi({
        "POST /api/v1/chatbot/chat/stream": json(status, body),
      });
      renderChat();
      await screen.findByText("Noted, Berlin.");
      const user = userEvent.setup();

      await user.type(screen.getByLabelText("Message"), "Where do I live?");
      await user.click(screen.getByRole("button", { name: "Send" }));

      expect(
        await screen.findByText("Can't reach the server. Is the app running?"),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(
          "The assistant couldn't answer right now. Try again.",
        ),
      ).not.toBeInTheDocument();
    },
  );
});

describe("The memory panel", () => {
  it("shows known facts apart from the verbatim conversation record", async () => {
    chatApi();
    renderChat();

    const panel = await screen.findByRole("region", { name: "Memory" });
    const facts = await within(panel).findByRole("region", {
      name: "Known facts",
    });
    expect(within(facts).getByText("I live in Berlin")).toBeInTheDocument();
    expect(within(panel).getByTestId("conversation-record")).toHaveTextContent(
      "I live in Berlin",
    );
  });

  it("after a reply, refreshes until the move shows: one Paris fact, Berlin gone from known facts", async () => {
    chatApi();
    renderChat();
    const panel = await screen.findByRole("region", { name: "Memory" });
    const before = await within(panel).findByRole("region", {
      name: "Known facts",
    });
    await within(before).findByText("I live in Berlin");

    await userEvent
      .setup()
      .click(
        screen.getByRole("button", { name: "I moved to Paris last week" }),
      );
    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );

    await waitFor(
      () => {
        const facts = within(panel).getByRole("region", {
          name: "Known facts",
        });
        expect(within(facts).getAllByTestId("memory-item")).toHaveLength(1);
        expect(facts).toHaveTextContent("I moved to Paris last week");
        expect(facts).not.toHaveTextContent("I live in Berlin");
      },
      { timeout: 5_000 },
    );
    expect(within(panel).getByTestId("conversation-record")).toHaveTextContent(
      "I live in Berlin",
    );
  });

  it("an unavailable engine shows in the panel while the chat keeps working", async () => {
    chatApi({
      "GET /api/v1/memory/": json(502, {
        detail: { code: "engine_unavailable", detail: null },
      }),
    });
    renderChat();

    expect(
      await screen.findByText("The memory engine is unavailable."),
    ).toBeInTheDocument();
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Where do I live?" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getByText("Got it, Paris.")).toBeInTheDocument();
  });

  it("clicking a memory opens its detail drawer", async () => {
    chatApi({
      ["GET /api/v1/memory/" + BERLIN_FACT.id]: json(200, BERLIN_FACT),
    });
    renderChat();
    const panel = await screen.findByRole("region", { name: "Memory" });

    const facts = await within(panel).findByRole("region", {
      name: "Known facts",
    });
    await userEvent.setup().click(within(facts).getByTestId("memory-item"));

    expect(
      await within(
        await screen.findByRole("dialog", { name: "Memory detail" }),
      ).findByText(BERLIN_FACT.content),
    ).toBeInTheDocument();
  });
});

describe("Retrying a failed message", () => {
  it("does not record a second Time Travel marker for the same message", async () => {
    let attempts = 0;
    chatApi({
      "POST /api/v1/chatbot/chat/stream": () => {
        attempts += 1;
        return attempts === 1
          ? sse([
              { content: "Partial reply", done: false },
              { content: "synthetic model failure", done: true },
            ])
          : sse([
              { content: "Recovered.", done: false },
              { content: "", done: true },
            ]);
      },
    });
    renderChat();
    await screen.findByText("Noted, Berlin.");
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Where do I live?" }));
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(attempts).toBe(1);
    expect(screen.queryByText("Partial reply")).not.toBeInTheDocument();
    expect(
      screen.queryByText("synthetic model failure"),
    ).not.toBeInTheDocument();
    await user.click(retry);

    await waitFor(() =>
      expect(screen.getByLabelText("Message")).toHaveValue(""),
    );
    expect(screen.getByText("Recovered.")).toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(readMarkers(SESSION.email).map((m) => m.text)).toEqual([
      "Where do I live?",
    ]);
  });
});
