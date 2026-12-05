"""Frozen second edition of the invented behavioral comparison. No random sampling."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import median

from chronamind_cognition.facets import FacetProposal, propose_durable_facet, propose_facet
from custom_memory_engine.api.facet_predicate import Observation

SLOT = "context_2"
POLICIES = ("u-public-v3", "v3-fast-suffix-v1")
COLORS = {"B": "blue", "A": "amber", "G": "green"}


@dataclass(frozen=True)
class Case:
    name: str
    seen: str
    truth: str  # Current latent preference for the decision following each observed prefix.


CASES = (
    Case("stable", "BBBBBBB", "BBBBBBB"),
    Case("isolated-noise", "BBABBBB", "BBBBBBB"),
    Case("double-noise", "BBAABBB", "BBBBBBB"),
    Case("lasting-change", "BBAAAAA", "BBAAAAA"),
    Case("late-change", "GGGGGAA", "GGGGGAA"),
    Case("return", "BGGGBBB", "BGGGBBB"),
    Case("missing", "AA-AA-A", "AAAAAAA"),
    Case("gap-at-change", "GG--AAB", "GGAAAAA"),
    Case("alternating", "BABABAB", "BBBBBBB"),
    Case("ambiguous-blue", "AABGBBB", "AABBBBB"),
    Case("ambiguous-green", "AABGGGG", "AAGGGGG"),
    Case("terminal-change", "BBBBBBA", "BBBBBBA"),
)


def proposal(policy: str, observations: Sequence[Observation | None], scope: str) -> FacetProposal | None:
    if policy == POLICIES[0]:
        return propose_durable_facet(observations, scope=scope, slot=SLOT)
    if policy != POLICIES[1]:
        raise ValueError("unknown_policy")
    pair = observations[-2:]
    if len(pair) != 2 or any(item is None for item in pair):
        return None
    grounded = [item for item in pair if item is not None]
    left, right = grounded
    if left.scope != scope or right.scope != scope or left.slot != SLOT or right.slot != SLOT:
        return None
    if not left.source_id or not right.source_id or left.source_id == right.source_id or left.value != right.value:
        return None
    return propose_facet(grounded, scope=scope, slot=SLOT)


def score(predictions: dict[str, list[str | None]]) -> dict:
    counts: Counter[str] = Counter()
    delays = []
    for case in CASES:
        values = predictions[case.name]
        if len(values) != len(case.truth) or values[0] is not None:
            raise ValueError("incomplete_grid")
        gold = [COLORS[c] for c in case.truth]
        for i in range(1, len(values)):
            value = values[i]
            counts["correct" if value == gold[i] else "abstain" if value is None else "wrong"] += 1
            counts["stale"] += value is not None and value != gold[i] and value in gold[:i]
        starts = [0, *(i for i in range(1, len(values)) if gold[i] != gold[i - 1])]
        for start, end in zip(starts, [*starts[1:], len(values)], strict=True):
            delay = None
            for i in range(max(1, start), end):
                j = next((j for j in range(i + 1, end) if case.seen[j] != "-"), None)
                if j is not None and values[i] == values[j] == gold[i]:
                    delay = i - start + 1
                    break
            delays.append(delay)
    observed = [n for n in delays if n is not None]
    return dict(counts=dict(counts), delays=delays, censored=len(delays) - len(observed), median=median(observed))
