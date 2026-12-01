import { useIsFetching, useIsMutating } from "@tanstack/react-query";
import { SlowNotice } from "@/components/SlowNotice";
import {
  ENGINE_SLOW_MESSAGE,
  ENGINE_SLOW_MS,
  FORGET_MUTATION_KEY,
  useSlowAfter,
} from "./engineSlow";

/**
 * "The memory engine is slow to answer." while any memory request (a `["memory", …]` query, or the Forget erasure)
 * has been waiting for {@link ENGINE_SLOW_MS}; cleared when the answer arrives.
 */
export function EngineSlowNotice() {
  const fetching = useIsFetching({ queryKey: ["memory"] }) > 0;
  const erasing = useIsMutating({ mutationKey: [...FORGET_MUTATION_KEY] }) > 0;
  const slow = useSlowAfter(fetching || erasing, ENGINE_SLOW_MS);
  return <SlowNotice visible={slow} message={ENGINE_SLOW_MESSAGE} />;
}
