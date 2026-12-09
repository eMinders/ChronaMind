"""Development-only contract tests for the C-022 controlled renderer."""

from collections.abc import Mapping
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
PROVENANCE = (SimpleNamespace(source_id="source-1", scope_path="/u/alice/", readable=True),)


def artifact(**changes: object) -> SimpleNamespace:
    values = {
        "artifact_id": "artifact-1",
        "predicate": "statement",
        "content": "The user prefers tea.",
        "lifecycle": "inferred",
        "verification": "verified",
        "channel": "facts",
        "scope_path": "/u/alice/",
        "semantic_slot": "preferred_drink",
        "um_facet": "preference",
        "bound": BOUND,
        "provenance": PROVENANCE,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def test_the_renderer_preserves_typed_identity_and_bound() -> None:
    relation = relation_from_artifact(artifact())
    assert relation.semantic_identity == "preferred_drink"
    assert relation.bound is BOUND
    assert relation.provenance == PROVENANCE


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("verification", "unverified", "relation_not_verified"),
        ("channel", "hypotheses", "relation_not_verified"),
        ("lifecycle", "retired", "relation_lifecycle_invalid"),
        ("bound", None, "relation_bound_missing"),
        ("provenance", (), "relation_provenance_missing"),
        (
            "provenance",
            (SimpleNamespace(source_id="x", scope_path="/u/bob/", readable=False),),
            "relation_provenance_not_visible",
        ),
        (
            "bound",
            SimpleNamespace(
                support_count=8,
                opportunity_count=10,
                confidence_lower=0.91,
                coverage=0.8,
                method_id="method",
                method_version="1",
                verified_on="2026-01-01",
                expires_at=NOW - timedelta(seconds=1),
            ),
            "relation_expired",
        ),
    ],
)
def test_untrusted_or_incomplete_relations_fail_closed(field: str, value: object, error: str) -> None:
    values = artifact()
    setattr(values, field, value)
    with pytest.raises(StatementRenderError, match=error):
        relation_from_artifact(values)


class FakeEngine:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(self, _ctx: object, operation: str, arguments: Mapping[str, object]) -> object:
        self.calls.append((operation, dict(arguments)))
        return self.result


class Selector:
    def __init__(self, template: str) -> None:
        self.template = template
        self.received: VerifiedRelation | None = None

    async def select_template(self, relation: VerifiedRelation) -> str:
        self.received = relation
        return self.template


@pytest.mark.asyncio
@pytest.mark.parametrize("template", ["en.fact", "ar.fact", "code_switch.fact"])
async def test_public_workflow_uses_fixed_templates_and_unchanged_arguments(template: str) -> None:
    engine = FakeEngine(artifact())
    selector = Selector(template)
    result = await render_statement(engine, SimpleNamespace(tier="B"), "artifact-1", selector)
    assert engine.calls == [("get", {"artifact_id": "artifact-1"})]
    assert result.template_id == template
    assert "preferred_drink" in result.text
    assert "0.91" in result.text and "0.80" in result.text
    assert "The user prefers tea." in result.text
    assert selector.received is result.relation


@pytest.mark.asyncio
async def test_public_workflow_rejects_protected_provider_output() -> None:
    selector = Selector("en.fact")
    with pytest.raises(StatementRenderError, match="protected_attribute_refused"):
        await render_statement(
            FakeEngine(artifact(content="medical history")), SimpleNamespace(tier="B"), "artifact-1", selector
        )
    assert selector.received is None


@pytest.mark.asyncio
async def test_public_workflow_rejects_arbitrary_provider_output_and_tier_c() -> None:
    with pytest.raises(StatementRenderError, match="template_id_invalid"):
        await render_statement(FakeEngine(artifact()), SimpleNamespace(tier="B"), "artifact-1", Selector("freeform"))
    with pytest.raises(StatementRenderError, match="tier_b_required"):
        await render_statement(FakeEngine(artifact()), SimpleNamespace(tier="C"), "artifact-1", Selector("en.fact"))
