"""Public-only rendering of verified relations returned by an engine client."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast

from custom_memory_engine.api.protected_attributes import contains_protected_attribute


class StatementRenderError(ValueError):
    """Static, content-free renderer contract failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class BoundMetadata(Protocol):
    support_count: int
    opportunity_count: int
    confidence_lower: float
    coverage: float
    method_id: str
    method_version: str
    verified_on: str
    expires_at: datetime


class ProvenanceMetadata(Protocol):
    source_id: str


class EngineClient(Protocol):
    async def call(self, context: object, operation: str, arguments: dict[str, object]) -> object: ...


@dataclass(frozen=True, slots=True)
class VerifiedRelation:
    """Engine-owned facts a renderer is allowed to verbalize."""

    artifact_id: str
    predicate: str
    statement: str
    lifecycle: str
    verification: str
    channel: str
    scope_path: str
    expires_at: datetime | None
    bound: BoundMetadata | None
    provenance: tuple[ProvenanceMetadata, ...]

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (
                self.artifact_id,
                self.predicate,
                self.statement,
                self.lifecycle,
                self.verification,
                self.channel,
                self.scope_path,
            )
        ):
            raise StatementRenderError("relation_metadata_invalid")
        if self.verification != "verified" or self.channel != "facts":
            raise StatementRenderError("relation_not_verified")
        if self.lifecycle != "inferred":
            raise StatementRenderError("relation_lifecycle_invalid")
        if not self.provenance:
            raise StatementRenderError("relation_provenance_missing")
        if not all(hasattr(item, "source_id") for item in self.provenance):
            raise StatementRenderError("relation_provenance_invalid")
        if self.expires_at is not None and (
            not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None
        ):
            raise StatementRenderError("relation_expiry_invalid")
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise StatementRenderError("relation_expired")
        if self.bound is None:
            raise StatementRenderError("relation_bound_missing")
        _validate_bound(self.bound)


@dataclass(frozen=True, slots=True)
class RenderedStatement:
    """Provider wording paired with unchanged engine relation metadata."""

    text: str
    relation: VerifiedRelation


class StatementLanguageModel(Protocol):
    async def render(self, relation: VerifiedRelation) -> str: ...


def _validate_bound(bound: object) -> None:
    required = (
        "support_count",
        "opportunity_count",
        "confidence_lower",
        "coverage",
        "method_id",
        "method_version",
        "verified_on",
        "expires_at",
    )
    if any(not hasattr(bound, name) for name in required):
        raise StatementRenderError("relation_bound_invalid")
    candidate = cast(BoundMetadata, bound)
    if (
        not isinstance(candidate.support_count, int)
        or isinstance(candidate.support_count, bool)
        or candidate.support_count < 0
        or not isinstance(candidate.opportunity_count, int)
        or isinstance(candidate.opportunity_count, bool)
        or candidate.opportunity_count <= 0
        or candidate.support_count > candidate.opportunity_count
        or not isinstance(candidate.confidence_lower, (int, float))
        or not 0 <= candidate.confidence_lower <= 1
        or not isinstance(candidate.coverage, (int, float))
        or not 0 <= candidate.coverage <= 1
        or not isinstance(candidate.expires_at, datetime)
        or candidate.expires_at.tzinfo is None
    ):
        raise StatementRenderError("relation_bound_invalid")
    if any(
        not isinstance(getattr(bound, name), str) or not getattr(bound, name).strip()
        for name in ("method_id", "method_version", "verified_on")
    ):
        raise StatementRenderError("relation_bound_invalid")


def relation_from_artifact(artifact: object) -> VerifiedRelation:
    """Validate and copy the public ``get`` or ``query`` artifact."""
    values = {
        name: getattr(artifact, name, None)
        for name in (
            "artifact_id",
            "predicate",
            "content",
            "lifecycle",
            "verification",
            "channel",
            "scope_path",
            "bound",
            "provenance",
        )
    }
    text_values = values.copy()
    del text_values["bound"], text_values["provenance"]
    if not all(isinstance(value, str) for value in text_values.values()):
        raise StatementRenderError("relation_metadata_invalid")
    provenance = values["provenance"]
    if not isinstance(provenance, tuple):
        provenance = tuple(provenance) if isinstance(provenance, list) else ()
    if not all(hasattr(item, "source_id") for item in provenance):
        raise StatementRenderError("relation_provenance_invalid")
    bound = values["bound"]
    expires_at = getattr(bound, "expires_at", None)
    return VerifiedRelation(
        artifact_id=cast(str, values["artifact_id"]),
        predicate=cast(str, values["predicate"]),
        statement=cast(str, values["content"]),
        lifecycle=cast(str, values["lifecycle"]),
        verification=cast(str, values["verification"]),
        channel=cast(str, values["channel"]),
        scope_path=cast(str, values["scope_path"]),
        expires_at=expires_at,
        bound=cast(BoundMetadata | None, bound),
        provenance=provenance,
    )


async def render_statement(
    engine: EngineClient,
    context: object,
    artifact_id: str,
    language_model: StatementLanguageModel,
) -> RenderedStatement:
    """Fetch through the public ``get`` operation and render only Tier-B verified facts."""
    if getattr(context, "tier", None) != "B":
        raise StatementRenderError("tier_b_required")
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise StatementRenderError("artifact_id_invalid")
    artifact = await engine.call(context, "get", {"artifact_id": artifact_id})
    relation = relation_from_artifact(artifact)
    if contains_protected_attribute(relation.predicate, relation.statement):
        raise StatementRenderError("protected_attribute_refused")
    text = await language_model.render(relation)
    if not isinstance(text, str) or not text.strip():
        raise StatementRenderError("rendered_statement_invalid")
    if contains_protected_attribute(text):
        raise StatementRenderError("protected_attribute_refused")
    return RenderedStatement(text=text, relation=relation)


__all__ = [
    "RenderedStatement",
    "StatementLanguageModel",
    "StatementRenderError",
    "VerifiedRelation",
    "relation_from_artifact",
    "render_statement",
]
