"""Run a registered edition on one custodian-provisioned PostgreSQL authority.

The operator receives a public partition. A separately authenticated scorer reads
committed bytes and gold through a restricted view. Neither client provisions
studies, creates roles, accepts filesystem inputs, or authorizes an edition.
"""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from psycopg import Connection
from psycopg.pq import TransactionStatus

from evaluation.harness.config import canonical_json


@dataclass(frozen=True)
class PartitionBinding:
    suite: Literal["P", "U"]
    edition: str
    package_sha256: str
    public_sha256: str
    sealed_sha256: str


def _verified(payload: bytes | None, expected: str) -> bytes:
    if payload is None or sha256(payload).hexdigest() != expected:
        raise ValueError("custody_digest_mismatch")
    return payload


def run_publisher(conn: Connection, binding: PartitionBinding, predict: Callable[[bytes], list[dict]]) -> str:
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
    payload = canonical_json(predict(public))
    with conn.transaction():
        conn.execute("SET LOCAL synchronous_commit = on")
        committed = conn.execute("SELECT w5_pilot.commit_grid(%s,%s)", (claim[0], payload)).fetchone()
        if committed is None or committed[0] != sha256(payload).digest():
            raise ValueError("prediction_digest_mismatch")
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
