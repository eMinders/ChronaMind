/**
 * The memory inspector routes (`/api/v1/memory`, `apps/api/docs/memory.md`). They all act
 * as the signed-in user and take the **user** token, except `health`.
 */
import { request } from "./client";
import type {
  AdjudicateResult,
  ChangesView,
  ConstraintsView,
  EngineHealth,
  ExportManifest,
  ExportPayload,
  ForgetResult,
  MemoryItemResponse,
  MemoryView,
  OperationReceipt,
  ProvenanceOut,
  TimelineView,
} from "./types";

export const MEMORY_LIST_LIMIT = 500;

const BASE = "/api/v1/memory";

export function getMemoryHealth(signal?: AbortSignal): Promise<EngineHealth> {
  return request<EngineHealth>(`${BASE}/health`, { auth: "none", signal });
}

export function listMemory(
  limit = 200,
  signal?: AbortSignal,
): Promise<MemoryView> {
  return request<MemoryView>(`${BASE}/?limit=${limit}`, { signal });
}

export function searchMemory(
  text: string,
  signal?: AbortSignal,
): Promise<MemoryView> {
  return request<MemoryView>(`${BASE}/search`, {
    method: "POST",
    json: { text },
    signal,
  });
}

export function getMemoryItem(
  id: string,
  signal?: AbortSignal,
): Promise<MemoryItemResponse> {
  return request<MemoryItemResponse>(`${BASE}/${encodeURIComponent(id)}`, {
    signal,
  });
}

export function getProvenance(
  id: string,
  depth = 1,
  signal?: AbortSignal,
): Promise<ProvenanceOut> {
  return request<ProvenanceOut>(
    `${BASE}/${encodeURIComponent(id)}/provenance?depth=${depth}`,
    { signal },
  );
}

/** `at` is an ISO-8601 instant with an offset; `+` must be URL-encoded. */
export function getTimeline(
  at: string,
  signal?: AbortSignal,
): Promise<TimelineView> {
  return request<TimelineView>(
    `${BASE}/timeline?at=${encodeURIComponent(at)}`,
    { signal },
  );
}

export function getChanges(
  start: string,
  end: string,
  signal?: AbortSignal,
): Promise<ChangesView> {
  return request<ChangesView>(
    `${BASE}/changes?start=${encodeURIComponent(start)}&end=${encodeURIComponent(end)}`,
    { signal },
  );
}

export function adjudicate(
  id: string,
  decision: "confirm" | "deny",
  note?: string,
): Promise<AdjudicateResult> {
  return request<AdjudicateResult>(
    `${BASE}/${encodeURIComponent(id)}/adjudicate`,
    { method: "POST", json: note ? { decision, note } : { decision } },
  );
}

export function dissent(id: string, note?: string): Promise<OperationReceipt> {
  return request<OperationReceipt>(
    `${BASE}/${encodeURIComponent(id)}/dissent`,
    {
      method: "POST",
      json: note ? { note } : {},
    },
  );
}

export function getConstraints(
  includeLifted = false,
  signal?: AbortSignal,
): Promise<ConstraintsView> {
  return request<ConstraintsView>(
    `${BASE}/constraints?include_lifted=${includeLifted}`,
    { signal },
  );
}

export function liftConstraint(
  id: string,
  evidenceArtifactId: string,
  note?: string,
): Promise<OperationReceipt> {
  return request<OperationReceipt>(
    `${BASE}/constraints/${encodeURIComponent(id)}/lift`,
    {
      method: "POST",
      json: note
        ? { evidence_artifact_id: evidenceArtifactId, note }
        : { evidence_artifact_id: evidenceArtifactId },
    },
  );
}

export function exportMemory(selectors?: unknown[]): Promise<ExportManifest> {
  return request<ExportManifest>(`${BASE}/export`, {
    method: "POST",
    json: selectors ? { selectors } : {},
  });
}

export function serveExport(snapshotId: string): Promise<ExportPayload> {
  return request<ExportPayload>(
    `${BASE}/export/${encodeURIComponent(snapshotId)}`,
  );
}

export function deleteMemory(
  scope: "memory" | "topic",
  targetRef: string,
): Promise<OperationReceipt> {
  return request<OperationReceipt>(`${BASE}/delete`, {
    method: "POST",
    json: { scope, target_ref: targetRef },
  });
}

export function forgetEverything(): Promise<ForgetResult> {
  return request<ForgetResult>(`${BASE}/forget`, {
    method: "POST",
    json: { confirm: "DELETE" },
  });
}
