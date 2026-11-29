"""C-012 restricted-role integration coverage for the real null suite."""

from __future__ import annotations

from typing import cast

import pytest

from evaluation.suites.null_suite import PublicEngine, generate_null_scenarios, run_real_null_suite
from tests.integration.test_api_wiring_lifecycle_db import world
from tests.integration.test_api_wiring_structure import caller, database, rows  # noqa: F401

pytestmark = pytest.mark.integration


async def test_real_null_suite_uses_engine_call_and_keeps_tenant_audit_content_free(database) -> None:  # noqa: F811
    async with world(database) as (conn, engine, _schema):
        generated = generate_null_scenarios(seed=19, count=1, episodes=8)[0].model_copy(
            update={"principal": "alice", "scope": "/u/alice/p/null/"}
        )

        def restricted_caller(principal: str, tier: str) -> object:
            if principal.startswith("c012-foreign-"):
                return caller("bob", "B")
            if tier == "C-admin":
                return caller("alice", "C", admin=True)
            return caller("alice", "B")

        report = await run_real_null_suite(
            cast(PublicEngine, engine),
            caller=restricted_caller,
            scenarios=(generated,),
            seed=19,
            model_identifiers=("test-wired-engine",),
        )
        assert report.scenario_total == 1
        assert report.negative_controls == 1
        assert report.split == "dev"
        assert report.commit_sha

        audit_rows = await rows(
            conn,
            "SELECT details::text FROM audit_event WHERE user_id = 'alice' AND event_type IN "
            "('soundness_assessed', 'verification_recorded')",
        )
        assert all("content" not in str(details) and "evidence_span" not in str(details) for (details,) in audit_rows)
