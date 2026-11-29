import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArchitectureDiagram } from "@/content/ArchitectureDiagram";
import { AppShell } from "@/layout/AppShell";
import { About } from "./About";

const EMOJI_OR_SYMBOL_RE = /[\p{Extended_Pictographic}\p{So}]/u;

function renderAboutInShell() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });

  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/about"]}>
        <AppShell>
          <About />
        </AppShell>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("ArchitectureDiagram", () => {
  it("draws Tier B cognition and Personal Digital Twin as dashed and labelled Planned", () => {
    const { container } = render(<ArchitectureDiagram />);

    const svg = screen.getByRole("img", { name: /chronamind architecture/i });
    expect(svg.tagName.toLowerCase()).toBe("svg");

    const tierB = container.querySelector('[data-node="tier-b-cognition"]');
    expect(tierB).not.toBeNull();
    expect(
      tierB?.querySelector("rect")?.getAttribute("stroke-dasharray"),
    ).toBeTruthy();
    expect(tierB?.textContent).toContain("Planned");

    const pdt = container.querySelector('[data-node="personal-digital-twin"]');
    expect(pdt).not.toBeNull();
    expect(
      pdt?.querySelector("rect")?.getAttribute("stroke-dasharray"),
    ).toBeTruthy();
    expect(pdt?.textContent).toContain("Planned");

    for (const id of [
      "fastapi-agent",
      "engine-host",
      "tier-a-substrate",
      "postgresql",
    ]) {
      const node = container.querySelector(`[data-node="${id}"]`);
      expect(node).not.toBeNull();
      expect(
        node?.querySelector("rect")?.getAttribute("stroke-dasharray"),
      ).toBeNull();
    }
  });
});

describe("About page", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders with the app stopped and shows Engine status unknown in the health line", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(
      new TypeError("Failed to fetch"),
    );

    renderAboutInShell();

    expect(
      await screen.findByText("Engine status unknown"),
    ).toBeInTheDocument();

    const main = screen.getByRole("main");
    expect(
      within(main).getByRole("heading", { name: "Evidence and status" }),
    ).toBeInTheDocument();
    expect(
      within(main).getByRole("img", { name: /chronamind architecture/i }),
    ).toBeInTheDocument();
  });

  it("displays measured results, N, split, source, and the non-confirmatory notice", () => {
    render(<About />);

    const table = screen.getByRole("table", { name: /measured results/i });
    const rows = within(table).getAllByRole("row");
    // 1 header row + 5 result rows
    expect(rows).toHaveLength(6);

    const tableText = table.textContent ?? "";
    expect(tableText).toContain("0/20");
    expect(tableText).toContain("20/20");
    expect(tableText).toContain("0.168");
    expect(tableText).toContain("0.882");
    expect(tableText).toContain("0.765");
    expect(tableText).toContain("0.726");
    expect(tableText).toContain("0.982");
    expect(tableText).toContain("0.393");
    expect(tableText).toContain("0.125 to 0");
    expect(tableText).toContain("8 no-match questions");
    expect(tableText).toContain("63,488");
    expect(tableText).toContain("development split");
    expect(tableText).toContain("engineering measurement");
    expect(tableText).toContain("SHOWCASE.md §8.2");

    expect(
      screen.getByText("No confirmatory experiment has been run yet."),
    ).toBeInTheDocument();
  });

  it("renders the status legend with words only and lists W4 to W8 under Not yet built", () => {
    render(<About />);

    const legendSection = screen.getByRole("region", {
      name: /status legend/i,
    });
    expect(within(legendSection).getByText("Implemented")).toBeInTheDocument();
    expect(within(legendSection).getByText("Partial")).toBeInTheDocument();
    expect(within(legendSection).getByText("Planned")).toBeInTheDocument();
    expect(
      within(legendSection).getByText("Research design"),
    ).toBeInTheDocument();
    expect(EMOJI_OR_SYMBOL_RE.test(legendSection.textContent ?? "")).toBe(
      false,
    );

    const plannedSection = screen.getByRole("region", {
      name: /not yet built/i,
    });
    const items = within(plannedSection).getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items.map((item) => item.textContent?.slice(0, 2))).toEqual([
      "W4",
      "W5",
      "W6",
      "W7",
      "W8",
    ]);
  });
});
