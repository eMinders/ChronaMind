"""Provision and verify the restricted runtime role (Invariant 7).

Role creation is DDL, so it lives here rather than in the checksum-bound migration. The SQL text is
``rls.sql``; this module substitutes validated identifiers into it and runs each section.
"""

import re
from pathlib import Path
from typing import LiteralString, cast

from psycopg import AsyncConnection, sql
from psycopg.errors import InvalidParameterValue
from psycopg.rows import tuple_row

RLS_SQL = Path(__file__).with_name("rls.sql")
SCHEMA_PATTERN = re.compile(r"cme_[a-z][a-z0-9_]*")
ROLE_PATTERN = re.compile(r"[a-z_][a-z0-9_]{0,62}")

# Tenant-scoped tables; shared catalog tables (predicate_schema, method) are excluded.
USER_TABLES = (
    "app_user",
    "session",
    "turn",
    "memory_version",
    "memory_evidence",
    "memory_derivation",
    "memory_embedding",
    "memory_conflict",
    "audit_event",
    "deletion_request",
    "job",
    "scope_grant",
    "association",
    "entity",
    "abstraction_stats",
    "verification",
    "negative_constraint",
    "api_idempotency",
    "entity_link",
    "outcome_stats",
    "procedure_shape",
    "export_snapshot",
    "artifact_provenance",
    "entity_mention",
    "verification_artifact",
    "erasure_marker",
    "erased_turn",
    "cost_event",
)

# Least-privilege grant matrix; mirrors the @grants section of rls.sql.
# TRUNCATE, REFERENCES, and TRIGGER bypass or sidestep RLS and are always refused.
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
_APPEND = frozenset({"SELECT", "INSERT"})
_MUTABLE = frozenset({"SELECT", "INSERT", "UPDATE"})
_FULL = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})
TABLE_GRANTS: dict[str, frozenset[str]] = {
    "app_user": _APPEND,
    "session": _APPEND,
    "turn": _APPEND,
    "memory_evidence": _APPEND,
    "audit_event": _APPEND,
    "deletion_request": _APPEND,
    "memory_embedding": _MUTABLE,
    "memory_conflict": _MUTABLE,
    "scope_grant": _MUTABLE,
    "memory_version": _FULL,
    "memory_derivation": _FULL,
    "job": _FULL,
    "predicate_schema": frozenset({"SELECT"}),
    "association": _FULL,
    "entity": _MUTABLE,
    "abstraction_stats": _MUTABLE,
    "verification": _APPEND,
    "negative_constraint": _MUTABLE,
    "api_idempotency": _APPEND,
    "entity_link": _APPEND,
    "outcome_stats": _MUTABLE,
    "procedure_shape": _APPEND,
    "export_snapshot": _APPEND,
    "method": _APPEND,
    "artifact_provenance": _APPEND,
    "entity_mention": _APPEND,
    "verification_artifact": _APPEND,
    "erasure_marker": _APPEND,
    "erased_turn": _APPEND,
    "restore_reconciliation": _APPEND,
    "cost_event": frozenset({"SELECT", "INSERT", "DELETE"}),
    "queue_metrics_aggregate": frozenset({"SELECT"}),
    "erasure_journal_status": frozenset({"SELECT"}),
    "maintenance_status": frozenset({"SELECT"}),
}


class RlsProvisioningError(InvalidParameterValue):
    """Static provisioning error (SQLSTATE 22023) without credentials or content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _sections() -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in RLS_SQL.read_text(encoding="utf-8").splitlines():
        marker = re.match(r"^-- @([a-z-]+)\s*$", line)
        if marker:
            name = marker.group(1)
            current = name
            sections[name] = []
        elif current is not None:
            sections[current].append(line)
    return {name: "\n".join(lines).strip() for name, lines in sections.items()}


def _validated(schema_name: str, role_name: str) -> tuple[str, str]:
    if not isinstance(schema_name, str) or len(schema_name) > 63 or SCHEMA_PATTERN.fullmatch(schema_name) is None:
        raise RlsProvisioningError("isolated_engine_schema_identifier_required")
    if not isinstance(role_name, str) or ROLE_PATTERN.fullmatch(role_name) is None:
        raise RlsProvisioningError("valid_runtime_role_required")
    return schema_name, role_name


def _render_section(section: str, schema_name: str, role_name: str) -> sql.Composed:
    """Quote identifiers and let PostgreSQL parse the SQL, including dollar-quoted bodies."""
    pieces: list[sql.Composable] = []
    for part in re.split(r"(\{\{role\}\}|\{\{schema\}\})", _sections()[section]):
        if part == "{{role}}":
            pieces.append(sql.Identifier(role_name))
        elif part == "{{schema}}":
            pieces.append(sql.Identifier(schema_name))
        else:
            pieces.append(sql.SQL(cast(LiteralString, part)))
    return sql.Composed(pieces)


async def verify_forced_rls(connection: AsyncConnection, schema_name: str) -> None:
    """Assert ENABLE and FORCE ROW LEVEL SECURITY on every user-scoped table, or raise."""
    _validated(schema_name, "placeholder")
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            "SELECT count(*) FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n "
            "ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind = 'r' AND c.relname = ANY(%s)",
            (schema_name, list(USER_TABLES)),
        )
        row = await cursor.fetchone()
        present = int(row[0]) if row else 0
        await cursor.execute(
            cast(LiteralString, _sections()["verify-rls"]), {"schema": schema_name, "tables": list(USER_TABLES)}
        )
        offenders = [r[0] for r in await cursor.fetchall()]
    if present != len(USER_TABLES):
        raise RlsProvisioningError("user_tables_missing")
    if offenders:
        raise RlsProvisioningError("row_level_security_not_forced")


async def verify_runtime_role(connection: AsyncConnection, role_name: str) -> None:
    """Assert the role exists and holds none of the privileges that bypass or escalate past RLS."""
    _validated("cme_placeholder", role_name)
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(cast(LiteralString, _sections()["verify-role"]), {"role": role_name})
        row = await cursor.fetchone()
    if row is None:
        raise RlsProvisioningError("runtime_role_missing")
    if any(bool(flag) for flag in row):
        raise RlsProvisioningError("runtime_role_has_dangerous_attribute")


def expected_grants(relation: str) -> frozenset[str]:
    """Return the exact privilege set the runtime role must hold on ``relation``."""
    return TABLE_GRANTS.get(relation, frozenset())


async def privilege_violations(connection: AsyncConnection, schema_name: str, role_name: str) -> list[str]:
    """Return every deviation from the least-privilege contract, as static codes.

    Checked through the catalog (``has_*_privilege``), so grants via ``PUBLIC`` or role
    membership count exactly as a direct grant would. An empty list is the pass condition.
    """
    schema_name, role_name = _validated(schema_name, role_name)
    violations: list[str] = []
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            "SELECT c.relname, p.privilege, pg_catalog.has_table_privilege(%(role)s, c.oid, p.privilege) "
            "FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "CROSS JOIN unnest(%(privileges)s::text[]) AS p(privilege) "
            "WHERE n.nspname = %(schema)s AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f') "
            "ORDER BY c.relname, p.privilege",
            {"role": role_name, "schema": schema_name, "privileges": list(TABLE_PRIVILEGES)},
        )
        for relation, privilege, held in await cursor.fetchall():
            wanted = privilege in expected_grants(relation)
            if held and not wanted:
                violations.append(f"extra_{privilege.lower()}_on_{relation}")
            elif wanted and not held:
                violations.append(f"missing_{privilege.lower()}_on_{relation}")
        await cursor.execute(
            "SELECT pg_catalog.has_schema_privilege(%(role)s, %(schema)s, 'CREATE'), "
            "pg_catalog.has_schema_privilege(%(role)s, %(schema)s, 'USAGE'), "
            "pg_catalog.has_schema_privilege(%(role)s, 'public', 'CREATE'), "
            "pg_catalog.has_database_privilege(%(role)s, pg_catalog.current_database(), 'CREATE'), "
            "EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members AS m "
            "        JOIN pg_catalog.pg_roles AS r ON r.oid = m.member WHERE r.rolname = %(role)s)",
            {"role": role_name, "schema": schema_name},
        )
        row = await cursor.fetchone()
    if row is None:
        return [*violations, "privilege_catalog_unreadable"]
    schema_create, schema_usage, public_create, database_create, has_memberships = row
    if schema_create:
        violations.append("extra_create_on_engine_schema")
    if not schema_usage:
        violations.append("missing_usage_on_engine_schema")
    if public_create:
        violations.append("extra_create_on_public_schema")
    if database_create:
        violations.append("extra_create_on_database")
    if has_memberships:
        violations.append("runtime_role_inherits_other_roles")
    return violations


async def verify_privileges(connection: AsyncConnection, schema_name: str, role_name: str) -> None:
    """Raise unless the role holds exactly the least-privilege grant set."""
    if await privilege_violations(connection, schema_name, role_name):
        raise RlsProvisioningError("runtime_role_privileges_not_least")


async def provision_runtime_role(
    connection: AsyncConnection,
    schema_name: str,
    role_name: str,
    *,
    login_role: str | None = None,
) -> None:
    """Create or verify the restricted role and reapply its grants atomically.

    ``login_role`` (optional) is granted membership so a login role can ``SET ROLE`` to it; the runtime
    role itself never has ``LOGIN``. Raises ``RlsProvisioningError`` if forced RLS or the role's
    attributes are not as required. Runs on the caller's connection; the caller owns commit semantics.
    """
    schema_name, role_name = _validated(schema_name, role_name)
    if login_role is not None and ROLE_PATTERN.fullmatch(login_role) is None:
        raise RlsProvisioningError("valid_login_role_required")
    async with connection.transaction():
        # A schema owner can refresh an existing role's grants without cluster-wide CREATEROLE.
        existing = await connection.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (role_name,))
        if await existing.fetchone() is None:
            await connection.execute(_render_section("create-role", schema_name, role_name), prepare=False)
        await verify_runtime_role(connection, role_name)
        await verify_forced_rls(connection, schema_name)
        await connection.execute(_render_section("grants", schema_name, role_name), prepare=False)
        await verify_privileges(connection, schema_name, role_name)
        if login_role is not None:
            await connection.execute(
                sql.SQL("GRANT {} TO {}").format(sql.Identifier(role_name), sql.Identifier(login_role))
            )


__all__ = [
    "TABLE_GRANTS",
    "USER_TABLES",
    "RlsProvisioningError",
    "expected_grants",
    "privilege_violations",
    "provision_runtime_role",
    "verify_forced_rls",
    "verify_privileges",
    "verify_runtime_role",
]
