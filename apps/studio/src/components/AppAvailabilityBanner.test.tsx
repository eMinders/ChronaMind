import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppAvailabilityBanner } from "./AppAvailabilityBanner";

function renderBanner() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <AppAvailabilityBanner />
    </QueryClientProvider>,
  );
}

describe("AppAvailabilityBanner", () => {
  afterEach(() => vi.restoreAllMocks());

  it("shows an application outage and retry action", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("offline"));
    renderBanner();
    expect(
      await screen.findByText("Application unavailable"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("refreshes engine health after an outage recovers", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: 0 } },
    });
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ status: "up" }), { status: 200 }),
      );
    render(
      <QueryClientProvider client={client}>
        <AppAvailabilityBanner />
      </QueryClientProvider>,
    );
    await screen.findByText("Application unavailable");
    await client.invalidateQueries({ queryKey: ["app-availability"] });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await vi.waitFor(() =>
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ["memory-health"] }),
    );
  });

  it("stays hidden when the app availability endpoint is healthy", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ status: "up" }), { status: 200 }),
    );
    renderBanner();
    await vi.waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    expect(
      screen.queryByText("Application unavailable"),
    ).not.toBeInTheDocument();
  });
});
