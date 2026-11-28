import { ApiError } from "@/api/client";
import { messageFor } from "@/api/errors";
import type { TurnMarker } from "@/features/chat/turnMarkers";

export const FUTURE_INSTANT_MESSAGE = "Pick a time that is not in the future";

const ONE_MINUTE_MS = 60_000;
const LOCAL_INPUT_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/;

function pad(value: number, width = 2): string {
  return String(value).padStart(width, "0");
}

/** The instant as the router expects it: ISO-8601 in UTC with an explicit offset. */
export function toInstant(local: Date): string {
  return local.toISOString().replace("Z", "+00:00");
}

export function isFuture(instant: Date, now: Date = new Date()): boolean {
  return instant.getTime() > now.getTime();
}

export function sliderBounds(
  markers: TurnMarker[],
  now: Date = new Date(),
): { min: number; max: number } {
  const max = now.getTime();
  const timestamps = markers
    .map((marker) => Date.parse(marker.at))
    .filter((value) => Number.isFinite(value));
  const first = timestamps.length > 0 ? Math.min(...timestamps) : max;
  return { min: Math.min(first - ONE_MINUTE_MS, max), max };
}

/** Formats a Date for `<input type="datetime-local" step="1">` in local time. */
export function toLocalDateTimeInput(date: Date): string {
  return (
    `${pad(date.getFullYear(), 4)}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  );
}

/** Parses a `<input type="datetime-local">` value as local time, or null if invalid. */
export function parseLocalDateTimeInput(value: string): Date | null {
  const match = LOCAL_INPUT_RE.exec(value.trim());
  if (!match) {
    return null;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = match[6] ? Number(match[6]) : 0;

  const parsed = new Date(year, month - 1, day, hour, minute, second);
  if (
    parsed.getFullYear() !== year ||
    parsed.getMonth() !== month - 1 ||
    parsed.getDate() !== day ||
    parsed.getHours() !== hour ||
    parsed.getMinutes() !== minute ||
    parsed.getSeconds() !== second
  ) {
    return null;
  }
  return parsed;
}

/** Displays an instant in the user's local timezone (never raw UTC). */
export function formatLocalInstant(
  instant: Date | string,
  locale?: string,
  timeZone?: string,
): string {
  const date = instant instanceof Date ? instant : new Date(instant);
  if (!Number.isFinite(date.getTime())) {
    return typeof instant === "string" ? instant : "";
  }
  return new Intl.DateTimeFormat(locale, {
    dateStyle: "medium",
    timeStyle: "medium",
    ...(timeZone ? { timeZone } : {}),
  }).format(date);
}

/** Surfaces field-level 422 validation messages when present, otherwise standard `messageFor`. */
export function timeTravelErrorMessage(error: unknown): string {
  if (error instanceof ApiError && Object.keys(error.fields).length > 0) {
    return Object.values(error.fields).join(" ");
  }
  return messageFor(error);
}
