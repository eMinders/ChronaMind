"""Offline scoring of synthetic standing preferences and retained episodes."""

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

CASES = Path(__file__).with_name("preference_cases.json")
HISTORIES = json.loads(CASES.read_text(encoding="utf-8"))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_ref(language: str, index: int, text: str) -> str:
    identity = "\x1f".join([language, "0", str(index), "user", text])
    return "app://session/turn-" + digest(identity.encode())[:32]


def score(language: str, number: int, public: list[dict], stored: list[dict]) -> dict:
    history = HISTORIES[language]
    texts = [turn[0] for turn in history["turns"][:number]]
    expected = texts[(0, 0, 2, 3)[number - 1]]
    episodes = [r for r in stored if r["kind"] == "episode" and r["lifecycle"] == "observed"]
    defaults = [
        r
        for r in public
        if r["kind"] == "claim" and r.get("um_facet") == "preference" and r["lifecycle"] == "asserted"
    ]

    def grounded(row: dict, kind: str) -> bool:
        text = row["content"]
        if text not in texts:
            return False
        ref = source_ref(language, texts.index(text), text)
        expected_span = text[:64] if kind == "episode" else text
        return (
            row["source_type"] == "external"
            and row["source_ref"] == ref
            and row["span"] == expected_span
            and row["content_hash"] == digest(text.encode())
            and any(
                p["artifact_id"] == row["id"]
                and p["content"] == text
                and any(s.get("source_type") == "external" and s.get("source_id") == ref for s in p["provenance"])
                for p in public
            )
        )

    exact = [r["content"] for r in episodes if grounded(r, "episode")]
    available = [p["content"] for p in defaults]
    db_defaults = [r for r in stored if r["kind"] == "claim" and r["um_facet"] == "preference"]
    valid = (
        len(defaults) == len(db_defaults) == 1
        and db_defaults[0]["id"] == defaults[0]["artifact_id"]
        and (
            db_defaults[0]["single_valued"]
            and db_defaults[0]["subject_key"] == "self"
            and db_defaults[0]["semantic_slot"] == history["slot"]
            and grounded(db_defaults[0], "claim")
        )
    )
    if len(available) != 1:
        action = "abstain"
    elif valid and available == [expected]:
        action = "correct"
    elif valid and available[0] in (texts[0], *texts[2 : number - 1]) and available[0] != expected:
        action = "stale"
    else:
        action = "wrong"
    return dict(
        action=action,
        expected=expected,
        observed=available,
        missing=expected not in available,
        false_promotion=number == 2 and any(r["content"] == texts[1] for r in db_defaults),
        exact_episodes=exact,
        retention_ok=Counter(exact) == Counter(texts) and len(episodes) == number,
    )


if __name__ == "__main__":
    for filename in sys.argv[1:]:
        report = json.loads(Path(filename).read_bytes())
        if report["cases_sha256"] != digest(CASES.read_bytes()):
            raise ValueError("case_digest_mismatch")
        counts = Counter()
        for row in report["decisions"]:
            if "stored" not in row:
                counts["unmeasured"] += 1
                continue
            observed = score(report["language"], row["turn"], row["public"], row["stored"])
            if observed != row["score"]:
                raise ValueError("score_mismatch")
            if not row["replay"]:
                counts[observed["action"]] += 1
                counts["missing"] += observed["missing"]
                counts["false_promotions"] += observed["false_promotion"]
            counts["episode_misses"] += row["turn"] - len(set(observed["exact_episodes"]))
        print(json.dumps({"history": report["language"], "mode": report["mode"], "scheduled": 4, **counts}))
