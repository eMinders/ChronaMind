"""Public-only, controlled rendering of verified relations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol, cast

from custom_memory_engine.api.protected_attributes import contains_protected_attribute

TemplateId = Literal["en.fact", "ar.fact", "code_switch.fact"]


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
    scope_path: str
    readable: bool


class EngineClient[C](Protocol):
    async def call(self, context: C, operation: str, arguments: dict[str, object], /) -> object: ...


class TemplateSelector(Protocol):
    async def select_template(self, relation: VerifiedRelation, /) -> str: ...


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
    semantic_slot: str | None = None
    um_facet: str | None = None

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
        if any(
            not hasattr(item, "source_id")
            or not hasattr(item, "scope_path")
            or getattr(item, "readable", False) is not True
            for item in self.provenance
        ):
            raise StatementRenderError("relation_provenance_not_visible")
        if self.expires_at is not None and (
            not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None
        ):
            raise StatementRenderError("relation_expiry_invalid")
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise StatementRenderError("relation_expired")
        if self.bound is None:
            raise StatementRenderError("relation_bound_missing")
        _validate_bound(self.bound)
        for value in (self.semantic_slot, self.um_facet):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise StatementRenderError("relation_metadata_invalid")

    @property
    def semantic_identity(self) -> str:
        return self.semantic_slot or self.predicate


@dataclass(frozen=True, slots=True)
class RenderSelection:
    template_id: TemplateId


@dataclass(frozen=True, slots=True)
class RenderedStatement:
    """Controlled template wording paired with unchanged engine relation metadata."""

    text: str
    relation: VerifiedRelation
    template_id: TemplateId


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
            "semantic_slot",
            "um_facet",
        )
    }
    text_values = {
        name: values[name]
        for name in (
            "artifact_id",
            "predicate",
            "content",
            "lifecycle",
            "verification",
            "channel",
            "scope_path",
        )
    }
    if not all(isinstance(value, str) for value in text_values.values()):
        raise StatementRenderError("relation_metadata_invalid")
    provenance = values["provenance"]
    if not isinstance(provenance, tuple):
        provenance = tuple(provenance) if isinstance(provenance, list) else ()
    bound = values["bound"]
    return VerifiedRelation(
        artifact_id=cast(str, values["artifact_id"]),
        predicate=cast(str, values["predicate"]),
        statement=cast(str, values["content"]),
        lifecycle=cast(str, values["lifecycle"]),
        verification=cast(str, values["verification"]),
        channel=cast(str, values["channel"]),
        scope_path=cast(str, values["scope_path"]),
        expires_at=getattr(bound, "expires_at", None),
        bound=cast(BoundMetadata | None, bound),
        provenance=provenance,
        semantic_slot=values["semantic_slot"],
        um_facet=values["um_facet"],
    )


def _template(template_id: TemplateId, relation: VerifiedRelation) -> str:
    bound = cast(BoundMetadata, relation.bound)
    values = {
        "statement": relation.statement,
        "predicate": relation.semantic_identity,
        "confidence": f"{bound.confidence_lower:.2f}",
        "coverage": f"{bound.coverage:.2f}",
        "expires": bound.expires_at.isoformat(),
    }
    templates = {
        "en.fact": (
            "{statement} (verified {predicate}, confidence ≥ {confidence}, coverage {coverage}, expires {expires})"
        ),
        "ar.fact": ("{statement} (موثّق: {predicate}، حد الثقة {confidence}، التغطية {coverage}، ينتهي {expires})"),
        "code_switch.fact": (
            "{statement} (verified {predicate}, حد الثقة {confidence}, coverage {coverage}, expires {expires})"
        ),
    }
    return templates[template_id].format(**values)


async def render_statement[C](
    engine: EngineClient[C],
    context: C,
    artifact_id: str,
    selector: TemplateSelector,
) -> RenderedStatement:
    """Fetch through public ``get`` and render a verified fact with a fixed template."""
    if getattr(context, "tier", None) != "B":
        raise StatementRenderError("tier_b_required")
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise StatementRenderError("artifact_id_invalid")
    relation = relation_from_artifact(await engine.call(context, "get", {"artifact_id": artifact_id}))
    if contains_protected_attribute(relation.semantic_identity, relation.statement):
        raise StatementRenderError("protected_attribute_refused")
    selected = await selector.select_template(relation)
    if selected not in ("en.fact", "ar.fact", "code_switch.fact"):
        raise StatementRenderError("template_id_invalid")
    template_id = cast(TemplateId, selected)
    return RenderedStatement(_template(template_id, relation), relation, template_id)


__all__ = [
    "RenderedStatement",
    "RenderSelection",
    "StatementRenderError",
    "TemplateId",
    "TemplateSelector",
    "VerifiedRelation",
    "relation_from_artifact",
    "render_statement",
]
