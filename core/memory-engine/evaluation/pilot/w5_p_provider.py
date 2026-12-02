"""Frozen single-attempt model transport for the prospective paired P adapter."""

import os
from collections.abc import Mapping, Sequence
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Literal, Self

import httpx
from pydantic import Field, model_validator
from tokenizers import Tokenizer

from chronamind_cognition.candidates import Predicate, Score
from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.pilot.w5_input_bounds import chat_overhead, proposal_payload, score_payload


class ProviderBudget(Record):
    calls: int = Field(gt=0, le=32)
    input_tokens: int = Field(gt=0)
    output_tokens: int = Field(gt=0)
    cost_usd: Decimal = Field(gt=0)


class ModelPlan(Record):
    completion_url: str
    embedding_url: str
    completion_model: str = Field(min_length=1)
    embedding_model: str = Field(min_length=1)
    chat_framing: Literal["two-unnamed-messages-3-plus-3-v1"]
    tokenizer_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    temperature: Literal[0]
    seed: int = Field(ge=0)
    max_output_tokens: int = Field(gt=0, le=512)
    # Upper bound from the pinned deployment context limit (includes message framing).
    max_input_tokens_per_attempt: int = Field(gt=0, le=4096)
    proposal_prompt: str = Field(min_length=1)
    freeform_prompt: str = Field(min_length=1)
    score_prompt: str = Field(min_length=1)
    input_usd_per_million: Decimal = Field(ge=0)
    output_usd_per_million: Decimal = Field(ge=0)
    embedding_usd_per_million: Decimal = Field(ge=0)
    budget: ProviderBudget

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.completion_url == self.embedding_url or self.proposal_prompt == self.freeform_prompt:
            raise ValueError("distinct_operations_required")
        return self

    def require_schedule_budget(self, discovery: int, groups: int) -> None:
        # P embeds once, proposes per group and scores every passage for each distinct
        # non-null proposal. This also covers X's one completion per group at the same tariff.
        completions = groups * (1 + discovery)
        attempts = 1 + completions
        inputs = attempts * self.max_input_tokens_per_attempt
        outputs = completions * self.max_output_tokens
        cost = (
            self.max_input_tokens_per_attempt * self.embedding_usd_per_million
            + completions * self.max_input_tokens_per_attempt * self.input_usd_per_million
            + outputs * self.output_usd_per_million
        ) / 1_000_000
        if (
            self.budget.calls < attempts
            or self.budget.input_tokens < inputs
            or self.budget.output_tokens < outputs
            or self.budget.cost_usd < cost
        ):
            raise ValueError("insufficient_p_worst_case_provider_budget")

    def tokenizer(self, trust: Path) -> Tokenizer:
        raw = (trust / "p-tokenizer.json").read_bytes()
        if sha256(raw).hexdigest() != self.tokenizer_sha256:
            raise ValueError("p_tokenizer_digest_mismatch")
        return Tokenizer.from_str(raw.decode())


class Answer(Record):
    predicate: Predicate | None


class MeteredModel:
    """Reserve a full attempt before transmission. A missing receipt consumes the reservation and aborts."""

    def __init__(self, plan: ModelPlan, tokenizer: Tokenizer, client: httpx.AsyncClient, log: Path) -> None:
        self.plan = plan
        self.tokenizer = tokenizer
        self.client = client
        self.log = log.open("xb")
        self.calls = self.inputs = self.outputs = 0
        self.cost = Decimal(0)
        self.pending = False
        self.receipt_ids: set[str] = set()

    def record(self, data: dict) -> None:
        self.log.write(canonical_json(data))
        self.log.flush()
        os.fsync(self.log.fileno())

    async def request(self, operation: str, data: dict, texts: Sequence[str]) -> dict:
        if self.pending:
            raise ValueError("unreconciled_provider_attempt")
        plan = self.plan
        embedding = operation == "embed"
        reserve_in = plan.max_input_tokens_per_attempt
        reserve_out = 0 if embedding else plan.max_output_tokens
        tariff = plan.embedding_usd_per_million if embedding else plan.input_usd_per_million
        estimate = sum(len(self.tokenizer.encode(s).ids) for s in texts)
        if not embedding:
            estimate += chat_overhead(self.tokenizer)

        def price(i: int, o: int) -> Decimal:
            return (i * tariff + o * plan.output_usd_per_million) / 1_000_000

        budget = plan.budget
        if (
            estimate > reserve_in
            or self.calls + 1 > budget.calls
            or self.inputs + reserve_in > budget.input_tokens
            or self.outputs + reserve_out > budget.output_tokens
            or self.cost + price(reserve_in, reserve_out) > budget.cost_usd
        ):
            raise ValueError("p_provider_budget_exceeded")
        self.calls += 1
        self.pending = True
        reserved_cost = price(reserve_in, reserve_out)
        self.inputs += reserve_in
        self.outputs += reserve_out
        self.cost += reserved_cost
        self.record(
            dict(
                attempt=self.calls,
                operation=operation,
                status="reserved",
                input_tokens=reserve_in,
                output_tokens=reserve_out,
                cost_usd=str(price(reserve_in, reserve_out)),
                estimated_input_tokens=estimate,
                request_sha256=sha256(canonical_json(data)).hexdigest(),
            )
        )
        response = await self.client.post(plan.embedding_url if embedding else plan.completion_url, json=data)
        request_id = (response.headers.get("x-request-id") or response.headers.get("request-id") or "").strip()
        self.record(
            dict(
                attempt=self.calls,
                operation=operation,
                status="response",
                provider_request_id=request_id or None,
                http_status=response.status_code,
                response_sha256=sha256(response.content).hexdigest(),
            )
        )
        response.raise_for_status()
        if not request_id or request_id in self.receipt_ids:
            raise ValueError("missing_or_duplicate_provider_request_id")
        self.receipt_ids.add(request_id)
        reply = response.json()
        usage = reply["usage"]
        i = usage["prompt_tokens"]
        o = 0 if embedding else usage["completion_tokens"]
        if (
            reply["model"] != data["model"]
            or type(i) is not int
            or type(o) is not int
            or not 0 < i <= reserve_in
            or not 0 <= o <= reserve_out
            or type(usage["total_tokens"]) is not int
            or usage["total_tokens"] != i + o
        ):
            self.record(
                dict(
                    attempt=self.calls,
                    operation=operation,
                    status="receipt_mismatch",
                    reported_input_tokens=i if type(i) is int else None,
                    reported_output_tokens=o if type(o) is int else None,
                )
            )
            raise ValueError("p_provider_receipt_mismatch")
        self.inputs += i - reserve_in
        self.outputs += o - reserve_out
        self.cost += price(i, o) - reserved_cost
        self.record(
            dict(
                attempt=self.calls,
                operation=operation,
                status="settled",
                provider_request_id=request_id,
                input_tokens=i,
                output_tokens=o,
                cost_usd=str(price(i, o)),
                response_sha256=sha256(response.content).hexdigest(),
            )
        )
        self.pending = False
        return reply

    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        reply = await self.request("embed", dict(model=self.plan.embedding_model, input=list(texts)), texts)
        rows = sorted(reply["data"], key=lambda row: row["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError("invalid_embedding_receipt")
        return [r["embedding"] for r in rows]

    async def ask(self, op: str, instruction: str, payload: Mapping) -> str:
        body = canonical_json(payload).decode()
        reply = await self.request(
            op,
            dict(
                model=self.plan.completion_model,
                messages=[dict(role="system", content=instruction), dict(role="user", content=body)],
                temperature=self.plan.temperature,
                seed=self.plan.seed,
                max_tokens=self.plan.max_output_tokens,
                response_format={"type": "json_object"},
                n=1,
            ),
            [instruction, body],
        )
        choices = reply["choices"]
        if len(choices) != 1 or choices[0]["finish_reason"] != "stop":
            raise ValueError("incomplete_p_provider_response")
        return choices[0]["message"]["content"]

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
