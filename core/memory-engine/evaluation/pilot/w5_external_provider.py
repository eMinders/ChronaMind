"""Frozen external-provider transport for W5 G5 prospective execution.

Two independent physical operations: an OpenAI-compatible chat completion that returns one JSON
document, and a Gemini ``batchEmbedContents`` call that returns unit-norm vectors with a billable
token count. Every physical POST reserves its worst case first, records the provider's own receipt
and reported usage, and settles the exact price. A retry is a new reservation, so the ledger always
describes what left the process, not what the caller intended to send.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Literal, Self

import httpx
from pydantic import Field, model_validator

from chronamind_cognition.candidates import Predicate, Score
from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.pilot.w5_input_bounds import proposal_payload, score_payload
from evaluation.pilot.w5_p_provider import Answer

RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})
_MAX_RETRY_AFTER_SECONDS = 90.0


class ExternalProviderBudget(Record):
    calls: int = Field(gt=0, le=64)
    input_tokens: int = Field(gt=0)
    output_tokens: int = Field(gt=0)
    cost_usd: Decimal = Field(gt=0)


class ExternalModelPlan(Record):
    """Signed provider envelope for a real model. Nothing here is discovered at run time."""

    completion_url: str
    embedding_url: str
    completion_model: str = Field(min_length=1)
    embedding_model: str = Field(min_length=1)
    chat_style: Literal["openai-chat-json-object-v1"]
    embedding_style: Literal["gemini-batch-embed-contents-v1"]
    embedding_dimensions: int = Field(ge=64, le=3072)
    temperature: Literal[0]
    seed: int = Field(ge=0)
    max_output_tokens: int = Field(ge=64, le=4096)
    # Worst-case prompt bound, including the provider's own message framing. A reported count
    # larger than this means the signed envelope no longer describes the traffic and aborts.
    max_input_tokens_per_attempt: int = Field(ge=256, le=16384)
    max_attempts_per_call: int = Field(ge=1, le=6)
    min_interval_seconds: Decimal = Field(gt=0, le=120)
    proposal_prompt: str = Field(min_length=1)
    freeform_prompt: str = Field(min_length=1)
    score_prompt: str = Field(min_length=1)
    input_usd_per_million: Decimal = Field(ge=0)
    output_usd_per_million: Decimal = Field(ge=0)
    embedding_usd_per_million: Decimal = Field(ge=0)
    budget: ExternalProviderBudget

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.completion_url == self.embedding_url:
            raise ValueError("distinct_operation_urls_required")
        if self.proposal_prompt == self.freeform_prompt:
            raise ValueError("distinct_arm_prompts_required")
        if self.embedding_dimensions <= 0:
            raise ValueError("embedding_dimensions_required")
        return self

    def worst_case_cost(self, completions: int, embeddings: int) -> Decimal:
        outputs = completions * self.max_output_tokens
        return (
            completions * self.max_input_tokens_per_attempt * self.input_usd_per_million
            + embeddings * self.max_input_tokens_per_attempt * self.embedding_usd_per_million
            + outputs * self.output_usd_per_million
        ) / 1_000_000

    def require_schedule_budget(self, discovery_passages: int, proposal_groups: int) -> None:
        # P embeds once, proposes per group and scores every discovery passage for each distinct
        # proposal; X issues one free-form prediction per group at the same tariff.
        completions = proposal_groups * (1 + discovery_passages)
        attempts = 1 + completions
        inputs = attempts * self.max_input_tokens_per_attempt
        outputs = completions * self.max_output_tokens
        cost = self.worst_case_cost(completions, 1)
        budget = self.budget
        if (
            budget.calls < attempts
            or budget.input_tokens < inputs
            or budget.output_tokens < outputs
            or budget.cost_usd < cost
        ):
            raise ValueError("insufficient_p_worst_case_provider_budget")


class _Pacer:
    """One endpoint-wide clock, so parallel arms still respect the signed minimum spacing."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.next_at = 0.0

    async def wait(self) -> float:
        async with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            if delay > 0:
                await asyncio.sleep(delay)
                now = time.monotonic()
            self.next_at = max(now, self.next_at) + self.interval
            return now

    interval = 0.0


_PACERS: dict[str, _Pacer] = {}


def pacer_for(url: str, interval: float) -> _Pacer:
    pacer = _PACERS.get(url)
    if pacer is None:
        pacer = _PACERS[url] = _Pacer()
    pacer.interval = max(pacer.interval, interval)
    return pacer


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _provider_error(body: bytes) -> str | None:
    """The provider's own error status word, never the request or the credential."""
    import json

    try:
        payload = json.loads(body)
    except ValueError:
        return None
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return None
    status = error.get("status") or error.get("code") or error.get("type")
    return str(status)[:80] if status else None


def _retry_after(response: httpx.Response, body: bytes) -> float | None:
    raw = (response.headers.get("retry-after") or "").strip()
    if raw:
        try:
            return max(0.0, min(float(raw), _MAX_RETRY_AFTER_SECONDS))
        except ValueError:
            pass
    # Gemini reports a float delay in its error JSON rather than a header.
    try:
        import json

        detail = json.loads(body)
    except ValueError:
        return None
    for row in detail.get("error", {}).get("details", []) or []:
        if isinstance(row, dict) and isinstance(row.get("retryDelay"), str):
            text = row["retryDelay"].removesuffix("s")
            try:
                return max(0.0, min(float(text), _MAX_RETRY_AFTER_SECONDS))
            except ValueError:
                return None
    return None


class ExternalMeteredModel:
    """A single-attempt-at-a-time client with one durable ledger row per physical POST."""

    def __init__(
        self,
        plan: ExternalModelPlan,
        client: httpx.AsyncClient,
        log: Path,
        credential: str,
        *,
        embedding_credential: str | None = None,
        sleeper: object = asyncio.sleep,
    ) -> None:
        if not credential:
            raise ValueError("provider_credential_required")
        self.plan = plan
        self.client = client
        self.credential = credential
        self.embedding_credential = embedding_credential or credential
        self.log = log.open("xb")
        self.sleeper = sleeper
        self.calls = self.inputs = self.outputs = 0
        self.cost = Decimal(0)
        self.pending = False
        self.attempts = 0
        self.retries = 0
        self.receipt_ids: set[str] = set()
        self.chat_pacer = pacer_for(plan.completion_url, float(plan.min_interval_seconds))
        self.embed_pacer = pacer_for(plan.embedding_url, float(plan.min_interval_seconds))

    # ---- ledger -------------------------------------------------------------------------
    def record(self, data: dict) -> None:
        self.log.write(canonical_json(data))
        self.log.flush()

    def _price(self, operation: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
        plan = self.plan
        rate = plan.embedding_usd_per_million if operation == "embed" else plan.input_usd_per_million
        return (prompt_tokens * rate + completion_tokens * plan.output_usd_per_million) / 1_000_000

    def _reserve(self, operation: str, data: dict) -> tuple[int, int, Decimal]:
        plan = self.plan
        embedding = operation == "embed"
        reserve_in = plan.max_input_tokens_per_attempt
        reserve_out = 0 if embedding else plan.max_output_tokens
        reserved = self._price(operation, reserve_in, reserve_out)
        budget = plan.budget
        if (
            self.calls + 1 > budget.calls
            or self.inputs + reserve_in > budget.input_tokens
            or self.outputs + reserve_out > budget.output_tokens
            or self.cost + reserved > budget.cost_usd
        ):
            raise ValueError("external_provider_budget_exceeded")
        self.calls += 1
        self.inputs += reserve_in
        self.outputs += reserve_out
        self.cost += reserved
        return reserve_in, reserve_out, reserved

    # ---- transport ----------------------------------------------------------------------
    def _request_headers(self, embedding: bool) -> dict[str, str]:
        headers = {"content-type": "application/json", "accept": "application/json"}
        if embedding:
            headers["x-goog-api-key"] = self.embedding_credential
        else:
            headers["authorization"] = "Bearer " + self.credential
        return headers

    async def request(self, operation: str, data: dict) -> dict:
        """Reserve, transmit, verify and settle one logical call, with bounded retries."""
        if self.pending:
            raise ValueError("unreconciled_provider_attempt")
        plan = self.plan
        embedding = operation == "embed"
        url = plan.embedding_url if embedding else plan.completion_url
        pacer = self.embed_pacer if embedding else self.chat_pacer
        reserved_in, reserved_out, reserved_cost = self._reserve(operation, data)
        delay = 0.0
        failure: str | None = None
        for attempt in range(1, plan.max_attempts_per_call + 1):
            self.attempts += 1
            if attempt > 1:
                self.retries += 1
            self.record(
                dict(
                    attempt=self.attempts,
                    operation=operation,
                    status="reserved",
                    retry_index=attempt - 1,
                    input_tokens=reserved_in,
                    output_tokens=reserved_out,
                    cost_usd=str(self._price(operation, reserved_in, reserved_out)),
                    request_sha256=sha256(canonical_json(data)).hexdigest(),
                )
            )
            if delay:
                await self.sleeper(delay)  # type: ignore[operator]
            await pacer.wait()
            sent = _now()
            started = time.monotonic()
            try:
                response = await self.client.post(url, json=data, headers=self._request_headers(embedding))
            except httpx.HTTPError as error:
                failure = "provider_transport_error:" + type(error).__name__
                self.record(dict(attempt=self.attempts, operation=operation, status="transport_error", error=failure))
                delay = float(plan.min_interval_seconds)
                continue
            elapsed = round(1000 * (time.monotonic() - started), 2)
            body = response.content
            request_id = (response.headers.get("x-request-id") or "").strip() or None
            self.record(
                dict(
                    attempt=self.attempts,
                    operation=operation,
                    status="response",
                    http_status=response.status_code,
                    provider_request_id=request_id,
                    response_sha256=sha256(body).hexdigest(),
                    sent_utc=sent,
                    elapsed_ms=elapsed,
                    retry_index=attempt - 1,
                )
            )
            if response.status_code != 200:
                wait = _retry_after(response, body)
                if response.status_code in RETRYABLE_STATUS and attempt < plan.max_attempts_per_call:
                    delay = (
                        wait
                        if wait is not None
                        else min(float(plan.min_interval_seconds) * (2 ** (attempt - 1)), _MAX_RETRY_AFTER_SECONDS)
                    )
                    self.record(
                        dict(
                            attempt=self.attempts,
                            operation=operation,
                            status="retry_scheduled",
                            http_status=response.status_code,
                            delay_seconds=round(delay, 3),
                        )
                    )
                    continue
                self.record(
                    dict(
                        attempt=self.attempts,
                        operation=operation,
                        status="http_error",
                        http_status=response.status_code,
                        provider_error=_provider_error(body),
                    )
                )
                raise ValueError(f"provider_http_{response.status_code}")
            try:
                reply = response.json()
            except ValueError:
                failure = "provider_invalid_json"
                if attempt < plan.max_attempts_per_call:
                    delay = float(plan.min_interval_seconds)
                    continue
                raise ValueError(failure) from None
            settled = self._settle(operation, reply, reserved_in, reserved_out, reserved_cost, request_id)
            if settled is None:
                failure = "provider_receipt_mismatch"
                if attempt < plan.max_attempts_per_call:
                    delay = float(plan.min_interval_seconds)
                    continue
                raise ValueError(failure)
            return reply
        raise ValueError(failure or "provider_attempts_exhausted")

    def _settle(
        self,
        operation: str,
        reply: dict,
        reserved_in: int,
        reserved_out: int,
        reserved_cost: Decimal,
        request_id: str | None,
    ) -> dict | None:
        plan = self.plan
        embedding = operation == "embed"
        if not isinstance(reply, dict):
            return None
        if embedding:
            usage = reply.get("usageMetadata") or {}
            prompt_tokens = usage.get("promptTokenCount")
            completion_tokens = 0
            if reply.get("model") not in (None, plan.embedding_model):
                return None
        else:
            usage = reply.get("usage") or {}
            prompt_tokens = usage.get("prompt_tokens")
            completion_tokens = usage.get("completion_tokens")
            if reply.get("model") != plan.completion_model:
                return None
            if usage.get("total_tokens") != (prompt_tokens or 0) + (completion_tokens or 0):
                return None
        if (
            type(prompt_tokens) is not int
            or type(completion_tokens) is not int
            or not 0 < prompt_tokens <= reserved_in
            or not 0 <= completion_tokens <= reserved_out
        ):
            return None
        exact = self._price(operation, prompt_tokens, completion_tokens)
        self.inputs += prompt_tokens - reserved_in
        self.outputs += completion_tokens - reserved_out
        self.cost += exact - reserved_cost
        if request_id is not None:
            if request_id in self.receipt_ids:
                return None
            self.receipt_ids.add(request_id)
        self.record(
            dict(
                attempt=self.attempts,
                operation=operation,
                status="settled",
                provider_request_id=request_id,
                input_tokens=prompt_tokens,
                output_tokens=completion_tokens,
                cost_usd=str(exact),
            )
        )
        return reply

    # ---- operations ---------------------------------------------------------------------
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        plan = self.plan
        if not texts:
            raise ValueError("empty_embedding_request")
        data = {
            "requests": [
                {
                    "model": f"models/{plan.embedding_model}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": plan.embedding_dimensions,
                }
                for text in texts
            ]
        }
        reply = await self.request("embed", data)
        rows = reply.get("embeddings")
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise ValueError("invalid_embedding_receipt")
        vectors = []
        for row in rows:
            values = row.get("values") if isinstance(row, dict) else None
            if not isinstance(values, list) or len(values) != plan.embedding_dimensions:
                raise ValueError("invalid_embedding_width")
            vector = [float(value) for value in values]
            norm = sum(value * value for value in vector) ** 0.5
            if not 0.99 <= norm <= 1.01:
                raise ValueError("invalid_embedding_norm")
            vectors.append(vector)
        return vectors

    async def ask(self, operation: str, instruction: str, payload: Mapping) -> str:
        plan = self.plan
        body = canonical_json(payload).decode()
        reply = await self.request(
            operation,
            {
                "model": plan.completion_model,
                "messages": [
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": body},
                ],
                "temperature": plan.temperature,
                "seed": plan.seed,
                "max_tokens": plan.max_output_tokens,
                "response_format": {"type": "json_object"},
                "n": 1,
            },
        )
        choices = reply.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValueError("incomplete_p_provider_response")
        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if choice.get("finish_reason") != "stop" or not isinstance(content, str) or not content.strip():
            raise ValueError("model_output_truncated")
        return content

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        return Answer.model_validate_json(
            await self.ask("propose", self.plan.proposal_prompt, proposal_payload(passages))
        ).predicate

    async def predict(self, passages: tuple[str, ...]) -> Predicate | None:
        return Answer.model_validate_json(
            await self.ask("predict", self.plan.freeform_prompt, proposal_payload(passages))
        ).predicate

    async def score(self, predicate: Predicate, passage: str) -> Score:
        return Score.model_validate_json(
            await self.ask("score", self.plan.score_prompt, score_payload(predicate.model_dump(), passage))
        )


def reconcile_ledger(paths: Sequence[Path]) -> dict[str, object]:
    """Recompute the settled totals from the raw ledger rows and refuse an unbalanced journal."""
    import json

    posts: dict[tuple[str, int], dict[str, object]] = {}
    prompt = completion = 0
    cost = Decimal(0)
    ids: set[str] = set()
    operations: dict[str, int] = {}
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            key = (str(path), int(row["attempt"]))
            post = posts.setdefault(key, {"settled": False, "reserved_cost": Decimal(0), "retried": False})
            if row.get("status") == "reserved":
                post["reserved_cost"] = Decimal(row["cost_usd"])
                post["retried"] = bool(row.get("retry_index"))
            elif row.get("status") == "settled":
                post["settled"] = True
                cost += Decimal(row["cost_usd"])
                prompt += int(row["input_tokens"])
                completion += int(row["output_tokens"])
                name = str(row["operation"])
                operations[name] = operations.get(name, 0) + 1
                receipt = row.get("provider_request_id")
                if receipt:
                    if receipt in ids:
                        raise ValueError("duplicate_provider_request_id_in_ledger")
                    ids.add(str(receipt))
    unsettled = [key for key, post in posts.items() if not post["settled"]]
    exposed = sum((Decimal(str(posts[key]["reserved_cost"])) for key in unsettled), Decimal(0))
    return dict(
        physical_posts=len(posts),
        settled_posts=len(posts) - len(unsettled),
        unsettled_posts=len(unsettled),
        retried_posts=sum(1 for post in posts.values() if post["retried"]),
        input_tokens=prompt,
        output_tokens=completion,
        settled_cost_usd=str(cost),
        unsettled_reserved_exposure_usd=str(exposed),
        provider_request_ids=len(ids),
        operations=operations,
    )
