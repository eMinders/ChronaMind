import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppShell } from "./AppShell";

function renderShell(
  options: {
    initialPath?: string;
    demoMode?: "live" | "mock";
  } = {},
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });

  vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify({ engine: "up" }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );

  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[options.initialPath ?? "/chat"]}>
        <AppShell demoMode={options.demoMode}>
          <p>Main screen body</p>
        </AppShell>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AppShell", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("renders the navigation rail in exact order with keyboard-reachable links and visible focus ring", async () => {
    const user = userEvent.setup();
    renderShell();

    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    const links = within(nav).getAllByRole("link");

    expect(links.map((link) => link.textContent?.trim())).toEqual([
      "Chat",
      "Memory",
      "Time Travel",
      "Forget",
      "Evidence",
    ]);

    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/chat",
      "/memory",
      "/time",
      "/forget",
      "/about",
    ]);

    for (const link of links) {
      expect(link.className).toContain("focus-visible:ring-2");
    }

    links[0].focus();
    expect(links[0]).toHaveFocus();
    await user.tab();
    expect(links[1]).toHaveFocus();
  });

  it("shows the live mode and labels synthesized fixtures", async () => {
    vi.stubEnv("VITE_DEMO_MODE", "live");
    const { unmount } = renderShell();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(await screen.findByText("Engine up")).toBeInTheDocument();
    unmount();

    vi.stubEnv("VITE_DEMO_MODE", "mock");
    renderShell();
    expect(
      screen.getByText("DEMO DATA — synthesized fixtures"),
    ).toBeInTheDocument();
  });

  it.each([
    ["local_stub", "recorded with local model stub"],
    ["unspecified", "recorded rehearsal"],
  ])("labels recorded fixtures with model source %s", (model, label) => {
    vi.stubEnv("VITE_DEMO_MODE", "mock");
    vi.stubEnv("VITE_FIXTURE_SOURCE", "recorded");
    vi.stubEnv("VITE_FIXTURE_MODEL", model);
    renderShell();
    expect(screen.getByText(`DEMO DATA — ${label}`)).toBeInTheDocument();
  });

  it("presents the brand mark and wordmark in a sticky header", () => {
    renderShell();
    const header = screen.getByRole("banner");
    expect(header.querySelector("[data-brand-mark]")).not.toBeNull();
    expect(within(header).getByText(/ChronaMind/)).toBeInTheDocument();
    expect(header.className).toContain("sticky top-0");
  });

  it("marks the active item with a raised surface and a brand indicator, and tones the rest", () => {
    renderShell();
    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    const links = within(nav).getAllByRole("link");
    const classes = (element: Element) => element.className.split(" ");

    expect(classes(links[0])).toContain("bg-surface-2");
    expect(classes(links[0])).toContain("md:before:bg-primary");
    for (const link of links.slice(1)) {
      expect(classes(link)).not.toContain("md:before:bg-primary");
      expect(classes(link)).toContain("text-foreground-secondary");
    }
  });

  it("labels the desktop navigation rail", () => {
    renderShell();
    const nav = screen.getByRole("navigation", { name: "Primary navigation" });
    const caption = within(nav).getByText("Navigate");
    expect(caption).toHaveAttribute("aria-hidden", "true");
  });

  it("offers a skip link that jumps to the main content", () => {
    renderShell();
    const skip = screen.getByRole("link", { name: "Skip to content" });
    expect(skip).toHaveAttribute("href", "#main-content");
    const main = document.getElementById("main-content");
    expect(main?.tagName).toBe("MAIN");
  });
});
