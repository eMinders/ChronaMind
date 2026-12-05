"""Bound and account for each serial physical request in the synthetic contextual study."""

import asyncio
import json
import re
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from psycopg import AsyncConnection, pq

from custom_memory_engine.integrations.wire import Completion, ModelError, parse_json_text
from custom_memory_engine.semantic.contracts import RELATIONS
from evaluation.pilot.ai_pg_paired import store
from evaluation.pilot.contextual_score import digest
from evaluation.pilot.ergo_live import LUNA, URL, persist


def span(text: str, quote: object) -> list[int] | None:
    if isinstance(quote, str) and quote and quote in text:
        start = text.index(quote)
        return [start, start + len(quote)]
    return None


def label(value: object, allowed: Sequence[str] | frozenset[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def summarize(document: Any, text: str) -> dict:
    if not isinstance(document, dict):
        return {"object": False}
    result: dict[str, Any] = {"object": True}
    if "relation" in document:
        result["relation"] = label(document["relation"], RELATIONS)
    if isinstance(document.get("claims"), list):
        result["claims"] = [
            dict(
                quote=span(text, p.get("quote")),
                scope=label(p.get("preference_scope"), ("current_default", "unresolved", "exception")),
                is_self=p.get("subject_mention") is None,
                slot_hash=digest(str(p.get("semantic_slot")).encode())[:16],
                relation=label(p.get("relation"), RELATIONS),
            )
            if isinstance(p, dict)
            else None
            for p in document["claims"]
        ]
    return result


class StudyClient:
    model = LUNA

    def __init__(
        self, directory: Path, stream: str, arm: str, phase: str, conn: AsyncConnection, http: httpx.AsyncClient
    ):
        self.directory, self.stream, self.arm, self.phase = directory, stream, arm, phase
        self.connection, self.http = conn, http
        self.number = 0
        self.pacing_ms = 0.0
        self.text = ""

    async def aclose(self) -> None:
        pass  # The history owns the shared connection pool.

    async def complete(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Completion:
        if self.connection.info.transaction_status != pq.TransactionStatus.IDLE:
            raise RuntimeError("model_call_inside_transaction")
        files = sorted(self.directory.glob("call-*.json"))
        events = [json.loads(path.read_bytes()) for path in files]
        physical = [e for e in events if e["physical"]]
        same = [
            e
            for e in events
            if (e["stream"], e["arm"], e["turn"], e["phase"]) == (self.stream, self.arm, self.number, self.phase)
        ]
        name = f"call-{len(events):03}-{self.arm}-{self.stream}-{self.number}.json"
        path = self.directory / name
        event: dict[str, Any] = dict(
            stream=self.stream,
            turn=self.number,
            arm=self.arm,
            phase=self.phase,
            requested_model=LUNA,
            request_sha256=digest(json.dumps(list(messages), ensure_ascii=False).encode()),
            physical=False,
            status="reserved",
            receipt_id_sha256=None,
            receipt_id_source=None,
        )
        if self.phase == "relation":
            try:
                query = json.loads(messages[-1]["content"])
                event["new_statement_hash"] = digest(query["new_statement"].encode())[:16]
                event["existing_memory_hash"] = digest(query["existing_memory"].encode())[:16]
            except (IndexError, KeyError, ValueError, AttributeError, TypeError):
                pass
        if self.phase == "extraction" and same:
            event["status"] = "repeated_extraction_refused"
            persist(path, event)
            raise RuntimeError("second_extraction_request")
        if (
            self.phase == "relation"
            and (self.arm != "baseline" or sum(e["phase"] == "relation" for e in physical) >= 15)
        ) or len(physical) >= 45:
            event["status"] = "budget_refused"
        if any(e.get("http") in (401, 402, 403) or e.get("retry_after", 0) > 180 for e in physical) or (
            len(physical) >= 3 and all(e.get("http") in (429, 503) for e in physical[-3:])
        ):
            event["status"] = "provider_stop"
        if event["status"] != "reserved":
            persist(path, event)
            raise ModelError(event["status"])
        if physical and "finished_at" in physical[-1]:
            last = physical[-1]
            delay = max(last.get("retry_after", 0), 30 if last.get("http") in (429, 503) else 3)
            before_sleep = time.perf_counter()
            await asyncio.sleep(max(0, last["finished_at"] + delay - time.time()))
            self.pacing_ms += (time.perf_counter() - before_sleep) * 1000
        event.update(physical=True, max_tokens=8192 if self.phase == "extraction" else 2048)
        store(path, json.dumps(event).encode())
        start = time.perf_counter()
        try:
            async with asyncio.timeout(90):
                response = await self.http.post(
                    URL, json={"model": LUNA, "messages": list(messages), "max_tokens": event["max_tokens"]}
                )
            event["http"] = response.status_code
            for header in ("x-request-id", "request-id"):
                if receipt := response.headers.get(header):
                    if len(receipt) <= 512:
                        event.update(receipt_id_source=header, receipt_id_sha256=digest(receipt.encode()))
                        break
            if delay_header := response.headers.get("retry-after"):
                from email.utils import parsedate_to_datetime

                try:
                    event["retry_after"] = max(
                        0,
                        int(delay_header)
                        if delay_header.isdecimal()
                        else int(parsedate_to_datetime(delay_header).timestamp() - time.time()) + 1,
                    )
                except (OverflowError, ValueError, TypeError):
                    event["retry_after"] = 181
            if response.status_code != 200:
                raise ModelError(f"model_http_{response.status_code}")
            body = response.json()
            receipt = body.get("id")
            if event["receipt_id_sha256"] is None and isinstance(receipt, str) and 0 < len(receipt) <= 512:
                event.update(receipt_id_source="response.id", receipt_id_sha256=digest(receipt.encode()))
            identity = body.get("model")
            event["returned_model"] = LUNA if identity == LUNA else None
            if identity != LUNA:
                event["returned_model_hash"] = digest(str(identity).encode()) if identity else None
                raise ModelError("model_identity_unverified")
            choice = body["choices"][0]
            for field in ("prompt_tokens", "completion_tokens"):
                n = (body.get("usage") or {}).get(field)
                if type(n) is int and n >= 0:
                    event[field] = n
            event["finish"] = label(choice.get("finish_reason"), ("stop", "length", "content_filter"))
            if event["finish"] != "stop":
                raise ModelError("model_output_truncated" if event["finish"] == "length" else "incomplete")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ModelError("model_output_not_json")
            bearer = self.http.headers.get("authorization", "").removeprefix("Bearer ")
            if (bearer and bearer in content) or re.search(r"(?:coa_|sk-)[a-zA-Z0-9_-]{16,}", content):
                raise ModelError("unsafe_response")
            document = parse_json_text(content)
            event["synthetic_response_document"] = document
            event["response_summary"] = summarize(document, self.text)
            event["response_sha256"] = digest(content.encode())
            if self.phase == "relation" and not event["response_summary"].get("relation"):
                raise ModelError("invalid_relation")
            event["status"] = "ok"
            return Completion(content, LUNA, finish_reason="stop")
        except ModelError as error:
            event["status"] = error.code
            raise
        except (TimeoutError, httpx.TimeoutException):
            event["status"] = "timeout"
            raise ModelError("timeout") from None
        except (httpx.TransportError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            event["status"] = "invalid_response"
            raise ModelError("invalid_response") from None
        finally:
            event.update(elapsed_ms=round((time.perf_counter() - start) * 1000, 2), finished_at=time.time())
            persist(path, event)

    async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Any:
        return parse_json_text((await self.complete(messages, max_tokens=max_tokens)).text)
