import { afterEach, expect, it, vi } from "vitest";
import { scheduleExpiryUpdate } from "./expiry";

afterEach(() => vi.useRealTimers());

it("reschedules long expiry dates instead of overflowing the browser timer", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-01-01T00:00:00.000Z"));
  const onExpire = vi.fn();
  const cleanup = scheduleExpiryUpdate("2026-04-01T00:00:00.000Z", onExpire);

  vi.advanceTimersByTime(2_147_483_647);
  expect(onExpire).not.toHaveBeenCalled();
  vi.advanceTimersByTime(90 * 24 * 60 * 60 * 1000 - 2_147_483_647 + 2);
  expect(onExpire).toHaveBeenCalledOnce();
  cleanup();
});
