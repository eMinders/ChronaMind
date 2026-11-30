"""C-012 real null-suite unit coverage without replacing the database integration path."""

from types import SimpleNamespace

import pytest

from evaluation.suites.null_suite import generate_null_scenarios, run_real_null_suite


def test_null_streams_are_seeded_and_have_no_repeated_payload() -> None:
    first = generate_null_scenarios(seed=7, count=2, episodes=8)
    second = generate_null_scenarios(seed=7, count=2, episodes=8)
    assert first == second
    assert len({content for scenario in first for content in scenario.contents}) == 16
    assert first[0].scenario_id != first[1].scenario_id


class FakeEngine:
    def __init__(self) -> None:
        self.operations: list[str] = []
        self.next_id = 0

    async def call(self, ctx: object, operation: str, arguments: dict[str, object]) -> object:
        self.operations.append(operation)
        if operation == "register_method":
            return "method-c012"
        if operation == "ingest_episode":
            self.next_id += 1
            return SimpleNamespace(id=f"episode-{self.next_id}")
        if operation == "infer":
            self.next_id += 1
            return SimpleNamespace(id=f"abstraction-{self.next_id}")
        if operation == "verify":
            return SimpleNamespace(effect="verified")
        raise RuntimeError("foreign_read_refused")


@pytest.mark.asyncio
async def test_real_runner_uses_public_infer_verify_and_records_tenant_control() -> None:
    engine = FakeEngine()

    def caller(principal: str, tier: str) -> tuple[str, str]:
        return principal, tier

    report = await run_real_null_suite(
        engine,
        caller=caller,
        scenarios=generate_null_scenarios(seed=11, count=100, episodes=8),
        seed=11,
        model_identifiers=("fixture-model",),
    )
    assert report.scenario_total == 100
    assert report.false_admissions == 100
    assert report.infer_admissions == 100
    assert report.verify_admissions == 100
    assert report.negative_controls == 100
    assert report.cp_upper is not None
    assert report.cp_upper > 0.0
    assert set(engine.operations) >= {"register_method", "ingest_episode", "infer", "verify", "get"}
