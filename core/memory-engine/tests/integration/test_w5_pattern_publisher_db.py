"""Paired P publication on invented support, controls and counter-worlds in PostgreSQL."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel

from custom_memory_engine.api.runtime import DbTargets
from evaluation.pilot import w5_publisher as command
from evaluation.pilot.tests.test_w5_publisher import config
from evaluation.pilot.w5_pattern_publisher import Followup, PublicPatterns, Scenario, Trial
from evaluation.pilot.w5_public_runtime import METHOD
from evaluation.pilot.w5_user_publisher import Event
from tests.integration.test_api_wiring_lifecycle_db import database, world  # noqa: F401

pytestmark = pytest.mark.integration


def scenario(adverse: bool, unchanged: bool = False) -> Scenario:
    start = datetime(2008, 1, 7, tzinfo=UTC)
    positive = "When the lamp flashes, the fan stops."
    counter = "When the lamp flashes, it is false that the fan stops."
    outside = "When the bell rings, it is false that the fan stops."

    def event(key, week, text):
        return Event(key=key, time=start + timedelta(weeks=week), text=text)

    def follow(week, alternate):
        return Followup(
            held=tuple(
                event(f"h{week}-{i}", week + i, counter if alternate and not unchanged else positive)
                for i in range(160)
            ),
            controls=tuple(
                event(f"c{week}-{i}", week + 160 + i, "When the bell rings, the fan stops." if adverse else outside)
                for i in range(12)
            ),
        )

    return Scenario(
        cluster="adverse" if adverse else "positive",
        discovery=(event("d0", 0, positive), event("d1", 0, positive)),
        support=tuple(event(f"s{i}", 1, positive) for i in range(48)),
        probe=Trial(
            support=tuple(event(f"probe{i}", 360, positive) for i in range(48)),
            observed=follow(361, False),
            alternate=follow(540, True),
        ),
        observed=follow(2, False),
        alternate=follow(180, True),
    )


@pytest.mark.parametrize("mode", ["verified", "biased_controls", "null_predictions", "unchanged_world"])
async def test_signed_grid_shape_real_arms_and_admission_controls(
    database,  # noqa: F811
    tmp_path: Path,
    monkeypatch,
    mode: str,
) -> None:
    adverse = mode == "biased_controls"
    null = mode == "null_predictions"
    unchanged = mode == "unchanged_world"
    case = scenario(adverse, unchanged)
    tokenizer = Tokenizer(WordLevel({"UNK": 0}, unk_token="UNK"))
    cfg = config(tmp_path).model_dump(exclude={"adapter", "methods", "max_provider_calls"})
    completions = "https://provider.invalid/chat"
    embeddings = "https://provider.invalid/embeddings"
    cfg.update(
        endpoints=(completions, embeddings),
        adapter="p-public-v1",
        roster=(case.cluster,),
        method=dict(id=METHOD.id, version=METHOD.version, params_hash=METHOD.params_hash),
        probe_predicate=dict(context="the lamp flashes", outcome="the fan stops"),
        model=dict(
            completion_url=completions,
            embedding_url=embeddings,
            completion_model="chat-r1",
            embedding_model="embed-r1",
            tokenizer_sha256="c" * 64,
            temperature=0,
            seed=12,
            max_output_tokens=64,
            max_input_tokens_per_attempt=128,
            proposal_prompt="primary",
            freeform_prompt="freeform",
            score_prompt="score",
            input_usd_per_million=Decimal(1),
            output_usd_per_million=Decimal(2),
            embedding_usd_per_million=Decimal(1),
            budget=dict(calls=8, input_tokens=1024, output_tokens=512, cost_usd=Decimal(1)),
        ),
    )
    requests = []

    request_number = 0

    def reply(req):
        nonlocal request_number
        request_number += 1
        body = json.loads(req.content)
        model = body["model"]
        if req.url.path == "/embeddings":
            out = dict(
                data=[dict(index=i, embedding=[1.0, 0.0]) for i in range(len(body["input"]))],
                usage=dict(prompt_tokens=4, total_tokens=4),
            )
        else:
            prompt, public = body["messages"]
            data = json.loads(public["content"])
            requests.append((prompt["content"], data))
            assert body["seed"] == 12 and body["temperature"] == 0 and body["max_tokens"] == 64
            answer = (
                dict(state="support", quote=data["passage"])
                if prompt["content"] == "score"
                else dict(predicate=None if null else dict(context="the lamp flashes", outcome="the fan stops"))
            )
            out = dict(
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answer)))],
                usage=dict(prompt_tokens=6, completion_tokens=3, total_tokens=9),
            )
        return httpx.Response(200, json=dict(model=model, **out), headers={"request-id": f"test-{request_number}"})

    client = httpx.AsyncClient
    monkeypatch.setattr(
        command.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(reply), **kwargs)
    )
    async with world(database) as (_, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        cfg.update(
            engine_role=engine.resolver.runtime.role,
            engine_schema=schema,
            max_public_calls_per_arm=1500,
            max_seconds_per_arm=240,
        )
        plan = command.PatternConfig.model_validate(cfg)
        connection = dict(
            conninfo=database[0].database_url.get_secret_value(),
            autocommit=True,
            options="-c role=" + plan.engine_role,
        )
        raw = PublicPatterns(version=1, suite="P", edition=plan.edition, scenarios=(case,)).model_dump_json().encode()
        rows = await asyncio.to_thread(
            lambda: list(
                command.pattern_predictions(
                    raw, plan, connection, "a" * 64, datetime.now(UTC) + timedelta(minutes=5), tokenizer, "invented"
                )
            )
        )
    assert len(rows) == 18
    assert [json.loads(r["id"])[-1] for r in rows] == list(range(9)) * 2
    for offset in (0, 9):
        slots = [r["decision"] for r in rows[offset : offset + 9]]
        if null:
            assert slots[0] is None
        else:
            assert slots[0]["tier"] == ("provisional" if adverse else "verified")
        assert slots[1:4] == [None] * 3 and slots[4:7] == [not unchanged] * 3
        assert slots[7] is (not adverse and not unchanged)
        assert slots[8]["base_rate_null_passed"] is (not adverse)
        assert slots[8]["recovery_or_retirement"] is (not unchanged)
        assert slots[8]["lifetime_passed"] and slots[8]["dependence_passed"]
    assert requests[0][1] == requests[-1][1]
    assert [k for k, _ in requests] == (["primary", "freeform"] if null else ["primary", "score", "score", "freeform"])
    logs = [list(map(json.loads, p.read_text().splitlines())) for p in (tmp_path / ("a" * 64)).glob("*.jsonl")]
    assert sorted(sum(e.get("status") == "settled" for e in log) for log in logs) == [1, 2 if null else 4]
    for log in logs:
        renders = [e for e in log if e["operation"] == "verified_fact_render"]
        assert len(renders) == (0 if adverse else 1 if null else 2)
        assert all(r["passed"] and r["statistically_verified"] for r in renders)
