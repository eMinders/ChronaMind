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
from tests.integration.schema import engine_database


@pytest.mark.integration
async def test_independent_sessions_enforce_claim_commit_and_scoring_order() -> None:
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
                with psycopg.connect(dsn, autocommit=True) as writer, psycopg.connect(dsn, autocommit=True) as reader:
                    writer.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(publisher)))
                    reader.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(scorer)))
                    with pytest.raises(InsufficientPrivilege):
                        writer.execute("SELECT * FROM w5_pilot.scoring_input")
                    with pytest.raises(InsufficientPrivilege):
                        reader.execute("SELECT * FROM w5_pilot.edition")
                    with pytest.raises(ValueError, match="unavailable"):
                        scoring_inputs(reader, binding, "0" * 64)
                    # A committed roster mutation is refused before consuming the edition.
                    owner.execute("UPDATE w5_pilot.slot SET decision_id='unexpected'")
                    with pytest.raises(RaiseException, match="claim_unavailable"):
                        run_publisher(writer, binding, lambda _: [])
                    owner.execute("UPDATE w5_pilot.slot SET decision_id='first'")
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
            finally:
                owner.execute("DROP SCHEMA w5_pilot CASCADE")
                for role in (publisher, scorer):
                    owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
