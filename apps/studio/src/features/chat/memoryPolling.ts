/**
 * When to keep refreshing the memory panel after a chat reply.
 *
 * The app writes memory in the background *after* it replies, and it first
 * asks the model whether the message states a current fact ("I moved to
 * Paris"), so a new fact lands a few seconds after the answer. The panel
 * therefore polls after every reply until what is *believed* (facts,
 * hypotheses, procedures, conflicts) has changed and then stayed the same for
 * two polls in a row, or until the window closes (a timer in the hook calls
 * `expire`). A new conversation turn alone does not stop it: the turn is
 * written first and the fact only after the classifier, 2-4 s later, so
 * stopping on the turn would hide the fact until a reload.
 *
 * Pure functions, so the rule is tested exactly without timers.
 */
import type { MemoryView } from "@/api/types";

export const POLL_INTERVAL_MS = 1_500;
export const POLL_WINDOW_MS = 15_000;
/** Polls in a row that must agree after a change before polling stops. */
export const STABLE_POLLS = 2;

export interface PollState {
  /** The memory as it was when the reply arrived. */
  baseline: string;
  /** What the last poll saw. */
  last: string;
  /** How many polls in a row saw the same memory, with what is believed changed. */
  stable: number;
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

/** The believed part of a fingerprint: the conversation record left out. */
function believed(print: string): string {
  return print.split("|")[0];
}

export function startPolling(baseline: string): PollState {
  return {
    baseline,
    last: baseline,
    stable: 0,
    polling: true,
    noChange: false,
  };
}

/** One poll's result: polling stops once a change to what is believed has held for `STABLE_POLLS` polls. */
export function observe(state: PollState, seen: string): PollState {
  if (!state.polling) {
    return state;
  }
  const changed = believed(seen) !== believed(state.baseline);
  const stable = changed && seen === state.last ? state.stable + 1 : 0;
  return { ...state, last: seen, stable, polling: stable < STABLE_POLLS };
}

/** The window closed: stop, and say whether anything changed at all. */
export function expire(state: PollState): PollState {
  if (!state.polling) {
    return state;
  }
  return { ...state, polling: false, noChange: state.last === state.baseline };
}
