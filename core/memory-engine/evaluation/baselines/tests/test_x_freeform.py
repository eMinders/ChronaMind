"""Synthetic replay controls for the C-015 reflection comparison."""

from datetime import UTC, datetime

import pytest

from evaluation.baselines.contracts import ADAPTER_VERSION, EVIDENCE_METRICS
from evaluation.baselines.tests.helpers import FakeServices, config, settings, turn
from evaluation.baselines.x_freeform import XFreeformAdapter
from evaluation.harness.budget import AccountedOperationError
from evaluation.harness.models import QuestionRecord, Usage

CLOCK = datetime(2020, 1, 2, tzinfo=UTC)
PROBE = QuestionRecord(question_id="q", user_id="user", question="What would they prefer?")


def setup_adapter(**changes: object) -> tuple[XFreeformAdapter, FakeServices]:
    selected = settings(**changes)
    services = FakeServices(selected)
    adapter = XFreeformAdapter(config("X-freeform", selected, memory_budget=12), selected, services)
    adapter.reset_user("user")
    adapter.set_clock(CLOCK)
    adapter.prepare_question(PROBE)
    return adapter, services


def retrieve(adapter: XFreeformAdapter):
    return adapter.retrieve("user", PROBE.question, PROBE.mode, CLOCK, adapter.config.B_mem)


def test_reflection_uses_only_visible_history_and_is_invalidated_by_deletion_and_reset() -> None:
    adapter, services = setup_adapter()
    adapter.reset_user("neighbor")
    adapter.ingest_turn(turn("one", "neighbor-only", user="neighbor"))
    assert retrieve(adapter).usage == Usage.zero()
    assert not services.requests
    adapter.ingest_turn(turn("one", "deleted-observation"))
    adapter.ingest_turn(turn("two", "surviving-observation"))
    services.answer_text = "possibly longer than budget"
    result = retrieve(adapter)
    assert result.rendered_context == services.answer_text[:12]
    assert result.usage == services.completion_usage
    assert result.retrieval_latency_ms is not None
    assert result.unavailable_metrics == EVIDENCE_METRICS
    assert result.items[0].evidence_turn_ids == ()
    prompt = services.requests[-1][1].content
    assert "deleted-observation" in prompt and "surviving-observation" in prompt and "neighbor-only" not in prompt
    adapter.delete("user", "memory", "one")
    with pytest.raises(ValueError, match="prepared_answer_context_mismatch"):
        adapter.answer("user", PROBE, CLOCK)
    services.answer_text = "NO_INSIGHT"
    result = retrieve(adapter)
    assert result.items == () and result.usage == services.completion_usage
    assert "deleted-observation" not in services.requests[-1][1].content
    assert "surviving-observation" in services.requests[-1][1].content
    adapter.reset_user("user")
    adapter.prepare_question(PROBE)
    assert retrieve(adapter).items == () and len(services.requests) == 2


def test_reflection_fits_whole_turns_and_accounts_failed_recomputation() -> None:
    adapter, services = setup_adapter(context_window_tokens=3300)
    adapter.ingest_turn(turn("old", "x" * 1600))
    adapter.ingest_turn(turn("new", "recent observation", speaker="Alex"))
    retrieve(adapter)
    messages = services.requests[-1]
    assert "recent observation" in messages[1].content and "Alex" in messages[1].content
    assert '"turn_id":"old"' not in messages[1].content
    assert services.tokenizer.count_messages(messages) + 2048 + 64 <= 3300
    services.fail_after_completion = True
    with pytest.raises(AccountedOperationError) as failed:
        retrieve(adapter)
    assert failed.value.usage == services.completion_usage
    with pytest.raises(ValueError, match="prepared_answer_context_mismatch"):
        adapter.answer("user", PROBE, CLOCK)


def test_reflection_requires_the_prompt_bound_adapter_version() -> None:
    selected = settings()
    stale = config("X-freeform", selected).model_copy(update={"adapter_version": ADAPTER_VERSION})
    with pytest.raises(ValueError, match="baseline_frozen_configuration_mismatch"):
        XFreeformAdapter(stale, selected, FakeServices(selected))
