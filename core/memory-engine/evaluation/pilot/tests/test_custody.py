"""Exercise the custody DDL and both clients on a private PostgreSQL clone."""

from collections.abc import Iterator
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import InsufficientPrivilege, RaiseException, UniqueViolation

from evaluation.pilot.custody import PartitionBinding, run_publisher, scoring_inputs
from evaluation.pilot.tests.test_w5_sealed_scorer import observer_trust, p_inputs, signer  # noqa: F401
from evaluation.pilot.w5_sealed_scorer import score_from_custody
from evaluation.pilot.w5_verify_ledger import verify_ledger
from tests.integration.schema import engine_database


@pytest.mark.integration
async def test_independent_sessions_enforce_claim_commit_and_scoring_order(
    p_inputs,  # noqa: F811
    signer,  # noqa: F811
    monkeypatch,
    tmp_path,
) -> None:
    public, gold = b"invented visible event", b"invented sealed label"
    binding = PartitionBinding("U", "synthetic", "0" * 64, sha256(public).hexdigest(), sha256(gold).hexdigest())
    schema = (Path(__file__).parents[1] / "w5_custody.sql").read_text()
    # Roles are cluster-wide, including across isolated test database clones.
    publisher, scorer = ("w5_test_" + uuid4().hex for _ in range(2))
    async with engine_database() as (config, _):
        dsn = config.database_url.get_secret_value()
        with psycopg.connect(dsn, autocommit=True) as owner:
            owner.execute(cast(LiteralString, schema.replace("w5_publisher", publisher).replace("w5_scorer", scorer)))
            try:
                owner.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('U','synthetic',%s,%s,%s,"
                    "now()-interval '1 hour',now()+interval '1 hour',%s,%s,1,sha256('5:first'::bytea))",
                    (binding.package_sha256, publisher, scorer, public, gold),
                )
                owner.execute("INSERT INTO w5_pilot.slot VALUES ('U','synthetic',1,'first')")
                with (
                    psycopg.connect(dsn, autocommit=True) as writer,
                    psycopg.connect(dsn, autocommit=True) as reader,
                    psycopg.connect(dsn, autocommit=True) as ledger,
                ):
                    writer.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(publisher)))
                    reader.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(scorer)))
                    ledger.execute("SET SESSION AUTHORIZATION w5_ledger_writer")
                    assert ledger.execute(
                        "SELECT w5_pilot.record_access(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                        (
                            "custodian",
                            "test-authority",
                            "attempt",
                            "U",
                            "synthetic",
                            None,
                            "test",
                            "denied probe",
                            "denied",
                            '{"reason":"synthetic"}',
                        ),
                    ).fetchone() == (1,)
                    assert ledger.execute(
                        "SELECT w5_pilot.record_access(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                        (
                            "custodian",
                            "test-authority",
                            "claim",
                            "U",
                            "synthetic",
                            None,
                            "test",
                            "successful claim",
                            "success",
                            "{}",
                        ),
                    ).fetchone() == (2,)
                    assert owner.execute(
                        "SELECT sequence, preceding_digest = lag(record_digest) OVER (ORDER BY sequence) "
                        "FROM w5_pilot.access_ledger ORDER BY sequence"
                    ).fetchall() == [(1, None), (2, True)]
                    assert owner.execute(
                        "SELECT bool_and(record_digest = sha256(convert_to(jsonb_build_array(sequence, "
                        "extract(epoch FROM recorded_at), actor, actor_role, authority, action, suite, edition, "
                        "encode(object_digest,'hex'), destination, purpose, outcome, details, "
                        "encode(preceding_digest,'hex'))::text,'UTF8'))) FROM w5_pilot.access_ledger"
                    ).fetchone() == (True,)
                    checkpoint = ledger.execute(
                        "SELECT sequence, record_digest FROM w5_pilot.access_ledger ORDER BY sequence DESC LIMIT 1"
                    ).fetchone()
                    assert checkpoint
                    verify_ledger(ledger, *checkpoint)
                    with pytest.raises(ValueError, match="checkpoint_mismatch"):
                        verify_ledger(ledger, checkpoint[0], bytes(32))
                    with pytest.raises(ValueError, match="checkpoint_mismatch"):
                        verify_ledger(ledger, checkpoint[0] + 1, checkpoint[1])
                    with pytest.raises(InsufficientPrivilege):
                        writer.execute("SELECT * FROM w5_pilot.scoring_input")
                    with pytest.raises(InsufficientPrivilege):
                        reader.execute("SELECT * FROM w5_pilot.edition")
                    with pytest.raises(ValueError, match="unavailable"):
                        scoring_inputs(reader, binding, "0" * 64)
                    with pytest.raises(RaiseException, match="immutable_custody_record"):
                        owner.execute("UPDATE w5_pilot.slot SET decision_id='unexpected'")
                    with pytest.raises(RaiseException, match="slot_outside_enrolled_grid"):
                        owner.execute("INSERT INTO w5_pilot.slot VALUES ('U','synthetic',2,'extra')")
                    with writer.transaction(force_rollback=True):
                        claim = writer.execute(
                            "SELECT w5_pilot.claim('U','synthetic',%s)", (binding.package_sha256,)
                        ).fetchone()
                        assert claim and writer.execute("SELECT w5_pilot.public_input(%s)", claim).fetchone() == (
                            None,
                        )

                    def predict(events: bytes) -> list[dict]:
                        assert events == public
                        with psycopg.connect(dsn, autocommit=True) as second:
                            second.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(publisher)))
                            with pytest.raises(RaiseException, match="claim_unavailable"):
                                run_publisher(second, binding, predict)
                        token = owner.execute("SELECT token FROM w5_pilot.attempt").fetchone()
                        assert token
                        with pytest.raises(RaiseException, match="grid_mismatch"):
                            writer.execute(
                                "SELECT w5_pilot.append_rows(%s,1,%s::jsonb)",
                                (*token, '[{"id":"wrong","decision":null}]'),
                            )
                        with pytest.raises(ValueError, match="unavailable"):
                            scoring_inputs(reader, binding, "0" * 64)
                        with pytest.raises(RaiseException, match="grid_mismatch"):
                            writer.execute(
                                "SELECT w5_pilot.append_rows(%s,1,%s::jsonb)",
                                (*token, '[{"id":"first","decision":null,"extra":true}]'),
                            )
                        return [{"id": "first", "decision": None}]

                    digest = run_publisher(writer, binding, predict)
                    predictions, labels = scoring_inputs(reader, binding, digest)
                    assert sha256(predictions).hexdigest() == digest and labels == gold
                    token = owner.execute("SELECT token FROM w5_pilot.attempt").fetchone()
                    assert token
                    with pytest.raises(UniqueViolation):
                        writer.execute("SELECT w5_pilot.commit_grid(%s)", token)

                    owner.execute(
                        "INSERT INTO w5_pilot.edition SELECT suite,'interrupted',package_sha256,publisher,scorer,"
                        "opens_at,closes_at,public_partition,sealed_partition,129,%s FROM w5_pilot.edition",
                        (sha256("".join(f"{len(str(i))}:{i}" for i in range(1, 130)).encode()).digest(),),
                    )
                    owner.execute(
                        "INSERT INTO w5_pilot.slot SELECT 'U','interrupted',n,n::text FROM generate_series(1,129) n"
                    )
                    interrupted = replace(binding, edition="interrupted")

                    def interrupt(_: bytes) -> Iterator[dict]:
                        for n in range(1, 129):
                            yield {"id": str(n), "decision": None}
                        raise RuntimeError("synthetic interruption")

                    with pytest.raises(RuntimeError, match="synthetic interruption"):
                        run_publisher(writer, interrupted, interrupt)
                    with pytest.raises(RaiseException, match="claim_unavailable"):
                        run_publisher(writer, interrupted, interrupt)
                    assert owner.execute(
                        "SELECT count(*) FROM w5_pilot.prediction JOIN w5_pilot.attempt USING(token) "
                        "WHERE edition='interrupted'"
                    ).fetchone() == (128,)
                    assert reader.execute(
                        "SELECT count(*) FROM w5_pilot.scoring_input WHERE edition='interrupted'"
                    ).fetchone() == (0,)
                    bound, rows, labels = p_inputs
                    ids = [row["id"] for row in rows]
                    roster_digest = sha256("".join(f"{len(key.encode())}:{key}" for key in ids).encode()).digest()
                    owner.execute(
                        "INSERT INTO w5_pilot.edition VALUES ('P','scored',%s,%s,%s,"
                        "now()-interval '1 minute',now()+interval '1 hour',%s,%s,%s,%s)",
                        (bound.package_sha256, publisher, scorer, b"public", labels, len(ids), roster_digest),
                    )
                    with owner.cursor() as cur:
                        cur.executemany("INSERT INTO w5_pilot.slot VALUES ('P','scored',%s,%s)", enumerate(ids, 1))
                    committed = run_publisher(writer, bound, lambda _: rows)
                    proof = signer(bound, rows, commitment=committed)
                    monkeypatch.setenv("W5_OBSERVER_ARCHIVE", str(tmp_path))
                    monkeypatch.setenv("W5_OBSERVER_ALLOWED_SIGNERS", str(proof.allowed_signers))
                    scored = score_from_custody(reader, bound, committed)
                    assert scored["evidence"][0]["proposed"]["slots"][0] == "verified_true"
                    assert scored["prediction_sha256"] == committed and scored["decision"]["status"] == "adverse"
            finally:
                owner.execute("DROP SCHEMA w5_pilot CASCADE")
                for role in (publisher, scorer, "w5_ledger_writer"):
                    owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
