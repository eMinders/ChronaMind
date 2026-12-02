"""Exercise a real custom-format backup and restore with invented custody rows."""

import asyncio
import os
from hashlib import sha256
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.errors import RaiseException

from evaluation.pilot.custody import PartitionBinding, run_publisher
from evaluation.pilot.w5_verify_ledger import verify_ledger
from tests.integration.schema import engine_database


async def _run(*args: str, env: dict[str, str]) -> None:
    process = await asyncio.create_subprocess_exec(
        *args, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    if process.returncode:
        raise RuntimeError(f"backup_command_failed:{args[0]}:{stdout.decode()}:{stderr.decode()}")


def _restore_schema(source: str) -> str:
    """Roles are cluster-wide, so do not recreate them in a same-cluster restore database."""
    return "\n".join(line for line in source.splitlines() if not line.startswith("CREATE ROLE "))


@pytest.mark.integration
async def test_pg_dump_restore_preserves_checkpoint_consumed_claim_and_partial_attempt(tmp_path: Path) -> None:
    suffix = uuid4().hex
    groups = {
        name: f"{name}_{suffix}" for name in ("w5_publisher", "w5_scorer", "w5_ledger_writer", "w5_operation_recorder")
    }
    schema = (Path(__file__).parents[1] / "w5_custody.sql").read_text()
    for group, deployed in groups.items():
        schema = schema.replace(group, deployed)
    restore_schema = _restore_schema(schema)
    async with engine_database() as (config, _):
        source_dsn = config.database_url.get_secret_value()
        params = conninfo_to_dict(source_dsn)
        target_name = f"cme_restore_{suffix[:12]}"
        target_dsn = make_conninfo(source_dsn, dbname=target_name)
        dump = tmp_path / "invented-custody.dump"
        passwords = {role: uuid4().hex for role in groups.values()}
        with psycopg.connect(make_conninfo(source_dsn, dbname="postgres"), autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_name)))
        env = os.environ | {"PGPASSWORD": str(params["password"])}
        plain_dsn = make_conninfo(
            host=params["host"], port=params["port"], user=params["user"], dbname=params["dbname"]
        )

        def configure_audit(owner: psycopg.Connection) -> None:
            endpoint = owner.execute("SELECT host(inet_server_addr()), inet_server_port()").fetchone()
            assert endpoint is not None
            owner.execute(
                sql.SQL(
                    "CREATE SERVER w5_audit_endpoint FOREIGN DATA WRAPPER dblink_fdw "
                    "OPTIONS (host {}, port {}, dbname {})"
                ).format(sql.Literal(endpoint[0]), sql.Literal(str(endpoint[1])), sql.Literal(owner.info.dbname))
            )
            owner.execute(
                sql.SQL(
                    "CREATE USER MAPPING FOR CURRENT_USER SERVER w5_audit_endpoint OPTIONS (user {}, password {})"
                ).format(
                    sql.Literal(groups["w5_operation_recorder"]),
                    sql.Literal(passwords[groups["w5_operation_recorder"]]),
                )
            )

        try:
            with psycopg.connect(source_dsn, autocommit=True) as owner:
                owner.execute(cast(LiteralString, schema))
                for role in groups.values():
                    owner.execute(
                        sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                            sql.Identifier(role), sql.Literal(passwords[role])
                        )
                    )
                configure_audit(owner)
                package = "1" * 64
                scorer = groups["w5_scorer"]
                publisher = groups["w5_publisher"]
                owner.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('P','committed',%s,%s,%s,now()-interval '1 hour',"
                    "now()+interval '1 hour',%s,%s,1,sha256('14:invented-first'::bytea))",
                    (package, publisher, scorer, b"invented public P", b"invented sealed P"),
                )
                owner.execute("INSERT INTO w5_pilot.slot VALUES ('P','committed',1,'invented-first')")
                owner.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('U','partial',%s,%s,%s,now()-interval '1 hour',"
                    "now()+interval '1 hour',%s,%s,2,sha256('5:first6:second'::bytea))",
                    (package, publisher, scorer, b"invented public U", b"invented sealed U"),
                )
                owner.execute("INSERT INTO w5_pilot.slot VALUES ('U','partial',1,'first'),('U','partial',2,'second')")

            def connect(login: str, dsn: str = source_dsn) -> psycopg.Connection:
                return psycopg.connect(make_conninfo(dsn, user=login, password=passwords[login]), autocommit=True)

            binding = PartitionBinding(
                "P",
                "committed",
                package,
                sha256(b"invented public P").hexdigest(),
                sha256(b"invented sealed P").hexdigest(),
            )
            with connect(publisher) as writer:
                commitment = run_publisher(
                    writer, binding, lambda public: [{"id": "invented-first", "decision": None}]
                )
                partial_claim = writer.execute("SELECT w5_pilot.claim(%s,%s,%s)", ("U", "partial", package)).fetchone()
                assert partial_claim is not None
                partial_token = partial_claim[0]
                writer.execute("SELECT w5_pilot.public_input(%s)", (partial_token,))
                writer.execute(
                    "SELECT w5_pilot.append_rows(%s,1,%s::jsonb)",
                    (partial_token, '[{"id":"first","decision":null}]'),
                )
                with pytest.raises(RaiseException, match="prediction_grid_mismatch"):
                    writer.execute("SELECT w5_pilot.commit_grid(%s)", (partial_token,))
                with pytest.raises(RaiseException, match="claim_unavailable"):
                    writer.execute("SELECT w5_pilot.claim(%s,%s,%s)", ("P", "committed", package))

            with psycopg.connect(source_dsn, autocommit=True) as source:
                checkpoint = source.execute(
                    "SELECT sequence,record_digest FROM w5_pilot.access_ledger ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                assert checkpoint and checkpoint[0] > 0
                verify_ledger(source, *checkpoint)
                await _run(
                    "pg_dump",
                    "--format=custom",
                    "--data-only",
                    "--no-owner",
                    "--no-privileges",
                    "--schema=w5_pilot",
                    "--file",
                    str(dump),
                    plain_dsn,
                    env=env,
                )
                newer = source.execute(
                    "SELECT w5_pilot.record_access(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                    (
                        "custodian",
                        "invented-authority",
                        "backup",
                        "P",
                        "committed",
                        None,
                        "invented-archive",
                        "post-dump checkpoint",
                        "success",
                        '{"synthetic":true}',
                    ),
                ).fetchone()
                newer_checkpoint = source.execute(
                    "SELECT sequence,record_digest FROM w5_pilot.access_ledger ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                assert newer and newer_checkpoint and newer_checkpoint[0] > checkpoint[0]
                verify_ledger(source, *newer_checkpoint)

            with psycopg.connect(target_dsn, autocommit=True) as restored:
                restored.execute(cast(LiteralString, restore_schema))
                configure_audit(restored)
            await _run(
                "pg_restore",
                "--data-only",
                "--no-owner",
                "--no-privileges",
                "--schema=w5_pilot",
                "--dbname",
                make_conninfo(host=params["host"], port=params["port"], user=params["user"], dbname=target_name),
                str(dump),
                env=env,
            )
            with psycopg.connect(target_dsn, autocommit=True) as restored:
                restored_checkpoint = restored.execute(
                    "SELECT sequence,record_digest FROM w5_pilot.access_ledger ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                assert restored_checkpoint is not None and restored_checkpoint == checkpoint
                verify_ledger(restored, *restored_checkpoint)
                with pytest.raises(ValueError, match="checkpoint_mismatch"):
                    verify_ledger(restored, *newer_checkpoint)
                assert restored.execute(
                    "SELECT count(*) FROM w5_pilot.attempt WHERE edition='committed'"
                ).fetchone() == (1,)
                assert restored.execute(
                    "SELECT count(*) FROM w5_pilot.attempt WHERE edition='partial'"
                ).fetchone() == (1,)
                assert restored.execute("SELECT encode(digest,'hex') FROM w5_pilot.commitment").fetchone() == (
                    commitment,
                )
                assert restored.execute("SELECT count(*) FROM w5_pilot.prediction WHERE ordinal=1").fetchone() == (2,)
                assert restored.execute(
                    "SELECT decision FROM w5_pilot.prediction WHERE token=%s AND ordinal=1", (partial_token,)
                ).fetchone() == ({"id": "first", "decision": None},)
            with connect(publisher, target_dsn) as restored_writer:
                for suite, edition in (("P", "committed"), ("U", "partial")):
                    with pytest.raises(RaiseException, match="claim_unavailable"):
                        restored_writer.execute("SELECT w5_pilot.claim(%s,%s,%s)", (suite, edition, package))
        finally:
            with psycopg.connect(make_conninfo(source_dsn, dbname="postgres"), autocommit=True) as admin:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(target_name)))
            with psycopg.connect(source_dsn, autocommit=True) as cleanup:
                cleanup.execute("DROP SERVER IF EXISTS w5_audit_endpoint CASCADE")
                cleanup.execute("DROP SCHEMA IF EXISTS w5_pilot CASCADE")
            with psycopg.connect(make_conninfo(source_dsn, dbname="postgres"), autocommit=True) as admin:
                for role in groups.values():
                    admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
