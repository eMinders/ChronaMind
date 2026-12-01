"""Development-only contract tests for the C-022 statement renderer."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from chronamind_cognition.statement_renderer import (
    StatementRenderError,
    VerifiedRelation,
    relation_from_artifact,
    render_statement,
)

NOW = datetime.now(UTC)
BOUND = SimpleNamespace(
    support_count=8,
    opportunity_count=10,
    confidence_lower=0.91,
    coverage=0.8,
    method_id="method",
    method_version="1",
    verified_on="2026-01-01T00:00:00+00:00",
    expires_at=NOW + timedelta(days=1),
)
PROVENANCE = (SimpleNamespace(source_id="source-1"),)


def artifact(**changes: object) -> SimpleNamespace:
    values = {
        "artifact_id": "artifact-1",
        "predicate": "prefers",
        "content": "The user prefers tea.",
        "lifecycle": "inferred",
        "verification": "verified",
        "channel": "facts",
        "scope_path": "/u/alice/",
        "bound": BOUND,
        "provenance": PROVENANCE,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_the_renderer_copies_engine_metadata_without_reinterpreting_the_predicate() -> None:
    relation = relation_from_artifact(artifact())

    assert relation.predicate == "prefers"
    assert relation.statement == "The user prefers tea."
    assert relation.bound is BOUND
    assert relation.provenance == PROVENANCE
    assert relation.scope_path == "/u/alice/"


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("verification", "unverified", "relation_not_verified"),
        ("channel", "hypotheses", "relation_not_verified"),
        ("lifecycle", "retired", "relation_lifecycle_invalid"),
        ("bound", None, "relation_bound_missing"),
        ("provenance", (), "relation_provenance_missing"),
        ("expires_at", NOW - timedelta(seconds=1), "relation_expired"),
    ],
)
def test_untrusted_or_incomplete_relations_fail_closed(field: str, value: object, error: str) -> None:
    values = artifact()
    if field == "expires_at":
        values.bound = SimpleNamespace(expires_at=value)
    else:
        setattr(values, field, value)

    with pytest.raises(StatementRenderError, match=error):
        relation_from_artifact(values)


class FakeEngine:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(self, context: object, operation: str, arguments: dict[str, object]) -> object:
        self.calls.append((operation, arguments))
        return self.result


class LanguageModel:
    def __init__(self) -> None:
        self.received: VerifiedRelation | None = None

    async def render(self, relation: VerifiedRelation) -> str:
        self.received = relation
        return f"Rendered: {relation.statement}"


@pytest.mark.asyncio
async def test_public_workflow_uses_get_and_returns_original_relation_metadata() -> None:
    engine = FakeEngine(artifact())
    model = LanguageModel()
    result = await render_statement(engine, SimpleNamespace(tier="B"), "artifact-1", model)

    assert engine.calls == [("get", {"artifact_id": "artifact-1"})]
    assert result.text == "Rendered: The user prefers tea."
    assert result.relation.predicate == "prefers"
    assert result.relation.bound is BOUND
    assert model.received is result.relation


@pytest.mark.asyncio
async def test_public_workflow_requires_tier_b_context() -> None:
    with pytest.raises(StatementRenderError, match="tier_b_required"):
        await render_statement(FakeEngine(artifact()), SimpleNamespace(tier="C"), "artifact-1", LanguageModel())


@pytest.mark.asyncio
async def test_public_workflow_rejects_protected_provider_output() -> None:
    class ProtectedModel:
        async def render(self, relation: VerifiedRelation) -> str:
            return "Rendered: the user's medical condition"

    with pytest.raises(StatementRenderError, match="protected_attribute_refused"):
        await render_statement(FakeEngine(artifact()), SimpleNamespace(tier="B"), "artifact-1", ProtectedModel())


@pytest.mark.asyncio
async def test_public_workflow_rejects_empty_provider_output() -> None:
    class EmptyModel:
        async def render(self, relation: VerifiedRelation) -> str:
            return "  "

    with pytest.raises(StatementRenderError, match="rendered_statement_invalid"):
        await render_statement(FakeEngine(artifact()), SimpleNamespace(tier="B"), "artifact-1", EmptyModel())
