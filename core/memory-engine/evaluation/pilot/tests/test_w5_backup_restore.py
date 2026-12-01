"""Exercise a real custom-format backup and restore with invented custody rows."""

import asyncio
import os
import shutil
from hashlib import sha256
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.errors import UniqueViolation

from evaluation.pilot.w5_verify_ledger import verify_ledger
from tests.integration.schema import engine_database


async def _run(*args: str, env: dict[str, str]) -> None:
    process = await asyncio.create_subprocess_exec(
        *args, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    if process.returncode:
        raise RuntimeError(f"backup_command_failed:{args[0]}:{stdout.decode()}:{stderr.decode()}")


@pytest.mark.integration
@pytest.mark.skipif(
    not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="postgres client tools required"
)
async def test_pg_dump_restore_preserves_checkpoint_consumed_claim_and_partial_attempt(tmp_path: Path) -> None:
    suffix = uuid4().hex
    groups = {
        name: f"{name}_{suffix}" for name in ("w5_publisher", "w5_scorer", "w5_ledger_writer", "w5_operation_recorder")
    }
    schema = (Path(__file__).parents[1] / "w5_custody.sql").read_text()
    for group, deployed in groups.items():
        schema = schema.replace(group, deployed)
    async with engine_database() as (config, _):
        source_dsn = config.database_url.get_secret_value()
        params = conninfo_to_dict(source_dsn)
        target_name = f"cme_restore_{suffix[:12]}"
        target_dsn = make_conninfo(source_dsn, dbname=target_name)
        dump = tmp_path / "invented-custody.dump"
        with psycopg.connect(make_conninfo(source_dsn, dbname="postgres"), autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(target_name)))
        try:
            with psycopg.connect(source_dsn, autocommit=True) as source:
                source.execute(cast(LiteralString, schema))
                publisher = groups["w5_publisher"]
                package = "1" * 64
                public = b"invented public P"
                sealed = b"invented sealed P"
                source.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('P','committed',%s,%s,%s,now()-interval '1 hour',"
                    "now()+interval '1 hour',%s,%s,1,sha256('5:first'::bytea))",
                    (package, publisher, groups["w5_scorer"], public, sealed),
                )
                source.execute("INSERT INTO w5_pilot.slot VALUES ('P','committed',1,'invented-first')")
                source.execute(
                    "INSERT INTO w5_pilot.edition VALUES ('U','partial',%s,%s,%s,now()-interval '1 hour',"
                    "now()+interval '1 hour',%s,%s,2,sha256('5:first6:second'::bytea))",
                    (package, publisher, groups["w5_scorer"], b"invented public U", b"invented sealed U"),
                )
                source.execute("INSERT INTO w5_pilot.slot VALUES ('U','partial',1,'first'),('U','partial',2,'second')")
                committed_token = source.execute(
                    "INSERT INTO w5_pilot.attempt(suite,edition) VALUES ('P','committed') RETURNING token"
                ).fetchone()[0]
                source.execute("INSERT INTO w5_pilot.attempt(suite,edition) VALUES ('U','partial')")
                payload = b'[{"id":"invented-first","decision":null}]'
                source.execute(
                    "INSERT INTO w5_pilot.prediction VALUES (%s,1,%s::jsonb)", (committed_token, payload.decode())
                )
                source.execute(
                    "INSERT INTO w5_pilot.commitment(token,payload) VALUES (%s,%s)", (committed_token, payload)
                )
                source.execute(
                    "SELECT w5_pilot.record_access(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                    (
                        "custodian",
                        "invented-authority",
                        "commit",
                        "P",
                        "committed",
                        sha256(payload).digest(),
                        "invented-archive",
                        "backup rehearsal",
                        "success",
                        '{"synthetic":true}',
                    ),
                )
                checkpoint = source.execute(
                    "SELECT sequence,record_digest FROM w5_pilot.access_ledger ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                assert checkpoint
                verify_ledger(source, *checkpoint)
                env = os.environ | {"PGPASSWORD": str(params["password"])}
                plain_dsn = make_conninfo(
                    host=params["host"], port=params["port"], user=params["user"], dbname=params["dbname"]
                )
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
            with psycopg.connect(target_dsn, autocommit=True) as restored:
                restored.execute(cast(LiteralString, schema))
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
                assert restored_checkpoint == checkpoint
                verify_ledger(restored, *restored_checkpoint)
                assert restored.execute(
                    "SELECT count(*) FROM w5_pilot.attempt WHERE edition='committed'"
                ).fetchone() == (1,)
                assert restored.execute(
                    "SELECT count(*) FROM w5_pilot.attempt WHERE edition='partial'"
                ).fetchone() == (1,)
                assert restored.execute("SELECT payload FROM w5_pilot.commitment").fetchone() == (payload,)
                assert restored.execute(
                    "SELECT count(*) FROM w5_pilot.prediction WHERE token=%s", (committed_token,)
                ).fetchone() == (1,)
                with pytest.raises(UniqueViolation):
                    restored.execute("INSERT INTO w5_pilot.attempt(suite,edition) VALUES ('P','committed')")
                with pytest.raises(ValueError, match="checkpoint_mismatch"):
                    verify_ledger(restored, checkpoint[0] - 1, checkpoint[1])
        finally:
            with psycopg.connect(make_conninfo(source_dsn, dbname="postgres"), autocommit=True) as admin:
                admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(target_name)))
