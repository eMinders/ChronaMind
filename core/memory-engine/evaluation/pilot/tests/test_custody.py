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
    publisher, scorer, recorder, custodian = ("w5_test_" + uuid4().hex for _ in range(4))
    async with engine_database() as (config, _):
        dsn = config.database_url.get_secret_value()
        with psycopg.connect(dsn, autocommit=True) as owner:
            for group, role in zip(
                ("w5_publisher", "w5_scorer", "w5_operation_recorder", "w5_ledger_writer"),
                (publisher, scorer, recorder, custodian),
                strict=True,
            ):
                schema = schema.replace(group, role)
            owner.execute(cast(LiteralString, schema))
            try:
                passwords = {role: uuid4().hex for role in (publisher, scorer, recorder, custodian)}
                for login, password in passwords.items():
                    owner.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login), password))

                def connect(login: str) -> psycopg.Connection:
                    return psycopg.connect(dsn, autocommit=True, user=login, password=passwords[login])

                owner.execute(
                    sql.SQL(
                        "CREATE SERVER w5_audit_endpoint FOREIGN DATA WRAPPER dblink_fdw "
                        "OPTIONS (host '127.0.0.1', dbname {})"
                    ).format(owner.info.dbname)
                )
                owner.execute(
                    sql.SQL(
                        "CREATE USER MAPPING FOR CURRENT_USER SERVER w5_audit_endpoint OPTIONS (user {}, password {})"
                    ).format(recorder, passwords[recorder])
                )
                owner.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('U','synthetic',%s,%s,%s,"
                    "now()-interval '1 hour',now()+interval '1 hour',%s,%s,1,sha256('5:first'::bytea))",
                    (binding.package_sha256, publisher, scorer, public, gold),
                )
                owner.execute("INSERT INTO w5_pilot.slot VALUES ('U','synthetic',1,'first')")
                with (
                    connect(publisher) as writer,
                    connect(scorer) as reader,
                    connect(custodian) as ledger,
                ):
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
                    for client in (writer, reader):
                        for statement in (
                            "SELECT * FROM w5_pilot.edition",
                            "SELECT * FROM w5_pilot.scoring_input",
                            "SELECT * FROM w5_pilot.commitment",
                            "SELECT w5_pilot.apply_claim('U','synthetic','fake')",
                            "SELECT w5_pilot.record_operation('impostor','claim','U','synthetic',"
                            "gen_random_uuid(),'success')",
                            "SELECT w5_pilot.record_access('r','a','read','U','e',NULL,NULL,'p','success')",
                            "SELECT w5_audit_transport.dblink_connect('w5_audit_endpoint')",
                        ):
                            with pytest.raises(InsufficientPrivilege):
                                client.execute(cast(LiteralString, statement))
                    with pytest.raises(InsufficientPrivilege):
                        writer.execute("SELECT * FROM w5_pilot.read_scoring_input('U','synthetic','fake','00')")
                    with pytest.raises(InsufficientPrivilege):
                        reader.execute("SELECT w5_pilot.public_input(gen_random_uuid())")
                    owner.execute("ALTER SERVER w5_audit_endpoint RENAME TO temporarily_unavailable")
                    try:
                        with pytest.raises(psycopg.Error):
                            writer.execute("SELECT w5_pilot.claim('U','synthetic',%s)", (binding.package_sha256,))
                        assert owner.execute("SELECT count(*) FROM w5_pilot.attempt").fetchone() == (0,)
                    finally:
                        owner.execute("ALTER SERVER temporarily_unavailable RENAME TO w5_audit_endpoint")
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

                    assert owner.execute(
                        "SELECT purpose,outcome FROM w5_pilot.access_ledger WHERE details->>'study_login'=%s "
                        "ORDER BY sequence",
                        (publisher,),
                    ).fetchall() == [
                        ("claim", "attempted"),
                        ("claim", "success"),
                        ("public_input", "attempted"),
                        ("public_input", "denied"),
                    ]

                    def predict(events: bytes) -> list[dict]:
                        assert events == public
                        with connect(publisher) as second:
                            with pytest.raises(RaiseException, match="claim_unavailable"):
                                run_publisher(second, binding, predict)
                        token = owner.execute("SELECT token FROM w5_pilot.attempt").fetchone()
                        assert token
                        with pytest.raises(RaiseException, match="grid_mismatch"):
                            writer.execute("SELECT w5_pilot.commit_grid(%s)", token)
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
                    with pytest.raises(ValueError, match="unavailable"):
                        scoring_inputs(reader, interrupted, digest)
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
                    receipts = owner.execute(
                        "SELECT suite,edition,actor,details->>'study_login',purpose, "
                        "array_agg(outcome ORDER BY sequence) FROM w5_pilot.access_ledger "
                        "WHERE authority='custody_sql' GROUP BY 1,2,3,4,5,details->>'receipt'"
                    ).fetchall()
                    synthetic = []
                    for suite, edition, actor, login, op, outcomes in receipts:
                        assert actor == recorder and login == (scorer if op == "scoring_input" else publisher)
                        assert outcomes in (["attempted", "success"], ["attempted", "denied"])
                        if (suite, edition) == ("U", "synthetic"):
                            synthetic.append((op, outcomes[1]))
                    assert sorted(synthetic) == sorted(
                        [
                            ("claim", "success"),
                            ("public_input", "denied"),  # rolled back by caller
                            ("scoring_input", "denied"),
                            ("claim", "success"),
                            ("public_input", "success"),
                            ("claim", "denied"),
                            ("commit_grid", "denied"),
                            ("append_rows", "denied"),
                            ("scoring_input", "denied"),
                            ("append_rows", "denied"),
                            ("append_rows", "success"),
                            ("commit_grid", "success"),
                            ("scoring_input", "success"),
                            ("commit_grid", "denied"),
                        ]
                    )
                    # Simulate retained commitments outside their signed scoring windows.
                    for edition, days in (("expired", -1), ("future", 1)):
                        owner.execute(
                            "INSERT INTO w5_pilot.edition SELECT suite,%s,package_sha256,publisher,scorer,"
                            "opens_at + make_interval(days => %s),closes_at + make_interval(days => %s),"
                            "public_partition,sealed_partition,grid_count,grid_sha256 FROM w5_pilot.edition "
                            "WHERE edition='synthetic'",
                            (edition, days, days),
                        )
                        retained = owner.execute(
                            "INSERT INTO w5_pilot.attempt (suite,edition) VALUES ('U',%s) RETURNING token", (edition,)
                        ).fetchone()
                        assert retained
                        owner.execute(
                            "INSERT INTO w5_pilot.commitment(token,payload) VALUES (%s,%s)", (*retained, predictions)
                        )
                        with pytest.raises(ValueError, match="committed_edition_unavailable"):
                            scoring_inputs(reader, replace(binding, edition=edition), digest)
                        assert owner.execute(
                            "SELECT outcome FROM w5_pilot.access_ledger WHERE edition=%s ORDER BY sequence", (edition,)
                        ).fetchall() == [("attempted",), ("denied",)]
                    # Fault after the attempt is committed and the sealed bytes are located.
                    owner.execute("ALTER TABLE w5_pilot.access_ledger ADD CHECK (outcome <> 'success') NOT VALID")
                    with pytest.raises(psycopg.errors.CheckViolation):
                        scoring_inputs(reader, binding, digest)
                    assert owner.execute(
                        "SELECT purpose,outcome,details->>'study_login' FROM w5_pilot.access_ledger "
                        "ORDER BY sequence DESC LIMIT 1"
                    ).fetchone() == ("scoring_input", "attempted", scorer)
            finally:
                owner.execute("DROP SCHEMA w5_pilot CASCADE")
                owner.execute("DROP SERVER w5_audit_endpoint CASCADE")
                for role in (publisher, scorer, recorder, custodian):
                    owner.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
