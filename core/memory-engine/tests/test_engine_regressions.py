"""Unit regressions for HostService keys, batched adjudication, entity context, slots, and worker config."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from custom_memory_engine.api.entry import Credential
from custom_memory_engine.host.credentials import HostCredentials
from custom_memory_engine.host.service import HostService, HostSettings
from custom_memory_engine.integrations.openai_compatible import (
    ChatClient,
    OpenAiCompatibleAdjudicator,
    OpenAiCompatibleEntityAdjudicator,
)
from custom_memory_engine.schema.migrate import MigrationConfig
from custom_memory_engine.scope.provenance import ProvenanceKey, opaque_handle
from custom_memory_engine.semantic.conflict import Neighbour
from custom_memory_engine.semantic.contracts import ExtractedClaim
from custom_memory_engine.semantic.entities import NEW_ENTITY
from custom_memory_engine.semantic.slots import normalize_slot
from custom_memory_engine.worker.loop import settings_from_environment as worker_settings_from_env
from custom_memory_engine.worker.maintenance import settings_from_environment as maintenance_settings_from_env


def test_host_service_wraps_provenance_key_bytes_for_opaque_handles() -> None:
    """HostSettings.provenance_key (bytes) must be wrapped in ProvenanceKey for Runtime."""
    settings = HostSettings(
        dsn="postgresql://user:pass@localhost:5432/db",
        role="cme_runtime",
        provenance_key=b"a" * 32,
        deletion_key=b"b" * 32,
    )
    service = HostService(settings, HostCredentials({"t" * 24: Credential(principal="alice", tier="B")}))
    runtime = service._runtime(AsyncMock())
    assert isinstance(runtime.provenance_key, ProvenanceKey)
    handle = opaque_handle(runtime.provenance_key, "alice", "src-1")
    assert handle.startswith("opq_")


def test_normalize_slot_splits_camel_case_boundaries() -> None:
    assert normalize_slot("preferredEditor") == "preferred_editor"
    assert normalize_slot("preferred_editor") == "preferred_editor"
    assert normalize_slot("HTMLParserMode") == "html_parser_mode"


async def test_adjudicator_batches_all_neighbours_into_one_call_with_timestamps_and_slots() -> None:
    calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        payload = json.loads(body["messages"][1]["content"])
        assert payload["occurred_at"] == "2026-06-01T10:00:00+00:00"
        assert len(payload["candidates"]) == 2
        assert payload["candidates"][0]["slot"] == "residence"
        assert payload["candidates"][0]["valid_from"] == "2025-01-01T00:00:00+00:00"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "relations": [
                                        {"n": 1, "relation": "update"},
                                        {"n": 2, "relation": "unrelated"},
                                    ]
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = ChatClient(base_url="http://fixture", api_key="k", model="m", transport=httpx.MockTransport(handler))
    try:
        adjudicator = OpenAiCompatibleAdjudicator(client)
        claim = ExtractedClaim(
            content="User lives in Tokyo", verbatim_quote="live in Tokyo", semantic_slot="home_city"
        )
        neighbours = (
            Neighbour(
                "v1",
                "User lives in Berlin",
                0.82,
                0,
                semantic_slot="residence",
                event_start=datetime(2025, 1, 1, tzinfo=UTC),
                recorded_at=datetime(2025, 1, 2, tzinfo=UTC),
            ),
            Neighbour("v2", "User likes tea", 0.79, 0, semantic_slot="drink"),
        )
        results = await adjudicator.adjudicate(
            claim,
            [("v1", "User lives in Berlin"), ("v2", "User likes tea")],
            neighbours=neighbours,
            occurred_at=datetime(2026, 6, 1, 10, tzinfo=UTC),
        )
        assert len(calls) == 1
        assert [(r.existing_id, r.relation) for r in results] == [("v1", "update"), ("v2", "unrelated")]
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("response_json", "expected"),
    [
        ({"match": 1}, "ent_1"),
        ({"match": None, "distinct": True}, NEW_ENTITY),
        ({"match": None, "distinct": False}, None),
        ({"match": None}, None),
    ],
)
async def test_entity_adjudicator_passes_context_and_distinguishes_new_entities(
    response_json: dict[str, object], expected: str | None
) -> None:
    seen_payload: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_payload.append(json.loads(body["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response_json)}}]})

    client = ChatClient(base_url="http://fixture", api_key="k", model="m", transport=httpx.MockTransport(handler))
    try:
        adjudicator = OpenAiCompatibleEntityAdjudicator(client)
        result = await adjudicator.choose(
            "Munich office",
            [("ent_1", "Berlin office")],
            context="The user transferred to the Munich office.",
        )
        assert result == expected
        assert seen_payload[0]["context"] == "The user transferred to the Munich office."
    finally:
        await client.aclose()


def test_worker_maintenance_and_healthcheck_reject_wildcard_tenant_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import sys
    from pathlib import Path

    env = {
        "CME_RUNTIME_ROLE": "cme_runtime",
        "CME_WORKER_USERS": "*",
        "CME_LLM_BASE_URL": "http://localhost:9999/v1",
        "CME_LLM_API_KEY": "fixture-key",
        "CME_EXTRACTOR_MODEL": "test-model",
    }
    with pytest.raises(ValueError, match="cme_worker_users_wildcard_unsupported"):
        worker_settings_from_env(env)
    with pytest.raises(ValueError, match="cme_worker_users_wildcard_unsupported"):
        maintenance_settings_from_env(env)

    engine_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("CME_DATABASE_URL", "postgresql://u:p@localhost:5433/db")
    monkeypatch.setenv("CME_WORKER_USERS", "*")
    result = subprocess.run(
        [sys.executable, "scripts/worker_healthcheck.py"],
        cwd=engine_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "wildcard" in result.stderr.lower()


def test_retired_extract_v4_anchored_prompt_raises_migration_diagnostic() -> None:
    env = {
        "CME_RUNTIME_ROLE": "cme_runtime",
        "CME_WORKER_USERS": "alice",
        "CME_LLM_BASE_URL": "http://localhost:9999/v1",
        "CME_LLM_API_KEY": "fixture-key",
        "CME_EXTRACTOR_MODEL": "test-model",
        "CME_EXTRACTOR_PROMPT_VERSION": "extract-v4-anchored",
    }
    with pytest.raises(ValueError, match="retired_extraction_prompt_version"):
        worker_settings_from_env(env)


def test_migration_config_prefers_cme_database_url_with_rl_fallback() -> None:
    primary = MigrationConfig.from_environment(
        {
            "CME_DATABASE_URL": "postgresql://u:p@localhost:5433/cme_primary",
            "RL_DATABASE_URL": "postgresql://u:p@localhost:5433/rl_legacy",
        }
    )
    assert primary.database_url.get_secret_value().endswith("/cme_primary")
    fallback = MigrationConfig.from_environment({"RL_DATABASE_URL": "postgresql://u:p@localhost:5433/rl_legacy"})
    assert fallback.database_url.get_secret_value().endswith("/rl_legacy")
