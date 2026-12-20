"""Task-local slow-lane accounting at the physical POST boundary (V2-D143)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import structlog

from custom_memory_engine.engine.cost_accounting import CostEvent, CostLedger
from custom_memory_engine.semantic.slow_lane import JobFailure

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SpendPolicy:
    tokens: int | None = None
    usd: Decimal | None = None
    usd_per_million: Decimal | None = None

    def __post_init__(self) -> None:
        if self.tokens is not None and (type(self.tokens) is not int or self.tokens < 0):
            raise ValueError("cme_llm_daily_tokens_invalid")
        if self.usd is not None and (not self.usd.is_finite() or self.usd < 0):
            raise ValueError("cme_llm_daily_usd_invalid")
        if self.usd_per_million is not None and (not self.usd_per_million.is_finite() or self.usd_per_million <= 0):
            raise ValueError("cme_llm_usd_per_million_invalid")
        if self.usd is not None and self.usd_per_million is None:
            raise ValueError("cme_llm_usd_per_million_required")

    @classmethod
    def from_environment(cls, env: Mapping[str, str]) -> SpendPolicy:
        def number(name: str) -> Decimal | None:
            raw = env.get(name, "").strip()
            try:
                return Decimal(raw) if raw else None
            except InvalidOperation:
                raise ValueError(f"{name.lower()}_invalid") from None

        raw = env.get("CME_LLM_DAILY_TOKENS", "").strip()
        if raw and not raw.isdecimal():
            raise ValueError("cme_llm_daily_tokens_invalid")
        return cls(int(raw) if raw else None, number("CME_LLM_DAILY_USD"), number("CME_LLM_USD_PER_MILLION"))

    def price(self, tokens: int) -> Decimal | None:
        return None if self.usd_per_million is None else self.usd_per_million * tokens / 1_000_000


@contextmanager
def measure(
    ledger: Callable[[], AbstractAsyncContextManager[CostLedger]], policy: SpendPolicy, user: str, operation: str
) -> Iterator[None]:
    from custom_memory_engine.integrations.attempts import AttemptUsage, Settlement, llm_admission

    async def admit(route: str, payload: Mapping[str, object], attempt: int) -> Settlement:
        pending = CostEvent(
            operation_id=uuid4().hex,
            idempotency_key=uuid4().hex,
            operation=operation,
            provider=route,
            model=str(payload["model"]),
            configuration_id="worker_v1",
            profile="slow_lane",
            attempt=attempt,
            outcome="failure",
            embedding_tokens=0,
        )
        capped = policy.tokens is not None or policy.usd is not None
        if capped:
            # Conservative byte bound for byte-tokenized prompts plus the full requested generation.
            bound = len(json.dumps(payload).encode()) + int(str(payload["max_tokens"]))
            async with ledger() as costs:
                if not await costs.reserve(
                    user, pending, tokens=bound, token_cap=policy.tokens, usd=policy.price(bound), usd_cap=policy.usd
                ):
                    raise JobFailure("resource_limit", terminal=True)

        async def finish(usage: AttemptUsage) -> None:
            inputs, outputs = usage.input_tokens, usage.output_tokens
            price = policy.price(inputs + outputs) if inputs is not None and outputs is not None else None
            event = replace(
                pending,
                outcome="success" if usage.success else "failure",
                input_tokens=inputs,
                output_tokens=outputs,
                cost_usd=price,
                latency_ms=Decimal(usage.elapsed_ns) / 1_000_000,
            )
            try:
                async with ledger() as costs:
                    if capped:
                        await costs.settle(user, event)
                    else:
                        await costs.record(user, event)
            except Exception:
                # Accounting is best effort after the provider has returned. A failed
                # settlement leaves the reservation for expiry and must not rebill the call.
                logger.exception("llm_cost_accounting_failed", operation=operation, capped=capped)

        return finish

    token = llm_admission.set(admit)
    try:
        yield
    finally:
        llm_admission.reset(token)
