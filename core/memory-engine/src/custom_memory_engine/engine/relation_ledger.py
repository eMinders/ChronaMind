"""Independently ground explicit semantic relations inside the infer transaction."""

from collections.abc import Sequence

from psycopg import AsyncConnection

from custom_memory_engine.api.relation_predicate import RelationPredicate
from custom_memory_engine.engine.abstraction_ledger import DerivedLedger, LedgerError, derive_ledger
from custom_memory_engine.engine.grounded_observations import grounded_observations
from custom_memory_engine.scope.access import ReadSet

MAX_RELATION_SOURCES = 256


async def derive_relation_ledger(
    connection: AsyncConnection,
    user_id: str,
    sources: Sequence[str],
    *,
    predicate: RelationPredicate,
    scope_path: str,
    read_set: ReadSet,
    schema_name: str = "cme_engine",
) -> DerivedLedger:
    """Every named opportunity must have one distinct independently interpretable source turn."""
    if not 2 <= len(sources) <= MAX_RELATION_SOURCES or len(set(sources)) != len(sources):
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
    if set(general.derivation_sources) != set(sources):
        raise LedgerError("contradictory_derivation")
    rows = await grounded_observations(connection, user_id, sources, scope_path=scope_path, schema_name=schema_name)
    support, counter, undetermined = [], [], []
    for identifier, content, turn in rows:
        observed = predicate.observation(content)
        if observed is None or predicate.observation(turn) != observed:
            raise LedgerError("relation_source_mismatch")
        if identifier in general.undetermined_ids or observed == "undetermined":
            undetermined.append(identifier)
        elif identifier in general.counter_ids or observed == "counter":
            counter.append(identifier)
        else:
            support.append(identifier)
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
