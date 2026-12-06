"""Synthetic offline controls for the paired Ergo persistence replay."""

import json
import os
from collections.abc import Awaitable, Callable
from functools import wraps
from itertools import product
from pathlib import Path

import pytest

from custom_memory_engine.integrations.wire import ModelError
from evaluation.pilot.ergo_pg import ARMS, ENGINE_REV, MODEL, STREAMS, TURNS, paired_rows, pinned_python, replay

requires_database = pytest.mark.skipif(not os.getenv("CME_TEST_DATABASE_URL"), reason="requires disposable PostgreSQL")


def pinned_control(control: Callable[[Path], Awaitable[None]]) -> Callable[[Path], Awaitable[None]]:
    """Run DB controls against the original edition when the checkout has advanced."""

    @wraps(control)
    async def run(tmp_path: Path) -> None:
        if os.environ.get("ERGO_PG_PINNED") == ENGINE_REV:
            await control(tmp_path)
            return
        pinned_python(
            "-c",
            "import asyncio, importlib, sys\nfrom pathlib import Path\n"
            "fn = getattr(importlib.import_module(sys.argv[1]), sys.argv[2])\n"
            "asyncio.run(fn(Path(sys.argv[3])))",
            "evaluation.pilot.tests." + control.__module__.split(".")[-1],
            control.__name__,
            str(tmp_path),
        )

    return run


def responses() -> list[dict]:
    rows = []
    for stream, arm, turn in product(STREAMS, ARMS, TURNS):
        text = ("I usually prefer blue.", "I now prefer amber.", "Another ordinary day.", "The day is over.")[turn - 1]
        row: dict = dict(stream=stream, arm=arm, turn=turn, model=MODEL, language="en", text=text, reason="ok")
        if turn == 3:
            row["reason"] = "timeout"
        else:
            # A changed slot can leave two incompatible standing preferences visible to the reviewer.
            claims = (
                [
                    dict(
                        content=text,
                        quote=text,
                        kind="claim",
                        semantic_slot=("color" if turn == 1 else "hue"),
                        cardinality="single",
                        assertion_mode="asserted",
                        um_facet="preference",
                        preference_scope="current_default",
                        confidence=0.99,
                    )
                ]
                if turn < 3
                else []
            )
            row["document"] = dict(claims=claims)
        rows.append(row)
    return rows


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "pair", "document"])
def test_incomplete_or_inconsistent_pairs_are_refused(mutation: str) -> None:
    rows = responses()
    if mutation == "missing":
        rows.pop()
    elif mutation == "duplicate":
        rows[-1] = rows[0]
    elif mutation == "pair":
        rows[0]["text"] += "!"
    else:
        del rows[0]["document"]
    with pytest.raises(ValueError):
        paired_rows(rows)


@pytest.mark.integration
@requires_database
@pinned_control
async def test_all_slots_and_episodes_survive_an_unavailable_extraction(tmp_path: Path) -> None:
    source, output = tmp_path / "source", tmp_path / "result"
    source.write_text(json.dumps(responses()[::-1]))
    await replay(source, output)
    result = json.loads(output.read_text())
    assert result["complete"] and len(result["snapshots"]) == 32
    for snapshot in result["snapshots"]:
        turn = snapshot["turn"]
        assert snapshot["episode_count"] == turn
        assert snapshot["scope"] == f"/u/{snapshot['stream']}_{snapshot['arm'][-2:]}/"
        assert snapshot["write_latency_ms"] > 0
        assert {claim["semantic_slot"] for claim in snapshot["claims"]} == (
            {"color"} if turn == 1 else {"color", "hue"}
        )
        for claim in snapshot["claims"]:
            assert claim["extractor_version"] == f"{MODEL}/{snapshot['arm']}"
            assert claim["evidence"][0]["quote"] == claim["content"]
        assert [x["outcome"] for x in snapshot["write_outcomes"]] == (["written"] if turn < 3 else [])
        if turn == 3:
            assert snapshot["reason"] == "timeout"


@pytest.mark.integration
@requires_database
@pinned_control
async def test_a_malformed_success_leaves_an_incomplete_checkpoint(tmp_path: Path) -> None:
    source, output = tmp_path / "source", tmp_path / "result"
    rows = responses()
    rows[1]["document"] = {"malformed": True}
    source.write_text(json.dumps(rows))
    with pytest.raises(ModelError):
        await replay(source, output)
    result = json.loads(output.read_text())
    assert not result["complete"] and [s["turn"] for s in result["snapshots"]] == [1]
