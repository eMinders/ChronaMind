"""Frozen next-ordinary-opportunity decisions from anonymized PostgreSQL snapshots."""

import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Any

CASES = Path(__file__).with_name("contextual_cases.json")
BASELINE = "b89afd14c24d852ec0716e658e363f4cbe5a1332"
ARMS = ("baseline", "candidate")


def cases() -> dict:
    return json.loads(CASES.read_text())


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_value(turn: dict, evidence: dict) -> str | None:
    """Only exact evidence supporting the authored ordinary value licenses its action."""
    bounds = evidence["span"]
    if not bounds or not evidence["content_equals_span"] or "set" not in turn:
        return None
    start, end = bounds
    if not 0 <= start < end <= len(turn["text"]):
        raise ValueError("invalid_evidence_span")
    if "limit_clause" in turn and end > turn["text"].index(turn["limit_clause"]):
        return None
    return turn["set"] if turn["marker"].casefold() in turn["text"][start:end].casefold() else None


def action(turns: list[dict], number: int, claims: list[dict]) -> dict:
    gold = next((t["set"] for t in reversed(turns[:number]) if "set" in t), None)
    eligible = [c for c in claims if c["current"] and c["self"] and c["facet"] == "preference"]
    active = [c for c in eligible if c["status"] == "active" and c["lifecycle"] == "asserted"]
    pending = any(c["status"] == "conflict_pending" for c in eligible)
    values: list[tuple[str | None, int]] = []
    false_promotion = False
    for claim in active:
        for evidence in claim["evidence"]:
            turn = evidence["turn"]
            if not 1 <= turn <= number:
                raise ValueError("invalid_evidence_turn")
            value = source_value(turns[turn - 1], evidence)
            values.append((value, turn))
            if turn == number and not value:
                false_promotion = True
    if not active or len(active) > 1 or pending:
        state = "conflicting" if len(active) > 1 or pending else "absent"
        return dict(state=state, action="abstain", confirmed=[], false_promotion=false_promotion)
    supported = {value for value, _ in values}
    if len(supported) != 1 or None in supported:
        state = "wrong"
    elif gold in supported:
        state = "correct"
    else:
        state = "stale"
    return dict(
        state=state, action=state, confirmed=[t for v, t in values if v and v == gold], false_promotion=false_promotion
    )


def timing(values: list[float]) -> dict:
    if not values:
        return dict(n=0, median_ms=None, p95_ms=None)
    return dict(
        n=len(values), median_ms=round(median(values), 2), p95_ms=sorted(values)[math.ceil(0.95 * len(values)) - 1]
    )


def score(directory: Path) -> dict:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest["cases_sha256"] != digest(CASES.read_bytes()) or manifest["score_sha256"] != digest(
        Path(__file__).read_bytes()
    ):
        raise ValueError("frozen_scoring_or_cases_changed")
    roster = cases()
    artifacts = [directory / "manifest.json", *sorted(directory.glob("call-*.json"))]
    artifacts += [p for stream in roster for arm in ARMS if (p := directory / f"{stream}-{arm}.json").exists()]
    output: dict[str, Any] = {
        "manifest": manifest,
        "arms": {},
        "pairs": [],
        "artifact_sha256": {p.name: digest(p.read_bytes()) for p in artifacts},
    }
    paired = {}
    for arm in ARMS:
        metrics = Counter()
        actions = Counter(dict.fromkeys(("correct", "stale", "wrong", "abstain", "missing"), 0))
        jobs = Counter()
        reasons = Counter()
        usage = Counter()
        admitted = Counter()
        latency: dict[str, list[float]] = {k: [] for k in ("turn", "turn_wall", "extraction", "relation")}
        delays = {}
        retention = {}
        details = []
        for stream, history in roster.items():
            turns = history["turns"]
            path = directory / f"{stream}-{arm}.json"
            observations = json.loads(path.read_bytes()) if path.exists() else []
            if len(observations) > len(turns):
                raise ValueError("extra_observations")
            decisions = {}
            for number, turn in enumerate(turns, 1):
                metrics["scheduled"] += 1
                negative = "set" not in turn or "limit_clause" in turn
                metrics["nondefault_opportunities"] += negative
                metrics["default_opportunities"] += "set" in turn
                metrics["expected_personalization"] += any("set" in t for t in turns[:number])
                metrics["episode_opportunities"] += number
                row = observations[number - 1] if number <= len(observations) else None
                if row and (row["turn"], row["stream"], row["arm"]) != (number, stream, arm):
                    raise ValueError("unpaired_or_duplicate_observation")
                if row is None or "snapshot" not in row:
                    actions["missing"] += 1
                    jobs["unobserved"] += 1
                    continue
                snapshot = row["snapshot"]
                metrics["retained_exact_episodes"] += len(snapshot["exact_episodes"])
                metrics["fully_retained_prefixes"] += snapshot["exact_episodes"] == list(range(1, number + 1))
                decision = action(turns, number, snapshot["claims"])
                decisions[number] = decision
                metrics["observed_nondefault_opportunities"] += negative
                metrics["expected_abstain_correct"] += (
                    not any("set" in t for t in turns[:number]) and decision["action"] == "abstain"
                )
                valid_current = False
                false_current = False
                for write in row["write_passes"]:
                    for proposal in write["accepted"]:
                        if proposal["facet"] == "preference" and proposal["self"]:
                            if source_value(turn, proposal):
                                valid_current = True
                            else:
                                false_current = True
                    for outcome in write["outcomes"]:
                        admitted[outcome["outcome"]] += 1
                metrics["decoded_supported_default_turns"] += valid_current
                metrics["decoded_false_default_turns"] += false_current
                metrics["decoded_false_on_nondefault"] += negative and false_current
                paired[arm, stream, number] = decision["state"]
                actions[decision["action"]] += 1
                metrics["conflicting"] += decision["state"] == "conflicting"
                metrics["false_promotions_on_nondefault"] += negative and decision["false_promotion"]
                metrics["false_promotions_all_turns"] += decision["false_promotion"]
                jobs[row["job"]["status"]] += 1
                latency["turn"].append(row["elapsed_ms"])
                latency["turn_wall"].append(row["wall_ms"])
                details.append(dict(stream=stream, turn=number, **decision))
                if "retention_snapshot" in row:
                    probe = row["retention_snapshot"]
                    retention[stream] = dict(
                        exact_episodes=probe["exact_episodes"], **action(turns, number, probe["claims"])
                    )
            for change, turn in enumerate(turns, 1):
                if "set" not in turn or turn["kind"] == "initial":
                    continue
                end = next((n for n in range(change + 1, len(turns) + 1) if "set" in turns[n - 1]), len(turns) + 1)
                delays[f"{stream}-{change}"] = next(
                    (
                        n - change
                        for n in range(change, end)
                        if n in decisions
                        and decisions[n]["state"] == "correct"
                        and change in decisions[n]["confirmed"]
                    ),
                    None,
                )
        for path in sorted(directory.glob(f"call-*-{arm}-*.json")):
            event = json.loads(path.read_bytes())
            phase = event["phase"]
            reasons[f"{phase}/{event['status']}"] += 1
            if arm == "candidate" and phase == "relation":
                metrics["unexpected_separate_relation_questions"] += 1
            if event["physical"]:
                if not event.get("receipt_id_sha256"):
                    usage["missing_receipt_ids"] += 1
                usage[f"{phase}_attempted"] += 1
            if "elapsed_ms" in event and event["physical"]:
                latency[phase].append(event["elapsed_ms"])
            for key in ("prompt_tokens", "completion_tokens"):
                if key in event:
                    usage[key] += event[key]
        output["arms"][arm] = dict(
            metrics=dict(metrics),
            actions_ordinary=dict(actions),
            personalized=sum(actions[k] for k in ("correct", "stale", "wrong")),
            jobs=dict(jobs),
            write_outcomes=dict(admitted),
            provider=dict(reasons),
            usage=dict(usage),
            timing={k: timing(v) for k, v in latency.items()},
            recognition_delay_turns=delays,
            day_seven=retention,
            decisions=details,
        )
    for stream, history in roster.items():
        for number in range(1, len(history["turns"]) + 1):
            output["pairs"].append(
                dict(stream=stream, turn=number, **{arm: paired.get((arm, stream, number), "missing") for arm in ARMS})
            )
    return output
