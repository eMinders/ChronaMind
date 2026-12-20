"""HTTP-only consumer boundary (V2-D07, V2-D93), using the deployment audit verbatim."""

from pathlib import Path
from typing import LiteralString, cast
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import RaiseException

from tests.integration.schema import engine_database

pytestmark = pytest.mark.integration
AUDIT = cast(LiteralString, (Path(__file__).parents[2] / "deploy/audit_consumer.sql").read_text())


async def test_http_consumer_login_has_no_engine_grants() -> None:
    async with engine_database() as (config, schema):
        dsn = config.database_url.get_secret_value()
        login = "api_consumer_" + uuid4().hex
        role = sql.Identifier(login)
        password = uuid4().hex
        async with await AsyncConnection.connect(dsn, autocommit=True) as owner:
            await owner.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(role, sql.Literal(password))
            )
            try:
                group = sql.Identifier("api_group_" + uuid4().hex)
                await owner.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(group))
                # engine_database cleans up roles with schema grants on this clone.
                await owner.execute(sql.SQL("GRANT USAGE ON SCHEMA cme_engine TO {}").format(group))
                await owner.execute(sql.SQL("GRANT SELECT ON cme_engine.job TO {}").format(group))
                api_dsn = make_conninfo(dsn, user=login, password=password)
                async with await AsyncConnection.connect(api_dsn, autocommit=True) as api:
                    await api.execute(AUDIT)
                    # A future table is covered without updating a table allowlist. No schema USAGE required.
                    table = sql.Identifier(schema, "audit_control")
                    await owner.execute(sql.SQL("CREATE TABLE {} (id integer)").format(table))
                    for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "SELECT (id)"):
                        await owner.execute(
                            sql.SQL("GRANT {} ON {} TO {}").format(
                                sql.SQL(cast(LiteralString, privilege)), table, role
                            )
                        )
                        with pytest.raises(RaiseException, match="consumer_has_engine_privileges"):
                            await api.execute(AUDIT)
                        await owner.execute(sql.SQL("REVOKE ALL ON {} FROM {}").format(table, role))
                        await api.execute(AUDIT)
                    await owner.execute("CREATE VIEW cme_engine.audit_view AS SELECT * FROM cme_engine.audit_control")
                    await owner.execute(
                        "CREATE MATERIALIZED VIEW cme_engine.audit_mv AS SELECT * FROM cme_engine.audit_control"
                    )
                    for name in ("audit_view", "audit_mv"):
                        view = sql.Identifier(schema, name)
                        await owner.execute(sql.SQL("GRANT SELECT ON {} TO PUBLIC").format(view))
                        with pytest.raises(RaiseException, match="consumer_has_engine_privileges"):
                            await api.execute(AUDIT)
                        await owner.execute(sql.SQL("REVOKE SELECT ON {} FROM PUBLIC").format(view))
                        await api.execute(AUDIT)
                    await owner.execute(sql.SQL("GRANT {} TO {}").format(group, role))
                    with pytest.raises(RaiseException, match="consumer_has_engine_privileges"):
                        await api.execute(AUDIT)
            finally:
                await owner.execute(sql.SQL("DROP OWNED BY {}").format(role))
                await owner.execute(sql.SQL("DROP ROLE {}").format(role))
