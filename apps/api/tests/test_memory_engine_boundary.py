"""The memory-engine boundary: the app talks to ChronaMind, not to ``mem0ai`` (``V2-D93``).

The app and the engine run on different interpreters on purpose, so the boundary is a wire contract rather than an
import. These tests hold both halves of that contract:

* the client sends the engine's own public operations, in the delegating envelope ``{operation, principal, arguments}``,
  with the arguments the engine accepts;
* the rendering keeps the four channels' *epistemic labels*, and renders a recorded turn (an ``episode``) as earlier
  conversation rather than as a known fact, because a flat list of "memories" is the defect the engine exists to remove;
* a user message is single-valued only when the slot classifier names its slot (``V2-D115``), and classifications are
  replayed from a bounded identity cache across whole-history resends (``V2-D121``);
* nothing is cached: a second search reflects the engine's current answer (``V2-D116``);
* nothing on the agent's path imports ``mem0ai`` any more, and a deployment that configures no engine gets no
  long-term memory rather than a silent fallback;
* the content hash this module computes is the engine's canonical form, so a replay on the other side matches.

These run without a server. The same contract against a real engine host and database is
``tests/integration/test_app_engine_boundary.py``.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Sequence
from typing import Any

import httpx
import pytest

from app.core.config import settings
from app.services.memory_engine import MemoryEngineClient, _render, canonical_hash
from app.services.memory_slots import MULTI, NullSlotClassifier, SlotClassification
from tests.slot_fakes import ASKED, current, recorded_classifier

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the async tests on asyncio: the app's own event loop, not trio's."""
    return "asyncio"


def transport(handler) -> httpx.MockTransport:  # type: ignore[no-untyped-def]
    """A mock transport that records every request and answers with ``handler(request, body)``."""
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


async def test_search_sends_the_engines_own_query_operation(configured) -> None:  # type: ignore[no-untyped-def]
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


async def test_a_hypothesis_is_labelled_and_a_conflict_is_shown_as_unresolved(configured) -> None:  # type: ignore[no-untyped-def]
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


async def test_an_anonymous_session_gets_no_long_term_memory_and_no_request(configured) -> None:  # type: ignore[no-untyped-def]
    """A shared partition would leak one caller's facts into another's prompt."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    assert await client.search(None, "anything") == ""
    assert recorder.requests == []


async def test_add_records_the_turn_before_it_asserts_a_claim(configured) -> None:  # type: ignore[no-untyped-def]
    """Ordering is the fast lane: the turn is durable even if the claim write fails."""
    recorder = Recorder()
    classifier, _ = recorded_classifier({"I moved to Berlin last spring": current("residence", "Berlin")})
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    await client.add(
        "alice",
        [
            {"role": "user", "content": "I moved to Berlin last spring"},
            {"role": "assistant", "content": "Noted"},
        ],
    )

    # both turns are recorded (each is durable and deletable); only the user's becomes a claim, and it does so right
    # after its own episode, so that episode is the evidence the claim cites
    assert recorder.operations() == ["ingest_episode", "assert", "ingest_episode"]
    episode = recorder.requests[0][1]["arguments"]
    assert episode["source"]["type"] == "external"
    assert episode["source"]["content_hash"] == canonical_hash("I moved to Berlin last spring")
    assert {body["principal"] for _, body in recorder.requests} == {"alice"}
    assert all("tier" not in body for _, body in recorder.requests)
    claim = recorder.requests[1][1]["arguments"]
    # a clear change of residence is single-valued with its slot, so the engine supersedes the previous one (V2-D115)
    assert (claim["cardinality"], claim["semantic_slot"]) == ("single", "residence")
    assert claim["evidence"][0]["content_hash"] == canonical_hash("I moved to Berlin last spring")
    # the app keeps the transcript, so it is the one that says who spoke: without this the engine quarantines the
    # claim as third-party evidence (V2-D96), which would make long-term memory write-only
    assert claim["evidence"][0]["role"] == "user"
    assert episode["source"]["role"] == "user"


async def test_temporal_context_and_external_evidence_preserve_the_speaker(
    configured: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "MEMORY_SLOT_TEMPORAL_ROUTING", True)
    recorder = Recorder()
    contexts: list[tuple[str, ...]] = []

    class RecordingClassifier:
        async def classify(self, message: str, context: Sequence[str]) -> SlotClassification:
            contexts.append(tuple(context))
            return MULTI

    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=RecordingClassifier())
    history = [{"role": role, "content": role + " text"} for role in ("user", "system", "tool", "assistant", "user")]
    await client.add("alice", history, session_id="s1")
    assert contexts == [(), ("user: user text", "assistant: assistant text")]
    episodes = [body["arguments"]["source"] for _, body in recorder.requests if body["operation"] == "ingest_episode"]
    assert [source.get("role") for source in episodes] == ["user", "system", None, "assistant", "user"]
    assert all(source["type"] == "external" for source in episodes)


async def test_a_message_that_is_not_a_clear_state_update_is_multi_and_names_no_slot(configured) -> None:  # type: ignore[no-untyped-def]
    """A single-valued claim without a slot would be exclusive with every other one, so ``multi`` sends no slot."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    await client.add("alice", [{"role": "user", "content": "I visited Paris last year and loved it"}])

    claim = recorder.requests[1][1]["arguments"]
    assert claim["cardinality"] == "multi"
    assert "semantic_slot" not in claim


async def test_classifications_are_replayed_for_whole_history_resends(configured) -> None:  # type: ignore[no-untyped-def]
    """Each user message is classified once, then its decision is replayed by identity on later history resends."""
    recorder = Recorder()
    classifier, model = recorded_classifier(
        {"أنا ساكن في برلين": current("residence", "برلين"), "انتقلت إلى باريس": current("residence", "باريس")}
    )
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    await client.add(
        "alice",
        [
            {"role": "user", "content": "أنا ساكن في برلين"},
            {"role": "assistant", "content": "تمام"},
            {"role": "user", "content": "انتقلت إلى باريس"},
            {"role": "assistant", "content": "مبروك"},
        ],
        session_id="s-1",
    )

    assert model.asked == ["أنا ساكن في برلين", "انتقلت إلى باريس"]
    first_asserts = [body["arguments"] for _, body in recorder.requests if body.get("operation") == "assert"]
    assert [(claim["content"], claim["cardinality"], claim.get("semantic_slot")) for claim in first_asserts] == [
        ("أنا ساكن في برلين", "single", "residence"),
        ("انتقلت إلى باريس", "single", "residence"),
    ]
    before = len(model.asked)
    await client.add(
        "alice",
        [
            {"role": "user", "content": "أنا ساكن في برلين"},
            {"role": "assistant", "content": "تمام"},
            {"role": "user", "content": "انتقلت إلى باريس"},
            {"role": "assistant", "content": "مبروك"},
        ],
        session_id="s-1",
    )
    assert len(model.asked) == before


@pytest.mark.parametrize(("question", "reply"), [("Where do I live?", "Paris"), ("أين أسكن؟", "في باريس")])
async def test_a_question_is_recorded_as_conversation_but_never_asserted(
    configured, question: str, reply: str
) -> None:  # type: ignore[no-untyped-def]
    """#320: the question is an episode (the Conversation record), and no claim is written for it."""
    recorder = Recorder()
    classifier, model = recorded_classifier({question: ASKED})
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    await client.add(
        "alice",
        [{"role": "user", "content": question}, {"role": "assistant", "content": reply}],
        session_id="s-1",
    )

    assert model.asked == [question]
    assert recorder.operations() == ["ingest_episode", "ingest_episode"]
    assert [body["arguments"]["content"] for _, body in recorder.requests] == [question, reply]


async def test_a_resent_question_is_still_not_asserted_and_the_statements_around_it_are(configured) -> None:  # type: ignore[no-untyped-def]
    """J1 of the demo: Berlin, Paris, then "Where do I live?". Every later turn resends the whole history."""
    recorder = Recorder()
    classifier, model = recorded_classifier(
        {
            "I live in Berlin": current("residence", "Berlin"),
            "I moved to Paris last week": current("residence", "Paris"),
            "Where do I live?": ASKED,
            "I work at Siemens": current("employer", "Siemens"),
        }
    )
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    history: list[dict[str, str]] = []
    for said in ("I live in Berlin", "I moved to Paris last week", "Where do I live?", "I work at Siemens"):
        history += [{"role": "user", "content": said}, {"role": "assistant", "content": "ok"}]
        await client.add("alice", list(history), session_id="s-1")

    assert model.asked == ["I live in Berlin", "I moved to Paris last week", "Where do I live?", "I work at Siemens"]
    asserted = {body["arguments"]["content"] for _, body in recorder.requests if body.get("operation") == "assert"}
    assert asserted == {"I live in Berlin", "I moved to Paris last week", "I work at Siemens"}
    episodes = {
        body["arguments"]["content"] for _, body in recorder.requests if body.get("operation") == "ingest_episode"
    }
    assert "Where do I live?" in episodes


async def test_a_fresh_client_classifies_a_replayed_question_before_asserting(configured) -> None:  # type: ignore[no-untyped-def]
    """A process restart cannot turn a historical question into a claim."""
    recorder = Recorder()
    classifier, model = recorded_classifier({"Where do I live?": ASKED})
    first = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    await first.add("alice", [{"role": "user", "content": "Where do I live?"}], session_id="s-1")

    fresh_classifier, fresh_model = recorded_classifier({"Where do I live?": ASKED})
    fresh = MemoryEngineClient(transport=transport(recorder), slot_classifier=fresh_classifier)
    await fresh.add("alice", [{"role": "user", "content": "Where do I live?"}], session_id="s-1")

    assert model.asked == ["Where do I live?"]
    assert fresh_model.asked == ["Where do I live?"]
    assert [body["operation"] for _, body in recorder.requests] == ["ingest_episode", "ingest_episode"]


async def test_a_cache_eviction_reclassifies_a_replayed_question_before_asserting(
    configured, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    """Evicting a question's decision causes safe reclassification, never an implicit multi-valued claim."""
    import app.services.memory_engine as module

    monkeypatch.setattr(module, "_CLASSIFICATION_LIMIT", 1)
    recorder = Recorder()
    classifier, model = recorded_classifier(
        {"Where do I live?": ASKED, "I live in Berlin": current("residence", "Berlin")}
    )
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    history = [{"role": "user", "content": "Where do I live?"}, {"role": "user", "content": "I live in Berlin"}]
    await client.add("alice", history, session_id="s-1")
    await client.add("alice", [{"role": "user", "content": "Where do I live?"}], session_id="s-1")

    assert model.asked == ["Where do I live?", "I live in Berlin", "Where do I live?"]
    assert [(body["operation"], body["arguments"]["content"]) for _, body in recorder.requests] == [
        ("ingest_episode", "Where do I live?"),
        ("ingest_episode", "I live in Berlin"),
        ("assert", "I live in Berlin"),
        ("ingest_episode", "Where do I live?"),
    ]


async def test_question_classification_is_scoped_to_each_user_and_session(configured) -> None:  # type: ignore[no-untyped-def]
    """Control: each user's same historical question is classified independently."""
    recorder = Recorder()
    classifier, _ = recorded_classifier({"Where do I live?": ASKED})
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    await client.add("alice", [{"role": "user", "content": "Where do I live?"}], session_id="s-1")
    await client.add(
        "bob",
        [{"role": "user", "content": "Where do I live?"}, {"role": "user", "content": "hi"}],
        session_id="s-2",
    )

    asserted = [
        (body["principal"], body["arguments"]["content"])
        for _, body in recorder.requests
        if body.get("operation") == "assert"
    ]
    assert ("alice", "Where do I live?") not in asserted
    assert ("bob", "Where do I live?") not in asserted
    assert ("bob", "hi") in asserted


async def test_with_the_classifier_off_a_question_is_asserted_multi_as_before(configured) -> None:  # type: ignore[no-untyped-def]
    """The fallback is the behaviour before #320: nothing is withheld without a classifier's answer."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=NullSlotClassifier())
    await client.add("alice", [{"role": "user", "content": "Where do I live?"}])

    assert recorder.operations() == ["ingest_episode", "assert"]
    assert recorder.requests[1][1]["arguments"]["cardinality"] == "multi"


async def test_an_assistant_message_is_recorded_but_never_becomes_a_claim(configured) -> None:  # type: ignore[no-untyped-def]
    """An assistant's text is not evidence about the user."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    await client.add("alice", [{"role": "assistant", "content": "You live in Berlin"}])
    assert recorder.operations() == ["ingest_episode"]


# ------------------------------------------------------------------------------------------------------ no cache


async def test_a_second_search_reflects_the_engines_current_answer_and_never_a_cached_render(configured) -> None:  # type: ignore[no-untyped-def]
    """``V2-D116``: a rendered context is plaintext memory, so a client-side copy would outlive a deletion.

    The engine's answer changes between two identical searches (as it does after a deletion or a supersession); the
    second search must ask the engine again and render the new answer.
    """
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


async def test_an_engine_refusal_degrades_to_no_memory_and_never_raises(configured) -> None:  # type: ignore[no-untyped-def]
    """The host's error envelope (``{"error": {"code", "detail"}}`` with a 4xx) is a failure, not an empty answer."""

    def refuse(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": "validation_error", "detail": "principal_required"}})

    client = MemoryEngineClient(transport=transport(refuse))
    assert await client.search("alice", "where do I live") == ""
    assert await client.add("alice", [{"role": "user", "content": "I live in Berlin"}]) is None


async def test_a_response_without_the_result_envelope_renders_nothing(configured) -> None:  # type: ignore[no-untyped-def]
    """The host wraps every answer in ``result``; top-level channels are not the contract and are not read."""

    def unwrapped(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"facts": [{"kind": "claim", "content": "I live in Berlin"}]})

    client = MemoryEngineClient(transport=transport(unwrapped))
    assert await client.search("alice", "where do I live") == ""


async def test_an_unreachable_engine_degrades_to_no_memory_and_never_raises(configured) -> None:  # type: ignore[no-untyped-def]

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = MemoryEngineClient(transport=transport(fail))
    assert await client.search("alice", "where do I live") == ""
    assert await client.add("alice", [{"role": "user", "content": "x"}]) is None


async def test_an_unconfigured_deployment_has_no_memory_and_makes_no_request(unconfigured) -> None:  # type: ignore[no-untyped-def]
    """No silent fallback to mem0: 'not configured' means no long-term memory, not a weaker one."""
    recorder = Recorder()
    client = MemoryEngineClient(transport=transport(recorder))
    assert client.backend == "none"
    assert await client.search("alice", "q") == ""
    await client.add("alice", [{"role": "user", "content": "x"}])
    assert recorder.requests == []


async def test_a_pre_warm_failure_is_logged_and_swallowed(configured) -> None:  # type: ignore[no-untyped-def]
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = MemoryEngineClient(transport=transport(fail))
    assert await client.initialize() is None


# ---------------------------------------------------------------------------------------------- the shared contract


def test_the_content_hash_matches_the_engines_canonical_form() -> None:
    r"""``grounding.sources.canonical_hash``: NFC, ``\\r\\n``/``\\r`` -> ``\\n``, UTF-8, SHA-256.

    Duplicated rather than imported, because the two projects share no code. This is the test that keeps the
    duplication from drifting: both sides agree on these vectors.
    """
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


def test_a_message_repeated_after_the_history_is_cleared_is_a_new_claim() -> None:
    """`DELETE /messages` restarts the positions, so position alone would replay the pre-clear claim."""
    from app.services.memory_engine import _turn_id

    before = _turn_id("session-1", 0, "user", "I live in Berlin", 0)
    resent = _turn_id("session-1", 0, "user", "I live in Berlin", 0)
    after_clear = _turn_id("session-1", 0, "user", "I live in Berlin", 1)
    assert resent == before, "a resend of the same history replays instead of duplicating"
    assert after_clear != before, "the same words after a clear are a new statement"


def test_no_module_on_the_agents_path_imports_mem0() -> None:
    """The regression this phase exists to prevent: the agent running on the retired store."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    offenders = []
    for path in (root / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "from mem0" in text or "import mem0" in text:
            offenders.append(path.name)
    # exactly one memory client: the engine's. The mem0 client that shipped with the template is gone (T-43), so a
    # reintroduction is a failure rather than one module nobody imports.
    assert offenders == [], offenders
    assert not (root / "app/services/memory.py").exists()
    for path in (root / "app/core/langgraph/graph.py", root / "app/main.py"):
        assert "services.memory " not in path.read_text(encoding="utf-8"), path


def test_an_episode_is_earlier_conversation_never_a_known_fact() -> None:
    """The engine returns recorded turns in ``facts`` (``kind == "episode"``); only claims are "Known facts".

    An episode is verbatim, unattributed and never superseded: after "I live in Berlin" then "I moved to Paris" the
    Berlin turn is still a recorded turn, and an assistant's turn ("You live in Madrid") is one too.
    """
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


async def test_two_turns_of_one_session_write_in_order_even_when_the_first_classifies_slowly(configured) -> None:  # type: ignore[no-untyped-def]
    """Each turn's write is a background task; a slow classifier on turn 1 must not let turn 2's claim land first.

    Otherwise turn 1's single-valued Berlin claim is asserted after turn 2's Paris claim and supersedes it.
    """
    import asyncio

    recorder = Recorder()
    classifier, model = recorded_classifier(
        {"I live in Berlin": current("residence", "Berlin"), "I moved to Paris": current("residence", "Paris")}
    )
    release = asyncio.Event()
    classifying_first = asyncio.Event()
    answer = model.__call__

    async def slow_on_berlin(messages, config):  # type: ignore[no-untyped-def]
        if str(messages[-1].content).endswith("I live in Berlin"):
            classifying_first.set()
            await release.wait()
        return await answer(messages, config)

    classifier._extract = slow_on_berlin  # type: ignore[assignment]
    client = MemoryEngineClient(transport=transport(recorder), slot_classifier=classifier)
    first = [{"role": "user", "content": "I live in Berlin"}, {"role": "assistant", "content": "ok"}]
    second = [*first, {"role": "user", "content": "I moved to Paris"}]

    turn_one = asyncio.create_task(client.add("alice", first, session_id="s-1"))
    await asyncio.wait_for(classifying_first.wait(), timeout=5)
    turn_two = asyncio.create_task(client.add("alice", second, session_id="s-1"))
    try:
        await asyncio.sleep(0)
        assert [body.get("operation") for _, body in recorder.requests] == ["ingest_episode"]
    finally:
        release.set()
        await asyncio.gather(turn_one, turn_two)

    singles = [
        body["arguments"]["content"]
        for _, body in recorder.requests
        if body.get("operation") == "assert" and body["arguments"]["cardinality"] == "single"
    ]
    assert singles == ["I live in Berlin", "I live in Berlin", "I moved to Paris"]
    keys = [body["arguments"]["idempotency_key"] for _, body in recorder.requests if body.get("operation") == "assert"]
    assert keys[0] == keys[1] != keys[2]
    assert client._turn_locks == {}  # an idle session keeps no lock
