import { afterEach, describe, expect, it } from "vitest";
import { memoryItem, memoryView } from "@/api/samples";
import type { ForgetResult } from "@/api/types";
import { readMarkers, recordMarker } from "@/features/chat/turnMarkers";
import {
  CONFIRM_WORD,
  allChecksPassed,
  checkRows,
  clearTurnMarkers,
  receiptRows,
  sectionCounts,
} from "./forgetHelpers";

function makeForgetResult(overrides: Partial<ForgetResult> = {}): ForgetResult {
  return {
    request_id: "11111111-1111-1111-1111-111111111111",
    cleared_chat_sessions: 2,
    failed_chat_sessions: 0,
    receipt: {
      deletion_epoch: 4,
      deleted_versions: 7,
      dependents: 3,
      retired_dependents: 2,
      rederived_dependents: 1,
      deleted_turns: 5,
      deleted_entities: 2,
      deleted_mentions: 4,
    },
    checks: {
      memory_list_empty: true,
      export_artifact_count: 0,
      old_item_not_found: true,
      chat_history_cleared: true,
    },
    ...overrides,
  };
}

afterEach(() => {
  sessionStorage.clear();
});

describe("CONFIRM_WORD", () => {
  it("is strictly DELETE", () => {
    expect(CONFIRM_WORD).toBe("DELETE");
  });
});

describe("sectionCounts", () => {
  it("counts each memory section without including item content", () => {
    const view = memoryView({
      known_facts: [
        memoryItem({
          id: "f-1",
          kind: "claim",
          lifecycle: "asserted",
          channel: "facts",
          content: "Secret address 123 Main St",
        }),
        memoryItem({
          id: "ep-in-facts",
          kind: "episode",
          lifecycle: "observed",
          channel: "facts",
          content: "Should not be counted as a fact",
        }),
      ],
      hypotheses: [
        memoryItem({
          id: "h-1",
          kind: "claim",
          lifecycle: "inferred",
          channel: "hypotheses",
          content: "Likes espresso",
        }),
      ],
      procedures: [],
      conflicts: [
        memoryItem({
          id: "c-1",
          kind: "claim",
          lifecycle: "contested",
          channel: "conflicts",
          content: "Berlin vs Paris",
        }),
      ],
      conversation: [
        memoryItem({
          id: "ep-1",
          kind: "episode",
          lifecycle: "observed",
          channel: "facts",
          content: "Turn 1",
        }),
        memoryItem({
          id: "ep-2",
          kind: "episode",
          lifecycle: "observed",
          channel: "facts",
          content: "Turn 2",
        }),
      ],
    });

    const counts = sectionCounts(view);

    expect(counts).toEqual([
      { key: "known_facts", label: "Known facts", count: 1 },
      { key: "hypotheses", label: "Hypotheses", count: 1 },
      { key: "procedures", label: "Procedures", count: 0 },
      { key: "conflicts", label: "Conflicts", count: 1 },
      { key: "conversation", label: "Conversation record", count: 2 },
    ]);
    expect(JSON.stringify(counts)).not.toContain("Secret address");
  });
});

describe("checkRows", () => {
  it("marks all passing checks as passed with observed values", () => {
    const rows = checkRows({
      memory_list_empty: true,
      export_artifact_count: 0,
      old_item_not_found: true,
      chat_history_cleared: true,
    });

    expect(rows).toEqual([
      {
        id: "memory_list_empty",
        label: "Memory list is empty",
        status: "passed",
        passed: true,
        value: "true",
      },
      {
        id: "export_artifact_count",
        label: "Export finds 0 items",
        status: "passed",
        passed: true,
        value: "0",
      },
      {
        id: "old_item_not_found",
        label: "An item that existed before is now not found",
        status: "passed",
        passed: true,
        value: "true",
      },
      {
        id: "chat_history_cleared",
        label: "Chat history cleared",
        status: "passed",
        passed: true,
        value: "true",
      },
    ]);
    expect(allChecksPassed(rows)).toBe(true);
  });

  it("hides old_item_not_found when it is null", () => {
    const rows = checkRows({
      memory_list_empty: true,
      export_artifact_count: 0,
      old_item_not_found: null,
      chat_history_cleared: true,
    });

    expect(rows.map((row) => row.id)).toEqual([
      "memory_list_empty",
      "export_artifact_count",
      "chat_history_cleared",
    ]);
    expect(allChecksPassed(rows)).toBe(true);
  });

  it("marks false or non-zero checks as failed with their exact observed values", () => {
    const rows = checkRows({
      memory_list_empty: false,
      export_artifact_count: 3,
      old_item_not_found: false,
      chat_history_cleared: false,
    });

    expect(rows).toEqual([
      {
        id: "memory_list_empty",
        label: "Memory list is empty",
        status: "failed",
        passed: false,
        value: "false",
      },
      {
        id: "export_artifact_count",
        label: "Export finds 0 items",
        status: "failed",
        passed: false,
        value: "3",
      },
      {
        id: "old_item_not_found",
        label: "An item that existed before is now not found",
        status: "failed",
        passed: false,
        value: "false",
      },
      {
        id: "chat_history_cleared",
        label: "Chat history cleared",
        status: "failed",
        passed: false,
        value: "false",
      },
    ]);
    expect(allChecksPassed(rows)).toBe(false);
  });

  it("marks null engine checks as unverified rather than passed", () => {
    const rows = checkRows({
      memory_list_empty: null,
      export_artifact_count: null,
      old_item_not_found: null,
      chat_history_cleared: true,
    });

    expect(rows[0]).toEqual({
      id: "memory_list_empty",
      label: "Memory list is empty",
      status: "unverified",
      passed: false,
      value: "not verified",
    });
    expect(rows[1]).toEqual({
      id: "export_artifact_count",
      label: "Export finds 0 items",
      status: "unverified",
      passed: false,
      value: "not verified",
    });
    expect(allChecksPassed(rows)).toBe(false);
  });
});

describe("receiptRows", () => {
  it("lists every content-free erasure count from the receipt", () => {
    const rows = receiptRows(makeForgetResult());

    expect(rows).toEqual([
      { id: "deleted_versions", label: "Deleted versions", value: 7 },
      { id: "deletion_epoch", label: "Deletion epoch", value: 4 },
      { id: "dependents", label: "Dependents", value: 3 },
      { id: "retired_dependents", label: "Retired dependents", value: 2 },
      { id: "rederived_dependents", label: "Rederived dependents", value: 1 },
      { id: "deleted_turns", label: "Deleted turns", value: 5 },
      { id: "deleted_entities", label: "Deleted entities", value: 2 },
      { id: "deleted_mentions", label: "Deleted mentions", value: 4 },
      {
        id: "cleared_chat_sessions",
        label: "Cleared chat sessions",
        value: 2,
      },
      {
        id: "failed_chat_sessions",
        label: "Failed chat sessions",
        value: 0,
        alert: false,
      },
    ]);
  });

  it("flags failed_chat_sessions when any session failed to clear", () => {
    const rows = receiptRows(makeForgetResult({ failed_chat_sessions: 2 }));
    const failedRow = rows.find((row) => row.id === "failed_chat_sessions");
    expect(failedRow).toEqual({
      id: "failed_chat_sessions",
      label: "Failed chat sessions",
      value: 2,
      alert: true,
    });
  });
});

describe("clearTurnMarkers", () => {
  it("removes stored Time Travel markers for the user without touching other users", () => {
    recordMarker("me@example.com", "I live in Berlin");
    recordMarker("other@example.com", "Keep me");

    clearTurnMarkers("me@example.com");

    expect(readMarkers("me@example.com")).toEqual([]);
    expect(readMarkers("other@example.com").map((m) => m.text)).toEqual([
      "Keep me",
    ]);
  });
});
