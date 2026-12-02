"""Invented P transport, frozen exposure and budget controls."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from tokenizers import Tokenizer
from tokenizers.models import WordLevel

from custom_memory_engine.api.relation_predicate import RelationPredicate
from evaluation.pilot.w5_p_provider import MeteredModel, ModelPlan, ProviderBudget
from evaluation.pilot.w5_pattern_publisher import Followup, PatternSchedule, PublicPatterns, checks
from evaluation.pilot.w5_user_publisher import Event


def plan(root: Path) -> ModelPlan:
    raw = Tokenizer(WordLevel({"unknown": 0}, unk_token="unknown")).to_str().encode()
    (root / "p-tokenizer.json").write_bytes(raw)
    return ModelPlan(
        completion_url="https://r.invalid/chat",
        embedding_url="https://r.invalid/embed",
        completion_model="chat-immutable",
        embedding_model="embedding-immutable",
        temperature=0,
        seed=4,
        chat_framing="two-unnamed-messages-3-plus-3-v1",
        tokenizer_sha256=sha256(raw).hexdigest(),
        max_output_tokens=10,
        max_input_tokens_per_attempt=20,
        proposal_prompt="invented primary",
        freeform_prompt="invented comparator",
        score_prompt="invented score",
        input_usd_per_million=Decimal(2),
        output_usd_per_million=Decimal(4),
        embedding_usd_per_million=Decimal(3),
        budget=ProviderBudget(calls=1, input_tokens=30, output_tokens=10, cost_usd=Decimal("0.1")),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    (
        "ok",
        "missing_request_id",
        "missing_usage",
        "wrong_model",
        "too_many_tokens",
        "redirect",
        "insufficient_budget",
        "zero_price_budget",
    ),
)
async def test_no_transmission_without_reservation_and_no_unaccounted_retry(tmp_path, case) -> None:
    cfg = plan(tmp_path)
    log = tmp_path / "attempts"
    if case == "insufficient_budget":
        cfg = cfg.model_copy(update={"budget": cfg.budget.model_copy(update={"input_tokens": 19})})
    if case == "zero_price_budget":
        cfg = cfg.model_copy(update={"budget": cfg.budget.model_copy(update={"cost_usd": Decimal("0.000001")})})
    calls = []

    def reply(req):
        records = list(map(json.loads, log.read_text().splitlines()))
        assert records[-1]["status"] == "reserved" and records[-1]["input_tokens"] == 20
        calls.append(req.url.path)
        if case == "redirect":
            return httpx.Response(307, headers={"location": "https://other.invalid/"})
        data: dict = dict(
            model="wrong" if case == "wrong_model" else "chat-immutable",
            choices=[dict(finish_reason="stop", message={"content": '{"predicate":null}'})],
        )
        if case != "missing_usage":
            i = 21 if case == "too_many_tokens" else 3
            data["usage"] = {"prompt_tokens": i, "completion_tokens": 2, "total_tokens": i + 2}
        return httpx.Response(200, json=data, headers={} if case == "missing_request_id" else {"x-request-id": "one"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), follow_redirects=False) as client:
        model = MeteredModel(cfg, cfg.tokenizer(tmp_path), client, log)
        try:
            if case == "ok":
                assert await model.propose(("made up",)) is None
                assert json.loads(log.read_text().splitlines()[-1])["provider_request_id"] == "one"
                assert (model.inputs, model.outputs, model.cost) == (3, 2, Decimal("0.000014"))
            else:
                with pytest.raises((ValueError, KeyError, httpx.HTTPStatusError)):
                    await model.propose(("made up",))
            with pytest.raises(ValueError):
                await model.propose(("made up",))
        finally:
            model.log.close()
    assert len(calls) == (0 if case in ("insufficient_budget", "zero_price_budget") else 1)
    if calls and case != "ok":
        assert (model.inputs, model.outputs, model.cost) == (20, 10, Decimal("0.00008"))
        assert "settled" not in log.read_text()


def invented_case() -> dict:
    start = datetime(2010, 1, 4, tzinfo=UTC)

    def event(key, week):
        return dict(key=key, time=(start + timedelta(weeks=week)).isoformat(), text="Invented visible text.")

    def trial(start_week):
        def segment(w):
            return dict(held=[event(f"h{w + i}", w + i) for i in range(3)], controls=[event(f"c{w}", w + 3)])

        return dict(
            support=[event(f"s{start_week}-{i}", start_week) for i in range(2)],
            observed=segment(start_week + 1),
            alternate=segment(start_week + 6),
        )

    return dict(cluster="one", discovery=[event("d0", 0), event("d1", 0)], **trial(1), probe=trial(20))


@pytest.mark.parametrize(
    "alteration",
    (
        "none",
        "gold",
        "reused_source",
        "unmatched_alternate",
        "future_discovery",
        "precomputed_control",
        "probe_overlap",
    ),
)
def test_blind_projection_and_matched_windows(alteration) -> None:
    case = invented_case()
    start = datetime(2010, 1, 4, tzinfo=UTC)
    if alteration == "gold":
        case["discovery"][0]["latent_rule"] = "sealed"
    elif alteration == "reused_source":
        case["alternate"]["held"][0]["key"] = case["support"][0]["key"]
    elif alteration == "unmatched_alternate":
        case["alternate"]["held"][0]["time"] = (start + timedelta(weeks=7, hours=2)).isoformat()
    elif alteration == "future_discovery":
        case["discovery"][0]["time"] = case["support"][0]["time"]
    elif alteration == "precomputed_control":
        case["probe"]["refutations"] = [True] * 3
    elif alteration == "probe_overlap":
        case["probe"]["support"][0]["time"] = case["observed"]["held"][0]["time"]
    raw = json.dumps(dict(version=1, suite="P", edition="invented", scenarios=[case]))
    if alteration == "none":
        assert PublicPatterns.model_validate_json(raw).scenarios[0].cluster == "one"
    else:
        with pytest.raises(ValidationError):
            PublicPatterns.model_validate_json(raw)


@pytest.mark.parametrize("dimension", ("none", "discovery", "passage", "escaping", "support", "held", "controls"))
def test_public_schedule_refuses_oversized_slices(dimension) -> None:
    case = invented_case()
    if dimension == "discovery":
        case["discovery"].append(dict(case["discovery"][0], key="extra"))
    elif dimension == "passage":
        case["discovery"][1]["text"] = "longer X" * 8
    elif dimension == "escaping":
        case["discovery"][1]["text"] = "\u0001" * 8
    elif dimension == "support":
        case["probe"]["support"].append(dict(case["probe"]["support"][-1], key="extra"))
    elif dimension in ("held", "controls"):
        for key in ("observed", "alternate"):
            group = case["probe"][key][dimension]
            group.append(dict(group[-1], key=key + "-extra"))
    parsed = PublicPatterns.model_validate_json(
        json.dumps(dict(version=1, suite="P", edition="fixture", scenarios=[case]))
    )
    schedule = PatternSchedule(
        discovery_passages=2,
        proposal_groups=1,
        escaped_bytes_per_discovery_passage=40,
        tokens_per_discovery_passage=32,
        support_passages=2,
        held_passages=3,
        control_passages=1,
    )
    if dimension == "none":
        schedule.validate_case(parsed.scenarios[0], len)
    else:
        with pytest.raises(ValueError, match="exceeds_signed_schedule"):
            schedule.validate_case(parsed.scenarios[0], len)


def test_six_discovery_passages_and_four_groups_fit_at_exact_worst_case(tmp_path) -> None:
    cfg = plan(tmp_path)
    # 1 embedding, 4 proposals, 24 scores, each charged at its full configured token cap.
    cfg = cfg.model_copy(
        update={"budget": ProviderBudget(calls=29, input_tokens=580, output_tokens=280, cost_usd=Decimal("0.0023"))}
    )
    cfg.require_schedule_budget(6, 4)
    for field, value in [
        ("calls", 28),
        ("input_tokens", 579),
        ("output_tokens", 279),
        ("cost_usd", Decimal("0.002299")),
    ]:
        with pytest.raises(ValueError, match="worst_case_provider_budget"):
            cfg.model_copy(update={"budget": cfg.budget.model_copy(update={field: value})}).require_schedule_budget(
                6, 4
            )
    with pytest.raises(ValueError, match="worst_case_provider_budget"):
        cfg.require_schedule_budget(32, 4)


def test_tokenizer_and_closed_schema_refuse_drift(tmp_path) -> None:
    cfg = plan(tmp_path)
    (tmp_path / "p-tokenizer.json").write_bytes(b"different tokenizer")
    with pytest.raises(ValueError, match="tokenizer_digest_mismatch"):
        cfg.tokenizer(tmp_path)
    with pytest.raises(ValidationError):
        ModelPlan.model_validate(dict(**cfg.model_dump(), adapter_module="untrusted"))


def test_lifetime_and_block_permutation_are_distinct_from_base_rate_and_uncorrected_dependence() -> None:
    p = RelationPredicate(context="the lamp flashes", outcome="the fan stops")
    start = datetime(2010, 1, 4, tzinfo=UTC)

    def event(i, text):
        return Event(key=f"k{i}", time=start + timedelta(weeks=i), text=text)

    f = Followup(
        held=tuple(event(i, "When the lamp flashes, the fan stops.") for i in range(85)),
        controls=(event(86, "When the bell rings, it is false that the fan stops."),),
    )
    c = checks(p, f, {e.key: e.key for e in f.timeline()})
    assert c.majority and c.dependence and c.negative and not c.lifetime and not c.permutation
