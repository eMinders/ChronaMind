from decimal import Decimal
from typing import Any

import pytest

from custom_memory_engine.engine.cost_accounting import AccountingError, CostEvent


def event(**changes: object) -> CostEvent:
    values: dict[str, Any] = {
        "operation_id": "op-1",
        "idempotency_key": "attempt-1",
        "operation": "extract",
        "provider": "gateway",
        "model": "model-v1",
        "configuration_id": "config-v1",
        "attempt": 1,
        "outcome": "success",
        "input_tokens": 12,
        "output_tokens": 5,
        "latency_ms": Decimal("12.345"),
        "cost_usd": Decimal("0.0012"),
    }
    values.update(changes)
    return CostEvent(**values)


def test_cost_event_is_content_free_and_bounded() -> None:
    assert event().provenance_ref is None
    with pytest.raises(AccountingError, match="operation_invalid"):
        event(operation="prompt text")
    with pytest.raises(AccountingError, match="identifier_invalid"):
        event(model="x" * 193)


def test_cost_event_keeps_failed_and_retried_attempts_distinct() -> None:
    first = event(idempotency_key="try-1", attempt=1, outcome="failure")
    second = event(idempotency_key="try-2", attempt=2)
    assert first.outcome == "failure"
    assert second.attempt == 2
    assert first.idempotency_key != second.idempotency_key


def test_cost_event_rejects_unbounded_or_negative_usage() -> None:
    with pytest.raises(AccountingError, match="token_count_invalid"):
        event(input_tokens=-1)
    with pytest.raises(AccountingError, match="latency_invalid"):
        event(latency_ms=Decimal("-0.01"))
    with pytest.raises(AccountingError, match="cost_invalid"):
        event(cost_usd=Decimal("NaN"))
