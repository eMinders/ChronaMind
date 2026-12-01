"""Synthetic tests for the bounded contradiction watcher."""

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.engine.contradiction_watcher import (
    Contradiction,
    decide_contradiction,
    plan_contradictions,
    watch_contradictions,
)
from custom_memory_engine.scope.access import ReadSet

STAMP = datetime(2026, 1, 1, tzinfo=UTC)


def item(**changes: object) -> Contradiction:
    values: dict[str, object] = {
        "association_id": "assoc-1",
        "artifact_id": "inferred-1",
        "evidence_id": "episode-1",
        "evidence_type": "turn",
        "artifact_scope": "/u/alice/",
        "evidence_scope": "/u/alice/",
        "artifact_lifecycle": "inferred",
        "artifact_owner": "alice",
        "caller": "alice",
        "origin": "tier_c",
        "evidence_recorded_at": STAMP,
        "artifact_recorded_at": STAMP,
    }
    values.update(changes)
    return Contradiction(**values)  # type: ignore[arg-type]


def test_owned_inference_is_refuted_and_grounded_artifact_prompts_confirmation() -> None:
    assert decide_contradiction(item()).action == "refute"
    assert decide_contradiction(item(artifact_lifecycle="asserted", artifact_id="claim-1")).action == "confirm"


def test_unsafe_contradictions_are_refused_before_any_public_call() -> None:
    for changes, reason in (
        ({"evidence_scope": "/u/other/"}, "scope_mismatch"),
        ({"evidence_recorded_at": datetime(2025, 1, 1, tzinfo=UTC)}, "temporal_order_invalid"),
        ({"protected": True}, "protected_attribute"),
        ({"evidence_readable": False}, "unreadable_evidence"),
    ):
        decision = decide_contradiction(item(**changes))
        assert decision.action == "refuse"
        assert decision.reason == reason


def test_planning_is_stable_bounded_and_idempotent() -> None:
    first = item(association_id="a")
    second = item(association_id="b", artifact_id="inferred-2")
    assert plan_contradictions((second, first), budget=0) == ()
    decisions = plan_contradictions((second, first), budget=1)
    assert len(decisions) == 1
    assert decisions[0].artifact_id == "inferred-1"
    assert plan_contradictions((first,), seen_keys=(decisions[0].notification_key,)) == ()


@pytest.mark.asyncio
async def test_public_workflow_uses_engine_call_for_refutation_only() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    caller = CallerContext("alice", "B", False, "/u/alice/", ReadSet((), ()))

    async def public_call(ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
        assert ctx == caller
        calls.append((operation, dict(arguments)))
        return "receipt"

    result = await watch_contradictions(public_call, caller, (item(), item(artifact_lifecycle="asserted")))
    assert result.applied == ("receipt",)
    assert calls == [
        (
            "refute",
            {
                "artifact_id": "inferred-1",
                "counter_evidence": [{"type": "turn", "ref": "episode-1"}],
                "reason": "contradiction_watcher",
            },
        )
    ]


def test_invalid_budget_is_refused() -> None:
    with pytest.raises(ValueError, match="watcher_budget_invalid"):
        plan_contradictions((), budget=-1)
