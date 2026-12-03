/**
 * When to keep refreshing the memory panel after a chat reply.
 *
 * The app writes memory in the background *after* it replies, and it first
 * asks the model whether the message states a current fact ("I moved to
 * Paris"), so a new fact lands a few seconds after the answer. The panel
 * therefore polls after every reply until the window closes (a timer in the
 * hook calls `expire`).
 *
 * There is deliberately no earlier stop. Each turn's write is one locked unit
 * (episodes, then the classifier, then the claim), the units run in order per
 * session, but how long one takes depends on the configured model: on a fast
 * model the claims of two back-to-back turns land a second apart, on a slow
 * one several seconds apart. The panel cannot tell how many writes are still
 * queued, so any "the memory has settled" rule can stop on the intermediate
 * state and hide the last write until a reload. That is exactly what happened
 * on 2026-12-03 (J1, #276, with a slow self-hosted model): the Berlin claim
 * landed and held still for two polls while the previous turn's write was
 * still in flight, the old "unchanged for two polls in a row" rule stopped
 * the polling, and the Paris claim — already believed by the engine — never
 * appeared. The same race class was hit once before on a different shape
 * (#344: the turn lands before the fact); this removes the stop condition
 * rather than patching one more shape of it. The window is the contract, and
 * it has a stated limit: a write that lands more than 15 s after the reply is
 * not caught by this poll and surfaces on the next reply (which reopens the
 * window) or on a reload. Removing that limit needs a write-complete signal
 * from the app, which is a larger API change.
 *
 * Pure functions, so the rule is tested exactly without timers.
 */
import type { MemoryView } from "@/api/types";

export const POLL_INTERVAL_MS = 1_500;
export const POLL_WINDOW_MS = 15_000;

export interface PollState {
  /** The memory as it was when the reply arrived. */
  baseline: string;
  /** What the last poll saw. */
  last: string;
  polling: boolean;
  /** True when the window closed without any change. */
  noChange: boolean;
}

const ids = (items: { id: string }[]) =>
  items
    .map((item) => item.id)
    .sort()
    .join(",");

/**
 * A stable identity for "what the memory holds": the sorted ids of what is
 * believed, then (after `|`) the sorted ids of the conversation record.
 */
export function fingerprint(view: MemoryView | undefined): string {
  if (!view) {
    return "";
  }
  const believed = [
    ...view.known_facts,
    ...view.hypotheses,
    ...view.procedures,
    ...view.conflicts,
  ];
  return `${ids(believed)}|${ids(view.conversation)}`;
}

export function startPolling(baseline: string): PollState {
  return {
    baseline,
    last: baseline,
    polling: true,
    noChange: false,
  };
}

/** One poll's result: record what was seen. Only the window (`expire`) stops polling. */
export function observe(state: PollState, seen: string): PollState {
  if (!state.polling) {
    return state;
  }
  return { ...state, last: seen };
}

/** The window closed: stop, and say whether anything changed at all. */
export function expire(state: PollState): PollState {
  if (!state.polling) {
    return state;
  }
  return { ...state, polling: false, noChange: state.last === state.baseline };
}
