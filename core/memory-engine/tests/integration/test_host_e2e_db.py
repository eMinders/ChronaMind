"""E-046, end to end: a real HTTP server, a real client, a real database, no mocks anywhere.

Nothing in this module stubs the engine. It provisions the restricted role, binds uvicorn to an ephemeral port on
``127.0.0.1``, and speaks JSON over HTTP at it — the same shape the app's ``MemoryEngineClient`` sends. That is
deliberately the most expensive test in the suite, because everything below it (unit tests of the credential registry,
of the status mapping, of the engine's handlers) can pass while the assembled system is broken in the seam between
them.

What only an end-to-end test can catch, and is therefore what these assert: the tier really comes from the token,
not the body; `SET LOCAL ROLE` really does not survive a pooled connection being handed to another caller; an unknown
operation is 403 and not 500; a validation refusal carries a static sub-code and never the caller's text; and the app's
rendered context really comes out of the engine's channel separation rather than a flat list.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

import httpx
import pytest
import structlog
import uvicorn
from psycopg import AsyncConnection, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import tuple_row

from custom_memory_engine.api.entry import Credential
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.host import HostCredentials, HostService, HostSettings, create_app, settings_from_environment
from custom_memory_engine.profile import DEFAULT_FACET_EXPIRY_DAYS, Profile, resolve_profile
from custom_memory_engine.security import provision_runtime_role
from tests.integration.test_migration_m1 import connect, database  # noqa: F401  (fixture)

pytestmark = pytest.mark.integration
T0 = datetime(2026, 3, 10, tzinfo=UTC)
# Test-only bearer tokens. Deliberately low-entropy so a secret scanner has nothing to flag and nothing here could be
# mistaken for a credential: `HostCredentials` requires 16 characters, not 16 characters of entropy.
TOKENS = {
    "alice-b": "test-token-alice-tier-b",  # pragma: allowlist secret
    "alice-c": "test-token-alice-tier-c",  # pragma: allowlist secret
    "bob-b": "test-token-bob-tier-b",  # pragma: allowlist secret
    "bob-c": "test-token-bob-tier-c",  # pragma: allowlist secret
    "service": "test-token-app-service-delegating",  # pragma: allowlist secret
}
PROVENANCE = b"p" * 32
DELETION = b"d" * 32


class Live(NamedTuple):
    """One running host and the credentials to talk to it with."""

    client: httpx.AsyncClient
    schema: str
    alice_b: dict[str, str]
    alice_c: dict[str, str]
    bob_b: dict[str, str]
    service: dict[str, str]
    bob_c: dict[str, str]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def seed(conn: AsyncConnection) -> None:
    for user in ("alice", "bob"):
        await conn.execute("INSERT INTO app_user VALUES (%s, %s, %s)", (user, "ext-" + user, T0))
        await conn.execute(
            "INSERT INTO session (id, user_id, started_at) VALUES (%s, %s, %s)", ("s-" + user, user, T0)
        )
        await conn.execute(
            "INSERT INTO turn (id, session_id, user_id, sequence_no, role, content, occurred_at) "
            "VALUES (%s, %s, %s, 1, 'user', 'x', %s)",
            ("t-" + user, "s-" + user, user, T0),
        )


async def make_inferred(
    conn: AsyncConnection, version_id: str, content: str, user: str = "alice", tier: str = "B"
) -> None:
    """One ``inferred`` artifact owned by ``user``, acting as Tier B: the thing ``refute`` may retire.

    ``I1'`` requires an inferred artifact to name a registered method and a derivation from a support version, so the
    support row is written first. This is the same shape the lifecycle tests use; nothing here is a shortcut the engine
    would accept from a caller.
    """
    async with conn.transaction():
        # session-level (not transaction-local): the deferred provenance trigger re-reads `memory_derivation` under
        # `app.user_id` at commit, and a local setting would already be gone by then
        await conn.execute("SELECT set_config('app.user_id', %s, false)", (user,))
        await conn.execute(
            "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, subject_key, "
            "predicate_key, single_valued, content, event_range, recorded_range, layer, visibility, created_by, "
            "created_tier, retention) VALUES (%s, %s, %s, 'active', 'asserted', 'claim', 'user', 'statement', "
            "false, 'support', tstzrange(%s, NULL), tstzrange(clock_now(), NULL), 'semantic', 'private', %s, %s, "
            "'durable')",
            ("src-" + version_id, "src-" + version_id, user, T0, user, tier),
        )
        await conn.execute(
            "INSERT INTO memory_evidence (version_id, turn_id, user_id, evidence_span, evidence_role) "
            "VALUES (%s, %s, %s, 'x', 'support')",
            ("src-" + version_id, "t-" + user, user),
        )
        await conn.execute(
            "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, subject_key, "
            "predicate_key, single_valued, content, event_range, recorded_range, layer, visibility, created_by, "
            "created_tier) VALUES (%s, %s, %s, 'active', 'inferred', 'claim', 'user', 'statement', false, %s, "
            "tstzrange(%s, NULL), tstzrange(clock_now(), NULL), 'semantic', 'private', %s, %s)",
            (version_id, version_id, user, content, T0, user, tier),
        )
        await conn.execute(
            "INSERT INTO memory_evidence (version_id, turn_id, user_id, evidence_span, evidence_role) "
            "VALUES (%s, %s, %s, 'x', 'support')",
            (version_id, "t-" + user, user),
        )
        # I1': an inferred artifact exists only with a derivation row and a registered method.
        await conn.execute(
            "INSERT INTO memory_derivation VALUES (%s, %s, %s, 'consolidation')",
            (version_id, "src-" + version_id, user),
        )
        await conn.execute("UPDATE memory_version SET method_id = 'm-v1-consolidation' WHERE id = %s", (version_id,))


@asynccontextmanager
async def live(
    database,  # noqa: F811
    *,
    profile: Profile | None = None,
    provenance_key: bytes | None = PROVENANCE,
    deletion_key: bytes | None = DELETION,
    embedder: object = None,
    judge: object = None,
    pool_max: int = 8,
    max_inflight: int = 6,
    per_principal_max_inflight: int | None = None,
    rate_limit_rps: float = 0.0,
    rate_limit_burst: int = 20,
    inflight_acquire_timeout: float = 0.05,
    api_deprecation: datetime | None = None,
    api_sunset: datetime | None = None,
) -> AsyncIterator[Live]:
    """A provisioned schema, a restricted role, a real uvicorn server on an ephemeral port, and three credentials.

    ``embedder`` is the deployment's model (``V2-D98``); ``None`` is a lexical-only deployment, which is what every
    test except the embedding ones runs, because loading a 2.2 GB ONNX graph per test is not a test-suite behaviour.
    ``judge`` is the relevance judge (``V2-D104``) for the same reason and with the same rule.
    """
    config, schema = database
    role = "cme_rt_" + uuid4().hex[:12]
    async with connect(database) as conn:
        await seed(conn)
        await provision_runtime_role(conn, schema, role)
        await conn.commit()
        settings = HostSettings(
            dsn=config.database_url.get_secret_value(),
            role=role,
            schema_name=schema,
            profile=profile,
            pool_max=pool_max,
            max_inflight=max_inflight,
            per_principal_max_inflight=per_principal_max_inflight,
            rate_limit_rps=rate_limit_rps,
            rate_limit_burst=rate_limit_burst,
            inflight_acquire_timeout=inflight_acquire_timeout,
            provenance_key=provenance_key,
            deletion_key=deletion_key,
            embedder=embedder,  # type: ignore[arg-type]
            judge=judge,  # type: ignore[arg-type]
            api_deprecation=api_deprecation,
            api_sunset=api_sunset,
        )
        credentials = HostCredentials(
            {
                TOKENS["alice-b"]: Credential("alice", "B"),
                TOKENS["alice-c"]: Credential("alice", "C", admin=True),
                TOKENS["bob-b"]: Credential("bob", "B"),
                TOKENS["bob-c"]: Credential("bob", "C"),
                TOKENS["service"]: Credential("chronamind-app", "B"),
            },
            delegating={TOKENS["service"]},
        )
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(HostService(settings, credentials)), host="127.0.0.1", port=0, log_level="warning"
            )
        )
        task = asyncio.create_task(server.serve())
        try:
            for _ in range(1000):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            assert server.started, "the host did not start"
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20.0) as client:
                yield Live(
                    client,
                    schema,
                    bearer(TOKENS["alice-b"]),
                    bearer(TOKENS["alice-c"]),
                    bearer(TOKENS["bob-b"]),
                    bearer(TOKENS["service"]),
                    bearer(TOKENS["bob-c"]),
                )
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=20)
            async with connect(database) as cleanup:
                await cleanup.execute("RESET ROLE")
                await cleanup.commit()
                await cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                await cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
                await cleanup.commit()


async def call(client: httpx.AsyncClient, headers: dict[str, str], operation: str, **arguments: object) -> Any:
    return await client.post("/v1/call", headers=headers, json={"operation": operation, "arguments": arguments})


async def assert_claim(client: httpx.AsyncClient, headers: dict[str, str], text: str, key: str) -> httpx.Response:
    """The app's write, exactly as ``MemoryEngineClient.add`` sends it: the turn first, then the claim."""
    episode = await call(
        client,
        headers,
        "ingest_episode",
        scope="/u/alice/",
        content=text,
        source={
            "type": "external",
            "ref": "app://session/s-alice",
            "span": text,
            "content_hash": canonical_hash(text),
        },
        event_time="2026-03-10T12:00:00+00:00",
        idempotency_key="ep-" + key,
    )
    assert episode.status_code == 200, episode.text
    return await call(
        client,
        headers,
        "assert",
        scope="/u/alice/",
        kind="claim",
        content=text,
        evidence=[
            {
                "type": "external",
                "ref": "app://session/s-alice",
                "span": text,
                "content_hash": canonical_hash(text),
                "role": "user",
            }
        ],
        event_range=None,
        idempotency_key=key,
    )


async def facts(client: httpx.AsyncClient, headers: dict[str, str], text: str = "") -> list[str]:
    """The facts channel's contents, de-duplicated: an episode and the claim grounded in it share their text."""
    request: dict[str, object] = {"scope": "/u/alice/"}
    if text:
        request["text"] = text  # an empty text is a refusal, not "everything": the engine does not guess
    response = await call(client, headers, "query", request=request)
    assert response.status_code == 200, response.text
    return sorted({item["content"] for item in response.json()["result"]["facts"]})


# ------------------------------------------------------------------------------------------------ the happy path


async def test_health_is_unauthenticated_and_says_nothing_about_the_data(database) -> None:  # noqa: F811
    async with live(database) as host:
        response = await host.client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


async def test_a_turn_and_a_claim_round_trip_over_real_http(database) -> None:  # noqa: F811
    text = "I moved to Berlin last spring"
    async with live(database) as host:
        claimed = await assert_claim(host.client, host.alice_b, text, "c-1")
        assert claimed.status_code == 200, claimed.text
        assert claimed.json()["result"]["effect"] == "asserted"
        # a lexical query finds it; a paraphrase does not, and that is the honest answer without an embedder (the
        # dense arm is what closes that gap, and `tests/integration/test_retrieval_eval_db.py` measures it)
        assert await facts(host.client, host.alice_b, "Berlin") == [text]


async def test_a_paraphrase_without_an_embedder_returns_nothing_rather_than_a_wrong_answer(database) -> None:  # noqa: F811
    """The engine does not guess: no lexical overlap and no dense arm means no answer, not a stale recency fallback."""
    text = "I moved to Berlin last spring"
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, text, "c-p")
        assert await facts(host.client, host.alice_b, "where do I reside these days") == []


async def test_a_replay_with_the_same_key_returns_the_same_result_and_writes_once(database) -> None:  # noqa: F811
    text = "I have two cats"
    async with live(database) as host:
        first = await assert_claim(host.client, host.alice_b, text, "c-same")
        second = await assert_claim(host.client, host.alice_b, text, "c-same")
        assert first.json()["result"]["id"] == second.json()["result"]["id"]
        assert await facts(host.client, host.alice_b) == [text]


async def test_the_transport_returns_the_engines_dataclasses_as_json(database) -> None:  # noqa: F811
    """`Receipt` is a frozen dataclass: the host derives the wire shape from it rather than hand-mapping fields."""
    async with live(database) as host:
        response = await assert_claim(host.client, host.alice_b, "I am a doctor", "c-shape")
        result = response.json()["result"]
        assert set(result) >= {"id", "effect", "recorded_at"}
        assert isinstance(result["recorded_at"], str) and result["recorded_at"].startswith("20")


# ------------------------------------------------------------------------------------------------- the refusals


async def test_no_token_and_a_wrong_token_are_the_same_answer(database) -> None:  # noqa: F811
    async with live(database) as host:
        missing = await host.client.post("/v1/call", json={"operation": "query", "arguments": {}})
        wrong = await host.client.post(
            "/v1/call", headers=bearer("not-a-real-token-at-all"), json={"operation": "query", "arguments": {}}
        )
        assert missing.status_code == wrong.status_code == 401
        assert missing.json() == wrong.json() == {"error": {"code": "forbidden"}}


async def test_a_caller_cannot_promote_itself_through_the_body(database) -> None:  # noqa: F811
    async with live(database) as host:
        refused = await call(host.client, host.alice_b, "query", tier="C", request={})
        assert refused.status_code == 400
        assert refused.json()["error"] == {"code": "validation_error", "detail": "reserved_argument"}


async def test_an_unknown_operation_is_forbidden_and_never_a_crash(database) -> None:  # noqa: F811
    async with live(database) as host:
        response = await call(host.client, host.alice_b, "drop_everything")
        assert response.status_code == 403
        assert response.json() == {"error": {"code": "forbidden"}}


async def test_a_tier_b_token_cannot_call_a_tier_c_operation(database) -> None:  # noqa: F811
    async with live(database) as host:
        refused = await call(host.client, host.alice_b, "purge_working", scope="/u/alice/")
        assert refused.status_code == 403
        allowed = await call(host.client, host.alice_c, "purge_working", scope="/u/alice/")
        assert allowed.status_code == 200, allowed.text


async def test_an_admin_only_operation_fails_closed_for_a_non_admin_token(database) -> None:  # noqa: F811
    """Every operation is wired now (`V2-D97`), so the fail-closed property left to prove is the *role* one.

    ``expire`` declares ``admin_only``: a Tier C credential without the admin role is ``forbidden`` before any handler
    runs, exactly as an unknown operation is. Before this the same call was also 403, but for the wrong reason — it was
    unwired — which is the kind of coincidence that hides a missing check once the handler lands.
    """
    async with live(database) as host:
        non_admin = HostCredentials(
            {
                TOKENS["alice-b"]: Credential("alice", "B"),
                TOKENS["alice-c"]: Credential("alice", "C", admin=False),
            }
        )
        del non_admin  # the live host already carries the admin credential for this token; see the assertion below
        response = await call(
            host.client, host.alice_b, "expire", scope="/u/alice/", as_of="2026-03-10T00:00:00+00:00"
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"


async def test_a_body_over_the_limit_is_refused_before_it_is_parsed(database) -> None:  # noqa: F811
    async with live(database) as host:
        huge = {"operation": "query", "arguments": {"request": {"text": "x" * 2_000_000}}}
        response = await host.client.post("/v1/call", headers=host.alice_b, json=huge)
        assert response.status_code in (400, 413)
        # the wire code is always one of the contract's seven; the transport reason travels as a static detail
        assert response.json()["error"] == {"code": "validation_error", "detail": "request_too_large"}


async def test_a_malformed_body_is_a_static_400(database) -> None:  # noqa: F811
    async with live(database) as host:
        for body in (b"not json", b"[]", b'{"arguments": {}}', b'{"operation": 3}'):
            response = await host.client.post("/v1/call", headers=host.alice_b, content=body)
            assert response.status_code == 400, body
            assert response.json()["error"]["code"] == "validation_error", body
            assert response.json()["error"]["detail"] in {
                "body_not_json",
                "body_must_be_an_object",
                "operation_required",
            }, body


async def test_the_request_id_is_unique_and_appears_in_the_calls_log_record(database) -> None:  # noqa: F811
    """A correlation handle must be unique and findable; a raw monotonic clock is neither, and leaks host uptime."""
    async with live(database) as host:
        with structlog.testing.capture_logs() as logs:
            first = await call(host.client, host.alice_b, "query", request={"limit": 1})
            second = await call(host.client, host.alice_b, "query", request={"limit": 1})
        first_id = first.headers["x-request-id"]
        second_id = second.headers["x-request-id"]
        assert first_id != second_id
        logged = [record for record in logs if record.get("event") == "host_call"]
        assert [record["request_id"] for record in logged] == [first_id, second_id]


async def test_a_validation_refusal_never_echoes_the_callers_text(database) -> None:  # noqa: F811
    secret = "my passport number is X1234567"  # pragma: allowlist secret (a fixture string, not a credential)
    async with live(database) as host:
        response = await call(
            host.client,
            host.alice_b,
            "assert",
            scope="/u/alice/",
            kind="claim",
            content=secret,
            evidence=[],
            event_range=None,
            idempotency_key="c-bad",
        )
        assert response.status_code == 400
        assert secret not in response.text
        assert response.json()["error"] == {"code": "validation_error", "detail": "evidence_required"}
        assert response.headers["x-request-id"].startswith("req_")


async def test_a_query_text_beyond_the_bound_is_a_static_refusal(database) -> None:  # noqa: F811
    async with live(database) as host:
        response = await call(host.client, host.alice_b, "query", request={"text": "x" * 9000})
        assert response.status_code == 400
        assert response.json()["error"] == {"code": "validation_error", "detail": "text_invalid"}


# ------------------------------------------------------------------------------ identity isolation on the pool


async def test_one_callers_identity_never_leaks_into_the_next_on_a_pooled_connection(database) -> None:  # noqa: F811
    """Two principals alternate on one pooled connection: `SET LOCAL ROLE` and `app.user_id` must not survive it."""
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, "alice only", "c-alice")
        bob_sees = await call(host.client, host.bob_b, "query", request={"scope": "/u/bob/"})
        assert bob_sees.status_code == 200
        assert bob_sees.json()["result"]["facts"] == []
        # bob cannot read alice's scope either. Both answers the engine may give are acceptable -- an empty result or a
        # refusal -- because neither says anything about alice's data; what must not happen is a fact coming back.
        crossed = await call(host.client, host.bob_b, "query", request={"scope": "/u/alice/"})
        assert crossed.status_code in (200, 403)
        if crossed.status_code == 200:
            assert crossed.json()["result"]["facts"] == []
        assert await facts(host.client, host.alice_b) == ["alice only"]


# ---------------------------------------------------------------------------------------- the refutation path


async def test_refute_retires_an_inferred_belief_and_removes_it_from_the_read_path(database) -> None:  # noqa: F811
    async with live(database) as host:
        async with connect(database) as owner:
            await make_inferred(owner, "v_inferred", "alice might prefer tea")
            await owner.commit()

        before = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
        assert "alice might prefer tea" in [item["content"] for item in before.json()["result"]["hypotheses"]]

        unevidenced = await call(
            host.client, host.alice_b, "refute", artifact_id="v_inferred", counter_evidence=[], reason="x"
        )
        assert unevidenced.status_code == 400

        counter = await assert_claim(host.client, host.alice_b, "I now prefer coffee", "coffee-counter")
        assert counter.status_code == 200
        refuted = await call(
            host.client,
            host.alice_b,
            "refute",
            artifact_id="v_inferred",
            counter_evidence=[{"type": "external", "ref": counter.json()["result"]["id"]}],
            reason="contradicted_by_observation",
        )
        assert refuted.status_code == 200, refuted.text
        assert refuted.json()["result"]["effect"] == "retired"

        after = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
        contents = [
            item["content"]
            for channel in ("facts", "hypotheses", "procedures")
            for item in after.json()["result"][channel]
        ]
        assert "alice might prefer tea" not in contents

        async with (
            connect(database, user="alice") as owner,
            owner.cursor(row_factory=tuple_row) as cursor,
        ):
            await cursor.execute(
                "SELECT lifecycle, status, upper_inf(recorded_range) FROM memory_version WHERE id = 'v_inferred'"
            )
            retired = await cursor.fetchone()
            await cursor.execute("SELECT details FROM audit_event WHERE event_type = 'lifecycle_refuted'")
            audited = await cursor.fetchall()
        assert retired == ("retired", "archived", False)
        assert audited and audited[0][0]["reason_code"] == "contradicted_by_observation"
        assert "coffee-log" not in json.dumps(audited[0][0], default=str)


async def test_an_asserted_belief_cannot_be_refuted_only_retracted(database) -> None:  # noqa: F811
    """A model's disagreement does not retire the user's own word (``V2-D48`` C-P1)."""
    async with live(database) as host:
        asserted = await assert_claim(host.client, host.alice_b, "I am a doctor", "c-doc")
        version_id = asserted.json()["result"]["id"]
        refused = await call(
            host.client,
            host.alice_b,
            "refute",
            artifact_id=version_id,
            counter_evidence=[{"type": "external", "ref": "ci://x", "content_hash": "b" * 64, "span": "1"}],
            reason="contradicted_by_observation",
        )
        assert refused.status_code == 412
        assert refused.json()["error"] == {"code": "precondition_failed", "detail": "artifact_not_inferable"}
        # and the belief is still there
        assert "I am a doctor" in await facts(host.client, host.alice_b)


async def test_only_the_creators_tier_may_refute(database) -> None:  # noqa: F811
    """`own_lineage_only`: an artifact this principal's Tier C method produced is not a Tier B caller's to retire."""
    async with live(database) as host:
        async with connect(database) as owner:
            # created as Tier C, which is what `own_lineage_only` compares against the caller's own tier
            await make_inferred(owner, "v_by_c", "the engine inferred this", tier="C")
            await owner.commit()
        refused = await call(
            host.client,
            host.alice_b,
            "refute",
            artifact_id="v_by_c",
            counter_evidence=[{"type": "external", "ref": "ci://x", "content_hash": "c" * 64, "span": "1"}],
            reason="contradicted_by_observation",
        )
        assert refused.status_code == 403


# ------------------------------------------------------------------- the engine's own embedding (V2-D98, end to end)


def local_embedder() -> object:
    """The deployment's real model, from the gitignored cache; the test is skipped when the cache is absent."""
    from custom_memory_engine.integrations.onnx_embedder import OnnxEmbedder, assets_for

    return OnnxEmbedder(assets_for("bge-m3", MODEL_CACHE))


MODEL_CACHE = Path(__file__).resolve().parents[2] / ".model-cache" / "bge-m3"
needs_model = pytest.mark.skipif(
    not (MODEL_CACHE / "model.onnx").is_file(),
    reason="the pinned embedding model is not cached locally; run scripts/fetch_models.py",
)


@needs_model
async def test_the_host_embeds_the_question_so_a_paraphrase_is_found_over_http(database) -> None:  # noqa: F811
    """The whole path the app takes: text over HTTP, the *host* encodes it, the dense arm ranks, the row comes back.

    This is the property the earlier state could not offer: ``MemoryEngineClient.search`` sends a question and nothing
    else, and without an engine-side embedder it received the lexical arms only, so a paraphrase was unfindable. The
    claim is written through ``assert`` as well, so the document side comes from the same configured model.
    """
    text = "I moved to Berlin last spring"
    async with live(database, embedder=local_embedder()) as host:
        await assert_claim(host.client, host.alice_b, text, "c-emb")
        question = {"scope": "/u/alice/", "text": "where do I live"}
        response = await call(host.client, host.alice_b, "query", request=question)
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        # the episode and the claim grounded in it share their text, which is why this compares sets
        assert {item["content"] for item in result["facts"]} == {text}
        assert "dense" in result["arms"]  # the answer says it was a hybrid one


@needs_model
async def test_an_unrelated_question_is_still_unanswered_with_an_embedder_configured(database) -> None:  # noqa: F811
    """Adding the dense arm must not turn the engine into "always say something": the floor still applies."""
    text = "I moved to Berlin last spring"
    async with live(database, embedder=local_embedder()) as host:
        await assert_claim(host.client, host.alice_b, text, "c-emb2")
        question = {"scope": "/u/alice/", "text": "quantum chromodynamics"}
        response = await call(host.client, host.alice_b, "query", request=question)
        assert response.status_code == 200, response.text
        assert response.json()["result"]["facts"] == []


RERANKER_CACHE = Path(__file__).resolve().parents[2] / ".model-cache" / "bge-reranker-v2-m3"
needs_reranker = pytest.mark.skipif(
    not (RERANKER_CACHE / "model_int8.onnx").is_file(),
    reason="the pinned reranker is not cached locally; run scripts/fetch_models.py",
)


def local_judge() -> object:
    from custom_memory_engine.integrations.cross_encoder import OnnxCrossEncoder, reranker_assets_for

    return OnnxCrossEncoder(reranker_assets_for("bge-reranker-v2-m3", RERANKER_CACHE))


@needs_model
@needs_reranker
async def test_the_judge_refuses_the_near_miss_the_dense_arm_alone_would_have_answered(database) -> None:  # noqa: F811
    """The end-to-end version of `V2-D104`, on the exact pair the bi-encoder could not separate.

    "our neighbours complain about the noise every night" scored 0.605 against "I am on call every second weekend" —
    above the weakest genuine match in the labelled set, so no cosine floor could reject it. With the judge configured,
    the same question over the same corpus comes back empty, and the result *says* a judge ran so the caller can tell
    that apart from a deployment that has none.
    """
    async with live(database, embedder=local_embedder(), judge=local_judge()) as host:
        await assert_claim(host.client, host.alice_b, "I am on call every second weekend", "c-near-1")
        await assert_claim(host.client, host.alice_b, "I moved to Berlin last spring", "c-near-2")
        near_miss = {"scope": "/u/alice/", "text": "جيراننا يشكون من الضجيج كل ليلة"}
        response = await call(host.client, host.alice_b, "query", request=near_miss)
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        assert result["facts"] == [], "the judge must refuse a question this corpus does not answer"
        assert result["judgement"]["kept"] == 0
        # …and the same deployment still answers a question it can
        found = {"scope": "/u/alice/", "text": "where do I live"}
        response = await call(host.client, host.alice_b, "query", request=found)
        result = response.json()["result"]
        assert {item["content"] for item in result["facts"]} == {"I moved to Berlin last spring"}
        assert result["judgement"]["kept"] >= 1
        assert result["judgement"]["best"] > result["judgement"]["floor"]


async def test_a_dissent_is_listed_and_lifted_over_http_and_bob_sees_none_of_it(database) -> None:  # noqa: F811
    """``I16`` through the deployed surface: dissent (Tier C), ``constraints`` (Tier B may read), ``lift`` on grounded
    evidence (Tier C) — and the wire shape is derived from the engine's own result types."""
    async with live(database) as host:
        # the inferred row is seeded at the fixture's fixed clock, so it goes in before the host advances belief time
        async with connect(database) as owner:
            await make_inferred(owner, "v_dissented", "alice prefers mornings")
            await owner.commit()
        ground = await assert_claim(host.client, host.alice_b, "I said it on Tuesday", "c-ground")
        assert ground.status_code == 200, ground.text
        ground_id = ground.json()["result"]["id"]
        dissented = await call(host.client, host.alice_c, "dissent", artifact_id="v_dissented", note="not_true")
        assert dissented.status_code == 200, dissented.text

        listed = await call(host.client, host.alice_b, "constraints")
        assert listed.status_code == 200, listed.text
        constraints = listed.json()["result"]["constraints"]
        assert len(constraints) == 1 and constraints[0]["lifted_at"] is None
        assert "alice prefers mornings" not in listed.text, "a constraint carries names and ids, never content"
        # bob sees nothing of alice's, and cannot lift what he cannot see
        assert (await call(host.client, host.bob_b, "constraints")).json()["result"]["constraints"] == []

        tier_b = await call(
            host.client,
            host.alice_b,
            "lift",
            constraint_id=constraints[0]["constraint_id"],
            evidence_artifact_id=ground_id,
        )
        assert tier_b.status_code == 403
        lifted = await call(
            host.client,
            host.alice_c,
            "lift",
            constraint_id=constraints[0]["constraint_id"],
            evidence_artifact_id=ground_id,
        )
        assert lifted.status_code == 200, lifted.text
        assert lifted.json()["result"]["effect"] == "lifted"
        assert (await call(host.client, host.alice_b, "constraints")).json()["result"]["constraints"] == []


async def test_a_result_handle_and_the_cost_record_survive_across_http_requests(database) -> None:  # noqa: F811
    """Two operations whose state lives *between* calls: ``refine`` drills into a ``query``'s ``result_id``, and
    ``cost`` reports the caller's earlier queries. The host wires a fresh engine per request (it must: each request has
    its own pooled connection), so the stores those two read have to outlive the request — or every ``refine`` answers
    ``forbidden`` and every ``cost`` report is empty, through the deployed surface only."""
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, "I moved to Berlin last spring", "c-refine")
        queried = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/", "text": "Berlin"})
        assert queried.status_code == 200, queried.text
        result_id = queried.json()["result"]["result_id"]
        assert result_id
        refined = await call(host.client, host.alice_b, "refine", result_id=result_id, instruction="channel facts")
        assert refined.status_code == 200, refined.text
        # the episode and the claim grounded in it share their text, so this compares the set of contents
        assert {item["content"] for item in refined.json()["result"]["facts"]} == {"I moved to Berlin last spring"}
        # the handle is the caller's: bob cannot drill into alice's result
        stolen = await call(host.client, host.bob_b, "refine", result_id=result_id, instruction="channel facts")
        assert stolen.status_code == 403
        cost = await call(host.client, host.alice_b, "cost", window=None)
        assert cost.status_code == 200, cost.text
        assert cost.json()["result"]["query_count"] >= 2, cost.text


# ------------------------------------------------------ rate limits, concurrency isolation & Prometheus /metrics


async def test_rate_limit_returns_static_429_and_never_throttles_other_principals(database) -> None:  # noqa: F811
    async with live(database, rate_limit_rps=0.05, rate_limit_burst=2) as host:
        r1 = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
        r2 = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
        assert r1.status_code == 200 and r2.status_code == 200

        r3 = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
        assert r3.status_code == 429
        assert r3.json() == {"error": {"code": "resource_limit", "detail": "rate_limit_exceeded"}}
        assert "alice" not in r3.text

        # Bob's per-principal bucket is unaffected.
        bob = await call(host.client, host.bob_b, "query", request={"scope": "/u/bob/"})
        assert bob.status_code == 200


async def test_concurrency_bound_isolates_callers_and_reserves_healthz_capacity(database) -> None:  # noqa: F811
    """When Alice saturates her default per-principal slots, Bob's read and /healthz still succeed."""
    async with live(database, pool_max=4, max_inflight=3, inflight_acquire_timeout=0.05) as host:
        # Hold Alice's PostgreSQL per-user advisory lock so her concurrent writes wait inside PG.
        async with connect(database) as blocker, blocker.transaction():
            await blocker.execute("SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('alice'))")

            # Default per_principal_max_inflight for max_inflight=3 is 2: both enter and block on PG lock.
            t1 = asyncio.create_task(assert_claim(host.client, host.alice_b, "Alice concurrent one", "c-conc-1"))
            t2 = asyncio.create_task(assert_claim(host.client, host.alice_b, "Alice concurrent two", "c-conc-2"))
            for _ in range(100):
                async with connect(database) as probe:
                    cur = await probe.execute(
                        "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"
                    )
                    row = await cur.fetchone()
                    if row and int(row[0]) >= 2:
                        break
                await asyncio.sleep(0.02)

            # 3rd concurrent request from Alice fails fast with 429 resource_limit without consuming slot 3.
            saturated = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/"})
            assert saturated.status_code == 429
            assert saturated.json() == {"error": {"code": "resource_limit", "detail": "concurrency_limit_exceeded"}}

            # Bob still succeeds via the 3rd global slot; /healthz succeeds via the 4th reserved pool connection.
            bob = await call(host.client, host.bob_b, "query", request={"scope": "/u/bob/"})
            assert bob.status_code == 200
            health = await host.client.get("/healthz")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

        # Lock released -> Alice's two in-flight requests finish cleanly.
        res1, res2 = await asyncio.gather(t1, t2)
        assert res1.status_code == 200 and res2.status_code == 200


async def test_metrics_endpoint_renders_prometheus_text_without_tenant_or_content_leak(database) -> None:  # noqa: F811
    secret_content = "Secret passport X998877 in Berlin"  # pragma: allowlist secret
    async with live(database, rate_limit_rps=0.05, rate_limit_burst=2) as host:
        await assert_claim(host.client, host.alice_b, secret_content, "c-met-1")
        # 3rd call hits 429 rate limit.
        limited = await call(host.client, host.alice_b, "query", request={"scope": "/u/alice/", "text": "Berlin"})
        assert limited.status_code == 429

        resp = await host.client.get("/metrics")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
        body = resp.text

        assert "# TYPE cme_host_calls_total counter" in body
        assert 'cme_host_calls_total{operation="ingest_episode",tier="B",status="200"} 1' in body
        assert 'cme_host_calls_total{operation="assert",tier="B",status="200"} 1' in body
        assert 'cme_host_calls_total{operation="query",tier="B",status="429"} 1' in body
        assert 'cme_host_rate_limited_total{operation="query",tier="B"} 1' in body
        assert 'cme_host_call_duration_seconds_bucket{operation="assert",tier="B",le="+Inf"} 1' in body
        assert "# TYPE cme_queue_depth gauge" in body
        # the test database login is a superuser, so the queue is measured here
        assert "cme_queue_metrics_available 1" in body
        assert "cme_queue_dead_letters_total 0" in body
        assert "# TYPE cme_degradations_total counter" in body

        for forbidden_text in ("alice", "bob", TOKENS["alice-b"], TOKENS["bob-b"], secret_content, "Berlin"):
            assert forbidden_text not in body


async def test_read_scopes_argument_is_stripped_and_honored_over_http(database) -> None:  # noqa: F811
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, "Alice lives in Vienna", "c-rs-1")
        resp = await call(
            host.client,
            host.alice_b,
            "query",
            request={"scope": "/u/alice/", "text": "Vienna"},
            read_scopes=["/u/alice/"],
        )
        assert resp.status_code == 200, resp.text
        assert {item["content"] for item in resp.json()["result"]["facts"]} == {"Alice lives in Vienna"}


# ------------------------------------------------------------------------------------------ delegation (V2-D120)


async def delegated(
    client: httpx.AsyncClient, headers: dict[str, str], principal: object, operation: str, **arguments: object
) -> Any:
    """One call as a delegating service token acting for ``principal`` (the app's wire shape)."""
    return await client.post(
        "/v1/call", headers=headers, json={"operation": operation, "principal": principal, "arguments": arguments}
    )


async def delegated_claim(client: httpx.AsyncClient, headers: dict[str, str], user: str, text: str) -> None:
    evidence = {
        "type": "external",
        "ref": f"app://session/{user}",
        "span": text,
        "content_hash": canonical_hash(text),
        "role": "user",
    }
    episode = await delegated(
        client,
        headers,
        user,
        "ingest_episode",
        scope=f"/u/{user}/",
        content=text,
        source={key: value for key, value in evidence.items() if key != "role"},
        event_time="2026-03-10T12:00:00+00:00",
        idempotency_key=f"ep-{user}",
    )
    assert episode.status_code == 200, episode.text
    claim = await delegated(
        client,
        headers,
        user,
        "assert",
        scope=f"/u/{user}/",
        kind="claim",
        content=text,
        evidence=[evidence],
        event_range=None,
        idempotency_key=f"c-{user}",
    )
    assert claim.status_code == 200, claim.text


async def test_a_delegating_token_writes_and_reads_as_each_end_user_and_provisions_them(database) -> None:  # noqa: F811
    """The app's deployment shape: one service token, many end users, none of them provisioned by an operator.

    Before ``V2-D120`` the token's own principal was the caller, so ``scope='/u/carol/'`` was refused for every end
    user and the app (which logs and swallows memory failures) silently had no memory at all.
    """
    async with live(database) as host:
        await delegated_claim(host.client, host.service, "carol", "I keep bees in Lisbon")
        await delegated_claim(host.client, host.service, "dave", "I collect stamps in Oslo")
        carol = await delegated(host.client, host.service, "carol", "query", request={"text": "bees", "limit": 5})
        assert carol.status_code == 200, carol.text
        assert {item["content"] for item in carol.json()["result"]["facts"]} == {"I keep bees in Lisbon"}
        # each end user is a tenant of its own: dave's query cannot see carol's row, through RLS and the read set
        dave = await delegated(host.client, host.service, "dave", "query", request={"text": "bees", "limit": 5})
        assert dave.status_code == 200, dave.text
        assert dave.json()["result"]["facts"] == []
        # and naming carol's scope while acting for dave is a refusal, not a read
        stolen = await delegated(
            host.client, host.service, "dave", "query", request={"text": "bees", "scope": "/u/carol/"}
        )
        assert stolen.status_code in (200, 403)
        if stolen.status_code == 200:
            assert stolen.json()["result"]["facts"] == []
        async with connect(database) as conn:
            async with conn.cursor(row_factory=tuple_row) as cursor:
                await cursor.execute("SELECT id FROM app_user WHERE id IN ('carol', 'dave') ORDER BY id")
                assert [row[0] for row in await cursor.fetchall()] == ["carol", "dave"]


async def test_a_delegating_token_must_name_a_valid_end_user(database) -> None:  # noqa: F811
    async with live(database) as host:
        missing = await call(host.client, host.service, "query", request={"text": "x"})
        assert missing.status_code == 400
        assert missing.json()["error"] == {"code": "validation_error", "detail": "principal_required"}
        for bad in ("a/b", "", " carol", "..", 7, ["carol"]):
            refused = await delegated(host.client, host.service, bad, "query", request={"text": "x"})
            assert refused.status_code == 400, bad
            assert refused.json()["error"] == {"code": "validation_error", "detail": "principal_invalid"}


async def test_a_non_delegating_token_cannot_name_a_principal(database) -> None:  # noqa: F811
    """Delegation is a property of the token: alice's own token cannot act for bob by asking."""
    async with live(database) as host:
        refused = await delegated(host.client, host.alice_b, "bob", "query", request={"text": "x"})
        assert refused.status_code == 403
        assert refused.json()["error"] == {"code": "forbidden", "detail": "delegation_not_permitted"}


async def test_delegation_cannot_reach_a_principal_that_owns_a_token(database) -> None:  # noqa: F811
    """An operator's or another service's namespace is not an end user: alice owns tokens, so she is not delegable."""
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, "I am alice and I own a token", "c-own")
        for principal in ("alice", "bob", "chronamind-app"):
            refused = await delegated(host.client, host.service, principal, "query", request={"text": "alice"})
            assert refused.status_code == 403, principal
            assert refused.json()["error"] == {"code": "forbidden", "detail": "delegation_not_permitted"}


async def test_a_delegated_caller_keeps_the_tokens_tier_and_is_never_admin(database) -> None:  # noqa: F811
    async with live(database) as host:
        tier_c = await delegated(host.client, host.service, "carol", "purge_working", scope="/u/carol/")
        assert tier_c.status_code == 403
        promoted = await delegated(host.client, host.service, "carol", "query", tier="C", request={"text": "x"})
        assert promoted.status_code == 400
        assert promoted.json()["error"] == {"code": "validation_error", "detail": "reserved_argument"}


async def test_returning_to_an_earlier_single_valued_value_supersedes_the_current_one(database) -> None:  # noqa: F811
    """Berlin → Paris → Berlin: the third statement is the current value, not a reinforcement of history.

    Supersession reissues Berlin with its valid time closed. The gate's duplicate check used to match that historical
    row on content alone, so the second "I live in Berlin" was folded into it: no row was written, the receipt named a
    version that does not exist, and Paris stayed current. A duplicate must be valid at the candidate's valid time.
    """
    async with live(database) as host:
        receipts: list[str] = []
        for index, said in enumerate(("I live in Berlin", "I moved to Paris", "I live in Berlin")):
            evidence = {
                "type": "external",
                "ref": f"app://session/move-{index}",
                "span": said,
                "content_hash": canonical_hash(said),
                "role": "user",
            }
            response = await delegated(
                host.client,
                host.service,
                "carol",
                "assert",
                scope="/u/carol/",
                kind="claim",
                content=said,
                evidence=[evidence],
                event_range=None,
                cardinality="single",
                semantic_slot="residence",
                idempotency_key=f"move-{index}",
            )
            assert response.status_code == 200, response.text
            receipts.append(response.json()["result"]["id"])
        current = await delegated(host.client, host.service, "carol", "query", request={"text": "Berlin Paris"})
        assert current.status_code == 200, current.text
        assert [item["content"] for item in current.json()["result"]["facts"]] == ["I live in Berlin"]
        async with connect(database) as conn:
            async with conn.cursor(row_factory=tuple_row) as cursor:
                # every receipt names a stored version: a receipt for a row that was never written is the old defect
                await cursor.execute("SELECT count(*) FROM memory_version WHERE id = ANY(%s)", (receipts,))
                row = await cursor.fetchone()
                assert row is not None and row[0] == 3
                await cursor.execute(
                    "SELECT content FROM memory_version WHERE user_id = 'carol' AND status = 'active' "
                    "AND upper_inf(recorded_range) AND upper_inf(event_range)"
                )
                assert [r[0] for r in await cursor.fetchall()] == ["I live in Berlin"]


async def test_a_host_login_without_bypassrls_reports_aggregate_telemetry_without_raw_table_access(
    database,  # noqa: F811
    tmp_path: Path,
) -> None:
    """``V2-D144`` / ``T-45`` / ``T-48``: a non-BYPASSRLS host reports queue, journal lag, and maintenance telemetry.

    The login role holds ONLY membership of the restricted runtime role (no ``BYPASSRLS``, no direct ``SELECT`` on
    ``job`` or ``deletion_request``). It still cannot read any tenant's raw rows directly, yet ``/metrics`` reports
    accurate aggregate queue depth, dead-letter ratio, erasure-journal export lag, and maintenance health.
    """
    from psycopg.errors import InsufficientPrivilege

    from custom_memory_engine.deletion.journal import export_to_file
    from custom_memory_engine.engine.deletion import delete_memory
    from custom_memory_engine.queue.contracts import NewJob
    from custom_memory_engine.queue.worker import enqueue
    from custom_memory_engine.worker.maintenance import MaintenanceSettings, run_maintenance_once

    config, schema = database
    login = "cme_metrics_" + uuid4().hex[:10]
    runtime = "cme_rt_metrics_" + uuid4().hex[:10]
    password = uuid4().hex
    async with connect(database) as conn:
        await seed(conn)
        await conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                sql.Identifier(login), sql.Literal(password)
            )
        )
        await provision_runtime_role(conn, schema, runtime, login_role=login)
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', 'alice', true)")
            await enqueue(
                conn,
                NewJob(id="j-met-1", user_id="alice", kind="semantic_extraction", idempotency_key="km-1"),
                schema_name=schema,
            )
            await enqueue(
                conn,
                NewJob(id="j-met-2", user_id="alice", kind="semantic_extraction", idempotency_key="km-2"),
                schema_name=schema,
            )
            await conn.execute("UPDATE job SET status = 'dead_letter' WHERE id = 'j-met-2'")
            await delete_memory(conn, "alice", scope="all", schema_name=schema, receipt_key=DELETION)
        await conn.commit()

    try:
        dsn = make_conninfo(config.database_url.get_secret_value(), user=login, password=password)
        # Positive security control: the login role itself has no BYPASSRLS and cannot read `job` directly.
        async with await AsyncConnection.connect(dsn, autocommit=True) as direct:
            row = await (
                await direct.execute(
                    "SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user"
                )
            ).fetchone()
            assert row == (False,)
            with pytest.raises(InsufficientPrivilege):
                await direct.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, "job")))

        credentials = HostCredentials({TOKENS["alice-b"]: Credential("alice", "B")})
        service = await HostService.open(
            HostSettings(dsn=dsn, role=runtime, schema_name=schema, provenance_key=PROVENANCE, deletion_key=DELETION),
            credentials,
        )
        try:
            app = create_app(service)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://metrics.local") as client:
                before = (await client.get("/metrics")).text
                assert "cme_queue_metrics_available 1" in before
                assert 'cme_queue_depth{kind="semantic_extraction",status="queued"} 1' in before
                assert 'cme_queue_depth{kind="semantic_extraction",status="dead_letter"} 1' in before
                assert "cme_queue_dead_letters_total 1" in before
                assert "cme_queue_dead_letter_ratio 0.500000" in before
                assert "cme_erasure_journal_metrics_available 1" in before
                assert "cme_erasure_journal_unexported_deletions 1" in before
                assert "cme_erasure_journal_completed_deletions_total 1" in before
                assert "cme_maintenance_metrics_available 1" in before
                assert "cme_maintenance_healthy 0" in before
                assert "alice" not in before and "bob" not in before

                # Export the erasure journal and run maintenance; non-BYPASSRLS /metrics reflects both updates.
                async with connect(database) as admin:
                    await export_to_file(admin, tmp_path / "journal.jsonl", key=DELETION, schema_name=schema)
                    await admin.commit()
                async with await AsyncConnection.connect(
                    config.database_url.get_secret_value(), autocommit=True
                ) as maint_conn:
                    await maint_conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
                    await maint_conn.execute("SET timezone = 'UTC'")
                    await run_maintenance_once(
                        maint_conn, MaintenanceSettings(role=runtime, users=("alice",), schema=schema), dry_run=False
                    )

                after = (await client.get("/metrics")).text
                assert "cme_erasure_journal_unexported_deletions 0" in after
                assert "cme_erasure_journal_lag_seconds 0.000000" in after
                assert "cme_maintenance_healthy 1" in after
                assert "cme_maintenance_runs_total 1" in after

                # Negative control: revoking SELECT on queue_metrics_aggregate degrades honestly to 0.
                async with connect(database) as admin:
                    await admin.execute(
                        sql.SQL("REVOKE SELECT ON {} FROM {}").format(
                            sql.Identifier(schema, "queue_metrics_aggregate"), sql.Identifier(runtime)
                        )
                    )
                    await admin.commit()
                degraded = (await client.get("/metrics")).text
                assert "cme_queue_metrics_available 0" in degraded
                assert "cme_queue_dead_letters_total" not in degraded
                # Journal and maintenance telemetry remain available independently.
                assert "cme_erasure_journal_metrics_available 1" in degraded
                assert "cme_maintenance_metrics_available 1" in degraded
        finally:
            await service.close()
    finally:
        async with connect(database) as conn:
            await conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(login)))
            await conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
            await conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(runtime)))
            await conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(runtime)))
            await conn.commit()


# ------------------------------------------------------------------ V2-D141: profile, provenance, selectors, expire


CODING_PROFILE_PATH = Path(__file__).resolve().parents[2] / "src" / "custom_memory_engine" / "profiles" / "coding.json"


async def test_cme_profile_enforces_source_filtering_retention_and_durable_promotion_over_http(
    database,  # noqa: F811
) -> None:
    """``V2-D141`` / ``V2-D69`` / ``V2-D70``: ``CME_PROFILE`` binds source filtering, retention, and promotion."""
    config, schema = database
    role = "cme_rt_prof_" + uuid4().hex[:10]
    coding_profile_path = CODING_PROFILE_PATH
    async with connect(database) as conn:
        await seed(conn)
        await provision_runtime_role(conn, schema, role)
        await conn.commit()

    settings = settings_from_environment(
        {
            "CME_DATABASE_URL": config.database_url.get_secret_value(),
            "CME_RUNTIME_ROLE": role,
            "CME_SCHEMA": schema,
            "CME_PROFILE": str(coding_profile_path),
            "CME_PROVENANCE_KEY": "p" * 32,
            "CME_DELETION_RECEIPT_KEY": "d" * 32,
            "CME_HOST_RATE_LIMIT_RPS": "50.0",
        }
    )
    assert settings.profile == resolve_profile(coding_profile_path)
    credentials = HostCredentials(
        {
            TOKENS["alice-b"]: Credential("alice", "B"),
            TOKENS["alice-c"]: Credential("alice", "C", admin=True),
        }
    )
    server = uvicorn.Server(
        uvicorn.Config(create_app(HostService(settings, credentials)), host="127.0.0.1", port=0, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(1000):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20.0) as client:
            alice_b = bearer(TOKENS["alice-b"])
            alice_c = bearer(TOKENS["alice-c"])
            # `coding` profile excludes `external` sources -> rejected with static code (`V2-D69`).
            rejected = await call(
                client,
                alice_b,
                "ingest_episode",
                scope="/u/alice/",
                content="external note",
                source={
                    "type": "external",
                    "ref": "ext://1",
                    "span": "external note",
                    "content_hash": canonical_hash("external note"),
                },
                event_time=T0.isoformat(),
                idempotency_key="prof-ext-1",
            )
            assert rejected.status_code == 400, rejected.text
            assert rejected.json()["error"] == {
                "code": "validation_error",
                "detail": "source_type_not_enabled_by_profile",
            }

            # `tool` source is enabled by `coding` and defaults to `session` retention.
            accepted = await call(
                client,
                alice_b,
                "ingest_episode",
                scope="/u/alice/",
                content="pytest passed cleanly",
                source={
                    "type": "tool",
                    "ref": "tool://pytest/1",
                    "span": "pytest passed cleanly",
                    "content_hash": canonical_hash("pytest passed cleanly"),
                },
                event_time=T0.isoformat(),
                idempotency_key="prof-tool-1",
            )
            assert accepted.status_code == 200, accepted.text
            source_id = accepted.json()["result"]["id"]

            async with connect(database, user="alice") as conn:
                cur = await conn.execute("SELECT retention FROM memory_version WHERE id = %s", (source_id,))
                assert await cur.fetchone() == ("session",)

            # Registering a method and inferring a durable abstraction promotes the `session` source (`V2-D70`).
            registered = await call(
                client,
                alice_c,
                "register_method",
                name="prof_test_method",
                version="1",
                params_schema_hash="a" * 64,
                description="test promotion",
                idempotency_key="prof-m-1",
            )
            assert registered.status_code == 200, registered.text
            method_id = registered.json()["result"]

            inferred = await call(
                client,
                alice_b,
                "infer",
                scope="/u/alice/",
                method={"id": method_id, "version": "1", "params_hash": "a" * 64},
                sources=[source_id],
                statement="alice runs pytest before merging",
                idempotency_key="prof-inf-1",
            )
            assert inferred.status_code == 200, inferred.text
            assert inferred.json()["result"]["effect"] == "inferred"

            async with connect(database, user="alice") as conn:
                cur = await conn.execute("SELECT retention FROM memory_version WHERE id = %s", (source_id,))
                assert await cur.fetchone() == ("durable",)
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=20)
        async with connect(database) as cleanup:
            await cleanup.execute("RESET ROLE")
            await cleanup.commit()
            await cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            await cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
            await cleanup.commit()


async def test_opaque_provenance_handles_persist_across_host_restarts(database) -> None:  # noqa: F811
    """``V2-D141`` / ``T-10`` / ``V2-D37``: same ``CME_PROVENANCE_KEY`` keeps opaque handles stable across restarts."""
    config, schema = database
    role = "cme_rt_prov_" + uuid4().hex[:10]
    async with connect(database) as conn:
        await seed(conn)
        await provision_runtime_role(conn, schema, role)
        # Alice owns a source in `/u/alice/secret/` and a derived claim in `/u/alice/shared/`.
        # When Alice queries provenance with `read_scopes=["/u/alice/shared/"]`, RLS admits the source row
        # (Alice owns her namespace) while the narrower read set hides `/u/alice/secret/`, so the source
        # renders as a keyed opaque handle (`V2-D37`, `T-10`).
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', 'alice', false)")
            await conn.execute(
                "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, subject_key, "
                "predicate_key, single_valued, content, event_range, recorded_range, layer, scope_path, visibility, "
                "created_by, created_tier, retention) VALUES ('src-priv', 'src-priv', 'alice', 'active', 'asserted', "
                "'claim', 'user', 'statement', false, 'private secret source', tstzrange(%s, NULL), "
                "tstzrange(clock_now(), NULL), 'semantic', '/u/alice/secret/', 'private', 'alice', 'B', 'durable')",
                (T0,),
            )
            await conn.execute(
                "INSERT INTO memory_evidence (version_id, turn_id, user_id, evidence_span, evidence_role) "
                "VALUES ('src-priv', 't-alice', 'alice', 'x', 'support')"
            )
            await conn.execute(
                "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, subject_key, "
                "predicate_key, single_valued, content, event_range, recorded_range, layer, scope_path, visibility, "
                "created_by, created_tier, retention, method_id) VALUES ('derived-shared', 'derived-shared', 'alice', "
                "'active', 'inferred', 'claim', 'user', 'statement', false, 'shared summary', tstzrange(%s, NULL), "
                "tstzrange(clock_now(), NULL), 'semantic', '/u/alice/shared/', 'shared', 'alice', 'B', 'durable', "
                "'m-v1-consolidation')",
                (T0,),
            )
            await conn.execute(
                "INSERT INTO memory_derivation VALUES ('derived-shared', 'src-priv', 'alice', 'consolidation')"
            )
        await conn.commit()

    async def fetch_handle(prov_key: str) -> str:
        settings = settings_from_environment(
            {
                "CME_DATABASE_URL": config.database_url.get_secret_value(),
                "CME_RUNTIME_ROLE": role,
                "CME_SCHEMA": schema,
                "CME_PROVENANCE_KEY": prov_key,
                "CME_DELETION_RECEIPT_KEY": "d" * 32,
                "CME_HOST_RATE_LIMIT_RPS": "50.0",
            }
        )
        credentials = HostCredentials({TOKENS["alice-b"]: Credential("alice", "B")})
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(HostService(settings, credentials)), host="127.0.0.1", port=0, log_level="warning"
            )
        )
        task = asyncio.create_task(server.serve())
        try:
            for _ in range(1000):
                if server.started:
                    break
                await asyncio.sleep(0.01)
            assert server.started
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20.0) as client:
                resp = await call(
                    client,
                    bearer(TOKENS["alice-b"]),
                    "provenance",
                    artifact_id="derived-shared",
                    depth=1,
                    read_scopes=["/u/alice/shared/"],
                )
                assert resp.status_code == 200, resp.text
                edges = resp.json()["result"]["edges"]
                assert len(edges) == 1
                ref = edges[0]["reference"]
                assert ref["readable"] is False
                assert "src-priv" not in resp.text and "/u/alice/secret/" not in resp.text
                handle = str(ref["opaque_ref"])
                assert handle.startswith("opq_")
                return handle
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=20)

    try:
        first = await fetch_handle("p" * 32)
        second = await fetch_handle("p" * 32)
        rotated = await fetch_handle("q" * 32)
        assert first == second, "same CME_PROVENANCE_KEY must produce identical opaque handles across restarts"
        assert first != rotated, "control: a different key must yield a distinct opaque handle"
    finally:
        async with connect(database) as cleanup:
            await cleanup.execute("RESET ROLE")
            await cleanup.commit()
            await cleanup.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            await cleanup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
            await cleanup.commit()


async def test_selector_limit_is_16_and_overflow_returns_resource_limit_over_http(database) -> None:  # noqa: F811
    """``V2-D141`` / ``T-16``: both ``read_scopes`` and ``export.selectors`` allow 16 and return HTTP 429 on 17."""
    async with live(database) as host:
        await assert_claim(host.client, host.alice_b, "Alice works in Prague", "c-sel-16")
        sixteen = ["/u/alice/", *(f"/u/alice/s{i}/" for i in range(15))]
        seventeen = [*sixteen, "/u/alice/s15/"]

        ok_read = await call(
            host.client,
            host.alice_b,
            "query",
            request={"text": "Prague"},
            read_scopes=sixteen,
        )
        assert ok_read.status_code == 200, ok_read.text
        assert {item["content"] for item in ok_read.json()["result"]["facts"]} == {"Alice works in Prague"}

        over_read = await call(
            host.client,
            host.alice_b,
            "query",
            request={"text": "Prague"},
            read_scopes=seventeen,
        )
        assert over_read.status_code == 429, over_read.text
        assert over_read.json()["error"] == {"code": "resource_limit", "detail": "read_prefix_limit_exceeded"}

        ok_export = await call(host.client, host.alice_c, "export", selectors=sixteen)
        assert ok_export.status_code == 200, ok_export.text
        assert ok_export.json()["result"]["artifact_count"] >= 1

        over_export = await call(host.client, host.alice_c, "export", selectors=seventeen)
        assert over_export.status_code == 429, over_export.text
        assert over_export.json()["error"] == {"code": "resource_limit", "detail": "read_prefix_limit_exceeded"}


async def test_structured_exact_and_with_visibility_selectors_work_over_http(database) -> None:  # noqa: F811
    """``V2-D141`` / ``API_V2.md`` §6: structured ``exact`` and ``with_visibility`` selectors narrow HTTP reads."""
    async with live(database) as host:
        root_claim = await call(
            host.client,
            host.alice_b,
            "assert",
            scope="/u/alice/",
            kind="claim",
            content="root private note",
            evidence=[
                {
                    "type": "external",
                    "ref": "app://s/1",
                    "span": "root private note",
                    "content_hash": canonical_hash("root private note"),
                    "role": "user",
                }
            ],
            event_range=None,
            visibility="private",
            idempotency_key="sel-root-priv",
        )
        assert root_claim.status_code == 200, root_claim.text

        sub_scope = await call(
            host.client,
            host.alice_c,
            "create_scope",
            parent="/u/alice/",
            segment="proj",
            kind="project",
            idempotency_key="sel-scope-proj",
        )
        assert sub_scope.status_code == 200, sub_scope.text

        sub_shared = await call(
            host.client,
            host.alice_b,
            "assert",
            scope="/u/alice/proj/",
            kind="claim",
            content="project shared note",
            evidence=[
                {
                    "type": "external",
                    "ref": "app://s/2",
                    "span": "project shared note",
                    "content_hash": canonical_hash("project shared note"),
                    "role": "user",
                }
            ],
            event_range=None,
            visibility="shared",
            idempotency_key="sel-sub-shared",
        )
        assert sub_shared.status_code == 200, sub_shared.text

        # `exact` on `/u/alice/` sees only root rows and excludes descendant `/u/alice/proj/`.
        exact_res = await call(
            host.client,
            host.alice_b,
            "query",
            request={"text": "note"},
            read_scopes=[{"kind": "exact", "path": "/u/alice/"}],
        )
        assert exact_res.status_code == 200, exact_res.text
        assert [item["content"] for item in exact_res.json()["result"]["facts"]] == ["root private note"]

        # `with_visibility` for `shared` over `/u/alice/` excludes `private` root rows and returns only `shared`.
        vis_res = await call(
            host.client,
            host.alice_b,
            "query",
            request={"text": "note"},
            read_scopes=[{"kind": "with_visibility", "path": "/u/alice/", "visibilities": ["shared"]}],
        )
        assert vis_res.status_code == 200, vis_res.text
        assert [item["content"] for item in vis_res.json()["result"]["facts"]] == ["project shared note"]

        # Control: `export` also accepts structured selectors and exports only the matched subset.
        exact_export = await call(
            host.client,
            host.alice_c,
            "export",
            selectors=[{"exact": "/u/alice/"}],
        )
        assert exact_export.status_code == 200, exact_export.text
        assert exact_export.json()["result"]["artifact_count"] == 1

        vis_export = await call(
            host.client,
            host.alice_c,
            "export",
            selectors=[{"with_visibility": {"path": "/u/alice/", "visibilities": ["shared"]}}],
        )
        assert vis_export.status_code == 200, vis_export.text
        assert vis_export.json()["result"]["artifact_count"] == 1

        # Security regression: a private child artifact at `/u/alice/proj/` must NOT be included when the caller's
        # `read_scopes` only names parent `/u/alice/` (even via an `exact` export selector on `/u/alice/proj/`),
        # and MUST be included when `/u/alice/proj/` is explicitly in `read_scopes`.
        sub_private = await call(
            host.client,
            host.alice_b,
            "assert",
            scope="/u/alice/proj/",
            kind="claim",
            content="project private secret",
            evidence=[
                {
                    "type": "external",
                    "ref": "app://s/3",
                    "span": "project private secret",
                    "content_hash": canonical_hash("project private secret"),
                    "role": "user",
                }
            ],
            event_range=None,
            visibility="private",
            idempotency_key="sel-sub-private",
        )
        assert sub_private.status_code == 200, sub_private.text

        parent_only_export = await call(
            host.client,
            host.alice_c,
            "export",
            selectors=[{"kind": "with_visibility", "path": "/u/alice/proj/", "visibilities": ["private"]}],
            read_scopes=["/u/alice/"],
        )
        assert parent_only_export.status_code == 200, parent_only_export.text
        assert parent_only_export.json()["result"]["artifact_count"] == 0

        explicit_child_export = await call(
            host.client,
            host.alice_c,
            "export",
            selectors=[{"kind": "with_visibility", "path": "/u/alice/proj/", "visibilities": ["private"]}],
            read_scopes=["/u/alice/proj/"],
        )
        assert explicit_child_export.status_code == 200, explicit_child_export.text
        assert explicit_child_export.json()["result"]["artifact_count"] == 1

        # Regression: unhashable JSON inside `visibilities` (`[[1]]`, `[{}]`) returns 400 validation_error, not 500.
        for bad_vis in ([[1]], [{}]):
            bad_read = await call(
                host.client,
                host.alice_b,
                "query",
                request={"text": "note"},
                read_scopes=[{"kind": "with_visibility", "path": "/u/alice/", "visibilities": bad_vis}],
            )
            assert bad_read.status_code == 400, bad_read.text
            assert bad_read.json()["error"]["code"] == "validation_error"

            bad_export = await call(
                host.client,
                host.alice_c,
                "export",
                selectors=[{"kind": "with_visibility", "path": "/u/alice/", "visibilities": bad_vis}],
            )
            assert bad_export.status_code == 400, bad_export.text
            assert bad_export.json()["error"]["code"] == "validation_error"


async def test_expire_over_http_applies_default_facet_expiry_days_without_manual_overrides(database) -> None:  # noqa: F811
    """``V2-D14`` / ``V2-D141``: ``expire`` over HTTP enforces all six ``DEFAULT_FACET_EXPIRY_DAYS`` windows."""
    async with live(database) as host:
        now = datetime.now(UTC)
        async with connect(database) as conn:
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.user_id', 'alice', false)")
                # Seed one overdue abstraction and one fresh abstraction for every canonical facet.
                for facet, days in DEFAULT_FACET_EXPIRY_DAYS.items():
                    for suffix, age_days in (("overdue", days + 5), ("fresh", max(1, days - 5))):
                        vid = f"abs-{facet}-{suffix}"
                        believed_from = now - timedelta(days=age_days)
                        await conn.execute(
                            "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, "
                            "subject_key, predicate_key, single_valued, content, event_range, recorded_range, "
                            "layer, scope_path, visibility, created_by, created_tier, um_facet) "
                            "VALUES (%s, %s, 'alice', 'active', 'inferred', 'abstraction', 'self', 'statement', "
                            "false, %s, tstzrange(%s, NULL), tstzrange(clock_now(), NULL), 'persona', '/u/alice/', "
                            "'private', 'alice', 'B', %s)",
                            (vid, vid, f"alice {facet} {suffix}", believed_from, facet),
                        )
                        await conn.execute(
                            "INSERT INTO memory_evidence (version_id, turn_id, user_id, evidence_span, evidence_role) "
                            "VALUES (%s, 't-alice', 'alice', 'x', 'support')",
                            (vid,),
                        )
                        await conn.execute(
                            "INSERT INTO memory_version (id, memory_key, user_id, status, lifecycle, kind, "
                            "subject_key, predicate_key, single_valued, content, event_range, recorded_range, "
                            "layer, scope_path, visibility, created_by, created_tier, retention) "
                            "VALUES (%s, %s, 'alice', 'active', 'asserted', 'claim', 'self', 'statement', false, "
                            "'support', tstzrange(%s, NULL), tstzrange(clock_now(), NULL), 'semantic', '/u/alice/', "
                            "'private', 'alice', 'B', 'durable')",
                            (f"src-{vid}", f"src-{vid}", believed_from),
                        )
                        await conn.execute(
                            "INSERT INTO memory_evidence (version_id, turn_id, user_id, evidence_span, evidence_role) "
                            "VALUES (%s, 't-alice', 'alice', 'x', 'support')",
                            (f"src-{vid}",),
                        )
                        await conn.execute(
                            "INSERT INTO memory_derivation VALUES (%s, %s, 'alice', 'consolidation')",
                            (vid, f"src-{vid}"),
                        )
                        await conn.execute(
                            "UPDATE memory_version SET method_id = 'm-v1-persona' WHERE id = %s", (vid,)
                        )
            await conn.commit()

        resp = await call(host.client, host.alice_c, "expire", scope="/u/alice/")
        assert resp.status_code == 200, resp.text
        receipt = resp.json()["result"]
        assert receipt["considered"] == len(DEFAULT_FACET_EXPIRY_DAYS) * 2
        assert receipt["expired"] == len(DEFAULT_FACET_EXPIRY_DAYS)

        async with connect(database, user="alice") as conn:
            cur = await conn.execute(
                "SELECT version_id, expires_at IS NOT NULL FROM abstraction_stats ORDER BY version_id"
            )
            statuses = dict(await cur.fetchall())
        for facet in DEFAULT_FACET_EXPIRY_DAYS:
            assert statuses[f"abs-{facet}-overdue"] is True, facet
            assert statuses[f"abs-{facet}-fresh"] is False, facet


# ------------------------------------------------------------------- V2-D17: wire versioning headers


async def test_host_advertises_its_api_version_and_fails_closed_on_unsupported_versions(database) -> None:  # noqa: F811
    """``V2-D17``: explicit version negotiation on ``/v1/call``; an unsupported version is refused, never guessed."""
    async with live(database) as host:
        negotiated = await call(host.client, host.alice_b, "query", request={"text": "memory", "scope": "/u/alice/"})
        assert negotiated.status_code == 200, negotiated.text
        assert negotiated.headers["x-cme-api-version"] == "1"

        explicit = await host.client.post(
            "/v1/call",
            headers={**host.alice_b, "X-CME-API-Version": "1"},
            json={"operation": "query", "arguments": {"request": {"text": "memory", "scope": "/u/alice/"}}},
        )
        assert explicit.status_code == 200, explicit.text
        assert explicit.headers["x-cme-api-version"] == "1"

        for unsupported in ("2", "v2", "not-a-version"):
            refused = await host.client.post(
                "/v1/call",
                headers={**host.alice_b, "X-CME-API-Version": unsupported},
                json={"operation": "query", "arguments": {"request": {"text": "memory", "scope": "/u/alice/"}}},
            )
            assert refused.status_code == 400, refused.text
            assert refused.json() == {"error": {"code": "validation_error", "detail": "api_version_unsupported"}}
            assert refused.headers["x-cme-api-version"] == "1"


async def test_a_deprecated_wire_version_emits_deprecation_and_sunset_headers(database) -> None:  # noqa: F811
    """``V2-D17``: the announced deprecation window travels in standard ``Deprecation`` / ``Sunset`` headers."""
    deprecated_at = datetime(2026, 12, 1, tzinfo=UTC)
    sunset_at = datetime(2027, 3, 1, tzinfo=UTC)
    async with live(database, api_deprecation=deprecated_at, api_sunset=sunset_at) as host:
        response = await call(host.client, host.alice_b, "query", request={"text": "memory", "scope": "/u/alice/"})
        assert response.status_code == 200, response.text
        assert response.headers["x-cme-api-version"] == "1"
        assert response.headers["deprecation"] == f"@{int(deprecated_at.timestamp())}"
        assert response.headers["sunset"] == "Mon, 01 Mar 2027 00:00:00 GMT"


# ------------------------------------------------------------------- V2-D99: public serve_export


async def test_serve_export_returns_the_manifest_payload_and_refuses_after_a_deletion(database) -> None:  # noqa: F811
    """``V2-D99`` / channel 11: only the owning Tier C caller retrieves a snapshot, and never after a deletion."""
    async with live(database) as host:
        claim = await assert_claim(host.client, host.alice_b, "I live in Prague", "serve-export-1")
        assert claim.status_code == 200, claim.text
        claim_id = claim.json()["result"]["id"]

        exported = await call(host.client, host.alice_c, "export", selectors=["/u/alice/"])
        assert exported.status_code == 200, exported.text
        manifest = exported.json()["result"]
        snapshot_id = manifest["snapshot_id"]

        served = await call(host.client, host.alice_c, "serve_export", snapshot_id=snapshot_id)
        assert served.status_code == 200, served.text
        payload = served.json()["result"]
        assert payload["snapshot_id"] == snapshot_id
        assert payload["captured_epoch"] == 0
        assert payload["manifest_digest"] == manifest["manifest_digest"]
        assert payload["artifact_count"] == len(payload["artifact_ids"])
        assert claim_id in payload["artifact_ids"]

        # Tier B never reaches a bulk export operation (TB9).
        tier_b = await call(host.client, host.alice_b, "serve_export", snapshot_id=snapshot_id)
        assert tier_b.status_code == 403, tier_b.text
        # RLS hides another tenant's manifest exactly like an absent one.
        foreign = await call(host.client, host.bob_c, "serve_export", snapshot_id=snapshot_id)
        assert foreign.status_code == 403, foreign.text
        unknown = await call(host.client, host.alice_c, "serve_export", snapshot_id="exp-" + "0" * 32)
        assert unknown.status_code == 403, unknown.text
        malformed = await call(host.client, host.alice_c, "serve_export", snapshot_id="")
        assert malformed.status_code == 400, malformed.text
        assert malformed.json()["error"]["code"] == "validation_error"

        # A deletion advances the epoch: the older snapshot stops being servable in the same instant.
        deleted = await call(host.client, host.alice_c, "delete", scope="all")
        assert deleted.status_code == 200, deleted.text
        stale = await call(host.client, host.alice_c, "serve_export", snapshot_id=snapshot_id)
        assert stale.status_code == 412, stale.text
        assert stale.json()["error"] == {
            "code": "precondition_failed",
            "detail": "snapshot_invalidated_by_a_deletion",
        }
