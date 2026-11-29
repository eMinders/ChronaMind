import { describe, expect, it } from "vitest";
import {
  ARCHITECTURE_NODES,
  NOT_CONFIRMATORY,
  NOT_YET_BUILT,
  RESULTS,
  STATUS_LEGEND,
  type Status,
} from "./evidence";

const EMOJI_OR_SYMBOL_RE = /[\p{Extended_Pictographic}\p{So}]/u;

describe("evidence content", () => {
  it("carries N, split, and a SHOWCASE.md source on every measured result", () => {
    expect(RESULTS.length).toBeGreaterThanOrEqual(5);

    for (const row of RESULTS) {
      expect(row.measurement.trim().length).toBeGreaterThan(0);
      expect(row.result.trim().length).toBeGreaterThan(0);
      expect(row.n.trim().length).toBeGreaterThan(0);
      expect(["development split", "engineering measurement"]).toContain(
        row.split,
      );
      expect(row.source).toContain("SHOWCASE.md");
    }
  });

  it("matches every required figure and sample size from SHOWCASE.md §8.2", () => {
    const deletion = RESULTS.find((r) =>
      /deletion leak scan/i.test(r.measurement),
    );
    expect(deletion).toBeDefined();
    expect(deletion?.result).toContain("0/20");
    expect(deletion?.result).toContain("20/20");
    expect(deletion?.result).toContain("0.168");
    expect(deletion?.n).toContain("20");
    expect(deletion?.split).toBe("development split");

    const ndcg = RESULTS.find((r) => /nDCG/i.test(r.measurement));
    expect(ndcg).toBeDefined();
    expect(ndcg?.result).toContain("0.882");
    expect(ndcg?.result).toContain("0.765");
    expect(ndcg?.result).toContain("0.726");
    expect(ndcg?.n).toContain("64");
    expect(ndcg?.n).toContain("49");
    expect(ndcg?.split).toBe("development split");

    const recall = RESULTS.find((r) => /Recall@5/i.test(r.measurement));
    expect(recall).toBeDefined();
    expect(recall?.result).toContain("0.982");
    expect(recall?.result).toContain("0.393");
    expect(recall?.n).toContain("64");
    expect(recall?.n).toContain("49");
    expect(recall?.split).toBe("development split");

    const judge = RESULTS.find((r) => /relevance judge/i.test(r.measurement));
    expect(judge).toBeDefined();
    expect(judge?.result).toContain("0.125 to 0");
    expect(judge?.result).toContain("1/8 to 0/8");
    expect(judge?.result).toContain("2.73");
    expect(judge?.result).toContain("448");
    expect(judge?.n).toContain("8");
    expect(judge?.split).toBe("development split");

    const orderModel = RESULTS.find((r) =>
      /deletion-order model/i.test(r.measurement),
    );
    expect(orderModel).toBeDefined();
    expect(orderModel?.result).toContain("0 violations");
    expect(orderModel?.result).toContain("10,838");
    expect(orderModel?.n).toContain("63,488");
    expect(orderModel?.split).toBe("engineering measurement");
  });

  it("states explicitly that no confirmatory experiment has been run yet", () => {
    expect(NOT_CONFIRMATORY).toBe(
      "No confirmatory experiment has been run yet.",
    );
  });

  it("defines the four status legend entries with words only and no emojis or symbols", () => {
    const expectedStatuses: readonly Status[] = [
      "Implemented",
      "Partial",
      "Planned",
      "Research design",
    ];

    expect(STATUS_LEGEND.map((entry) => entry.status)).toEqual(
      expectedStatuses,
    );

    for (const entry of STATUS_LEGEND) {
      expect(entry.description.trim().length).toBeGreaterThan(0);
      expect(entry.source).toContain("SHOWCASE.md");
      expect(EMOJI_OR_SYMBOL_RE.test(entry.status)).toBe(false);
      expect(EMOJI_OR_SYMBOL_RE.test(entry.description)).toBe(false);
    }
  });

  it("marks Tier B cognition and Personal Digital Twin as Planned in the architecture", () => {
    const tierB = ARCHITECTURE_NODES.find((n) => n.id === "tier-b-cognition");
    const pdt = ARCHITECTURE_NODES.find(
      (n) => n.id === "personal-digital-twin",
    );

    expect(tierB?.status).toBe("Planned");
    expect(pdt?.status).toBe("Planned");

    for (const node of ARCHITECTURE_NODES) {
      expect(node.source).toContain("SHOWCASE.md");
    }
  });

  it("lists W4 through W8 in Not yet built, one line each, with sources", () => {
    expect(NOT_YET_BUILT.map((item) => item.wave)).toEqual([
      "W4",
      "W5",
      "W6",
      "W7",
      "W8",
    ]);

    for (const item of NOT_YET_BUILT) {
      expect(item.title.trim().length).toBeGreaterThan(0);
      expect(item.summary.trim().length).toBeGreaterThan(0);
      expect(item.summary).not.toContain("\n");
      expect(item.status).toBe("Planned");
      expect(item.source).toContain("SHOWCASE.md");
    }
  });
});
