import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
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
});
