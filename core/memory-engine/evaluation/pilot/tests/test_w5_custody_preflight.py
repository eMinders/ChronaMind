"""Catalog-only custody measurements against an empty invented deployment."""

import json
from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from evaluation.pilot import w5_custody_preflight as preflight
from tests.integration.schema import engine_database


@pytest.mark.integration
async def test_preflight_reports_measured_settings_grants_and_external_gaps(monkeypatch, capsys) -> None:
    suffix = uuid4().hex
    groups = {
        name: f"{name}_{suffix}" for name in ("w5_publisher", "w5_scorer", "w5_ledger_writer", "w5_operation_recorder")
    }
    publishers = [f"pub_{i}_{suffix}" for i in range(2)]
    scorers = [f"score_{i}_{suffix}" for i in range(2)]
    schema = (Path(__file__).parents[1] / "w5_custody.sql").read_text()
    for group, deployed in groups.items():
        schema = schema.replace(group, deployed)
    monkeypatch.setattr(preflight, "_GROUPS", {kind: groups[name] for kind, name in preflight._GROUPS.items()})
    async with engine_database() as (config, _):
        dsn = config.database_url.get_secret_value()
        # Serialize all cluster-wide role creation with the install, or roll it all back.
        with psycopg.connect(dsn, autocommit=True) as db:
            with db.transaction():
                db.execute(cast(LiteralString, schema))
                for kind, logins in (("publisher", publishers), ("scorer", scorers)):
                    for login in logins:
                        db.execute(
                            sql.SQL("CREATE ROLE {} LOGIN IN ROLE {}").format(
                                sql.Identifier(login), sql.Identifier(groups[f"w5_{kind}"])
                            )
                        )
            assessor = "assessor_" + suffix
            try:
                # Measure through a credential with only ordinary catalog visibility.
                db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'invented'").format(sql.Identifier(assessor)))
                with psycopg.connect(dsn, user=assessor, password="invented", autocommit=True) as observer:
                    report = preflight.measure(observer, publishers, scorers)
                    # CI may itself be an explicitly non-durable disposable instance.
                    expected = [
                        row["name"]
                        for row in report["settings"]
                        if row["setting"] != "on"
                        and not (row["name"] == "synchronous_commit" and row["setting"] == "remote_apply")
                    ]
                    assert report["database_findings"] == expected
                    assert report["external_evidence_required"] and report["server"]["assessor"] == assessor
                    assert len(report["roles"]) == 4 and len(report["relations"]) == 7
                    assert report["roles"][0]["relation_privileges"] == []
                    assert len(report["roles"][0]["executable_functions"]) == 4
                    db.execute("CREATE VIEW w5_pilot.unexpected AS SELECT 1 AS value")
                    unexpected = preflight.measure(observer, publishers, scorers)
                    assert "custody_relation_inventory" in unexpected["database_findings"]
                    db.execute("DROP VIEW w5_pilot.unexpected")
                    db.execute("CREATE SEQUENCE w5_pilot.unexpected")
                    unexpected = preflight.measure(observer, publishers, scorers)
                    assert "custody_relation_inventory" in unexpected["database_findings"]
                    observer.execute("SET synchronous_commit = off")
                    db.execute(
                        sql.SQL("GRANT SELECT (sealed_partition) ON w5_pilot.edition TO {}").format(
                            sql.Identifier(publishers[0])
                        )
                    )
                    changed = preflight.measure(observer, publishers, scorers)
                    assert "synchronous_commit" in changed["database_findings"]
                    assert f"{publishers[0]}:privilege_boundary" in changed["database_findings"]
                    assert changed["roles"][0]["relation_privileges"] == [
                        {"relname": "edition", "privilege": "SELECT"}
                    ]
                    with pytest.raises(ValueError, match="four_distinct"):
                        preflight.measure(observer, publishers, publishers)
                monkeypatch.setenv("W5_PREFLIGHT_DSN", dsn)
                assert preflight.main(["--publisher", *publishers, "--scorer", *scorers]) == 1
                assert json.loads(capsys.readouterr().out.splitlines()[-1])["roles"][0]["login"] == publishers[0]
            finally:
                db.execute("DROP SCHEMA w5_pilot CASCADE")
                for role in [*publishers, *scorers, assessor, *groups.values()]:
                    db.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
