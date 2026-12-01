"""Verify the complete custody ledger against an independently retained checkpoint."""

import argparse
import json
import os

import psycopg


def verify_ledger(conn: psycopg.Connection, sequence: int, digest: bytes) -> None:
    """Check one consistent snapshot, including the independently recorded terminal row."""
    if sequence < 1 or len(digest) != 32:
        raise ValueError("nonempty_ledger_checkpoint_required")
    result = conn.execute(
        """
        WITH checked AS (
            SELECT sequence, record_digest, row_number() OVER w AS ordinal,
                   preceding_digest IS NOT DISTINCT FROM lag(record_digest) OVER w AS linked,
                   record_digest = sha256(convert_to(jsonb_build_array(sequence, extract(epoch FROM recorded_at),
                       actor, actor_role, authority, action, suite, edition, encode(object_digest,'hex'), destination,
                       purpose, outcome, details, encode(preceding_digest,'hex'))::text,'UTF8')) AS intact
            FROM w5_pilot.access_ledger WINDOW w AS (ORDER BY sequence)
        )
        SELECT count(*) = %s AND bool_and(sequence = ordinal AND linked AND intact)
               AND bool_or(sequence = %s AND record_digest = %s) FROM checked
        """,
        (sequence, sequence, digest),
    ).fetchone()
    if result != (True,):
        raise ValueError("custody_ledger_checkpoint_mismatch")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    with psycopg.connect(os.environ["W5_LEDGER_DSN"]) as conn:
        verify_ledger(conn, args.sequence, bytes.fromhex(args.digest))
    print(json.dumps({"sequence": args.sequence, "digest": args.digest, "chain_verified": True}, sort_keys=True))


if __name__ == "__main__":
    main()
