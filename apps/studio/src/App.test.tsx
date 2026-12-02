import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sessionStore } from "@/auth/sessionStore";
import { json, stubApi } from "@/test/apiStub";
import { App, AppRoutes } from "./App";

const EMPTY_MEMORY_VIEW = {
  known_facts: [],
  hypotheses: [],
  procedures: [],
  conflicts: [],
  conversation: [],
};

const TEST_SESSION = {
  email: "demo@chronamind.test",
  userToken: "user-token",
  sessionToken: "session-token",
  sessionId: "session-1",
};

function renderRoute(initialPath: string, devMode: boolean) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });

  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialPath]}>
        <AppRoutes devMode={devMode} availability={false} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("App", () => {
  beforeEach(() => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ engine: "up" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  });

  afterEach(() => {
    sessionStore.signOut();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("sends a signed-out visitor from the start page to sign in, never to a public page", () => {
    render(<App />);

    expect(
      screen.getByRole("tablist", { name: "Account" }),
    ).toBeInTheDocument();
    // the former public placeholder page is gone
    expect(
      screen.queryByText("Select a workspace view from the navigation rail."),
    ).not.toBeInTheDocument();
  });

  it("opens Chat as the start page when signed in", async () => {
    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/chatbot/messages": json(200, { messages: [] }),
      "GET /api/v1/memory/": json(200, EMPTY_MEMORY_VIEW),
    });
    sessionStore.signIn(TEST_SESSION);

    renderRoute("/", false);
    expect(
      await screen.findByRole("button", { name: "Send" }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("region", { name: "Memory" }),
    ).toBeInTheDocument();
  });

  it("routes /dev/components only when devMode is true and renders every component including Arabic dir='auto'", () => {
    renderRoute("/dev/components", true);

    const main = screen.getByRole("main");

    expect(
      within(main).getByRole("heading", { name: "Component Gallery" }),
    ).toBeInTheDocument();

    const arabicSample = within(main).getByText("أنا ساكن في برلين");
    expect(arabicSample).toHaveAttribute("dir", "auto");

    expect(
      within(main).getAllByText(
        "Nothing proposes hypotheses until the reasoning layer (W5).",
      ).length,
    ).toBeGreaterThan(0);
    expect(within(main).getByText("Engine up")).toBeInTheDocument();
    expect(within(main).getByText("Engine down")).toBeInTheDocument();
    expect(within(main).getByText("Engine status unknown")).toBeInTheDocument();
    expect(within(main).getByText("LIVE")).toBeInTheDocument();
    expect(
      within(main).getByText("DEMO DATA — synthesized fixtures"),
    ).toBeInTheDocument();
  });

  it("does not expose /dev/components when devMode is false", () => {
    renderRoute("/dev/components", false);

    expect(
      screen.queryByRole("heading", { name: "Component Gallery" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Page not found" }),
    ).toBeInTheDocument();
  });

  it("renders /about publicly without requiring sign-in", () => {
    renderRoute("/about", false);

    const main = screen.getByRole("main");
    expect(
      within(main).getByRole("heading", { name: "Evidence and status" }),
    ).toBeInTheDocument();
    expect(
      within(main).getByRole("heading", { name: "System architecture" }),
    ).toBeInTheDocument();
    expect(
      within(main).getByRole("heading", { name: "Measured results" }),
    ).toBeInTheDocument();
  });

  it("guards /time behind auth and renders Time Travel when signed in", async () => {
    const first = renderRoute("/time", false);
    expect(
      screen.getByRole("tablist", { name: "Account" }),
    ).toBeInTheDocument();
    first.unmount();

    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, EMPTY_MEMORY_VIEW),
    });
    sessionStore.signIn(TEST_SESSION);

    renderRoute("/time", false);
    const main = screen.getByRole("main");
    expect(
      await within(main).findByRole("heading", { name: "Time Travel" }),
    ).toBeInTheDocument();
  });

  it("guards /forget behind auth and renders Forget me when signed in", async () => {
    const first = renderRoute("/forget", false);
    expect(
      screen.getByRole("tablist", { name: "Account" }),
    ).toBeInTheDocument();
    first.unmount();

    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, EMPTY_MEMORY_VIEW),
    });
    sessionStore.signIn(TEST_SESSION);

    renderRoute("/forget", false);
    const main = screen.getByRole("main");
    expect(
      await within(main).findByRole("heading", { name: "Forget me" }),
    ).toBeInTheDocument();
    expect(
      await within(main).findByTestId("count-known_facts"),
    ).toHaveTextContent("0");
  });

  it("after a sign-out, the next sign-in lands on Chat, not the previous user's last page", async () => {
    const user = userEvent.setup();
    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, EMPTY_MEMORY_VIEW),
      "POST /api/v1/auth/login": json(200, {
        access_token: "user-token-2",
        token_type: "bearer",
        expires_at: "2027-01-01T00:00:00Z",
      }),
      "POST /api/v1/auth/session": json(200, {
        session_id: "session-2",
        name: "",
        token: {
          access_token: "session-token-2",
          expires_at: "2027-01-01T00:00:00Z",
        },
      }),
      "GET /api/v1/chatbot/messages": json(200, { messages: [] }),
    });
    sessionStore.signIn(TEST_SESSION);

    // The first user is on /forget when they sign out.
    renderRoute("/forget", false);
    expect(
      await screen.findByRole("heading", { name: "Forget me" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Sign out" }));

    // The second user signs in on the same tab.
    await user.click(screen.getByRole("tab", { name: "Sign in" }));
    await user.type(screen.getByLabelText("Email"), "second@example.com");
    await user.type(screen.getByLabelText("Password"), "second-pass"); // pragma: allowlist secret
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // The sign-out goes to /login without a `from`, so the new user starts
    // on Chat — never on a page that belonged to the previous user's session.
    expect(
      await screen.findByRole("button", { name: "Send" }),
    ).toBeInTheDocument();
  });

  it("a fresh visitor who opens a held-claim link lands on that claim after signing in", async () => {
    // A fresh visitor means a new page load (no session in storage, no
    // sign-out reason) — the previous test's teardown sign-out must not leak
    // into this one.
    sessionStore.signOut();
    sessionStore.reload();
    const user = userEvent.setup();
    stubApi({
      "GET /api/v1/memory/health": json(200, { engine: "up" }),
      "GET /api/v1/memory/": json(200, EMPTY_MEMORY_VIEW),
      "GET /api/v1/memory/claim-1": json(200, {
        id: "claim-1",
        kind: "claim",
        channel: "conflicts",
        lifecycle: "inferred",
        verification: "none",
        content: "Layla is thinking of taking a new job in Berlin",
        sources: [],
        conflict_sides: [],
      }),
      "GET /api/v1/memory/claim-1/provenance": json(200, {
        edges: [],
        depth_limited: false,
      }),
      "POST /api/v1/auth/login": json(200, {
        access_token: "user-token-2",
        token_type: "bearer",
        expires_at: "2027-01-01T00:00:00Z",
      }),
      "POST /api/v1/auth/session": json(200, {
        session_id: "session-2",
        name: "",
        token: {
          access_token: "session-token-2",
          expires_at: "2027-01-01T00:00:00Z",
        },
      }),
    });

    // Nobody is signed in: the printed claim link, opened in a fresh tab.
    renderRoute("/memory/claim-1", false);
    expect(
      await screen.findByRole("tablist", { name: "Account" }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Sign in" }));
    await user.type(screen.getByLabelText("Email"), "layla@example.com");
    await user.type(screen.getByLabelText("Password"), "layla-pass"); // pragma: allowlist secret
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    // The claim's content is only rendered in the detail drawer, so finding
    // it proves the sign-in returned to /memory/claim-1, not Chat.
    expect(
      await screen.findByText(
        "Layla is thinking of taking a new job in Berlin",
      ),
    ).toBeInTheDocument();
  });
});
