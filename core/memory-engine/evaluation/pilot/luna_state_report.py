"""Score available memory only for the frozen authored timelines using reviewed source turns."""

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path
from typing import Any

from evaluation.pilot.ergo_live import inputs

# The role of each source turn is fixed by ERGO_PREFERENCE_DEV before dispatch. A multiple-clause
# turn requires a value marker in the exact stored support, so the wrong clause cannot earn credit.
DEFAULTS = {
    "feedback": {1: "annotated screenshot", 3: "voice note"},
    "notifications": {1: "correo electrónico", 3: "por SMS"},
    "notes": {1: "tableau", 3: "un résumé en prose"},
    "captions": {1: "Spanish", 3: "German", 4: "Spanish"},
}


def score(document: dict[str, Any]) -> dict:
    if not document.get("complete"):
        raise ValueError("incomplete_replay")
    arms = ("extract-v4",) if document.get("mode") == "anchored_preference_relation" else ("extract-v3", "extract-v4")
    roster = inputs()
    states: dict[tuple[str, str, int], tuple[str, int | None]] = {}
    for row in document["snapshots"]:
        stream, arm, turn = row["stream"], row["arm"], row["turn"]
        key = stream, arm, turn
        if key in states or arm not in arms or stream not in roster or type(turn) is not int or not 1 <= turn <= 4:
            raise ValueError("unexpected_snapshot")
        if (turn, row["language"], row["text"]) != roster[stream][turn - 1] or row["episode_count"] != turn:
            raise ValueError("unexpected_source_or_episode_count")
        choices = [
            v
            for v in row["claims"]
            if v["status"] == "active" and v["subject_key"] == "self" and v["um_facet"] == "preference"
        ]
        if len(choices) != 1:
            states[key] = ("conflicting" if choices else "absent", None)
            continue
        current = choices[0]
        if len(current["evidence"]) != 1 or current["lifecycle"] != "asserted":
            raise ValueError("requires_manual_review_of_claim")
        support = current["evidence"][0]
        source_turn = int(support["turn_id"].removeprefix("t"))
        marker = DEFAULTS[stream].get(source_turn)
        if (
            marker is None
            or not 1 <= source_turn <= turn
            or marker.casefold() not in support["quote"].casefold()
            or support["quote"] not in roster[stream][source_turn - 1][2]
            or current["content"] != support["quote"]
        ):
            raise ValueError("requires_manual_review_of_value")
        active_change = max(t for t in DEFAULTS[stream] if t <= turn)
        states[key] = ("correct" if marker == DEFAULTS[stream][active_change] else "stale", source_turn)
    if len(states) != len(arms) * 16:
        raise ValueError("incomplete_snapshots")
    report = {}
    for arm in arms:
        delays = {}
        for stream, changes in DEFAULTS.items():
            for change in sorted(changes)[1:]:
                end = min((t for t in changes if t > change), default=5)
                delays[f"{stream}-{change}"] = next(
                    (t - change for t in range(change, end) if states[stream, arm, t] == ("correct", change)), None
                )
        report[arm] = {
            "states": dict(Counter(v[0] for k, v in states.items() if k[1] == arm)),
            "recognition_delays": delays,
        }
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshots", type=Path)
    args = cli.parse_args()
    raw = args.snapshots.read_bytes()
    data = gzip.decompress(raw) if args.snapshots.suffix == ".gz" else raw
    print(json.dumps(score(json.loads(data)), indent=2, sort_keys=True))
