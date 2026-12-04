"""Fixed, provider-free simulation. Run python -m research.behavioral.state_filter."""

import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from itertools import pairwise
from random import Random
from statistics import median

from chronamind_cognition.facets import propose_durable_facet
from custom_memory_engine.api.facet_predicate import SLOTS, Observation

SLOT = "context_2"
SCOPE = "/u/state_filter/"
VALUES = SLOTS[SLOT][1]
ARMS = ("u-public-v3", "v3-state-filter-v1")
STRATA = ("stable_noise", "durable_change", "intermittent_change", "hidden_gap")


@dataclass(frozen=True)
class Case:
    stratum: str
    truth: tuple[str, ...]
    seen: tuple[str | None, ...]
    paired_gap: range = range(0)


def other(rng: Random, value: str) -> str:
    return rng.choice([v for v in VALUES if v != value])


def roster() -> tuple[Case, ...]:
    rng = Random(20261204)
    cases = []
    for stratum in STRATA:
        gap = stratum == "hidden_gap"
        for _ in range(16 if gap else 32):
            value = rng.choice(VALUES)
            truth = []
            seen = []
            for t in range(1, 25):
                if stratum == "durable_change" and t == 12:
                    value = other(rng, value)
                if stratum == "intermittent_change" and t > 1 and rng.random() < 0.08:
                    value = other(rng, value)
                truth.append(value)
                if (gap and 10 <= t <= 14) or rng.random() < 0.10:
                    seen.append(None)
                    continue
                noise = {"stable_noise": 0.20, "intermittent_change": 0.12}.get(stratum, 0.10)
                seen.append(other(rng, value) if rng.random() < noise else value)
            if gap:
                end = next((i for i in range(11, 24) if seen[i] is not None), 24)
                interval = range(11, end)
                cases.append(Case(stratum, tuple(truth), tuple(seen), interval))
                changed = other(rng, value)
                truth[11:] = [changed] * 13
                swap = {value: changed, changed: value}
                seen[11:] = [swap.get(v, v) if v is not None else None for v in seen[11:]]
            else:
                interval = range(0)
            cases.append(Case(stratum, tuple(truth), tuple(seen), interval))
    return tuple(cases)


def filter_value(values: Sequence[str | None]) -> str | None:
    """Filter only the public categorical choices in one chronological prefix."""
    posterior = dict.fromkeys(VALUES, 1 / len(VALUES))
    alternatives = len(VALUES) - 1
    present = 0
    for observed in values:
        weights = {v: 0.92 * p + 0.08 * (1 - p) / alternatives for v, p in posterior.items()}
        if observed is not None:
            present += 1
            for v in VALUES:
                weights[v] *= 0.88 if v == observed else 0.12 / alternatives
        total = sum(weights.values())
        posterior = {v: weight / total for v, weight in weights.items()}
    # The 0.90 threshold admits at most one state under a normalized posterior.
    return next((v for v, p in posterior.items() if present >= 2 and p >= 0.90), None)


def decisions(seen: tuple[str | None, ...], arm: str) -> list[str | None]:
    observations = [Observation(str(i), SCOPE, SLOT, v) if v is not None else None for i, v in enumerate(seen)]
    results: list[str | None] = [None]
    for end in range(2, len(seen) + 1):
        if arm == ARMS[0]:
            proposal = propose_durable_facet(observations[:end], scope=SCOPE, slot=SLOT)
            results.append(proposal.predicate.value if proposal else None)
        elif arm == ARMS[1]:
            results.append(filter_value(seen[:end]))
        else:
            raise ValueError("unknown_arm")
    return results


def delays(case: Case, choices: Sequence[str | None]) -> list[int | None]:
    starts = [i for i in range(1, len(case.truth)) if case.truth[i] != case.truth[i - 1]]
    measured = []
    for start, end in pairwise([*starts, len(case.truth)]):
        grounded = [i for i in range(start, end) if case.seen[i] is not None]
        measured.append(
            next((i - start + 1 for i, j in pairwise(grounded) if choices[i] == choices[j] == case.truth[i]), None)
        )
    return measured


@dataclass
class Counts:
    correct: int = 0
    wrong: int = 0
    stale: int = 0
    abstain: int = 0

    def add(self, guess: str | None, truth: Sequence[str], i: int) -> None:
        if guess == truth[i]:
            self.correct += 1
        elif guess is None:
            self.abstain += 1
        else:
            self.wrong += 1
            self.stale += guess in truth[:i]

    def summary(self) -> dict:
        total = self.correct + self.wrong + self.abstain
        emitted = self.correct + self.wrong
        return {
            **asdict(self),
            "total": total,
            "accuracy": self.correct / total,
            "wrong_rate": self.wrong / total,
            "stale_rate": self.stale / total,
            "abstain_rate": self.abstain / total,
            "emitted_accuracy": self.correct / emitted if emitted else None,
        }


def delay_summary(samples: list[int | None]) -> dict:
    observed = [n for n in samples if n is not None]
    return dict(
        transitions=len(samples), censored=len(samples) - len(observed), median=median(observed) if observed else None
    )


def run() -> dict:
    cases = roster()
    encoded = [(c.stratum, c.truth, c.seen, list(c.paired_gap)) for c in cases]
    digest = hashlib.sha256(json.dumps(encoded, separators=(",", ":")).encode()).hexdigest()
    result = {}
    for arm in ARMS:
        counts: defaultdict[str, Counts] = defaultdict(Counts)
        times: defaultdict[str, list[int | None]] = defaultdict(list)
        for c in cases:
            choices = decisions(c.seen, arm)
            changes = delays(c, choices)
            times["all"].extend(changes)
            times[c.stratum].extend(changes)
            for i in range(1, len(choices)):
                gap = "paired_gap" if i in c.paired_gap else "other"
                recent = "recent_missing" if None in c.seen[max(0, i - 2) : i + 1] else "recent_complete"
                for group in ("all", c.stratum, gap, recent):
                    counts[group].add(choices[i], c.truth, i)
        result[arm] = {
            "decisions": {k: v.summary() for k, v in counts.items()},
            "delay": {k: delay_summary(v) for k, v in times.items()},
        }
    return {"roster_sha256": digest, "arms": result}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
