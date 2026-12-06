"""Bounded preference-capture development run through the ordinary FastAPI memory client."""

import json
import os
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Any

import httpx
import psycopg
import pytest
from langchain_core.messages import BaseMessage
from langchain_core.runnables.config import RunnableConfig
from psycopg import sql
from psycopg.rows import dict_row

from app.core.config import settings
from app.services.memory_engine import EngineCallError, MemoryEngineClient
from app.services.memory_slots import LLMSlotClassifier, PreferenceSlotExtraction
from tests.integration import test_app_engine_boundary as boundary
from tests.integration.test_app_engine_boundary import anyio_backend, configured, engine_host  # noqa: F401

from tests.live.preference_score import CASES, HISTORIES, digest, score

URL = "https://coarena.ai/api/v1/chat/completions"
MODEL = "gpt-6-luna"
MODE = os.getenv("MEMORY_ADD_LIVE_EVAL")
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.integration,
    pytest.mark.skipif(MODE not in {"1", "offline"}, reason="explicit live or offline study required"),
    pytest.mark.skipif(
        not boundary.DATABASE_URL or not boundary.ENGINE_PYTHON.exists(), reason="engine and PG required"
    ),
]


def recorded_http(request: httpx.Request) -> httpx.Response:
    """Offline transport exercises the full wire encoder/decoder with synthetic answers and no network."""
    body = json.loads(request.content)
    assert request.url == URL and body["model"] == MODEL
    assert (
        json.loads(body["messages"][0]["content"].split("\nJSON schema:\n")[-1])
        == PreferenceSlotExtraction.model_json_schema()
    )
    text = body["messages"][1]["content"].split("Message to label:\n")[-1]
    for history in HISTORIES.values():
        for literal, value, cue in history["turns"]:
            if text == literal:
                answer = dict(
                    slot="none",
                    value="",
                    temporal_status="current",
                    subject_is_speaker=True,
                    confidence=1,
                    preference_slot=history["slot"].removeprefix("app_preference_"),
                    preference_value=value,
                    scope="standing" if cue else "temporary",
                    supporting_clause=text,
                    default_cue=cue or "",
                    limiting_context="" if cue else text,
                )
                return httpx.Response(
                    200,
                    json=dict(
                        model=MODEL,
                        id="recorded",
                        usage={"total_tokens": 0},
                        choices=[dict(finish_reason="stop", message=dict(content=json.dumps(answer)))],
                    ),
                )
    raise AssertionError("unregistered offline request")


async def committed(schema: str, user: str) -> list[dict]:
    """Independently observe the current rows and their literal evidence using a fresh read transaction."""
    query = sql.SQL("""SELECT v.id, v.kind, v.content, v.subject_key, v.single_valued, v.semantic_slot,
        v.um_facet, v.lifecycle, v.retention, e.source_type, e.source_ref, e.span, e.content_hash
        FROM {} v LEFT JOIN {} e ON e.version_id=v.id AND e.user_id=v.user_id
        WHERE v.user_id=%s AND v.scope_path=%s AND v.status='active'
        AND v.recorded_range @> now() AND v.event_range @> now() ORDER BY v.id,e.source_ref""").format(
        sql.Identifier(schema, "memory_version"), sql.Identifier(schema, "memory_evidence")
    )
    async with await psycopg.AsyncConnection.connect(boundary.DATABASE_URL, row_factory=dict_row) as conn:
        await conn.execute("SELECT set_config('app.user_id', %s, true)", (user,))
        return list(await (await conn.execute(query, (user, f"/u/{user}/"))).fetchall())


@pytest.mark.parametrize("language", HISTORIES)
async def test_contextual_chat_write(
    language: str,
    configured: boundary.EngineHost,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = MODE == "1"
    if not live:
        monkeypatch.setattr(settings, "MEMORY_SLOT_PREFERENCE_CAPTURE", True)
    assert settings.MEMORY_SLOT_PREFERENCE_CAPTURE and not settings.MEMORY_SLOT_TEMPORAL_ROUTING
    assert settings.MEMORY_ENGINE_TOKEN == boundary.SERVICE_TOKEN and settings.MEMORY_ENGINE_URL == configured.url
    turns = [t[0] for t in HISTORIES[language]["turns"]]
    assert len(HISTORIES) == 3 and len(turns) == len(set(turns)) == 4
    secret = Path(os.environ["COARENA_LIVE_KEY_FILE"]).read_text().strip() if live else "offline-placeholder"
    assert secret
    configured_evidence = os.environ.get("MEMORY_ADD_LIVE_EVIDENCE_FILE", "").strip()
    base = Path(configured_evidence) if configured_evidence else tmp_path / "offline.json"
    output = base.with_name(f"{base.stem}-{language}.json")
    output.touch(mode=0o600, exist_ok=False)
    user = boundary.end_user()
    calls: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    blocked: list[str] = []
    wire_violations: list[str] = []

    class StudyTransport(boundary.ObservedTransport):
        """Verify the agent's principal, token and source before forwarding each real request."""

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            """Record only static violation names, never headers."""
            envelope = json.loads(request.content)
            if (
                str(request.url) != configured.url + "/v1/call"
                or envelope["principal"] != user
                or request.headers.get("authorization") != f"Bearer {boundary.SERVICE_TOKEN}"
            ):
                wire_violations.append("destination_or_identity")
                raise RuntimeError("destination_or_identity")
            args = envelope["arguments"]
            if envelope["operation"] in {"assert", "ingest_episode"}:
                sources = args.get("evidence", [args.get("source", {})])
                if len(sources) != 1 or (sources[0].get("role"), sources[0].get("type")) != ("user", "external"):
                    wire_violations.append("external_user_source_required")
            return await super().handle_async_request(request)

    transport = StudyTransport()
    report = dict(
        language=language,
        mode=MODE,
        model=MODEL,
        endpoint=URL,
        cases_sha256=digest(CASES.read_bytes()),
        preference_capture=settings.MEMORY_SLOT_PREFERENCE_CAPTURE,
        temporal_routing=settings.MEMORY_SLOT_TEMPORAL_ROUTING,
        file_sha256={
            p.name: digest(p.read_bytes())
            for p in (
                Path(__file__),
                CASES.with_name("preference_score.py"),
                CASES.with_name("CONTEXTUAL_MEMORY_LIVE.md"),
                boundary.ROOT / "apps/api/app/services/memory_slots.py",
                boundary.ROOT / "apps/api/app/services/memory_engine.py",
            )
        },
        wire_violations=wire_violations,
        git_head=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        schema_sha256=digest(json.dumps(PreferenceSlotExtraction.model_json_schema(), sort_keys=True).encode()),
        calls=calls,
        decisions=rows,
        blocked_extractions=blocked,
        engine_http=transport.exchanges,
    )

    def save() -> None:
        raw = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if secret in raw:
            raise RuntimeError("credential_in_record")
        with NamedTemporaryFile(mode="w", dir=output.parent, delete=False, encoding="utf-8") as temp:
            temp.write(raw)
        Path(temp.name).replace(output)

    sent: set[str] = set()
    async with httpx.AsyncClient(
        transport=None if live else httpx.MockTransport(recorded_http),
        trust_env=False,
        follow_redirects=False,
        timeout=90.0,
    ) as http:

        async def extract(messages: list[BaseMessage], config: RunnableConfig) -> PreferenceSlotExtraction:
            del config
            prompt = str(messages[-1].content)
            literal = prompt.split("Message to label:\n")[-1]
            if literal not in turns or literal in sent or len(sent) == 4:
                blocked.append(digest(literal.encode()))
                save()
                raise RuntimeError("duplicate_or_unregistered_request")
            sent.add(literal)
            event: dict[str, Any] = dict(turn=turns.index(literal) + 1, requested=MODEL, outcome="reserved")
            calls.append(event)
            save()
            start = perf_counter()
            try:
                schema = json.dumps(PreferenceSlotExtraction.model_json_schema(), sort_keys=True)
                body = dict(
                    model=MODEL,
                    temperature=0,
                    max_tokens=2048,
                    response_format={"type": "json_object"},
                    messages=[
                        dict(
                            role="system", content=str(messages[0].content) + "\nReturn JSON.\nJSON schema:\n" + schema
                        ),
                        dict(role="user", content=prompt),
                    ],
                )
                event["request_sha256"] = digest(json.dumps(body, sort_keys=True).encode())
                response = await http.post(URL, json=body, headers={"Authorization": "Bearer " + secret})
                event["http"] = response.status_code
                if response.status_code != 200 or secret.encode() in response.content:
                    raise RuntimeError("unusable_provider_response")
                doc = response.json()
                returned = doc.get("model")
                event["returned"] = returned if returned == MODEL else "sha256:" + digest(str(returned).encode())
                event["usage"] = {k: v for k, v in (doc.get("usage") or {}).items() if type(v) is int}
                event["response_id_sha256"] = digest(doc["id"].encode()) if doc.get("id") else None
                choice = doc["choices"][0]
                event["finish"] = (
                    choice.get("finish_reason")
                    if choice.get("finish_reason") in {"stop", "length", "content_filter", "tool_calls"}
                    else "other"
                )
                if returned != MODEL or event["finish"] != "stop":
                    raise RuntimeError("identity_or_finish_mismatch")
                parsed = PreferenceSlotExtraction.model_validate_json(choice["message"]["content"])
                event.update(outcome="ok", finish="stop", preference_slot=parsed.preference_slot, scope=parsed.scope)
                return parsed
            except Exception as error:
                event["outcome"] = type(error).__name__
                raise RuntimeError("study_extraction_failed") from None
            finally:
                event["elapsed_ms"] = round(1000 * (perf_counter() - start), 2)
                save()

        client = MemoryEngineClient(transport=transport, slot_classifier=LLMSlotClassifier(extract), read_timeout=15.0)
        try:
            for number in [1, 2, 3, 4, 4]:
                replay = len(rows) == 4
                before = len(calls)
                start = perf_counter()
                await client.add(user, [{"role": "user", "content": t} for t in turns[:number]], session_id=language)
                elapsed = round((perf_counter() - start) * 1000, 2)
                row = dict(turn=number, replay=replay, add_ms=elapsed, new_requests=len(calls) - before)
                rows.append(row)
                save()
                try:
                    result = await client.call(
                        user, "query", {"request": {"scope": f"/u/{user}/", "mode": "current_state", "limit": 200}}
                    )
                    public = [
                        {
                            k: a.get(k)
                            for k in (
                                "artifact_id",
                                "kind",
                                "content",
                                "lifecycle",
                                "semantic_slot",
                                "um_facet",
                                "provenance",
                            )
                        }
                        for a in result["facts"]
                    ]
                except EngineCallError as error:
                    row["query_error"] = error.code
                    public = []
                stored = await committed(configured.schema, user)
                row.update(public=public, stored=stored, score=score(language, number, public, stored))
                save()
        finally:
            await client.aclose()
            report["replayed_classifier_calls"] = len(blocked)
            report["provider_posts_reserved"] = len(calls) if live else 0
            save()
    assert not wire_violations
    assert not blocked and [r["new_requests"] for r in rows] == [1, 1, 1, 1, 0]
    assert all(e["outcome"] == "ok" for e in calls)
    assert all(s == 200 for _, s in transport.exchanges)
    assert all(
        r["score"]["retention_ok"] and r["score"]["action"] == "correct" and not r["score"]["false_promotion"]
        for r in rows
    )
