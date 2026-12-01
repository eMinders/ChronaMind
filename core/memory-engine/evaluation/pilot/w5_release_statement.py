"""Emit the exact unsigned W5 release statement for an independent signer."""

import argparse
import sys
from pathlib import Path

from evaluation.pilot.w5_release_package import (
    OwnerAuthorization,
    ReleasePayload,
    ReviewerAttestation,
    _canonical_payload,
    _custody_bytes,
    _hash,
    _owner_bytes,
    _review_bytes,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path, help="reviewed ReleasePayload JSON")
    sub = parser.add_subparsers(dest="kind", required=True)
    sub.add_parser("digest", help="print the canonical package SHA-256")
    sub.add_parser("custodian").add_argument("suite", choices=("P", "U"))
    sub.add_parser("review").add_argument("attestation", type=Path, help="one ReviewerAttestation object")
    sub.add_parser("authorize").add_argument("authorization", type=Path, help="one OwnerAuthorization object")
    args = parser.parse_args(argv)
    payload = ReleasePayload.model_validate_json(args.payload.read_bytes())
    if args.kind == "digest":
        print(_hash(_canonical_payload(payload)))
        return
    if args.kind == "custodian":
        suite = next(suite for suite in payload.suites if suite.suite == args.suite)
        statement = _custody_bytes(payload, suite)
    elif args.kind == "review":
        review = ReviewerAttestation.model_validate_json(args.attestation.read_bytes())
        statement = _review_bytes(payload, review)
    else:
        authorization = OwnerAuthorization.model_validate_json(args.authorization.read_bytes())
        suite = next(suite for suite in payload.suites if suite.suite == authorization.suite)
        if authorization.operator_login != suite.publisher_login:
            raise ValueError("operator_must_match_publisher_login")
        statement = _owner_bytes(payload, authorization)
    sys.stdout.buffer.write(statement)


if __name__ == "__main__":
    main()
