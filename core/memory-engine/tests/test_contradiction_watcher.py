"""C-023 notification budgets limit consumption even when every receipt repeats."""

from itertools import repeat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from chronamind_cognition.contradiction_watcher import InMemoryWatchStore, WatchJournal, watch_contradictions
from tests.integration.test_api_wiring_structure import caller


async def test_zero_does_not_open_stream(tmp_path: Path):
    def stream():
        raise AssertionError("stream consumed")
        yield

    with pytest.raises(ValueError, match="postgres_dsn_required"):
        WatchJournal(tmp_path / "journal")  # type: ignore[arg-type]

    engine = AsyncMock()
    journal = WatchJournal(InMemoryWatchStore())
    assert await watch_contradictions(engine, caller("alice", "B"), stream(), budget=0, journal=journal) == ()
    engine.call.assert_not_awaited()
    await watch_contradictions(engine, caller("alice", "B"), repeat("receipt"), budget=2, journal=journal)
    assert engine.call.await_count == 2


@pytest.mark.parametrize("budget", [-1, True, 33, 1.5, "1"])
async def test_invalid_budget(budget):
    with pytest.raises(ValueError):
        await watch_contradictions(
            AsyncMock(), caller("alice", "B"), (), budget=budget, journal=WatchJournal(InMemoryWatchStore())
        )
