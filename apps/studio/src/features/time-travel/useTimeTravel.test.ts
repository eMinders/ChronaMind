import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/api/client";
import { memoryItem, memoryView } from "@/api/samples";
import { json, stubApi } from "@/test/apiStub";
import {
  formatLocalInstant,
  isFuture,
  parseLocalDateTimeInput,
  sliderBounds,
  timeTravelErrorMessage,
  toInstant,
  toLocalDateTimeInput,
  useTimeTravel,
} from "./useTimeTravel";

function wrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("instant conversion and local display", () => {
  it("formats instants as ISO-8601 UTC with an explicit +00:00 offset", () => {
    const instant = new Date("2026-05-01T14:25:30.000Z");
    expect(toInstant(instant)).toBe("2026-05-01T14:25:30.000+00:00");
    expect(toInstant(instant)).not.toContain("Z");
  });

  it("displays a UTC instant in local time", () => {
    const utc = "2026-05-01T12:00:00+00:00";
    // Explicit non-UTC zone proves conversion out of UTC (12:00 UTC -> 15:00 in +03:00).
    const formatted = formatLocalInstant(utc, "en-GB", "Asia/Riyadh");
    expect(formatted).toContain("15:00:00");
    expect(formatted).not.toContain("12:00:00");
    expect(formatted).not.toContain("+00:00");

    // Default call formats in the runtime's local timezone.
    const date = new Date(utc);
    const localFormatted = formatLocalInstant(utc);
    const expectedLocal = new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "medium",
    }).format(date);
    expect(localFormatted).toBe(expectedLocal);
  });

  it("round-trips a local Date through datetime-local input formatting", () => {
    const local = new Date(2026, 4, 1, 9, 5, 7);
    const input = toLocalDateTimeInput(local);
    expect(input).toBe("2026-05-01T09:05:07");

    const parsed = parseLocalDateTimeInput(input);
    expect(parsed?.getTime()).toBe(local.getTime());

    const withoutSeconds = parseLocalDateTimeInput("2026-05-01T09:05");
    expect(withoutSeconds?.getTime()).toBe(
      new Date(2026, 4, 1, 9, 5, 0).getTime(),
    );

    expect(parseLocalDateTimeInput("")).toBeNull();
    expect(parseLocalDateTimeInput("2026-02-31T10:00:00")).toBeNull();
  });

  it("identifies future instants strictly against now", () => {
    const now = new Date("2026-05-01T12:00:00.000Z");
    expect(isFuture(new Date("2026-05-01T12:00:00.001Z"), now)).toBe(true);
    expect(isFuture(new Date("2026-05-01T12:00:00.000Z"), now)).toBe(false);
    expect(isFuture(new Date("2026-05-01T11:59:59.000Z"), now)).toBe(false);
  });

  it("computes slider bounds from earliest marker minus 1 minute to now", () => {
    const now = new Date("2026-05-01T12:05:00.000Z");
    const markers = [
      { at: "2026-05-01T12:03:00.000Z", text: "I moved to Paris last week" },
      { at: "2026-05-01T12:01:00.000Z", text: "I live in Berlin" },
    ];
    expect(sliderBounds(markers, now)).toEqual({
      min: Date.parse("2026-05-01T12:00:00.000Z"),
      max: now.getTime(),
    });
  });

  it("surfaces field-level 422 validation messages", () => {
    const fieldError = new ApiError(422, "validation_error", null, {
      at: "Input should be a valid datetime",
    });
    expect(timeTravelErrorMessage(fieldError)).toBe(
      "Input should be a valid datetime",
    );

    const engineError = new ApiError(422, "validation_error", "at_in_future");
    expect(timeTravelErrorMessage(engineError)).toBe(
      "That request isn't valid (at in future).",
    );
  });
});

describe("useTimeTravel", () => {
  it("fetches timeline, current memory, and changes with UTC offset instants", async () => {
    const berlin = memoryItem({
      id: "v-berlin",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "Lives in Berlin",
    });
    const paris = memoryItem({
      id: "v-paris",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "Lives in Paris",
    });
    const at = new Date("2026-05-01T12:02:00.000Z");

    const { calls, fetchMock } = stubApi({
      "GET /api/v1/memory/": json(200, memoryView({ known_facts: [paris] })),
      "GET /api/v1/memory/timeline": json(200, {
        request_id: "req-1",
        at: "2026-05-01T12:02:00+00:00",
        beliefs: [berlin],
        conversation: [],
      }),
      "GET /api/v1/memory/changes": json(200, {
        request_id: "req-2",
        start: "2026-05-01T12:02:00+00:00",
        end: "2026-05-01T12:05:00+00:00",
        changes: [{ outcome: "changed", previous: [berlin], current: [paris] }],
      }),
    });

    const { result } = renderHook(() => useTimeTravel("me@example.com", at), {
      wrapper: wrapper(),
    });

    await waitFor(() => {
      expect(result.current.then.isSuccess).toBe(true);
      expect(result.current.now.isSuccess).toBe(true);
      expect(result.current.diff.isSuccess).toBe(true);
    });

    expect(result.current.invalid).toBe(false);
    const timelineCall = calls.find((c) =>
      c.path.startsWith("/api/v1/memory/timeline"),
    );
    expect(timelineCall?.path).toBe(
      "/api/v1/memory/timeline?at=2026-05-01T12%3A02%3A00.000%2B00%3A00",
    );

    const changesCall = calls.find((c) =>
      c.path.startsWith("/api/v1/memory/changes"),
    );
    expect(changesCall?.path).toContain(
      "start=2026-05-01T12%3A02%3A00.000%2B00%3A00",
    );
    expect(changesCall?.path).toMatch(/&end=.*%2B00%3A00$/);

    const timelineFetch = fetchMock.mock.calls.find(([path]) =>
      String(path).startsWith("/api/v1/memory/timeline"),
    );
    expect(timelineFetch?.[1]?.signal).toBeInstanceOf(AbortSignal);

    const changesFetch = fetchMock.mock.calls.find(([path]) =>
      String(path).startsWith("/api/v1/memory/changes"),
    );
    expect(changesFetch?.[1]?.signal).toBeInstanceOf(AbortSignal);
  });

  it("refuses a future instant without sending timeline or changes requests", async () => {
    const future = new Date(Date.now() + 60 * 60 * 1000);
    const { calls } = stubApi({
      "GET /api/v1/memory/": json(200, memoryView()),
    });

    const { result } = renderHook(
      () => useTimeTravel("me@example.com", future),
      { wrapper: wrapper() },
    );

    await waitFor(() => {
      expect(result.current.now.isSuccess).toBe(true);
    });

    expect(result.current.invalid).toBe(true);
    expect(
      calls.filter(
        (c) =>
          c.path.startsWith("/api/v1/memory/timeline") ||
          c.path.startsWith("/api/v1/memory/changes"),
      ),
    ).toHaveLength(0);
  });
});
