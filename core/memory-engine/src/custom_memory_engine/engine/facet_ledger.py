"""Tier-A grounding for the bounded UM-010 operator, inside infer's runtime transaction."""

from collections.abc import Sequence

from psycopg import AsyncConnection

from custom_memory_engine.api.facet_predicate import FacetPredicate, read_observation
from custom_memory_engine.engine.abstraction_ledger import DerivedLedger, LedgerError, derive_ledger
from custom_memory_engine.engine.grounded_observations import grounded_observations
from custom_memory_engine.scope.access import ReadSet


async def derive_facet_ledger(
    connection: AsyncConnection,
    user_id: str,
    sources: Sequence[str],
    *,
    predicate: FacetPredicate,
    scope_path: str,
    read_set: ReadSet,
    schema_name: str = "cme_engine",
) -> DerivedLedger:
    """Count distinct, current, same-scope observations of the proposed predicate.

    A readable version is insufficient by itself: the authenticated user's actual turn
    must independently express the same choice. Two versions of one turn are one
    witness. Ambiguous provenance fails closed. The general ledger retains its grounded
    contradiction checks, and its extra lineage must be recorded by the caller.
    """
    if not 2 <= len(sources) <= 256 or len(set(sources)) != len(sources):
        raise LedgerError("insufficient_evidence")
    general = await derive_ledger(
        connection,
        user_id,
        sources,
        statement=predicate.statement,
        scope_path=scope_path,
        read_set=read_set,
        schema_name=schema_name,
    )
    visible = set(general.support_ids + general.counter_ids + general.undetermined_ids)
    if visible != set(sources):
        raise LedgerError("insufficient_evidence")
    # A contradiction whose other endpoint is outside the bounded window cannot be
    # silently omitted from the closure, or included across the source scope.
    if set(general.derivation_sources) != visible:
        raise LedgerError("contradictory_derivation")
    rows = await grounded_observations(connection, user_id, sources, scope_path=scope_path, schema_name=schema_name)
    support, counter, undetermined = [], [], []
    for identifier, content, turn_content in rows:
        observed = read_observation(identifier, scope_path, content)
        if (
            observed is None
            or observed.slot != predicate.slot
            or read_observation(identifier, scope_path, turn_content) != observed
        ):
            raise LedgerError("facet_source_mismatch")
        if identifier in general.undetermined_ids or observed.value is None:
            undetermined.append(identifier)
        elif identifier in general.counter_ids or observed.value != predicate.value:
            counter.append(identifier)
        else:
            support.append(identifier)
    if len(support) < 2 or len(support) * 2 <= len(rows):
        raise LedgerError("insufficient_evidence")
    return DerivedLedger(
        len(support),
        len(counter),
        len(undetermined),
        len(rows),
        tuple(support),
        tuple(counter),
        tuple(undetermined),
        general.derivation_sources,
    )
