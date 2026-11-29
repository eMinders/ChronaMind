import { useQuery } from "@tanstack/react-query";
import {
  MEMORY_LIST_LIMIT,
  getChanges,
  getTimeline,
  listMemory,
} from "@/api/memory";
import { isFuture, toInstant } from "./timeInstant";

export {
  FUTURE_INSTANT_MESSAGE,
  formatLocalInstant,
  isFuture,
  parseLocalDateTimeInput,
  sliderBounds,
  timeTravelErrorMessage,
  toInstant,
  toLocalDateTimeInput,
} from "./timeInstant";
export type { TurnMarker } from "@/features/chat/turnMarkers";

export function useTimeTravel(userKey: string, instant: Date | null) {
  const valid = instant !== null && !isFuture(instant);
  const at = valid ? toInstant(instant) : "";

  const then = useQuery({
    queryKey: ["memory", userKey, "timeline", at],
    queryFn: ({ signal }) => getTimeline(at, signal),
    enabled: valid,
  });

  const now = useQuery({
    queryKey: ["memory", userKey],
    queryFn: ({ signal }) => listMemory(MEMORY_LIST_LIMIT, signal),
  });

  const diff = useQuery({
    queryKey: ["memory", userKey, "changes", at],
    queryFn: ({ signal }) => getChanges(at, toInstant(new Date()), signal),
    enabled: valid,
  });

  return {
    then,
    now,
    diff,
    at,
    invalid: instant !== null && !valid,
  };
}
