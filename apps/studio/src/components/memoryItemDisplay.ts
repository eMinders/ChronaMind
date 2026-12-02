import type { MemoryItem } from "@/api/types";

/**
 * A conversation turn (`kind === "episode"`) is a record of what was said,
 * not a channel member: its facts-channel membership would render as a green
 * "Facts" badge that reads as a fact. The list row and the detail drawer
 * share this one rule for whether an item shows a channel badge at all.
 */
export function showsChannelBadge(item: Pick<MemoryItem, "kind">): boolean {
  return item.kind !== "episode";
}
