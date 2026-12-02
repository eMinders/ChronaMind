/**
 * The recorded fixtures are safe to commit and say what the API says (WEB-13).
 *
 * `npm run record-fixtures` scrubs what it records; this test is the guarantee, so a fixture recorded by a broken or
 * bypassed scrubber cannot be committed: no token, no real email (only `demo@example.com`), no real chat-session
 * reference (only the stable fake). It also checks what the type check cannot see in a JSON file: the literal values.
 */
import { describe, expect, it } from "vitest";
import { fixtureManifest, fixtures } from "./fixtures";

const raw = import.meta.glob<string>("./fixtures/*.json", {
  query: "?raw",
  import: "default",
  eager: true,
});
const texts = Object.entries(raw).map(([path, text]) => ({
  name: path.slice(path.lastIndexOf("/") + 1),
  text,
}));
const files = texts.map(({ name }) => name);
const manifestText =
  texts.find(({ name }) => name === "manifest.json")?.text ?? "";

function rawKeyCount(key: string): number {
  return manifestText.match(new RegExp(`\\"${key}\\"\\s*:`, "g"))?.length ?? 0;
}

describe("recorded fixtures", () => {
  it.each(texts)("$name contains no token", ({ text }) => {
    expect(text).not.toMatch(/eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+/); // a JWT
    expect(text).not.toMatch(/"(access_token)"\s*:\s*"(?!mock-token")/);
    expect(text).not.toMatch(/Bearer\s+\S/i);
  });

  it.each(texts)("$name names no email but demo@example.com", ({ text }) => {
    const emails = text.match(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g) ?? [];
    expect(
      emails.filter((email: string) => email !== "demo@example.com"),
    ).toEqual([]);
  });

  it.each(texts)("$name keeps no real chat-session reference", ({ text }) => {
    const refs = text.match(/app:\/\/session\/[^"\s]*/g) ?? [];
    expect(
      refs.filter(
        (ref: string) => !/^app:\/\/session\/demo-session(\/|$)/.test(ref),
      ),
    ).toEqual([]);
  });

  it("has one raw provenance declaration per manifest key", () => {
    expect(rawKeyCount("source")).toBe(1);
    expect(rawKeyCount("model_source")).toBe(
      fixtureManifest.source === "recorded" ? 1 : 0,
    );
  });

  it("labels synthesized and recorded provenance distinctly", () => {
    expect(["synthesized", "recorded"]).toContain(fixtureManifest.source);
    if (fixtureManifest.source === "synthesized") {
      expect(fixtureManifest.model_source).toBeUndefined();
    } else {
      expect(["local_stub", "unspecified"]).toContain(
        fixtureManifest.model_source,
      );
    }
  });

  it("lists every fixture file in the manifest, and nothing else", () => {
    const listed = fixtureManifest.steps.map((entry) => `${entry.step}.json`);
    expect([...listed].sort()).toEqual(
      files.filter((name) => name !== "manifest.json").sort(),
    );
    for (const entry of fixtureManifest.steps) {
      expect(entry.method).toMatch(/^(GET|POST)$/);
      expect(entry.path).toMatch(/^\/api\/v1\//);
      expect(entry.status).toBe(200);
    }
  });

  it("uses only literal values the API defines", () => {
    const channels = ["facts", "hypotheses", "procedures", "conflicts", "none"];
    const kinds = ["episode", "claim", "procedure", "abstraction"];
    const lifecycles = [
      "observed",
      "asserted",
      "inferred",
      "contested",
      "retired",
    ];
    const items = Object.values(fixtures).flatMap((fixture) => {
      const found: { channel: string; kind: string; lifecycle: string }[] = [];
      JSON.stringify(fixture, (_key, value: unknown) => {
        if (
          value &&
          typeof value === "object" &&
          "kind" in value &&
          "lifecycle" in value
        ) {
          found.push(value as (typeof found)[number]);
        }
        return value;
      });
      return found;
    });
    expect(items.length).toBeGreaterThan(10);
    for (const item of items) {
      expect(channels).toContain(item.channel);
      expect(kinds).toContain(item.kind);
      expect(lifecycles).toContain(item.lifecycle);
    }
    expect(["up", "down", "not_configured"]).toContain(fixtures.health.engine);
    for (const change of fixtures.changesBerlinParis.changes) {
      expect(["added", "removed", "changed"]).toContain(change.outcome);
    }
  });
});
