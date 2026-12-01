"""Bounded measurements for a scheduled reflection and its provider calls."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from time import monotonic_ns

from chronamind_cognition.candidates import Embedder, Predicate, Provider, Score
from chronamind_cognition.scheduler import PublicEngine, ReflectionLook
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
        config: Configuration,
        provider: Provider | None,
        embedder: Embedder | None,
        budget: int,
    ):
        self.look = look
        self.config = config
        self.provider = provider
        self.embedder = embedder
        self.budget = min(120, budget)
        self.events: list[CostEvent] = []
        self.sequence = 0
        self.phase = ""
        self.wire_attempt = 0

    def _add(
        self,
        operation: str,
        usage: AttemptUsage,
        *,
        provider: str,
        model: str,
        ref: str | None = None,
        retries: int = 0,
    ) -> None:
        self.sequence += 1
        self.events.append(
            CostEvent(
                operation_id=self.look.idempotency_key,
                idempotency_key=f"{self.look.attempt}.{self.sequence}",
                operation=operation,
                profile=self.config.profile,
                provider=provider,
                model=model,
                configuration_id=self.config.configuration_id,
                attempt=self.look.attempt + retries,
                outcome="success" if usage.success else "failure",
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                latency_ms=Decimal(usage.elapsed_ns) / 1_000_000,
                provenance_ref=ref,
            )
        )

    def _reserve(self) -> None:
        if self.sequence >= self.budget:
            raise ValueError("provider_attempt_budget_exhausted")

    def reserve(self) -> Callable[[AttemptUsage], None]:
        self._reserve()
        retries = self.wire_attempt
        self.wire_attempt += 1
        return lambda usage: self._add(
            self.phase, usage, provider=self.config.provider, model=self.config.model, retries=retries
        )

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
                self._add(
                    phase,
                    AttemptUsage(succeeded, monotonic_ns() - started),
                    provider="local" if local else self.config.provider,
                    model=self.config.embedding_model if local else self.config.model,
                )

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
        self._add(
            "reflection_" + operation, AttemptUsage(succeeded, elapsed_ns), provider="local", model="engine", ref=ref
        )

    async def flush(self, engine: PublicEngine, ctx: CallerContext) -> None:
        if self.events:
            await engine.call(replace(ctx, cognition_events=tuple(self.events)), "cost", {})
            self.events.clear()
