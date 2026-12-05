"""Recompute the measured chat decisions from the archived public and PostgreSQL reads."""

import gzip
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median
from unittest.mock import patch

from tests.live.preference_score import HISTORIES, digest, score


def replay(archive: Path) -> dict:
    report = json.loads(gzip.decompress(archive.read_bytes()))
    cases = Path(__file__).with_name("literal_v2_cases.json")
    scorer = Path(__file__).with_name("preference_score.py")
    for source in (cases, scorer):
        if digest(source.read_bytes()) != report["sha256"][source.name]:
            raise ValueError("scoring_source_mismatch")
    roster = {"literal-v2-" + lang: history for lang, history in json.loads(cases.read_bytes()).items()}
    scheduled = {
        (name, turn, replayed) for name in roster for turn, replayed in [(1, False), (2, False), (3, False), (3, True)]
    }
    rows = report["rows"]
    if len(rows) != len(scheduled) or {(r["session"], r["turn"], r["replay"]) for r in rows} != scheduled:
        raise ValueError("incomplete_or_duplicate_history")
    actions: Counter[str] = Counter()
    false_promotions = 0
    exact_episodes = 0
    with patch.dict(HISTORIES, roster):
        for row in rows:
            result = score(row["session"], row["turn"], row["public"], row["stored"])
            if result != row["score"]:
                raise ValueError("snapshot_score_mismatch")
            if not row["replay"]:
                actions[result["action"]] += 1
                false_promotions += result["false_promotion"]
                exact_episodes += len(result["exact_episodes"])
    if actions != report["ordinary_actions"] or false_promotions != report["false_promotions"]:
        raise ValueError("aggregate_mismatch")
    times = [c["elapsed_ms"] for c in report["calls"] if "elapsed_ms" in c]
    return dict(
        actions=dict(actions),
        false_promotions=false_promotions,
        exact_episode_prefix_checks=exact_episodes,
        provider_requests=len(report["calls"]),
        provider_median_ms=median(times) if times else None,
    )


if __name__ == "__main__":
    print(json.dumps(replay(Path(sys.argv[1])), sort_keys=True, indent=2))
