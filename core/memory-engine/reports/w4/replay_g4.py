"""Replay the W4 development evidence against the disposable engine integration database."""

import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from custom_memory_engine.api.entry import CallerContext, Engine, EntryError
from custom_memory_engine.api.runtime import Rejected
from evaluation.suites.null_suite import generate_null_scenarios, run_real_null_suite
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_lifecycle_db import world
from tests.integration.test_api_wiring_structure import T0, caller


class ObservedEngine:
    """Count public results and static refusal codes while forwarding every call unchanged."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.outcomes: Counter[str] = Counter()

    async def call(self, ctx: object, operation: str, arguments: dict[str, object]) -> object:
        assert isinstance(ctx, CallerContext)
        try:
            result = await self.engine.call(ctx, operation, arguments)
        except EntryError as error:
            self.outcomes[f"{operation}/{error.code}/{error.detail}"] += 1
            raise
        outcome = result.reason_code if isinstance(result, Rejected) else type(result).__name__
        self.outcomes[f"{operation}/{outcome}"] += 1
        return result


def credential(principal: str, tier: str) -> CallerContext:
    if principal.startswith("c012-foreign-"):
        return caller("bob", "B")
    return caller(principal, "C", admin=True) if tier == "C-admin" else caller(principal, "B")


async def collect() -> dict[str, object]:
    scenarios = generate_null_scenarios(count=100)
    async with engine_database() as database, world(database) as (conn, engine, _):
        for scenario in scenarios:
            await conn.execute(
                "INSERT INTO app_user VALUES (%s, %s, %s)", (scenario.principal, "ext-" + scenario.principal, T0)
            )
        observed = ObservedEngine(engine)
        report = await run_real_null_suite(
            observed,
            caller=credential,
            scenarios=scenarios,
            model_identifiers=("wire_engine/embedder=None/judge=None",),
        )
        assessments = await conn.execute(
            "SELECT details->>'confidence_lower', details->>'tau_confidence', details->>'admissible_by_bound', "
            "count(*) FROM audit_event WHERE event_type = 'soundness_assessed' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        )
        return {
            "null_suite": report.model_dump(mode="json"),
            "operation_outcomes": dict(sorted(observed.outcomes.items())),
            "soundness_assessments": [
                {"confidence_lower": lower, "tau": tau, "admissible_by_bound": allowed, "count": count}
                for lower, tau, allowed, count in await assessments.fetchall()
            ],
        }


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(asyncio.run(collect()), indent=2) + "\n", encoding="utf-8")
