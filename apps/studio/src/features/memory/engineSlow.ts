import { useEffect, useState } from "react";

/** A memory request still waiting after this long shows the notice (drill D6, #302). */
export const ENGINE_SLOW_MS = 10_000;
export const ENGINE_SLOW_MESSAGE = "The memory engine is slow to answer.";
/** The Forget mutation's key, so the notice also covers an erasure that is still waiting. */
export const FORGET_MUTATION_KEY = ["forget"] as const;

/** `true` once `active` has held for `ms` without a break; back to `false` as soon as it stops. */
export function useSlowAfter(active: boolean, ms: number): boolean {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!active) {
      return undefined;
    }
    const timer = setTimeout(() => setSlow(true), ms);
    return () => {
      clearTimeout(timer);
      setSlow(false);
    };
  }, [active, ms]);
  return active && slow;
}
