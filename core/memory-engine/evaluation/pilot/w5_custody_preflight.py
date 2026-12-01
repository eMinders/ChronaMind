"""Measure custody database settings and study-role privileges without accessing study rows."""

import argparse
import json
import os
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

_GROUPS = {"publisher": "w5_publisher", "scorer": "w5_scorer"}
_FUNCTIONS = {
    "publisher": {
        "w5_pilot.claim(text,text,text)",
        "w5_pilot.public_input(uuid)",
        "w5_pilot.append_rows(uuid,integer,jsonb)",
        "w5_pilot.commit_grid(uuid)",
    },
    "scorer": {"w5_pilot.read_scoring_input(text,text,text,text)"},
}
_TABLES = {"access_ledger", "edition", "slot", "attempt", "prediction", "commitment"}
_EXTERNAL = [
    "independent human custody, host identities and credential exclusivity",
    "protected host, IAM, provider and PostgreSQL logs reconciled to an independently retained ledger checkpoint",
    "storage durability, backup isolation and recovery drill preserving claims, commitments and audit history",
    "TLS identity and routing from each study host and the audit transport",
    "approved DDL, code and deployment configuration, including effective settings on study and recorder sessions",
]


def measure(conn: psycopg.Connection, publishers: list[str], scorers: list[str]) -> dict[str, Any]:
    """Inspect a single read-only catalog snapshot. Supply the four independently enrolled logins."""
    if len(publishers) != 2 or len(scorers) != 2 or len(set(publishers + scorers)) != 4:
        raise ValueError("four_distinct_study_logins_required")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("idle_preflight_connection_required")
    failures = []
    roles = []
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cur.execute("SET LOCAL search_path TO pg_catalog")
        server = cur.execute(
            "SELECT current_database() AS database, session_user AS assessor, transaction_timestamp() AS observed_at, "
            "inet_server_addr()::text AS address, inet_server_port() AS port, "
            "current_setting('server_version') AS version, pg_is_in_recovery() AS in_recovery"
        ).fetchone()
        assert server is not None
        if server["in_recovery"] or server["assessor"] in publishers + scorers:
            failures.append("independent_primary_session_required")
        settings = cur.execute(
            "SELECT name, setting, source FROM pg_settings "
            "WHERE name IN ('fsync','full_page_writes','synchronous_commit') ORDER BY name"
        ).fetchall()
        for item in settings:
            allowed = {"on", "remote_apply"} if item["name"] == "synchronous_commit" else {"on"}
            if item["setting"] not in allowed:
                failures.append(item["name"])
        if len(settings) != 3:
            failures.append("missing_durability_settings")
        relations = cur.execute(
            "SELECT relname, relkind, relpersistence FROM pg_class "
            "WHERE relnamespace = 'w5_pilot'::regnamespace AND relkind IN ('r','v','p','m','f') ORDER BY relname"
        ).fetchall()
        if {
            r["relname"] for r in relations if (r["relkind"], r["relpersistence"]) == ("r", "p")
        } != _TABLES or not any(r["relname"] == "scoring_input" and r["relkind"] == "v" for r in relations):
            failures.append("custody_relation_inventory")
        for kind, logins in (("publisher", publishers), ("scorer", scorers)):
            for login in logins:
                role = cur.execute(
                    "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, "
                    "has_schema_privilege(oid, 'w5_pilot', 'USAGE') AS pilot_usage, "
                    "has_schema_privilege(oid, 'w5_pilot', 'CREATE') AS pilot_create, "
                    "has_schema_privilege(oid, 'w5_audit_transport', 'USAGE,CREATE') AS transport_access, "
                    "has_database_privilege(oid,current_database(),'CONNECT') AS database_connect, "
                    "has_database_privilege(oid,current_database(),'CREATE') AS database_create "
                    "FROM pg_roles WHERE rolname = %s",
                    (login,),
                ).fetchone()
                if role is None:
                    roles.append({"login": login, "kind": kind, "present": False})
                    failures.append(f"{login}:missing")
                    continue
                memberships = cur.execute(
                    "SELECT rolname, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                    "FROM pg_roles WHERE rolname <> %s AND pg_has_role(%s,oid,'MEMBER') ORDER BY rolname",
                    (login, login),
                ).fetchall()
                delegable_groups = cur.execute(
                    "SELECT roleid::regrole::text AS granted_role FROM pg_auth_members "
                    "WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s) AND admin_option ORDER BY granted_role",
                    (login,),
                ).fetchall()
                functions = cur.execute(
                    "SELECT oid::regprocedure::text AS signature, "
                    "has_function_privilege(%s,oid,'EXECUTE WITH GRANT OPTION') AS delegable "
                    "FROM pg_proc WHERE pronamespace IN "
                    "('w5_pilot'::regnamespace,'w5_audit_transport'::regnamespace) "
                    "AND has_function_privilege(%s,oid,'EXECUTE') ORDER BY signature",
                    (login, login),
                ).fetchall()
                grants = cur.execute(
                    "SELECT relname, privilege FROM pg_class CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE',"
                    "'DELETE','TRUNCATE','REFERENCES','TRIGGER']) privilege "
                    "WHERE relnamespace='w5_pilot'::regnamespace AND relkind IN ('r','v','p','m','f') "
                    "AND (has_table_privilege(%s,oid,privilege) OR CASE WHEN "
                    "privilege IN ('SELECT','INSERT','UPDATE','REFERENCES') "
                    "THEN has_any_column_privilege(%s,oid,privilege) "
                    "ELSE false END) ORDER BY relname,privilege",
                    (login, login),
                ).fetchall()
                admin_flags = ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls")
                if (
                    not role["rolcanlogin"]
                    or not role["pilot_usage"]
                    or not role["database_connect"]
                    or any(role[k] for k in (*admin_flags, "pilot_create", "transport_access", "database_create"))
                    or [r["rolname"] for r in memberships] != [_GROUPS[kind]]
                    or any(r[k] for r in memberships for k in (*admin_flags, "rolcanlogin"))
                    or {row["signature"] for row in functions} != _FUNCTIONS[kind]
                    or any(row["delegable"] for row in functions)
                    or delegable_groups
                    or grants
                ):
                    failures.append(f"{login}:privilege_boundary")
                roles.append(
                    {
                        "login": login,
                        "kind": kind,
                        "attributes": role,
                        "memberships": memberships,
                        "delegable_groups": delegable_groups,
                        "executable_functions": functions,
                        "relation_privileges": grants,
                    }
                )
    server["observed_at"] = server["observed_at"].isoformat()
    return {
        "version": 1,
        "server": server,
        "settings": settings,
        "relations": relations,
        "roles": roles,
        "database_findings": failures,
        "external_evidence_required": _EXTERNAL,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publisher", nargs=2, required=True, metavar=("P_LOGIN", "U_LOGIN"))
    parser.add_argument("--scorer", nargs=2, required=True, metavar=("P_LOGIN", "U_LOGIN"))
    args = parser.parse_args(argv)
    with psycopg.connect(os.environ["W5_PREFLIGHT_DSN"]) as conn:
        report = measure(conn, args.publisher, args.scorer)
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["database_findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
