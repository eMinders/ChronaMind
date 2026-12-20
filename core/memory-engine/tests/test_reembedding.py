from contextlib import asynccontextmanager
from typing import cast

import pytest
from psycopg import AsyncConnection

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
    renewed_leases = 0

    async def page(*_args, after_id: str | None, **_kwargs):
        cursors.append(after_id)
        return pages[after_id]

    @asynccontextmanager
    async def no_scope(*_args, **_kwargs):
        yield

    class Embedder:
        model = "new-model"
        dimensions = 384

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

    async def renew() -> bool:
        nonlocal renewed_leases
        renewed_leases += 1
        return True

    async def active_ids(*_args, version_ids, **_kwargs):
        return await _async_ids(tuple(version_id for version_id in version_ids if version_id != "c"))

    monkeypatch.setattr(reembedding, "load_backfill_page", page)
    monkeypatch.setattr(reembedding, "load_active_ids", active_ids)
    monkeypatch.setattr(reembedding, "tenant_scope", no_scope)
    monkeypatch.setattr(reembedding, "attach_embedding", attach)
    monkeypatch.setattr(reembedding, "current_deletion_epoch", epoch)
    monkeypatch.setattr(reembedding, "require_current_deletion_epoch", fence)
    monkeypatch.setattr(reembedding, "guard_verification_commit", fence)

    assert (
        await reembedding.backfill(
            cast(AsyncConnection, object()),
            user_id="alice",
            target_model="new-model",
            embedder=Embedder(),
            schema_name="cme_engine",
            role="runtime",
            batch_size=2,
            renew_lease=renew,
        )
        == 4
    )
    assert cursors == [None, "b", "d", "e"]
    assert embedded_batches == [["one", "two"], ["four"], ["five"]]
    assert attached == ["a", "b", "d", "e"]
    assert renewed_leases == 4


@pytest.mark.asyncio
async def test_backfill_stops_before_loading_a_page_after_losing_its_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def no_scope(*_args, **_kwargs):
        yield

    async def lost_lease() -> bool:
        return False

    async def epoch(*_args, **_kwargs):
        return 7

    class Embedder:
        model = "new-model"
        dimensions = 384

        async def embed(self, texts, *, query=False):
            pytest.fail("must not embed after losing the job lease")

    monkeypatch.setattr(reembedding, "tenant_scope", no_scope)
    monkeypatch.setattr(reembedding, "current_deletion_epoch", epoch)

    assert (
        await reembedding.backfill(
            cast(AsyncConnection, object()),
            user_id="alice",
            target_model="new-model",
            embedder=Embedder(),
            schema_name="cme_engine",
            role="runtime",
            renew_lease=lost_lease,
        )
        == 0
    )


@pytest.mark.asyncio
async def test_backfill_refuses_a_changed_deletion_epoch_before_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def no_scope(*_args, **_kwargs):
        yield

    class Embedder:
        model = "new-model"
        dimensions = 384

        async def embed(self, texts, *, query=False):
            del texts
            pytest.fail("must not embed after the deletion epoch changes")

    async def epoch(*_args, **_kwargs):
        return 7

    async def page(*_args, **_kwargs):
        return (("a", "private content"),)

    async def changed_epoch(*_args, **_kwargs):
        raise ValueError("deletion_epoch_changed")

    monkeypatch.setattr(reembedding, "tenant_scope", no_scope)
    monkeypatch.setattr(reembedding, "current_deletion_epoch", epoch)
    monkeypatch.setattr(reembedding, "load_backfill_page", page)
    monkeypatch.setattr(reembedding, "load_active_ids", changed_epoch)
    with pytest.raises(ValueError, match="deletion_epoch_changed"):
        await reembedding.backfill(
            cast(AsyncConnection, object()),
            user_id="alice",
            target_model="new-model",
            embedder=Embedder(),
            schema_name="cme_engine",
            role="runtime",
        )


@pytest.mark.asyncio
async def test_backfill_refuses_a_deletion_racing_with_embedding_before_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def no_scope(*_args, **_kwargs):
        yield

    attached: list[str] = []

    class Embedder:
        model = "new-model"
        dimensions = 384

        async def embed(self, texts, *, query=False):
            assert list(texts) == ["memory content"]
            assert query is False
            return [[1.0] * self.dimensions]

    async def epoch(*_args, **_kwargs):
        return 7

    async def page(*_args, **_kwargs):
        return (("a", "memory content"),)

    async def active(*_args, **_kwargs):
        return {"a"}

    async def deletion_committed(*_args, **_kwargs):
        raise ValueError("deletion_epoch_changed")

    async def attach(*_args, version_id: str, **_kwargs):
        attached.append(version_id)

    monkeypatch.setattr(reembedding, "tenant_scope", no_scope)
    monkeypatch.setattr(reembedding, "current_deletion_epoch", epoch)
    monkeypatch.setattr(reembedding, "load_backfill_page", page)
    monkeypatch.setattr(reembedding, "load_active_ids", active)
    monkeypatch.setattr(reembedding, "guard_verification_commit", deletion_committed)
    monkeypatch.setattr(reembedding, "attach_embedding", attach)
    with pytest.raises(ValueError, match="deletion_epoch_changed"):
        await reembedding.backfill(
            cast(AsyncConnection, object()),
            user_id="alice",
            target_model="new-model",
            embedder=Embedder(),
            schema_name="cme_engine",
            role="runtime",
        )
    assert attached == []


async def _async_ids(version_ids: tuple[str, ...]) -> set[str]:
    return set(version_ids)
