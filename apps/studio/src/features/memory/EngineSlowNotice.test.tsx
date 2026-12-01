import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ENGINE_SLOW_MESSAGE } from "./engineSlow";
import { EngineSlowNotice } from "./EngineSlowNotice";

function PendingMemory({ answer }: { answer: Promise<string> }) {
  useQuery({ queryKey: ["memory", "u"], queryFn: () => answer });
  return <EngineSlowNotice />;
}

describe("EngineSlowNotice (D6)", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("appears once a memory request has waited 10 s and clears when the answer arrives", async () => {
    let resolve!: (value: string) => void;
    const answer = new Promise<string>((done) => (resolve = done));
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <PendingMemory answer={answer} />
      </QueryClientProvider>,
    );

    await act(() => vi.advanceTimersByTimeAsync(9_900));
    expect(screen.queryByText(ENGINE_SLOW_MESSAGE)).toBeNull();

    await act(() => vi.advanceTimersByTimeAsync(100));
    expect(screen.getByText(ENGINE_SLOW_MESSAGE)).toBeTruthy();

    await act(async () => {
      resolve("answered");
      await answer;
      // react-query delivers its state changes on a zero-delay timer, which fake timers hold until advanced
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.queryByText(ENGINE_SLOW_MESSAGE)).toBeNull();
  });
});
