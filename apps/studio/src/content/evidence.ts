export type Status = "Implemented" | "Partial" | "Planned" | "Research design";

export type Result = {
  measurement: string;
  result: string;
  n: string;
  split: "development split" | "engineering measurement";
  source: string;
};

export type StatusLegendEntry = {
  status: Status;
  description: string;
  source: string;
};

export type ArchitectureNodeId =
  | "fastapi-agent"
  | "personal-digital-twin"
  | "tier-b-cognition"
  | "engine-host"
  | "tier-a-substrate"
  | "postgresql";

export type ArchitectureNode = {
  id: ArchitectureNodeId;
  tier: string;
  label: string;
  detail: string;
  status: Status;
  wave?: string;
  source: string;
};

export type PlannedWave = {
  wave: "W4" | "W5" | "W6" | "W7" | "W8";
  title: string;
  summary: string;
  status: Status;
  source: string;
};

export const STATUS_LEGEND: readonly StatusLegendEntry[] = [
  {
    status: "Implemented",
    description:
      "Built and enforced by a database constraint or an automated test.",
    source: "SHOWCASE.md status legend",
  },
  {
    status: "Partial",
    description:
      "Core mechanism works, with remaining profiles or components tracked as open work.",
    source: "SHOWCASE.md status legend; §6.11",
  },
  {
    status: "Planned",
    description:
      "Scheduled for a future wave from W4 through W8 and not built yet.",
    source: "SHOWCASE.md status legend; §10",
  },
  {
    status: "Research design",
    description:
      "Protocol and statistics are decided, and the experiment has not been run yet.",
    source: "SHOWCASE.md status legend; §3.2",
  },
] as const;

export const ARCHITECTURE_NODES: readonly ArchitectureNode[] = [
  {
    id: "fastapi-agent",
    tier: "Tier C: Applications",
    label: "FastAPI + LangGraph agent",
    detail: "Chat service calling the engine over HTTP",
    status: "Implemented",
    source: "SHOWCASE.md §4; §6.12",
  },
  {
    id: "personal-digital-twin",
    tier: "Tier C: Applications",
    label: "Personal Digital Twin",
    detail: "User-model application on the public API",
    status: "Planned",
    wave: "W7",
    source: "SHOWCASE.md §4; §10",
  },
  {
    id: "tier-b-cognition",
    tier: "Tier B: Cognition",
    label: "Tier B cognition",
    detail: "Reflection, pattern proposal, and user-model inference",
    status: "Planned",
    wave: "W5",
    source: "SHOWCASE.md §4; §10",
  },
  {
    id: "engine-host",
    tier: "Engine host",
    label: "POST /v1/call HTTP host",
    detail: "Bearer token sets caller tier and principal",
    status: "Implemented",
    source: "SHOWCASE.md §4; §6.2",
  },
  {
    id: "tier-a-substrate",
    tier: "Tier A: Memory substrate",
    label: "ChronaMind engine, core/memory-engine",
    detail:
      "Engine.call, semantic layer, admission gate, staged retrieval, two-phase deletion, and worker",
    status: "Implemented",
    source: "SHOWCASE.md §4; §6.1 to §6.10",
  },
  {
    id: "postgresql",
    tier: "Storage",
    label: "PostgreSQL 16 + pgvector + pg_trgm",
    detail: "FORCE ROW LEVEL SECURITY under a NOBYPASSRLS runtime role",
    status: "Implemented",
    source: "SHOWCASE.md §4; §6.3",
  },
] as const;

export const RESULTS: readonly Result[] = [
  {
    measurement: "Deletion leak scan, 11 channels",
    result:
      "0/20 scenarios leak; ablation leaks 20/20; Clopper–Pearson upper bound 0.168",
    n: "20 scenarios",
    split: "development split",
    source: "SHOWCASE.md §8.2",
  },
  {
    measurement: "Retrieval ranking (nDCG)",
    result: "hybrid 0.882; BM25-reranked 0.765; recency-reranked 0.726",
    n: "64 questions over 49 memories",
    split: "development split",
    source:
      "SHOWCASE.md §8.2; core/memory-engine/reports/retrieval/README.md (round 2)",
  },
  {
    measurement: "Value of the dense arm (Recall@5)",
    result: "hybrid 0.982; lexical-only 0.393",
    n: "64 questions over 49 memories",
    split: "development split",
    source:
      "SHOWCASE.md §8.2; core/memory-engine/reports/retrieval/README.md (round 2)",
  },
  {
    measurement: "Relevance judge, no-match false positives",
    result: "0.125 to 0 (1/8 to 0/8); 2.73-logit separation over 448 pairs",
    n: "8 no-match questions",
    split: "development split",
    source: "SHOWCASE.md §8.2; core/memory-engine/reports/retrieval/README.md",
  },
  {
    measurement: "Deletion-order model",
    result: "0 violations (sources-first); 10,838 (dependents-first)",
    n: "63,488 cases (every DAG up to 5 nodes)",
    split: "engineering measurement",
    source: "SHOWCASE.md §5.9 and §8.2",
  },
] as const;

export const NOT_CONFIRMATORY = "No confirmatory experiment has been run yet.";

export const NOT_YET_BUILT: readonly PlannedWave[] = [
  {
    wave: "W4",
    title: "Measurement instruments",
    summary:
      "Build the generative process suite, the null suite for confabulation checks, and the latent user generator before running cognition.",
    status: "Planned",
    source: "SHOWCASE.md §10",
  },
  {
    wave: "W5",
    title: "Cognition runtime and evolving user model",
    summary:
      "Add automated hypothesis proposal, blind evidence scoring, statistical verification, and user-model inference with sticky dissent.",
    status: "Planned",
    source: "SHOWCASE.md §10",
  },
  {
    wave: "W6",
    title: "Confirmatory experiments and meta-memory",
    summary:
      "Run the pre-registered H1 to H4 substrate experiments after the pilot freeze, add gap reporting, and measure ablations and cost.",
    status: "Planned",
    source: "SHOWCASE.md §10",
  },
  {
    wave: "W7",
    title: "Profiles and Personal Digital Twin application",
    summary:
      "Ship the four-profile registry, the Personal Digital Twin application over the public API, and coding-agent integration.",
    status: "Planned",
    source: "SHOWCASE.md §10",
  },
  {
    wave: "W8",
    title: "Thesis and reproducible release",
    summary:
      "Write the thesis across all four contribution families, package one-command reproduction of every table and figure, and release the suites.",
    status: "Planned",
    source: "SHOWCASE.md §10",
  },
] as const;
