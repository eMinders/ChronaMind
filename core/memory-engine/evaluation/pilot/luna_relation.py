"""One direct CoArena POST per production relation question in the Luna replication."""

import asyncio
from collections.abc import Mapping, Sequence
from time import perf_counter
from typing import Any

import httpx

from custom_memory_engine.integrations.wire import Completion, ModelError, parse_json_text
from custom_memory_engine.semantic.contracts import RELATIONS
from evaluation.pilot.ergo_live import URL


class LunaRelationClient:
    model = "gpt-6-luna"

    def __init__(self, key: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not key.strip():
            raise ValueError("credential_missing")
        self.http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {key}"},
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=60,
        )
        self.events: list[dict[str, Any]] = []
        self.attempted = 0

    async def aclose(self) -> None:
        await self.http.aclose()

    async def complete(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Completion:
        # The pilot's wire allowance includes reasoning tokens. Retain the production messages and parsing.
        event: dict[str, Any] = {"outcome": "budget_exhausted"}
        self.events.append(event)
        if self.attempted >= 32:
            raise ModelError("budget_exhausted")
        self.attempted += 1
        event.update(outcome="failed", reason="invalid_response")
        started = perf_counter()
        try:
            async with asyncio.timeout(60):
                response = await self.http.post(
                    URL, json={"model": self.model, "messages": messages, "max_tokens": 2048}
                )
            event["http"] = response.status_code
            if response.status_code != 200:
                raise ModelError("http_error")
            body = response.json()
            if body["model"] != self.model:
                raise ModelError("model_unverified")
            choice = body["choices"][0]
            for field in ("prompt_tokens", "completion_tokens"):
                value = (body.get("usage") or {}).get(field)
                if type(value) is int and value >= 0:
                    event[field] = value
            finish = choice["finish_reason"]
            if finish != "stop":
                raise ModelError("truncated" if finish == "length" else "incomplete")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ModelError("invalid_response")
            return Completion(text=content, model=self.model, finish_reason="stop")
        except ModelError as exc:
            event["reason"] = exc.code
            raise
        except (TimeoutError, httpx.TimeoutException):
            event["reason"] = "timeout"
            raise ModelError("timeout") from None
        except (httpx.TransportError, KeyError, ValueError, TypeError, IndexError, AttributeError):
            raise ModelError("invalid_response") from None
        finally:
            event["elapsed_seconds"] = round(perf_counter() - started, 4)

    async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Any:
        completion = await self.complete(messages, max_tokens=max_tokens)
        document = parse_json_text(completion.text)
        relation = document.get("relation") if isinstance(document, dict) else None
        if not isinstance(relation, str) or relation not in RELATIONS:
            self.events[-1]["reason"] = "invalid_relation"
            raise ModelError("invalid_relation")
        self.events[-1].update(outcome="successful", reason="ok", relation=relation)
        return document
