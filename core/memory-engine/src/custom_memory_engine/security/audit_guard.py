"""Content-free audit details and log redaction (Invariant 8).

Audit rows outlive deletion, so ``content_free_details`` enforces an allowlist of keys and
code-shaped values (no prose or whitespace) before any ``audit_event`` insert, and
``redact_log_event`` redacts content-bearing keys in structlog output.
"""

import re
from collections.abc import Mapping, MutableMapping
from typing import Any

from psycopg.errors import InvalidParameterValue

# Allowlisted keys for audit_event.details; values must never carry content or locators.
AUDIT_DETAIL_KEYS = frozenset(
    {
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
        "scope",
        "scope_kind",
        "depth",
        "deletion_epoch",
        "deleted_versions",
        "dependents",
        "re_derived_versions",
        "retired_dependents",
        "deleted_turns",
        "erasure_markers",
        "deleted_entities",
        "deleted_mentions",
        "purged_jobs",
        "purged_episodes",
        "retained_as_evidence",
        "external_exclusions",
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
        "refutation_attempts",
        "pinning_status",
        "visibility",
        "artifact_kind",
        "reason_code",
        "method_family",
        "counter_evidence_supplied",
        "counter_evidence_linked",
        "refutation_decision",
        "successor_id",
        "counter_edge_ids",
        "episode_referenced",
        "expired",
        "considered",
        "selector_count",
        "cross_scope_count",
        "job_id",
        "kind",
        "epoch_start",
        "current_epoch",
        "clock_mode",
        "transaction_id",
    }
)
# Keys that carry or derive from memory content; always redacted from logs and rejected in audit details.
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
