from contextlib import asynccontextmanager

import pytest

from custom_memory_engine.worker import reembedding
from custom_memory_engine.worker.reembedding import JOB_KIND, job_for


def test_backfill_job_is_pinned_to_the_target_model() -> None:
    job = job_for(user_id="alice", target_model="new-model", job_id="job-1", idempotency_key="cutover-1")
    assert job.kind == JOB_KIND
    assert job.payload == {"target_model": "new-model"}


@pytest.mark.asyncio
async def test_backfill_keyset_pages_are_bounded_and_do_not_skip_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {
        None: (("a", "one"), ("b", "two")),
        "b": (("c", "three"), ("d", "four")),
        "d": (("e", "five"),),
        "e": (),
    }
    cursors: list[str | None] = []
    embedded_batches: list[list[str]] = []
    attached: list[str] = []

    async def page(*_args, after_id: str | None, **_kwargs):
        cursors.append(after_id)
        return pages[after_id]

    @asynccontextmanager
    async def no_scope(*_args, **_kwargs):
        yield

    class Embedder:
        model = "new-model"

        async def embed(self, texts, *, query=False):
            assert query is False
            embedded_batches.append(list(texts))
            return [[1.0] * 384 for _ in texts]

    async def attach(*_args, version_id: str, **_kwargs):
        attached.append(version_id)

    async def epoch(*_args, **_kwargs):
        return 7

    async def fence(*_args, **_kwargs):
        return None

    monkeypatch.setattr(reembedding, "load_backfill_page", page)
    monkeypatch.setattr(reembedding, "load_active_ids", lambda *_args, version_ids, **_kwargs: _async_ids(version_ids))
    monkeypatch.setattr(reembedding, "tenant_scope", no_scope)
    monkeypatch.setattr(reembedding, "attach_embedding", attach)
    monkeypatch.setattr(reembedding, "current_deletion_epoch", epoch)
    monkeypatch.setattr(reembedding, "require_current_deletion_epoch", fence)

    assert (
        await reembedding.backfill(
            object(),
            user_id="alice",
            target_model="new-model",
            embedder=Embedder(),
            schema_name="cme_engine",
            role="runtime",
            batch_size=2,
        )
        == 5
    )
    assert cursors == [None, "b", "d", "e"]
    assert embedded_batches == [["one", "two"], ["three", "four"], ["five"]]
    assert attached == ["a", "b", "c", "d", "e"]


async def _async_ids(version_ids: tuple[str, ...]) -> set[str]:
    return set(version_ids)
