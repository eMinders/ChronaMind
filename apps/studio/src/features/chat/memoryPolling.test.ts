import { describe, expect, it } from "vitest";
import { memoryItem, memoryView } from "@/api/samples";
import { expire, fingerprint, observe, startPolling } from "./memoryPolling";

const BERLIN = memoryView({
  known_facts: [
    memoryItem({
      id: "v-berlin",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "I live in Berlin",
    }),
  ],
});
const PARIS = memoryView({
  known_facts: [
    memoryItem({
      id: "v-paris",
      kind: "claim",
      lifecycle: "asserted",
      channel: "facts",
      content: "I moved to Paris",
    }),
  ],
  conversation: [
    memoryItem({
      id: "ep-2",
      kind: "episode",
      lifecycle: "observed",
      channel: "facts",
      content: "I moved to Paris",
    }),
  ],
});

describe("fingerprint", () => {
  it("is the same for the same items in any order, and empty for no data", () => {
    const a = memoryView({
      known_facts: [BERLIN.known_facts[0], PARIS.known_facts[0]],
    });
    const b = memoryView({
      known_facts: [PARIS.known_facts[0], BERLIN.known_facts[0]],
    });
    expect(fingerprint(a)).toBe(fingerprint(b));
    expect(fingerprint(undefined)).toBe("");
  });

  it("changes when an item is added, removed or replaced", () => {
    expect(fingerprint(BERLIN)).not.toBe(fingerprint(PARIS));
  });
});

describe("the polling rule", () => {
  it("keeps polling while nothing has changed", () => {
    let state = startPolling(fingerprint(BERLIN));
    for (let i = 0; i < 5; i += 1) {
      state = observe(state, fingerprint(BERLIN));
    }
    expect(state.polling).toBe(true);
  });

  it("keeps polling until the window closes, even after the change has settled", () => {
    let state = startPolling(fingerprint(BERLIN));
    for (let i = 0; i < 10; i += 1) {
      state = observe(state, fingerprint(PARIS)); // the change arrives and holds
      expect(state.polling).toBe(true);
    }
    state = expire(state);
    expect(state.polling).toBe(false);
    expect(state.noChange).toBe(false);
  });

  it("registers a write that lands after an earlier write had settled (slow provider, two turns in a row)", () => {
    // J1 with a slow classifier (Obelion, 2026-12-03): the reply arrives before either write, the Berlin
    // claim lands and holds still for several polls, and only then does the previous turn's write land the
    // Paris claim. Stopping early on the settled Berlin state hid Paris until a reload.
    let state = startPolling(fingerprint(memoryView()));
    for (let i = 0; i < 5; i += 1) {
      state = observe(state, fingerprint(BERLIN));
    }
    state = observe(state, fingerprint(PARIS)); // the previous turn's claim lands late
    expect(state.polling).toBe(true);
    expect(state.last).toBe(fingerprint(PARIS));
  });

  it("keeps polling while the memory is still moving (the turn lands before the fact)", () => {
    const turnOnly = memoryView({
      known_facts: BERLIN.known_facts,
      conversation: PARIS.conversation,
    });
    let state = startPolling(fingerprint(BERLIN));
    state = observe(state, fingerprint(turnOnly));
    state = observe(state, fingerprint(turnOnly));
    state = observe(state, fingerprint(PARIS)); // the fact replaces Berlin: a new change
    expect(state.last).toBe(fingerprint(PARIS));
    expect(state.polling).toBe(true);
  });

  it("keeps polling while only the conversation changed, until the fact itself lands", () => {
    // Live run 3 on #344: the Paris turn lands first and holds still while the classifier decides; the claim
    // lands a few seconds later. The old early-stop rule could stop here; polling now runs to the window.
    const turnOnly = memoryView({
      known_facts: BERLIN.known_facts,
      conversation: PARIS.conversation,
    });
    let state = startPolling(fingerprint(BERLIN));
    for (let i = 0; i < 5; i += 1) {
      state = observe(state, fingerprint(turnOnly));
      expect(state.polling).toBe(true);
    }
    state = observe(state, fingerprint(PARIS)); // the fact lands
    for (let i = 0; i < 5; i += 1) {
      expect(state.polling).toBe(true);
      state = observe(state, fingerprint(PARIS));
    }
    state = expire(state);
    expect(state.polling).toBe(false);
    expect(state.noChange).toBe(false);
  });

  it("a turn that stores no fact still counts as a change when the window closes", () => {
    const turnOnly = memoryView({ conversation: PARIS.conversation });
    const state = expire(
      observe(startPolling(fingerprint(memoryView())), fingerprint(turnOnly)),
    );
    expect(state.noChange).toBe(false);
  });

  it("when the window closes with no change, says so", () => {
    const state = expire(
      observe(startPolling(fingerprint(BERLIN)), fingerprint(BERLIN)),
    );
    expect(state.polling).toBe(false);
    expect(state.noChange).toBe(true);
  });

  it("when the window closes after a change, does not claim nothing was stored", () => {
    const state = expire(
      observe(startPolling(fingerprint(BERLIN)), fingerprint(PARIS)),
    );
    expect(state.polling).toBe(false);
    expect(state.noChange).toBe(false);
  });

  it("ignores polls after it has stopped", () => {
    const stopped = expire(startPolling("a"));
    expect(observe(stopped, "b")).toBe(stopped);
    expect(expire(stopped)).toBe(stopped);
  });
});
