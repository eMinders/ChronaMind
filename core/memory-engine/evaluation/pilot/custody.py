"""Run a registered edition on one custodian-provisioned PostgreSQL authority.

The operator receives a public partition. A separately authenticated scorer reads
committed bytes and gold through a restricted view. Neither client provisions
studies, creates roles, accepts filesystem inputs, or authorizes an edition.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any, Literal

from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb


@dataclass(frozen=True)
class PartitionBinding:
    suite: Literal["P", "U"]
    edition: str
    package_sha256: str
    public_sha256: str
    sealed_sha256: str


def record_access(
    conn: Connection,
    *,
    actor_role: str,
    authority: str,
    action: str,
    purpose: str,
    outcome: str,
    suite: str | None = None,
    edition: str | None = None,
    object_digest: bytes | None = None,
    destination: str | None = None,
    details: Mapping[str, object] | None = None,
) -> int:
    """Append one custody event through the separately enrolled ledger authority."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("idle_custody_connection_required")
    row = conn.execute(
        "SELECT w5_pilot.record_access(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
        (
            actor_role,
            authority,
            action,
            suite,
            edition,
            object_digest,
            destination,
            purpose,
            outcome,
            Jsonb(dict(details or {})),
        ),
    ).fetchone()
    if row is None:
        raise ValueError("ledger_record_unavailable")
    return int(row[0])


def record_access_independently(
    connect: Callable[[], Connection], **kwargs: Any
) -> int:
    """Record an event on a fresh authority/session, including a failed caller attempt."""
    with connect() as ledger_conn:
        return record_access(ledger_conn, **kwargs)


def _verified(payload: bytes | None, expected: str) -> bytes:
    if payload is None or sha256(payload).hexdigest() != expected:
        raise ValueError("custody_digest_mismatch")
    return payload


def run_publisher(conn: Connection, binding: PartitionBinding, predict: Callable[[bytes], Iterable[dict]]) -> str:
    """Commit the claim before retrieving any public bytes. A failed prediction consumes the edition."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("idle_custody_connection_required")
    with conn.transaction():
        conn.execute("SET LOCAL synchronous_commit = on")
        claim = conn.execute(
            "SELECT w5_pilot.claim(%s,%s,%s)", (binding.suite, binding.edition, binding.package_sha256)
        ).fetchone()
        if claim is None:
            raise ValueError("claim_unavailable")
    with conn.transaction():
        row = conn.execute("SELECT w5_pilot.public_input(%s)", claim).fetchone()
        public = _verified(row[0] if row else None, binding.public_sha256)
    first_slot = 1
    chunk: list[dict] = []

    def flush() -> None:
        with conn.transaction():
            conn.execute("SET LOCAL synchronous_commit = on")
            conn.execute("SELECT w5_pilot.append_rows(%s,%s,%s)", (claim[0], first_slot, Jsonb(chunk)))

    for decision in predict(public):
        chunk.append(decision)
        if len(chunk) == 128:
            flush()
            first_slot += len(chunk)
            chunk.clear()
    if chunk:
        flush()
    with conn.transaction():
        conn.execute("SET LOCAL synchronous_commit = on")
        committed = conn.execute("SELECT w5_pilot.commit_grid(%s)", claim).fetchone()
        if committed is None:
            raise ValueError("prediction_commit_unavailable")
    return committed[0].hex()


def scoring_inputs(conn: Connection, binding: PartitionBinding, commitment: str) -> tuple[bytes, bytes]:
    """Read the exact committed predictions and sealed bytes under the enrolled scorer login."""
    row = conn.execute(
        "SELECT payload, sealed_partition FROM w5_pilot.scoring_input "
        "WHERE suite=%s AND edition=%s AND package_sha256=%s AND digest=decode(%s, 'hex')",
        (binding.suite, binding.edition, binding.package_sha256, commitment),
    ).fetchone()
    if row is None:
        raise ValueError("committed_edition_unavailable")
    return _verified(row[0], commitment), _verified(row[1], binding.sealed_sha256)
