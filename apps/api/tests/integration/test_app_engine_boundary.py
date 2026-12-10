"""Ownership: the engine suite owns engine semantics; this module owns the app-to-engine wire contract (`V2-D93`, `V2-D140`).

Every test here drives the app's real ``MemoryEngineClient`` — ``initialize()``, ``add()``, ``search()`` — against
the engine's real HTTP host (``core/memory-engine/scripts/run_host.py``, run by the engine's own interpreter) and real
slow-lane worker (``core/memory-engine/scripts/run_worker.py``, run by the engine's own interpreter) on a real
PostgreSQL schema migrated and provisioned by the engine's own commands. Zero direct Python imports cross the
app-to-engine boundary (`V2-D93`).

What this module proves across the boundary (`V2-D140`):
1. Chat turns written by `MemoryEngineClient.add()` over `POST /v1/call` (`ingest_turn`) persist with `USER`
   (`authority_rank = 0`) / `ASSISTANT` (`authority_rank = 2`) rank and enqueue `semantic_extraction` under RLS.
2. The engine's slow-lane worker (`scripts/run_worker.py --once`) claims those jobs, performs open-slot extraction,
   entity resolution, and conflict adjudication (superseding prior single-valued beliefs and keeping open-slot claims),
   and persists extracted claims with `USER` authority rank (`0`).
3. Authenticated `external` writes carrying `source.role = "user"` also preserve `USER` authority rank (`0`), while
   unattributed `external` and `tool` writes remain `THIRD_PARTY` (`3`).
4. Two end users behind one delegating service token remain completely isolated under RLS.

Runs when ``core/memory-engine/.venv/bin/python`` and ``CME_TEST_DATABASE_URL`` both exist; otherwise it skips with
the reason.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.core.config import settings
from app.services.memory_engine import MemoryEngineClient, canonical_hash

ROOT = Path(__file__).resolve().parents[4]
ENGINE_DIRECTORY = ROOT / "core" / "memory-engine"
ENGINE_PYTHON = ENGINE_DIRECTORY / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DATABASE_URL = os.environ.get("CME_TEST_DATABASE_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(
        not ENGINE_PYTHON.exists(),
        reason="engine interpreter absent: run `uv sync --locked --extra host` in core/memory-engine/",
    ),
    pytest.mark.skipif(not DATABASE_URL, reason="CME_TEST_DATABASE_URL is not set (PostgreSQL with pgvector)"),
]

# The app's service token, configured on the host as a delegating token (V2-D120). Deliberately low-entropy: a test
# value a secret scanner has nothing to flag in.
SERVICE_TOKEN = "test-token-chronamind-app-delegating"  # pragma: allowlist secret
HOST_TOKENS = json.dumps({SERVICE_TOKEN: {"principal": "chronamind-app", "tier": "B", "delegate": True}})
PROVENANCE_KEY = "test-provenance-key-" + "p" * 24  # pragma: allowlist secret
DELETION_RECEIPT_KEY = "test-deletion-receipt-key-" + "d" * 24  # pragma: allowlist secret

KNOWN_FACTS = "Known facts"
EARLIER_CONVERSATION = "Earlier conversation (verbatim; may be outdated; not confirmed facts)"


@pytest.fixture
def anyio_backend() -> str:
    """Run the async tests on asyncio: the app's own event loop."""
    return "asyncio"


@dataclass(frozen=True)
class EngineHost:
    """A running engine host on a throwaway schema."""

    url: str
    schema: str
    role: str


def _engine_environment(**overrides: str) -> dict[str, str]:
    """The inherited environment minus any engine or migration setting, plus ``overrides``."""
    inherited = {name: value for name, value in os.environ.items() if not name.startswith(("CME_", "RL_"))}
    return {**inherited, **overrides}


def _run_engine(arguments: list[str], environment: dict[str, str]) -> None:
    completed = subprocess.run(
        [str(ENGINE_PYTHON), *arguments],
        cwd=ENGINE_DIRECTORY,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(
            f"engine command {arguments[:2]} failed: {completed.stderr.strip()[-2000:] or completed.stdout.strip()[-2000:]}"
        )


#: Windows only: psycopg's async pool refuses the Proactor event loop uvicorn picks there, so the host is started on a
#: selector loop instead. The script, its environment and its configuration are the same; Linux and CI run it directly.
_WINDOWS_HOST_SHIM = """
import asyncio, runpy, sys, uvicorn
def run(app, **options):
    server = uvicorn.Server(uvicorn.Config(app, loop="none", **options))
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
uvicorn.run = run
sys.argv = ["scripts/run_host.py"]
runpy.run_path("scripts/run_host.py", run_name="__main__")
"""


def _host_command() -> list[str]:
    """The engine host's command line: ``scripts/run_host.py`` under the engine's interpreter."""
    if os.name == "nt":
        return [str(ENGINE_PYTHON), "-c", _WINDOWS_HOST_SHIM]
    return [str(ENGINE_PYTHON), "scripts/run_host.py"]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_for_health(url: str, host: subprocess.Popen[bytes], log: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if host.poll() is not None:
            pytest.fail(f"the engine host exited with {host.returncode}: {log.read_text(errors='replace')[-2000:]}")
        try:
            if httpx.get(f"{url}/healthz", timeout=1.0).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    pytest.fail(f"the engine host did not become healthy: {log.read_text(errors='replace')[-2000:]}")


def _drop_schema_and_role(schema: str, role: str) -> None:
    """Remove the throwaway runtime role and schema."""
    with psycopg.connect(DATABASE_URL, autocommit=True) as connection:
        if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is not None:
            connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
        connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture(scope="module")
def engine_host(tmp_path_factory: pytest.TempPathFactory) -> Iterator[EngineHost]:
    """Migrate a throwaway schema, provision its runtime role, start the real host with slow-lane queueing enabled."""
    suffix = uuid4().hex[:12]
    schema, role = f"cme_appe2e_{suffix}", f"cme_appe2e_rt_{suffix}"
    owner = _engine_environment(RL_DATABASE_URL=DATABASE_URL)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    log = tmp_path_factory.mktemp("engine-host") / "host.log"
    host: subprocess.Popen[bytes] | None = None
    try:
        _run_engine(["-m", "custom_memory_engine.schema.migrate", "apply", "--schema", schema], owner)
        _run_engine(["scripts/provision_role.py", "--schema", schema, "--role", role], owner)
        with log.open("wb") as output:
            host = subprocess.Popen(
                _host_command(),
                cwd=ENGINE_DIRECTORY,
                env=_engine_environment(
                    CME_DATABASE_URL=DATABASE_URL,
                    CME_RUNTIME_ROLE=role,
                    CME_SCHEMA=schema,
                    CME_HOST_TOKENS=HOST_TOKENS,
                    CME_PROVENANCE_KEY=PROVENANCE_KEY,
                    CME_DELETION_RECEIPT_KEY=DELETION_RECEIPT_KEY,
                    CME_HOST_HOST="127.0.0.1",
                    CME_HOST_PORT=str(port),
                    CME_ENQUEUE_SLOW_LANE="1",
                ),
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        _wait_for_health(url, host, log)
        yield EngineHost(url=url, schema=schema, role=role)
    finally:
        if host is not None:
            host.terminate()
            try:
                host.wait(timeout=20)
            except subprocess.TimeoutExpired:
                host.kill()
                host.wait(timeout=20)
        _drop_schema_and_role(schema, role)


class ObservedTransport(httpx.AsyncHTTPTransport):
    """A real network transport that also records ``(operation, status)`` for every exchange."""

    def __init__(self) -> None:
        """A default real transport with an empty exchange log."""
        super().__init__()
        self.exchanges: list[tuple[str, int]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send ``request`` over the network and record its operation and status."""
        response = await super().handle_async_request(request)
        operation = json.loads(request.content).get("operation", "?") if request.content else request.url.path
        self.exchanges.append((str(operation), response.status_code))
        return response


@pytest.fixture
def configured(engine_host: EngineHost, monkeypatch: pytest.MonkeyPatch) -> EngineHost:
    """Point the app's settings at the running host, exactly as a deployment's environment would."""
    monkeypatch.setattr(settings, "MEMORY_ENGINE_URL", engine_host.url, raising=False)
    monkeypatch.setattr(settings, "MEMORY_ENGINE_TOKEN", SERVICE_TOKEN, raising=False)
    return engine_host


def end_user() -> str:
    """A fresh end user, spelled as the app spells one (``str(session.user_id)``, a decimal integer)."""
    return str(uuid4().int % 10**15)


def section(rendered: str, label: str) -> list[str]:
    """The ``* `` lines under ``label:`` in a rendered context, or ``[]`` when the label is absent."""
    lines: list[str] = []
    inside = False
    for line in rendered.splitlines():
        if line.endswith(":") and not line.startswith("* "):
            inside = line == f"{label}:"
        elif inside and line.startswith("* "):
            lines.append(line[2:])
    return lines


def assert_all_accepted(transport: ObservedTransport) -> None:
    refused = [(operation, status) for operation, status in transport.exchanges if status != 200]
    assert not refused, f"the engine host refused the app's requests: {refused}"


@dataclass
class StubProvider:
    """In-test OpenAI-compatible HTTP server driving the real engine worker's extractor and adjudicators."""

    base_url: str
    extraction_calls: list[str]
    adjudication_calls: list[dict[str, Any]]


@asynccontextmanager
async def stub_llm_provider(
    extractions: dict[str, list[dict[str, Any]]],
    *,
    relation_decision: str = "update",
) -> AsyncIterator[StubProvider]:
    """Serve deterministic OpenAI-compatible JSON answers to ``scripts/run_worker.py``."""
    extraction_calls: list[str] = []
    adjudication_calls: list[dict[str, Any]] = []

    async def chat_completions(request: Request) -> JSONResponse:
        body = await request.json()
        messages = body.get("messages") or []
        system_text = str(messages[0].get("content", "")) if messages else ""
        user_text = str(messages[-1].get("content", "")) if messages else ""

        if "relates to existing memories" in system_text:
            payload = json.loads(user_text)
            adjudication_calls.append(payload)
            candidates = payload.get("candidates") or []
            answer: dict[str, Any] = {"relations": [{"n": c["n"], "relation": relation_decision} for c in candidates]}
        elif "known entities" in system_text:
            answer = {"match": 1}
        else:
            # Extractor prompt: user message ends with "TURN:\n<turn_text>" (optional trailing preference options)
            if "\nTURN:\n" in user_text:
                turn_text = user_text.split("\nTURN:\n", 1)[1].split("\n\nCurrent self-preference options", 1)[0]
            else:
                turn_text = user_text
            extraction_calls.append(turn_text)
            answer = {"claims": extractions.get(turn_text, []), "language": "en"}

        return JSONResponse(
            {
                "model": body.get("model"),
                "choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            }
        )

    app = Starlette(routes=[Route("/v1/chat/completions", chat_completions, methods=["POST"])])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(500):
        if server.started:
            break
        await asyncio.sleep(0.01)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield StubProvider(
            base_url=f"http://127.0.0.1:{port}/v1",
            extraction_calls=extraction_calls,
            adjudication_calls=adjudication_calls,
        )
    finally:
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(task, timeout=10)


async def drain_worker(host: EngineHost, user: str, llm_base_url: str, *, max_passes: int = 12) -> None:
    """Invoke the real engine worker process (``scripts/run_worker.py --once``) until ``user`` has no queued jobs."""
    env = _engine_environment(
        CME_DATABASE_URL=DATABASE_URL,
        CME_RUNTIME_ROLE=host.role,
        CME_SCHEMA=host.schema,
        CME_WORKER_USERS=user,
        CME_LLM_BASE_URL=llm_base_url,
        CME_LLM_API_KEY="test-stub-key",  # pragma: allowlist secret
        CME_EXTRACTOR_MODEL="stub-model",
        CME_ADJUDICATOR_MODEL="stub-model",
        CME_ENTITY_ADJUDICATOR_MODEL="stub-model",
    )
    for _ in range(max_passes):
        async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
            await conn.execute("SELECT set_config('app.user_id', %s, true)", (user,))
            row = await (
                await conn.execute(
                    sql.SQL("SELECT count(*) FROM {} WHERE user_id = %s AND status = 'queued'").format(
                        sql.Identifier(host.schema, "job")
                    ),
                    (user,),
                )
            ).fetchone()
            if row is not None and int(row[0]) == 0:
                return
        completed = await asyncio.to_thread(
            subprocess.run,
            [str(ENGINE_PYTHON), "scripts/run_worker.py", "--once"],
            cwd=ENGINE_DIRECTORY,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if completed.returncode != 0:
            pytest.fail(f"worker failed: {completed.stderr.strip()[-2000:] or completed.stdout.strip()[-2000:]}")
    pytest.fail("queued slow-lane jobs did not drain within max_passes")


# ------------------------------------------------------------------------------------------------ fast-lane round trip


async def test_initialize_add_and_search_fast_lane_round_trip_through_real_host(configured: EngineHost) -> None:
    """Fast lane: ``add`` writes turns via ``ingest_turn`` with USER/ASSISTANT rank and enqueues slow-lane jobs."""
    transport = ObservedTransport()
    client = MemoryEngineClient(transport=transport)
    user = end_user()
    try:
        await client.initialize()
        await client.add(
            user,
            [
                {"role": "user", "content": "I keep bees in Lisbon"},
                {"role": "assistant", "content": "Beekeeping is a lovely hobby"},
            ],
            session_id="bees-1",
        )
        rendered = await client.search(user, "bees")
        assistant = await client.search(user, "Beekeeping")
    finally:
        await client.aclose()

    assert_all_accepted(transport)
    assert transport.exchanges == [
        ("/healthz", 200),
        ("ingest_turn", 200),
        ("ingest_turn", 200),
        ("query", 200),
        ("query", 200),
    ]
    assert section(rendered, EARLIER_CONVERSATION) == ["I keep bees in Lisbon"]
    assert section(assistant, KNOWN_FACTS) == []
    assert section(assistant, EARLIER_CONVERSATION) == ["Beekeeping is a lovely hobby"]

    # Verify DB state: turn rows persisted, authority_rank = 0 (USER) and 2 (ASSISTANT), jobs queued.
    async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
        await conn.execute("SELECT set_config('app.user_id', %s, true)", (user,))
        ev_rows = await (
            await conn.execute(
                sql.SQL(
                    "SELECT v.content, e.source_type, e.evidence_role, e.authority_rank "
                    "FROM {} v JOIN {} e ON e.version_id = v.id AND e.user_id = v.user_id "
                    "WHERE v.user_id = %s ORDER BY v.content"
                ).format(
                    sql.Identifier(configured.schema, "memory_version"),
                    sql.Identifier(configured.schema, "memory_evidence"),
                ),
                (user,),
            )
        ).fetchall()
        job_rows = await (
            await conn.execute(
                sql.SQL("SELECT kind, status FROM {} WHERE user_id = %s AND turn_id IS NOT NULL").format(
                    sql.Identifier(configured.schema, "job")
                ),
                (user,),
            )
        ).fetchall()
    assert ev_rows == [
        ("Beekeeping is a lovely hobby", "turn", "assistant", 2),
        ("I keep bees in Lisbon", "turn", "user", 0),
    ]
    # Only the user turn enqueues slow-lane extraction; the assistant turn stays persisted verbatim for context.
    assert job_rows == [("semantic_extraction", "queued")]


# ------------------------------------------------------------------ end-to-end slow-lane convergence (V2-D140)


async def test_chat_turns_complete_open_slot_extraction_entity_resolution_and_conflict_adjudication(
    configured: EngineHost,
) -> None:
    """``V2-D140`` end-to-end over HTTP: ``add`` -> ``ingest_turn`` -> ``worker/loop.py`` -> ``search``.

    Covers open-slot extraction (``preferred_editor``, not in the retired 3-slot classifier), entity resolution
    (attaching a claim about ``Maya`` to a resolved entity), and single-valued conflict adjudication (superseding
    Berlin with Paris across whole-history resends), all stored with ``USER`` authority rank (``0``).
    """
    extractions: dict[str, list[dict[str, Any]]] = {
        "I live in Berlin and use Neovim": [
            {
                "content": "User lives in Berlin",
                "quote": "live in Berlin",
                "kind": "claim",
                "cardinality": "single",
                "semantic_slot": "residence",
                "confidence": 0.95,
            },
            {
                "content": "User uses Neovim",
                "quote": "use Neovim",
                "kind": "claim",
                "cardinality": "single",
                "semantic_slot": "preferred_editor",
                "confidence": 0.95,
            },
        ],
        "Maya works at ChronaLabs": [
            {
                "content": "Maya works at ChronaLabs",
                "quote": "Maya works at ChronaLabs",
                "kind": "claim",
                "cardinality": "single",
                "semantic_slot": "employer",
                "subject_mention": "Maya",
                "entities": [
                    {"mention": "Maya", "type": "person"},
                    {"mention": "ChronaLabs", "type": "organization"},
                ],
                "confidence": 0.95,
            }
        ],
        "I moved to Paris": [
            {
                "content": "User lives in Paris",
                "quote": "moved to Paris",
                "kind": "claim",
                "cardinality": "single",
                "semantic_slot": "residence",
                "confidence": 0.95,
            }
        ],
    }

    transport = ObservedTransport()
    client = MemoryEngineClient(transport=transport)
    user = end_user()
    history: list[dict[str, str]] = []
    async with stub_llm_provider(extractions, relation_decision="update") as provider:
        try:
            for turn_text in ("I live in Berlin and use Neovim", "Maya works at ChronaLabs", "I moved to Paris"):
                history.append({"role": "user", "content": turn_text})
                history.append({"role": "assistant", "content": "Noted."})
                await client.add(user, list(history), session_id="conv-1")
                await drain_worker(configured, user, provider.base_url)

            # Resending the whole history is idempotent: no new extraction jobs or duplicate claims.
            before_calls = len(provider.extraction_calls)
            await client.add(user, list(history), session_id="conv-1")
            await drain_worker(configured, user, provider.base_url)
            assert len(provider.extraction_calls) == before_calls

            paris = await client.search(user, "Paris")
            berlin = await client.search(user, "Berlin")
            neovim = await client.search(user, "Neovim")
            maya = await client.search(user, "Maya")
        finally:
            await client.aclose()

    assert_all_accepted(transport)
    # Conflict adjudication superseded Berlin with Paris while preserving the open-slot Neovim fact
    assert section(paris, KNOWN_FACTS) == ["User lives in Paris"]
    assert "User lives in Berlin" not in section(berlin, KNOWN_FACTS)
    assert section(neovim, KNOWN_FACTS) == ["User uses Neovim"]
    assert section(maya, KNOWN_FACTS) == ["Maya works at ChronaLabs"]
    assert provider.adjudication_calls, "conflict adjudicator must have been invoked for residence supersession"

    # Verify DB invariants: USER authority_rank = 0 on all extracted claims, entity resolved for Maya, all jobs done.
    async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
        await conn.execute("SELECT set_config('app.user_id', %s, true)", (user,))
        claims = await (
            await conn.execute(
                sql.SQL(
                    "SELECT v.content, v.semantic_slot, v.subject_entity_id, e.source_type, e.evidence_role, "
                    "e.authority_rank "
                    "FROM {} v JOIN {} e ON e.version_id = v.id AND e.user_id = v.user_id "
                    "WHERE v.user_id = %s AND v.kind = 'claim' AND v.status = 'active' "
                    "AND upper_inf(v.recorded_range) AND v.event_range @> transaction_timestamp() ORDER BY v.content"
                ).format(
                    sql.Identifier(configured.schema, "memory_version"),
                    sql.Identifier(configured.schema, "memory_evidence"),
                ),
                (user,),
            )
        ).fetchall()
        entities = await (
            await conn.execute(
                sql.SQL(
                    "SELECT canonical_name, entity_type FROM {} WHERE user_id = %s ORDER BY canonical_name"
                ).format(sql.Identifier(configured.schema, "entity")),
                (user,),
            )
        ).fetchall()
        job_statuses = await (
            await conn.execute(
                sql.SQL("SELECT DISTINCT status FROM {} WHERE user_id = %s AND kind = 'semantic_extraction'").format(
                    sql.Identifier(configured.schema, "job")
                ),
                (user,),
            )
        ).fetchall()

    by_content = {row[0]: row[1:] for row in claims}
    assert set(by_content) == {"User lives in Paris", "User uses Neovim", "Maya works at ChronaLabs"}
    for content, (slot, subject_entity_id, source_type, evidence_role, authority_rank) in by_content.items():
        assert (source_type, evidence_role, authority_rank) == ("turn", "user", 0), content
        if content == "Maya works at ChronaLabs":
            assert slot == "employer"
            assert subject_entity_id is not None
        elif content == "User uses Neovim":
            assert slot == "preferred_editor"
        else:
            assert slot == "residence"
    assert ("maya", "person") in entities
    assert ("chronalabs", "organization") in entities
    assert job_statuses == [("done",)]


async def test_external_user_source_preserves_user_authority_over_http(configured: EngineHost) -> None:
    """``V2-D140``: authenticated ``external`` writes with ``role='user'`` store ``authority_rank = 0`` (USER)."""
    client = MemoryEngineClient()
    user = end_user()
    text = "I prefer dark roast coffee"
    try:
        receipt = await client.call(
            user,
            "assert",
            {
                "scope": f"/u/{user}/",
                "kind": "claim",
                "content": text,
                "evidence": [
                    {
                        "type": "external",
                        "ref": "app://session/ext-1",
                        "span": text,
                        "content_hash": canonical_hash(text),
                        "role": "user",
                    }
                ],
                "event_range": None,
                "idempotency_key": "ext-claim-1",
            },
        )
        assert receipt["effect"] == "asserted"
    finally:
        await client.aclose()

    async with await psycopg.AsyncConnection.connect(DATABASE_URL) as conn:
        await conn.execute("SELECT set_config('app.user_id', %s, true)", (user,))
        stored = await (
            await conn.execute(
                sql.SQL("SELECT source_type, evidence_role, authority_rank FROM {} WHERE version_id = %s").format(
                    sql.Identifier(configured.schema, "memory_evidence")
                ),
                (receipt["id"],),
            )
        ).fetchall()
    assert stored == [("external", "user", 0)]


# ------------------------------------------------------------------------------------------------------ isolation


async def test_two_end_users_behind_one_service_token_never_see_each_others_memory(configured: EngineHost) -> None:
    transport = ObservedTransport()
    client = MemoryEngineClient(transport=transport)
    alice, bob = end_user(), end_user()
    try:
        await client.add(alice, [{"role": "user", "content": "I keep falcons in Granada"}], session_id="s-1")
        await client.add(bob, [{"role": "user", "content": "I keep goats in Tromso"}], session_id="s-1")
        alice_own = await client.search(alice, "falcons")
        bob_reads_alice = await client.search(bob, "falcons")
        bob_own = await client.search(bob, "goats")
        alice_reads_bob = await client.search(alice, "goats")
    finally:
        await client.aclose()

    assert_all_accepted(transport)
    assert section(alice_own, EARLIER_CONVERSATION) == ["I keep falcons in Granada"]
    assert section(bob_own, EARLIER_CONVERSATION) == ["I keep goats in Tromso"]
    assert bob_reads_alice == ""
    assert alice_reads_bob == ""
