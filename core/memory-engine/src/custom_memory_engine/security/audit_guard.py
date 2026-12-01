"""Content-free audit details and log events (RL-072, Invariant 8, deletion Channel 7).

Audit rows outlive deletion by design, so anything written into ``audit_event.details`` must be safe to keep
after the memory it describes is gone: no content, evidence spans, embeddings, hashes, subjects, predicates or
memory keys (``TECHNICAL_SPECIFICATION.md`` section 7.2 step 5). The database ``CHECK``
``audit_details_content_free`` only rejects three top-level keys, so it is a backstop, not the guarantee.

This module is the guarantee, by allowlist rather than blacklist:

* :func:`content_free_details` accepts only keys in :data:`AUDIT_DETAIL_KEYS`, and only values that are
  ``None``, booleans, integers, identifier- or code-shaped strings (no whitespace, bounded length), or lists of
  such strings. Prose cannot pass: it contains whitespace. A new detail key needs a reviewed edit here.
* :func:`redact_log_event` is a structlog processor that replaces the value of any content-bearing key.

Every engine writer of ``audit_event`` calls :func:`content_free_details` before the ``INSERT``.
"""

import re
from collections.abc import Mapping, MutableMapping
from typing import Any

from psycopg.errors import InvalidParameterValue

# Every key an engine audit writer emits. Adding one is a reviewed decision (RL-072).
AUDIT_DETAIL_KEYS = frozenset(
    {
        # versions and supersession
        "ablation",
        "version_id",
        "candidate_version_id",
        "existing_version_id",
        "inserted_version_id",
        "reissued_version_id",
        "reissued_prior_version_id",
        "reissued_later_version_id",
        "closed_version_id",
        "closed_version_ids",
        "deleted_version_id",
        "deleted_version_ids",
        "truncated_version_id",
        "conflict_id",
        "archival_branch",
        # deletion receipts (counts only)
        "scope",
        # Scope administration (`E-040`): `scope_kind` is one of four declared words and `depth` is a small integer,
        # so neither can carry a path segment, a user id or a scope.
        "scope_kind",
        "depth",
        "deletion_epoch",
        "deleted_versions",
        "dependents",
        "re_derived_versions",
        "retired_dependents",  # E-037 (V2-D50): count of dependents tombstoned by source deletion
        "deleted_turns",  # E-037 (S-08): count of exclusive evidence turns deleted in-transaction
        "erasure_markers",  # T-46 (V2-D125): count of erasure markers the request recorded
        "deleted_entities",  # V2-D108: count of orphaned entities erased by the deletion (never a name)
        "deleted_mentions",  # V2-D111: count of entity_mention rows removed by deletion (never a name)
        "purged_jobs",
        # working-memory purge (E-026): the scope event records how many episodes went and how many stayed as evidence
        "purged_episodes",
        "retained_as_evidence",
        # how many outside-the-boundary sources (D-ENG-04) a deletion listed; a count, never a locator or hash
        "external_exclusions",  # a count of external sources outside the deletion boundary (E-013)
        # soundness assessments (E-015): counts, registered-method identifiers, thresholds as decimal tokens
        "policy",
        "source_count",
        "method_id",
        "method_version",
        "params_hash",
        "support",
        "counter",
        "undetermined",
        "opportunity",
        "coverage",
        "confidence_lower",
        "tau_confidence",
        "tau_coverage",
        "creation_allowed",
        "creation_reasons",
        "admissible_by_bound",
        "verification_reasons",
        "refutation_attempts",  # V2-D112 / verification telemetry count (never prose)
        "pinning_status",  # V2-D112: static pinning status token ('pinned' | 'unpinned_pre_migration')
        "visibility",  # V2-D113: static visibility axis token ('private' | 'project' | 'shared')
        "artifact_kind",  # V2-D113: which table a visibility change hit ('memory_version' | 'entity' | 'association')
        # lifecycle retirements through the API (E-039): a static reason code, never free text
        "reason_code",
        # a lifted dissent (V2-D105): the constraint's id, which is an identifier, and the method *family*, which is a
        # registered name whose versions share it. Both are code-shaped, so neither can carry a memory's text.
        "method_family",
        # C-026 refutation (E-046): two counts. The counter-evidence *refs* are deliberately not audited -- a ref can
        # be a path or a URL, and `audit_event` outlives deletion (V2-D54).
        "counter_evidence_supplied",
        "counter_evidence_linked",
        "refutation_decision",
        "successor_id",
        "counter_edge_ids",
        # procedure outcome feedback (E-027): a boolean that an episode was cited, never the episode's id (a locator)
        "episode_referenced",
        # abstraction expiry (V2-D97): two counts. The window itself is not audited -- it is a policy value, and the
        # recommendation is a scope event about a scope, not a record of which beliefs expired.
        "expired",
        "considered",
        # cross-scope reads (E-011): counts only, never a path or a principal
        "selector_count",
        "cross_scope_count",
        # queue and clock
        "job_id",
        "kind",
        "epoch_start",
        "current_epoch",
        "clock_mode",
        "transaction_id",
    }
)
# Keys that carry, or are derived from, memory content. Never logged, never audited.
CONTENT_KEYS = frozenset(
    {
        "content",
        "text",
        "evidence_span",
        "embedding",
        "memory_key",
        "subject_key",
        "predicate_key",
        "target_ref",
        "query",
        "prompt",
        "answer",
        "context",
        "canary",
        "content_hash",
    }
)
MAX_TOKEN_LENGTH = 200
REDACTED = "[redacted]"
_TOKEN = re.compile(r"[A-Za-z0-9_.:@/+-]+")


class AuditContentError(InvalidParameterValue):
    """Static error (SQLSTATE 22023) naming the rule broken, never the offending value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _token(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_TOKEN_LENGTH and _TOKEN.fullmatch(value) is not None


def _allowed(value: object) -> bool:
    if value is None or isinstance(value, bool | int):
        return True
    if isinstance(value, list | tuple):
        return all(_token(item) for item in value)
    return _token(value)


def content_free_details(details: Mapping[str, object]) -> dict[str, object]:
    """Return ``details`` as a plain dict if it is content-free, else raise ``AuditContentError``."""
    if not isinstance(details, Mapping):
        raise AuditContentError("audit_details_must_be_a_mapping")
    checked: dict[str, object] = {}
    for key, value in details.items():
        if key not in AUDIT_DETAIL_KEYS:
            raise AuditContentError("audit_detail_key_not_allowed")
        if not _allowed(value):
            raise AuditContentError("audit_detail_value_not_identifier_shaped")
        checked[key] = list(value) if isinstance(value, tuple) else value
    return checked


def redact_log_event(_logger: Any, _method: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor: replace the value of every content-bearing key with ``[redacted]``."""
    for key in CONTENT_KEYS.intersection(event_dict):
        event_dict[key] = REDACTED
    return event_dict


__all__ = [
    "AUDIT_DETAIL_KEYS",
    "CONTENT_KEYS",
    "AuditContentError",
    "content_free_details",
    "redact_log_event",
]
