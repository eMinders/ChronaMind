import type { ChangesView, MemoryItem } from "@/api/types";

export type Change = ChangesView["changes"][number];

export const isEpisode = (item: MemoryItem) => item.kind === "episode";

/**
 * Splits the router's changes into belief changes and conversation turns.
 *
 * An episode is a verbatim turn (the user's message or the assistant's reply),
 * never a fact, so it is listed apart in "Conversation record", the same split
 * `MemorySections` and "Believed then" use. A change keeps its outcome word in
 * both lists.
 */
export function splitChanges(changes: readonly Change[]): {
  beliefs: Change[];
  conversation: Change[];
} {
  const beliefs: Change[] = [];
  const conversation: Change[] = [];
  for (const change of changes) {
    const belief = {
      ...change,
      previous: change.previous.filter((item) => !isEpisode(item)),
      current: change.current.filter((item) => !isEpisode(item)),
    };
    const turns = {
      ...change,
      previous: change.previous.filter(isEpisode),
      current: change.current.filter(isEpisode),
    };
    if (belief.previous.length + belief.current.length > 0) {
      beliefs.push(belief);
    }
    if (turns.previous.length + turns.current.length > 0) {
      conversation.push(turns);
    }
  }
  return { beliefs, conversation };
}
