"""Provider-neutral rendering of verified relations obtained through ``Engine.call``.

The renderer owns wording only. The engine owns the relation, verification, channel,
expiry, scope, bound and provenance metadata. A provider receives a validated
:class:`VerifiedRelation` and returns language. Its output cannot replace the
machine-readable relation or its metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from chronamind_cognition.candidates import PublicAPI
    from custom_memory_engine.api.entry import CallerContext
from custom_memory_engine.engine.channels import Bound
from custom_memory_engine.scope.provenance import ProvenanceReference


class StatementRenderError(ValueError):
    """Static, content-free renderer contract failure."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class VerifiedRelation:
    """The engine-owned facts a renderer is allowed to verbalize."""

    artifact_id: str
    predicate: str
    statement: str
    lifecycle: str
    verification: str
    channel: str
    scope_path: str
    expires_at: datetime | None
    bound: Bound | None
    provenance: tuple[ProvenanceReference, ...]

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
        if self.expires_at is not None and (
            not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None
        ):
            raise StatementRenderError("relation_expiry_invalid")
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise StatementRenderError("relation_expired")
        if self.bound is None:
            raise StatementRenderError("relation_bound_missing")


@dataclass(frozen=True, slots=True)
class RenderedStatement:
    """Provider wording paired with the unchanged engine relation."""

    text: str
    relation: VerifiedRelation


class StatementLanguageModel(Protocol):
    async def render(self, relation: VerifiedRelation) -> str:
        """Return user-facing language for the supplied verified relation."""
        ...


def relation_from_artifact(artifact: object) -> VerifiedRelation:
    """Validate and copy the public ``get`` artifact into the renderer contract."""
    fields = {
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
    text_fields = {
        name: fields[name]
        for name in ("artifact_id", "predicate", "content", "lifecycle", "verification", "channel", "scope_path")
    }
    if not all(isinstance(value, str) for value in text_fields.values()):
        raise StatementRenderError("relation_metadata_invalid")
    expires_at = getattr(fields["bound"], "expires_at", None)
    provenance = fields["provenance"]
    if not isinstance(provenance, tuple):
        provenance = tuple(provenance) if isinstance(provenance, list) else ()
    return VerifiedRelation(
        artifact_id=cast(str, text_fields["artifact_id"]),
        predicate=cast(str, text_fields["predicate"]),
        statement=cast(str, text_fields["content"]),
        lifecycle=cast(str, text_fields["lifecycle"]),
        verification=cast(str, text_fields["verification"]),
        channel=cast(str, text_fields["channel"]),
        scope_path=cast(str, text_fields["scope_path"]),
        expires_at=expires_at,
        bound=fields["bound"],
        provenance=provenance,
    )


async def render_statement(
    engine: PublicAPI[CallerContext],
    ctx: CallerContext,
    artifact_id: str,
    language_model: StatementLanguageModel,
) -> RenderedStatement:
    """Fetch one relation through ``Engine.call`` and render it with an injected provider."""
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        raise StatementRenderError("artifact_id_invalid")
    artifact = await engine.call(ctx, "get", {"artifact_id": artifact_id})
    relation = relation_from_artifact(artifact)
    text = await language_model.render(relation)
    if not isinstance(text, str) or not text.strip():
        raise StatementRenderError("rendered_statement_invalid")
    return RenderedStatement(text=text, relation=relation)


__all__ = [
    "RenderedStatement",
    "StatementLanguageModel",
    "StatementRenderError",
    "VerifiedRelation",
    "relation_from_artifact",
    "render_statement",
]
