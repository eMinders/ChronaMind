"""Bounded measurements for a scheduled reflection and its provider calls."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from time import monotonic_ns
from uuid import uuid4

from chronamind_cognition.candidates import Embedder, Predicate, Provider, Score
from chronamind_cognition.scheduler import PublicEngine, ReflectionLook, ReflectionQueue
from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.engine.cost_accounting import CostEvent
from custom_memory_engine.integrations.attempts import AttemptUsage, observer


@dataclass(frozen=True, slots=True)
class Configuration:
    profile: str = "development"
    provider: str = "unspecified"
    model: str = "unspecified"
    configuration_id: str = "development"
    embedding_model: str = "unspecified"


class ReflectionMeter:
    """One lease. A physical retry consumes the same budget as the first request."""

    def __init__(
        self,
        look: ReflectionLook,
        provider: Provider | None,
        embedder: Embedder | None,
        budget: int,
        stage: Callable[[str, int, str], None],
    ):
        self.look = look
        self.provider = provider
        self.embedder = embedder
        self.budget = min(120, budget)
        self.batch = uuid4().hex
        self.stage = stage
        self.final_cost: tuple[str, int, str] | None = None
        self.sequence = 0
        self.phase = ""
        self.wire_attempt = 0

    def _entry(
        self,
        operation: str,
        usage: AttemptUsage,
        *,
        source: str,
        ref: str | None = None,
        retries: int = 0,
    ) -> tuple[str, int, str]:
        self.sequence += 1
        measurement = json.dumps(
            dict(
                operation_id=self.look.idempotency_key,
                operation=operation,
                source=source,
                attempt=self.look.attempt + retries,
                outcome="success" if usage.success else "failure",
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                elapsed_ns=usage.elapsed_ns,
                provenance_ref=ref,
                provider=usage.provider,
                model=usage.model,
            )
        )
        return self.batch, self.sequence, measurement

    async def _persist(self, entry: tuple[str, int, str]) -> None:
        # Cancelling a thread await cannot cancel the PostgreSQL commit. Keep the final
        # measurement and its batch acknowledgement behind every earlier sequence.
        write = asyncio.create_task(asyncio.to_thread(self.stage, *entry))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    def _reserve(self) -> None:
        if self.sequence >= self.budget:
            raise ValueError("provider_attempt_budget_exhausted")

    def reserve(self) -> Callable[[AttemptUsage], Awaitable[None]]:
        self._reserve()
        retries = self.wire_attempt
        self.wire_attempt += 1
        phase = self.phase

        async def record(usage: AttemptUsage) -> None:
            entry = self._entry(phase, usage, source="provider", retries=retries)
            await self._persist(entry)

        return record

    async def _measure[T](self, phase: str, call: Callable[[], Awaitable[T]]) -> T:
        self._reserve()
        self.phase = phase
        self.wire_attempt = 0
        before = self.sequence
        started = monotonic_ns()
        token = observer.set(self)
        succeeded = False
        try:
            result = await call()
            succeeded = True
            return result
        finally:
            observer.reset(token)
            if self.sequence == before:
                # Local embedding and injected development adapters have no wire usage counters.
                local = phase == "embedding"
                entry = self._entry(
                    phase,
                    AttemptUsage(succeeded, monotonic_ns() - started),
                    source="embedding" if local else "provider",
                )

                await self._persist(entry)

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        if self.provider is None:
            raise ValueError("semantic_provider_required")
        provider = self.provider
        return await self._measure("propose", lambda: provider.propose(passages))

    async def score(self, predicate: Predicate, passage: str) -> Score:
        if self.provider is None:
            raise ValueError("semantic_provider_required")
        provider = self.provider
        return await self._measure("score", lambda: provider.score(predicate, passage))

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        if self.embedder is None:
            raise ValueError("embedder_required")
        embedder = self.embedder
        return await self._measure("embedding", lambda: embedder.embed(texts))

    def finish(self, operation: str, *, succeeded: bool, elapsed_ns: int, ref: str | None) -> None:
        self.final_cost = self._entry(
            "reflection_" + operation, AttemptUsage(succeeded, elapsed_ns), source="engine", ref=ref
        )


async def flush_pending(
    queue: ReflectionQueue, engine: PublicEngine, ctx: CallerContext, work: str, config: Configuration
) -> None:
    """Reconstruct deployment dimensions from the digest-bound work configuration."""
    while rows := await asyncio.to_thread(queue.cost_batch, ctx, work):
        events = []
        for batch, seq, measurement in rows:
            data = json.loads(measurement)
            source = data.pop("source")
            provider = data.pop("provider", None) or (config.provider if source == "provider" else "local")
            model = (
                data.pop("model", None)
                or {"provider": config.model, "embedding": config.embedding_model, "engine": "engine"}[source]
            )
            latency_ms = Decimal(data.pop("elapsed_ns")) / 1_000_000
            events.append(
                CostEvent(
                    **data,
                    latency_ms=latency_ms,
                    idempotency_key=f"{batch}.{seq}",
                    profile=config.profile,
                    configuration_id=config.configuration_id,
                    provider=provider,
                    model=model,
                )
            )
        await engine.call(replace(ctx, cognition_events=tuple(events)), "cost", {})
        batch, last_seq, _ = rows[-1]
        await asyncio.to_thread(queue.acknowledge_cost, ctx, work, batch, last_seq)
