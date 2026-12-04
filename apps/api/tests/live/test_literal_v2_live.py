"""Prospective independent literal-v2 cohort. One serial run owns all nine reservations."""

import asyncio
import json
import os
import subprocess
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic

import httpx
import pytest

from app.core.config import settings
from app.services import memory_slots as slots
from app.services.memory_engine import EngineCallError, MemoryEngineClient
from tests.integration import test_app_engine_boundary as boundary
from tests.live import preference_score as frozen_score
from tests.live.test_contextual_memory_live import MODEL, URL, committed

anyio_backend = boundary.anyio_backend
engine_host = boundary.engine_host
configured = boundary.configured

CASES = Path(__file__).with_name("literal_v2_cases.json")
MODE = os.getenv("MEMORY_LITERAL_V2_EVAL", "off")
PROFILE = "literal-v2"
PROMPT_USD = Decimal("0.00000006")
COMPLETION_USD = Decimal("0.0000003")


def retry_seconds(header: str | None) -> float:
    """Wait at least five seconds after completion, including HTTP-date Retry-After values."""
    if not header:
        return 5.0
    if header.strip().isdigit():
        return max(5.0, int(header))
    try:
        return max(5.0, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds())
    except TypeError, ValueError, OverflowError:
        return 5.0


@pytest.mark.anyio
@pytest.mark.integration
@pytest.mark.skipif(MODE not in {"live", "offline"}, reason="literal-v2 study disabled")
@pytest.mark.skipif(not boundary.DATABASE_URL or not boundary.ENGINE_PYTHON.exists(), reason="engine and PG required")
async def test_literal_v2_cohort(
    configured: boundary.EngineHost, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    histories = json.loads(CASES.read_bytes())
    roster = {
        text: (history["slot"].removeprefix("app_preference_"), value, scope)
        for history in histories.values()
        for text, value, scope in history["turns"]
    }
    assert len(roster) == 9 and not roster.keys() & {t[0] for h in frozen_score.HISTORIES.values() for t in h["turns"]}
    live = MODE == "live"
    if not live:
        monkeypatch.setattr(settings, "MEMORY_SLOT_PREFERENCE_CAPTURE", True)
        monkeypatch.setattr(settings, "MEMORY_SLOT_PREFERENCE_PROFILE", PROFILE)
        monkeypatch.setattr(settings, "MEMORY_SLOT_CLASSIFIER_MODEL", MODEL)
    assert slots.configured_preference_profile() == PROFILE and not settings.MEMORY_SLOT_TEMPORAL_ROUTING
    assert slots.classifier_model() == MODEL and settings.MEMORY_ENGINE_TOKEN == boundary.SERVICE_TOKEN
    key = Path(os.environ["COARENA_LIVE_KEY_FILE"]).read_text().strip() if live else "offline-study-only"
    assert key
    directory = (
        Path(os.environ["MEMORY_LITERAL_V2_ARCHIVE"])
        if live
        else Path(os.getenv("MEMORY_LITERAL_V2_ARCHIVE", tmp_path / "offline"))
    )
    directory.mkdir(mode=0o700, exist_ok=False)
    path = directory / "literal-v2.json"
    sources = [
        CASES,
        Path(__file__),
        CASES.with_name("LITERAL_V2.md"),
        Path(slots.__file__),
        Path(frozen_score.__file__),
        CASES.with_name("test_contextual_memory_live.py"),
        boundary.ROOT / "apps/api/app/services/memory_engine.py",
    ]
    report = dict(
        profile=PROFILE,
        mode=MODE,
        endpoint=URL,
        model=MODEL,
        provider_post_limit=9,
        max_output_tokens=2048,
        minimum_spacing_seconds=5,
        git_head=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        sha256={p.name: frozen_score.digest(p.read_bytes()) for p in sources},
        calls=[],
        rows=[],
        blocked=[],
        prices_usd_per_token={"prompt": str(PROMPT_USD), "completion": str(COMPLETION_USD)},
    )

    def save() -> None:
        encoded = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)
        if key in encoded:
            raise RuntimeError("credential_in_evidence")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as out:
            out.write(encoded + "\n")
        Path(out.name).replace(path)

    def recorded(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert str(request.url) == URL and body["model"] == MODEL
        text = body["messages"][-1]["content"].rsplit("Message to label:\n", 1)[1]
        slot, value, scope = roster[text]
        document = dict(proposal=dict(slot=slot, value=value, scope=scope, owner="speaker"))
        return httpx.Response(
            200,
            json=dict(
                model=MODEL,
                usage={"prompt_tokens": 8, "completion_tokens": 4},
                choices=[dict(finish_reason="stop", message=dict(content=json.dumps(document)))],
            ),
        )

    next_send = 0.0
    sent: set[str] = set()
    expected_turn = ""
    save()
    async with httpx.AsyncClient(
        transport=None if live else httpx.MockTransport(recorded), trust_env=False, follow_redirects=False, timeout=90
    ) as http:

        async def dispatch(messages, *, model_name, response_format, config, fallback, temperature):
            nonlocal next_send
            del config
            prompt = str(messages[-1].content)
            text = prompt.rsplit("Message to label:\n", 1)[-1]
            if text != expected_turn or text in sent or text not in roster or len(sent) >= 9:
                report["blocked"].append(frozen_score.digest(text.encode()))
                save()
                raise RuntimeError("unregistered_or_replayed")
            if (
                model_name != MODEL
                or fallback
                or temperature != 0
                or response_format is not slots.LiteralSlotExtraction
            ):
                raise RuntimeError("wrong_profile_or_model")
            system = (
                str(messages[0].content)
                + "\nReturn JSON.\nJSON schema:\n"
                + json.dumps(response_format.model_json_schema(), sort_keys=True)
            )
            body = dict(
                model=MODEL,
                temperature=0,
                max_tokens=2048,
                response_format={"type": "json_object"},
                messages=[dict(role="system", content=system), dict(role="user", content=prompt)],
            )
            if live:
                await asyncio.sleep(max(0.0, next_send - monotonic()))
            sent.add(text)
            event = dict(
                text=text,
                outcome="reserved",
                sent_utc=datetime.now(UTC).isoformat(),
                request_sha256=frozen_score.digest(json.dumps(body, sort_keys=True).encode()),
                estimated_usd=None,
            )
            report["calls"].append(event)
            save()
            start = monotonic()
            delay = 5.0
            try:
                response = await http.post(URL, json=body, headers={"Authorization": "Bearer " + key})
                event["status"] = response.status_code
                if response.status_code == 429:
                    delay = retry_seconds(response.headers.get("Retry-After"))
                if response.status_code != 200 or key.encode() in response.content:
                    raise RuntimeError("unusable_response")
                doc = response.json()
                returned = doc.get("model")
                event["returned_model"] = MODEL if returned == MODEL else frozen_score.digest(str(returned).encode())
                usage = doc.get("usage") or {}
                event["usage"] = {
                    k: usage[k]
                    for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    if type(usage.get(k)) is int
                }
                if {"prompt_tokens", "completion_tokens"} <= event["usage"].keys():
                    event["estimated_usd"] = str(
                        usage["prompt_tokens"] * PROMPT_USD + usage["completion_tokens"] * COMPLETION_USD
                    )
                choice = doc["choices"][0]
                if returned != MODEL or choice.get("finish_reason") != "stop":
                    raise RuntimeError("identity_or_finish")
                decoded = json.loads(choice["message"]["content"])
                if key in json.dumps(decoded, ensure_ascii=False):
                    raise RuntimeError("credential_in_completion")
                event["decoded"] = decoded
                event["schema_sha256"] = frozen_score.digest(
                    json.dumps(response_format.model_json_schema(), sort_keys=True).encode()
                )
                parsed = response_format.model_validate(decoded)
                proposal = parsed.proposal
                if isinstance(proposal, slots.LiteralPreference):
                    value = proposal.value.strip()
                    statement = text.strip()
                    event["preference_checks"] = dict(
                        speaker=proposal.owner == "speaker",
                        standing=proposal.scope == "standing",
                        alphanumeric=any(char.isalnum() for char in value),
                        literal=value in statement,
                        proper_part=slots._strip_edges(value) != slots._strip_edges(statement),
                        within_span_limit=len(statement) <= 512,
                    )
                event["outcome"] = "ok"
                return parsed
            except Exception as error:
                event["outcome"] = type(error).__name__
                raise RuntimeError("study_dispatch_failed") from None
            finally:
                next_send = monotonic() + delay
                event.update(elapsed_ms=round(1000 * (monotonic() - start), 2), next_wait_seconds=delay)
                save()

        monkeypatch.setattr(slots.llm_service, "call", dispatch)
        transport = boundary.ObservedTransport()
        client = MemoryEngineClient(
            transport=transport, slot_classifier=slots.LLMSlotClassifier(slots.llm_service_extract), read_timeout=15
        )
        report["engine_http"] = transport.exchanges
        try:
            for language, history in histories.items():
                session = PROFILE + "-" + language
                # The frozen three-prefix scoring rule is A, A, B. Add this cohort's own lookup for the duration of pytest.
                monkeypatch.setitem(frozen_score.HISTORIES, session, history)
                user = boundary.end_user()
                for number, replay in [(1, False), (2, False), (3, False), (3, True)]:
                    turns = [t[0] for t in history["turns"][:number]]
                    expected_turn = "" if replay else turns[-1]
                    before = len(sent)
                    start = monotonic()
                    await client.add(user, [{"role": "user", "content": t} for t in turns], session_id=session)
                    row = dict(
                        language=language,
                        session=session,
                        turn=number,
                        replay=replay,
                        requests=len(sent) - before,
                        add_ms=round(1000 * (monotonic() - start), 2),
                        text=turns[-1],
                    )
                    report["rows"].append(row)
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
                    row.update(public=public, stored=stored, score=frozen_score.score(session, number, public, stored))
                    save()
        finally:
            await client.aclose()
            priced = [Decimal(e["estimated_usd"]) for e in report["calls"] if e["estimated_usd"] is not None]
            ordinary = [r["score"] for r in report["rows"] if not r["replay"] and "score" in r]
            report.update(
                ordinary_actions=Counter(s["action"] for s in ordinary),
                scheduled=9,
                unmeasured=9 - len(ordinary),
                missing=sum(s["missing"] for s in ordinary),
                false_promotions=sum(s["false_promotion"] for s in ordinary),
                replay_requests=sum(r["requests"] for r in report["rows"] if r["replay"]),
                unpriced_attempts=len(report["calls"]) - len(priced),
                priced_attempts=len(priced),
                measured_estimated_usd=str(sum(priced)) if live and priced else None,
                physical_posts_reserved=len(sent) if live else 0,
            )
            save()
    assert len(sent) == 9 and not report["blocked"] and all(e["outcome"] == "ok" for e in report["calls"])
    assert all(s == 200 for _, s in transport.exchanges)
    assert all(
        r["requests"] == int(not r["replay"])
        and r["score"]["action"] == "correct"
        and r["score"]["retention_ok"]
        and not r["score"]["false_promotion"]
        for r in report["rows"]
    )
