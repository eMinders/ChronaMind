import type { ForgetResult, MemoryItem, MemoryView } from "@/api/types";

export const CONFIRM_WORD = "DELETE";

export type ForgetChecks = ForgetResult["checks"];

export interface SectionCount {
  key:
    "known_facts" | "hypotheses" | "procedures" | "conflicts" | "conversation";
  label: string;
  count: number;
}

export type CheckStatus = "passed" | "failed" | "unverified";

export interface CheckRow {
  id:
    | "memory_list_empty"
    | "export_artifact_count"
    | "old_item_not_found"
    | "chat_history_cleared";
  label: string;
  status: CheckStatus;
  passed: boolean;
  value: string;
}

export interface ReceiptRow {
  id: string;
  label: string;
  value: number;
  alert?: boolean;
}

const BELIEF_SECTIONS = [
  { key: "known_facts", label: "Known facts" },
  { key: "hypotheses", label: "Hypotheses" },
  { key: "procedures", label: "Procedures" },
  { key: "conflicts", label: "Conflicts" },
] as const;

const notEpisode = (item: MemoryItem) => item.kind !== "episode";

/** Counts items per section without exposing any stored content. */
export function sectionCounts(view: MemoryView): SectionCount[] {
  return [
    ...BELIEF_SECTIONS.map(({ key, label }) => ({
      key,
      label,
      count: view[key].filter(notEpisode).length,
    })),
    {
      key: "conversation",
      label: "Conversation record",
      count: view.conversation.length,
    },
  ];
}

/**
 * Turns the server's observed after-erasure checks into display rows.
 *
 * A `false` or non-zero value is failed, never hidden or rewritten. A `null`
 * engine check (`memory_list_empty` or `export_artifact_count`) could not run
 * and is shown as unverified, never as passed. `old_item_not_found: null`
 * means there was no prior item to probe, so that row is omitted.
 */
export function checkRows(checks: ForgetChecks): CheckRow[] {
  const memoryListStatus: CheckStatus =
    checks.memory_list_empty === true
      ? "passed"
      : checks.memory_list_empty === false
        ? "failed"
        : "unverified";

  const exportStatus: CheckStatus =
    checks.export_artifact_count === 0
      ? "passed"
      : checks.export_artifact_count === null
        ? "unverified"
        : "failed";

  const rows: CheckRow[] = [
    {
      id: "memory_list_empty",
      label: "Memory list is empty",
      status: memoryListStatus,
      passed: memoryListStatus === "passed",
      value:
        checks.memory_list_empty === null
          ? "not verified"
          : String(checks.memory_list_empty),
    },
    {
      id: "export_artifact_count",
      label: "Export finds 0 items",
      status: exportStatus,
      passed: exportStatus === "passed",
      value:
        checks.export_artifact_count === null
          ? "not verified"
          : String(checks.export_artifact_count),
    },
  ];

  if (checks.old_item_not_found !== null) {
    rows.push({
      id: "old_item_not_found",
      label: "An item that existed before is now not found",
      status: checks.old_item_not_found ? "passed" : "failed",
      passed: checks.old_item_not_found,
      value: String(checks.old_item_not_found),
    });
  }

  rows.push({
    id: "chat_history_cleared",
    label: "Chat history cleared",
    status: checks.chat_history_cleared ? "passed" : "failed",
    passed: checks.chat_history_cleared,
    value: String(checks.chat_history_cleared),
  });

  return rows;
}

export function allChecksPassed(rows: CheckRow[]): boolean {
  return rows.every((row) => row.status === "passed");
}

/** Content-free counts returned by `POST /api/v1/memory/forget`. */
export function receiptRows(result: ForgetResult): ReceiptRow[] {
  const { receipt } = result;
  return [
    {
      id: "deleted_versions",
      label: "Deleted versions",
      value: receipt.deleted_versions,
    },
    {
      id: "deletion_epoch",
      label: "Deletion epoch",
      value: receipt.deletion_epoch,
    },
    { id: "dependents", label: "Dependents", value: receipt.dependents },
    {
      id: "retired_dependents",
      label: "Retired dependents",
      value: receipt.retired_dependents,
    },
    {
      id: "rederived_dependents",
      label: "Rederived dependents",
      value: receipt.rederived_dependents,
    },
    {
      id: "deleted_turns",
      label: "Deleted turns",
      value: receipt.deleted_turns,
    },
    {
      id: "deleted_entities",
      label: "Deleted entities",
      value: receipt.deleted_entities,
    },
    {
      id: "deleted_mentions",
      label: "Deleted mentions",
      value: receipt.deleted_mentions,
    },
    {
      id: "cleared_chat_sessions",
      label: "Cleared chat sessions",
      value: result.cleared_chat_sessions,
    },
    {
      id: "failed_chat_sessions",
      label: "Failed chat sessions",
      value: result.failed_chat_sessions,
      alert: result.failed_chat_sessions > 0,
    },
  ];
}

/** Clears the tab's Time Travel markers for this user (`turnMarkers.ts` key). */
export function clearTurnMarkers(userKey: string): void {
  try {
    sessionStorage.removeItem(`chronamind.markers.${userKey}`);
  } catch {
    // Storage blocked: nothing to clear in this tab.
  }
}
