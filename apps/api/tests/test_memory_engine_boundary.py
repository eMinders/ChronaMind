"""The memory-engine boundary: the app talks to ChronaMind over ``/v1/call`` (``V2-D93``, ``V2-D140``).

The app and the engine run on different interpreters on purpose, so the boundary is a wire contract rather than an
import. These tests hold both halves of that contract:

* the client sends the engine's own public operations (``query``, ``ingest_turn``, ``ingest_episode``), in the
  delegating envelope ``{operation, principal, arguments}``, with the arguments the engine accepts;
* dialogue turns (``user``/``assistant``) go through ``ingest_turn`` with deterministic epoch-scoped session refs and
  idempotency keys so whole-history resends replay idempotently while post-clear repeats start a new epoch;
* non-dialogue roles (``system``/``tool``) go through ``ingest_episode`` with external references;
* the rendering keeps the four channels' *epistemic labels*, and renders a recorded turn (an ``episode``) as earlier
  conversation rather than as a known fact;
* nothing is cached: a second search reflects the engine's current answer (``V2-D116``);
* nothing on the agent's path imports ``mem0ai`` or the retired hardcoded 3-slot classifier ``memory_slots``;
* the content hash this module computes is the engine's canonical form, so a replay on the other side matches.

These run without a server. The same contract against a real engine host, worker, and database is
``tests/integration/test_app_engine_boundary.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import unicodedata
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.config import settings
from app.services.memory_engine import MemoryEngineClient, _render, _turn_id, canonical_hash

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the async tests on asyncio: the app's own event loop, not trio's."""
    return "asyncio"


def transport(handler: Any) -> httpx.MockTransport:
    """A mock transport that records every request and answers with ``handler(request)``."""
    return httpx.MockTransport(handler)


class Recorder:
    """Records ``(path, body)`` pairs and answers from a scripted table, wrapped as the host wraps it (``result``)."""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        """Record every request; answer ``{"result": responses[operation]}``."""
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self._responses = responses or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request, recording it first."""
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.url.path, body))
        if request.url.path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        operation = body.get("operation") if isinstance(body, dict) else None
        return httpx.Response(200, json={"result": self._responses.get(str(operation), {})})

    def operations(self) -> list[str]:
        """The operation names the client sent, in order."""
        return [body.get("operation", path) for path, body in self.requests]


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MEMORY_ENGINE_URL", "http://engine.test", raising=False)
    monkeypatch.setattr(settings, "MEMORY_ENGINE_TOKEN", "token", raising=False)


@pytest.fixture
def unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MEMORY_ENGINE_URL", "", raising=False)


# ------------------------------------------------------------------------------------------- the agent's three calls


async def test_search_sends_the_engines_own_query_operation(configured: None) -> None:
    recorder = Recorder({"query": {"facts": [{"kind": "claim", "content": "Alice lives in Berlin"}]}})
    client = MemoryEngineClient(transport=transport(recorder))
    rendered = await client.search("alice", "where do I live")

    assert rendered == "Known facts:\n* Alice lives in Berlin"
    path, body = recorder.requests[-1]
    assert path == "/v1/call"
    assert body["operation"] == "query"
    # the delegating envelope: the end user is named, and the tier is never sent (it comes from the token)
    assert body["principal"] == "alice"
    assert "tier" not in body
    assert body["arguments"]["request"]["text"] == "where do I live"
    assert body["arguments"]["request"]["scope"] == "/u/alice/"


async def test_a_hypothesis_is_labelled_and_a_conflict_is_shown_as_unresolved(configured: None) -> None:
    """The property a flat "memories" list cannot express, and why the rendering matters."""
    recorder = Recorder(
        {
            "query": {
                "facts": [{"kind": "claim", "content": "Alice lives in Berlin"}],
                "hypotheses": [{"content": "Alice prefers morning meetings"}],
                "conflicts": [{"content": "The CRM says Munich"}],
            }
        }
    )
    client = MemoryEngineClient(transport=transport(recorder))
    rendered = await client.search("alice", "what do I know about Alice")

    assert "Known facts:\n* Alice lives in Berlin" in rendered
    assert "Hypotheses (inferred, not confirmed):\n* Alice prefers morning meetings" in rendered
    assert "Open contradictions (unresolved):\n* The CRM says Munich" in rendered


async def test_an_anonymous_session_gets_no_long_term_memory_and_no_request(configured: None) -> None:
    """A shared partition would leak one caller's facts into another's prompt."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    assert await client.search(None, "anything") == ""
    assert recorder.requests == []


async def test_add_ingests_dialogue_turns_via_ingest_turn_and_never_asserts_client_side(configured: None) -> None:
    """``V2-D140``: dialogue turns go through ``ingest_turn``; open-slot extraction lives in the engine worker."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    await client.add(
        "alice",
        [
            {"role": "user", "content": "I moved to Berlin last spring"},
            {"role": "assistant", "content": "Noted"},
        ],
        session_id="chat-1",
    )

    assert recorder.operations() == ["ingest_turn", "ingest_turn"]
    assert {body["principal"] for _, body in recorder.requests} == {"alice"}
    assert all("tier" not in body for _, body in recorder.requests)
    first = recorder.requests[0][1]["arguments"]
    second = recorder.requests[1][1]["arguments"]
    assert first["scope"] == "/u/alice/"
    assert first["session_ref"] == "chat-1:epoch:0"
    assert (first["sequence_no"], first["role"], first["content"]) == (0, "user", "I moved to Berlin last spring")
    assert second["session_ref"] == "chat-1:epoch:0"
    assert (second["sequence_no"], second["role"], second["content"]) == (1, "assistant", "Noted")
    assert first["idempotency_key"] != second["idempotency_key"]
    assert first["legacy_episode_key"] == f"episode:{first['idempotency_key'].removeprefix('turn:')}"


async def test_non_dialogue_roles_use_ingest_episode_with_appropriate_role(configured: None) -> None:
    """System and tool messages are preserved as episodes without entering dialogue turn ingestion."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    history = [{"role": role, "content": role + " text"} for role in ("user", "system", "tool", "assistant")]
    await client.add("alice", history, session_id="s1")

    assert recorder.operations() == ["ingest_turn", "ingest_episode", "ingest_episode", "ingest_turn"]
    episodes = [body["arguments"]["source"] for _, body in recorder.requests if body["operation"] == "ingest_episode"]
    assert [source.get("role") for source in episodes] == ["system", None]
    assert all(source["type"] == "external" for source in episodes)


async def test_whole_history_resends_reuse_idempotency_keys_and_history_epoch_separates_clears(
    configured: None,
) -> None:
    """Resends produce identical idempotency keys; advancing ``history_epoch`` creates a fresh session ref and key."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    messages = [{"role": "user", "content": "I live in Berlin"}, {"role": "assistant", "content": "Noted"}]
    await client.add("alice", messages, session_id="s-1", history_epoch=0)
    await client.add("alice", messages, session_id="s-1", history_epoch=0)
    await client.add("alice", messages, session_id="s-1", history_epoch=1)

    keys = [body["arguments"]["idempotency_key"] for _, body in recorder.requests]
    refs = [body["arguments"]["session_ref"] for _, body in recorder.requests]
    assert keys[0:2] == keys[2:4]
    assert keys[4:6] != keys[0:2]
    assert refs[0:4] == ["s-1:epoch:0"] * 4
    assert refs[4:6] == ["s-1:epoch:1"] * 2


async def test_concurrent_turns_for_one_session_are_serialized(configured: None) -> None:
    """Concurrent background ``add`` tasks for the same session execute sequentially and clean up their lock."""
    order: list[str] = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            content = body["arguments"]["content"]
            order.append(f"start:{content}")
            if content == "first":
                first_started.set()
                await release_first.wait()
            order.append(f"end:{content}")
            return httpx.Response(200, json={"result": {"id": "v_1", "effect": "observed"}})

    client = MemoryEngineClient(transport=SlowTransport())
    t1 = asyncio.create_task(client.add("alice", [{"role": "user", "content": "first"}], session_id="s-1"))
    await asyncio.wait_for(first_started.wait(), timeout=5)
    t2 = asyncio.create_task(client.add("alice", [{"role": "user", "content": "second"}], session_id="s-1"))
    await asyncio.sleep(0)
    assert order == ["start:first"]
    release_first.set()
    await asyncio.gather(t1, t2)
    await client.aclose()

    assert order == ["start:first", "end:first", "start:second", "end:second"]
    assert client._turn_locks == {}


# ------------------------------------------------------------------------------------------------------ no cache


async def test_a_second_search_reflects_the_engines_current_answer_and_never_a_cached_render(configured: None) -> None:
    """``V2-D116``: a rendered context is plaintext memory, so a client-side copy would outlive a deletion."""
    answers = [
        {"facts": [{"kind": "claim", "content": "I live in Berlin"}]},
        {"facts": []},
    ]
    calls: list[str] = []

    def engine(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["operation"])
        return httpx.Response(200, json={"result": answers[len(calls) - 1]})

    client = MemoryEngineClient(transport=transport(engine))
    assert await client.search("alice", "where do I live") == "Known facts:\n* I live in Berlin"
    assert await client.search("alice", "where do I live") == ""
    assert calls == ["query", "query"]


def test_the_client_module_has_no_cache_dependency() -> None:
    """The regression guard for ``V2-D116``: the content cache cannot come back through an import."""
    import app.services.memory_engine as module

    assert not hasattr(module, "cache_service")
    assert not hasattr(module, "cache_key")


# ------------------------------------------------------------------------------------------------ failure behaviour


async def test_an_engine_refusal_degrades_to_no_memory_and_never_raises(configured: None) -> None:
    """The host's error envelope (``{"error": {"code", "detail"}}`` with a 4xx) is a failure, not an empty answer."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": "validation_error", "detail": "principal_required"}})

    client = MemoryEngineClient(transport=transport(refuse))
    assert await client.search("alice", "where do I live") == ""
    assert await client.add("alice", [{"role": "user", "content": "I live in Berlin"}]) is None


async def test_a_response_without_the_result_envelope_renders_nothing(configured: None) -> None:
    """The host wraps every answer in ``result``; top-level channels are not the contract and are not read."""

    def unwrapped(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"facts": [{"kind": "claim", "content": "I live in Berlin"}]})

    client = MemoryEngineClient(transport=transport(unwrapped))
    assert await client.search("alice", "where do I live") == ""


async def test_an_unreachable_engine_degrades_to_no_memory_and_never_raises(configured: None) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = MemoryEngineClient(transport=transport(fail))
    assert await client.search("alice", "where do I live") == ""
    assert await client.add("alice", [{"role": "user", "content": "x"}]) is None


async def test_an_unconfigured_deployment_has_no_memory_and_makes_no_request(unconfigured: None) -> None:
    """No silent fallback to mem0: 'not configured' means no long-term memory, not a weaker one."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    assert client.backend == "none"
    assert await client.search("alice", "q") == ""
    await client.add("alice", [{"role": "user", "content": "x"}])
    assert recorder.requests == []


async def test_a_pre_warm_failure_is_logged_and_swallowed(configured: None) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = MemoryEngineClient(transport=transport(fail))
    assert await client.initialize() is None


# ---------------------------------------------------------------------------------------------- the shared contract


def test_the_content_hash_matches_the_engines_canonical_form() -> None:
    r"""``grounding.sources.canonical_hash``: NFC, ``\\r\\n``/``\\r`` -> ``\\n``, UTF-8, SHA-256."""
    for text in ("plain", "line\r\nbreak", "carriage\rreturn", "e\u0301 composed"):
        expected = hashlib.sha256(
            unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
        ).hexdigest()
        assert canonical_hash(text) == expected
    assert canonical_hash("a\r\nb") == canonical_hash("a\nb")


def test_rendering_omits_an_empty_channel_and_never_invents_one() -> None:
    assert _render({}) == ""
    assert _render({"facts": [], "hypotheses": []}) == ""
    assert _render({"facts": [{"content": "  "}]}) == ""


def test_a_message_repeated_after_the_history_is_cleared_is_a_new_turn() -> None:
    """`DELETE /messages` restarts the positions, so position alone would replay the pre-clear turn."""
    before = _turn_id("session-1", 0, "user", "I live in Berlin", 0)
    resent = _turn_id("session-1", 0, "user", "I live in Berlin", 0)
    after_clear = _turn_id("session-1", 0, "user", "I live in Berlin", 1)
    assert resent == before, "a resend of the same history replays instead of duplicating"
    assert after_clear != before, "the same words after a clear are a new turn"


def test_no_module_on_the_agents_path_imports_mem0_engine_or_retired_slot_classifier() -> None:
    """Boundary guards (``V2-D93``, ``V2-D140``): no mem0, no direct engine import, no retired ``memory_slots``."""
    root = Path(__file__).resolve().parents[1]
    offenders: list[tuple[str, str]] = []
    for path in (root / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("from mem0", "import mem0", "custom_memory_engine", "memory_slots"):
            if forbidden in text:
                offenders.append((path.name, forbidden))
    assert offenders == [], offenders
    assert not (root / "app/services/memory.py").exists()
    assert not (root / "app/services/memory_slots.py").exists()
    for path in (root / "app/core/langgraph/graph.py", root / "app/main.py"):
        assert "services.memory " not in path.read_text(encoding="utf-8"), path


def test_an_episode_is_earlier_conversation_never_a_known_fact() -> None:
    """The engine returns recorded turns in ``facts`` (``kind == "episode"``); only claims are "Known facts"."""
    rendered = _render(
        {
            "facts": [
                {"kind": "episode", "content": "I live in Berlin"},
                {"kind": "episode", "content": "You live in Madrid now"},
                {"kind": "claim", "content": "I moved to Paris"},
            ]
        }
    )
    assert rendered == (
        "Known facts:\n* I moved to Paris\n"
        "Earlier conversation (verbatim; may be outdated; not confirmed facts):\n"
        "* I live in Berlin\n* You live in Madrid now"
    )


def test_an_episode_whose_text_is_already_rendered_is_dropped() -> None:
    """A claim is grounded in the turn that said it, so both carry one text: the claim is rendered, the turn is not."""
    rendered = _render(
        {
            "facts": [
                {"kind": "episode", "content": "I moved to Paris"},
                {"kind": "claim", "content": "I moved to Paris"},
                {"kind": "episode", "content": " I moved to Paris "},
            ],
            "conflicts": [{"content": "The CRM says Munich"}],
        }
    )
    assert rendered == "Known facts:\n* I moved to Paris\nOpen contradictions (unresolved):\n* The CRM says Munich"


def test_only_episodes_render_no_known_facts_heading() -> None:
    rendered = _render({"facts": [{"kind": "episode", "content": "hello"}, {"kind": "episode", "content": "hello"}]})
    assert rendered == "Earlier conversation (verbatim; may be outdated; not confirmed facts):\n* hello"
    assert "Known facts" not in rendered
