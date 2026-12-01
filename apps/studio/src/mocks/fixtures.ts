/**
 * The recorded fixtures, each checked against its generated API type (`schema.d.ts`).
 *
 * `npm run record-fixtures` writes these JSON files from the live stack. A JSON import is typed by inference (a string
 * field is `string`, never a literal union), so each file is checked with `satisfies JsonShape<T>`: the API type with
 * every string literal widened to `string`. A schema change that adds, removes or renames a field therefore fails
 * `npm run typecheck`. The literal values (channel, kind, lifecycle, outcome, engine) are checked at runtime by
 * `fixtures.test.ts`, the only part a type cannot see in a JSON file.
 */
import type {
  AdjudicateResult,
  ChangesView,
  EngineHealth,
  ForgetResult,
  MemoryItemResponse,
  MemoryView,
  ProvenanceOut,
  SessionResponse,
  TokenResponse,
  UserResponse,
} from "@/api/types";
import authLogin from "./fixtures/auth-login.json";
import authRegister from "./fixtures/auth-register.json";
import authSession from "./fixtures/auth-session.json";
import changesBerlinParis from "./fixtures/changes-berlin-paris.json";
import forget from "./fixtures/forget.json";
import health from "./fixtures/health.json";
import itemParis from "./fixtures/item-paris.json";
import laylaAdjudicate from "./fixtures/layla-adjudicate.json";
import laylaHeldClaim from "./fixtures/layla-held-claim.json";
import laylaMemoryConfirmed from "./fixtures/layla-memory-confirmed.json";
import laylaMemory from "./fixtures/layla-memory.json";
import manifest from "./fixtures/manifest.json";
import memoryAfterBerlin from "./fixtures/memory-after-berlin.json";
import memoryAfterParis from "./fixtures/memory-after-paris.json";
import memoryEmpty from "./fixtures/memory-empty.json";
import provenanceParis from "./fixtures/provenance-paris.json";

/** `T` as a JSON file is typed: every string literal widened to `string`, the structure kept exactly. */
export type JsonShape<T> = T extends string
  ? string
  : T extends number
    ? number
    : T extends boolean
      ? boolean
      : T extends null | undefined
        ? T
        : T extends readonly (infer U)[]
          ? readonly JsonShape<U>[]
          : { [K in keyof T]: JsonShape<T[K]> };

export const fixtures = {
  health: health satisfies JsonShape<EngineHealth> as EngineHealth,
  authRegister: authRegister satisfies JsonShape<UserResponse> as UserResponse,
  authLogin: authLogin satisfies JsonShape<TokenResponse> as TokenResponse,
  authSession:
    authSession satisfies JsonShape<SessionResponse> as SessionResponse,
  memoryEmpty: memoryEmpty satisfies JsonShape<MemoryView> as MemoryView,
  memoryAfterBerlin:
    memoryAfterBerlin satisfies JsonShape<MemoryView> as MemoryView,
  memoryAfterParis:
    memoryAfterParis satisfies JsonShape<MemoryView> as MemoryView,
  itemParis:
    itemParis satisfies JsonShape<MemoryItemResponse> as MemoryItemResponse,
  provenanceParis:
    provenanceParis satisfies JsonShape<ProvenanceOut> as ProvenanceOut,
  changesBerlinParis:
    changesBerlinParis satisfies JsonShape<ChangesView> as ChangesView,
  forget: forget satisfies JsonShape<ForgetResult> as ForgetResult,
  laylaMemory: laylaMemory satisfies JsonShape<MemoryView> as MemoryView,
  laylaHeldClaim:
    laylaHeldClaim satisfies JsonShape<MemoryItemResponse> as MemoryItemResponse,
  laylaAdjudicate:
    laylaAdjudicate satisfies JsonShape<AdjudicateResult> as AdjudicateResult,
  laylaMemoryConfirmed:
    laylaMemoryConfirmed satisfies JsonShape<MemoryView> as MemoryView,
} as const;

export interface ManifestEntry {
  step: string;
  method: string;
  path: string;
  status: number;
  /** When the response was recorded from the live stack; `null` for a fixture that was not recorded. */
  recorded_at: string | null;
}

export const fixtureManifest: {
  source: string;
  model_source?: string;
  note: string;
  steps: readonly ManifestEntry[];
} = manifest;

/** Layla's seeded account (`tools/demo/layla.py`) and the id of her held claim in the fixtures. */
export const LAYLA_EMAIL = "layla.demo@example.com";
export const LAYLA_HELD_CLAIM_ID = fixtures.laylaHeldClaim.id;
