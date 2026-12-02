"""Preclaim token proofs on complete serialized requests and pathological permitted strings."""

import json

import pytest
from tokenizers import Tokenizer, decoders, models, normalizers, pre_tokenizers, processors

from evaluation.harness.config import canonical_json
from evaluation.pilot.w5_input_bounds import chat_overhead, escaped_content_bytes, request_bounds


def byte_bpe() -> Tokenizer:
    alphabet = sorted(pre_tokenizers.ByteLevel.alphabet())
    vocab = {c: i for i, c in enumerate(alphabet)}
    vocab["aa"] = len(vocab)
    t = Tokenizer(models.BPE(vocab, [("a", "a")]))
    t.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    t.decoder = decoders.ByteLevel()
    return t


def word_whitespace() -> Tokenizer:
    t = Tokenizer(models.WordLevel({"UNK": 0}, unk_token="UNK"))
    t.pre_tokenizer = pre_tokenizers.Whitespace()
    return t


def bounds(t, passage, prompt, cap=32):
    return request_bounds(
        t,
        passages=2,
        tokens_per_passage=len(t.encode(passage).ids),
        escaped_bytes_per_passage=escaped_content_bytes(passage),
        output_cap=cap,
        proposal_prompt="propose",
        freeform_prompt="predict",
        score_prompt=prompt,
    )


def test_aggregate_feasible_envelope_cannot_cover_the_longer_valid_score_context() -> None:
    tokenizer = word_whitespace()
    passage = "lamp flashes"
    prompt = " ".join(["review"] * 38)
    result = bounds(tokenizer, passage, prompt)
    assert max(result.embedding, result.proposal, result.freeform) <= 64 < result.score
    for n, original, output in ((1, 55, 12), (17, 71, 28)):
        predicate = {"context": " ".join(["lamp"] * n), "outcome": "fan stops"}
        assert len(tokenizer.encode(canonical_json({"predicate": predicate}).decode()).ids) == output <= 32
        score = canonical_json({"predicate": predicate, "passage": passage}).decode()
        assert len(tokenizer.encode(prompt).ids) + len(tokenizer.encode(score).ids) == original
        assert original + chat_overhead(tokenizer) <= result.score <= 4096


@pytest.mark.parametrize("field", ["proposal_prompt", "freeform_prompt", "score_prompt"])
def test_each_complete_signed_instruction_counts_independently(field) -> None:
    tokenizer = byte_bpe()
    args: dict = dict(
        passages=2,
        tokens_per_passage=4,
        escaped_bytes_per_passage=12,
        output_cap=20,
        proposal_prompt="abc",
        freeform_prompt="abc",
        score_prompt="abc",
    )
    small = request_bounds(tokenizer, **args)
    assert max(small.embedding, small.proposal, small.freeform, small.score) < 256
    args[field] = "界" * 100
    wide = request_bounds(tokenizer, **args)
    for name in ("proposal", "freeform", "score"):
        if field == name + "_prompt":
            assert getattr(wide, name) > 256
        else:
            assert getattr(wide, name) == getattr(small, name)


@pytest.mark.parametrize("factory", [byte_bpe, word_whitespace])
@pytest.mark.parametrize("content", ['\\"\\n\t\x01', "🔬ع灯", "\ufffd\x00𝄞", "e\u0301" * 35])
def test_escaped_utf8_and_full_framing_are_covered(factory, content) -> None:
    tokenizer = factory()
    predicate = {"context": content, "outcome": content}
    answer = canonical_json({"predicate": predicate}).decode()
    result = bounds(tokenizer, content, "score", cap=len(tokenizer.encode(answer).ids))

    def count(prompt, payload):
        return (
            chat_overhead(tokenizer)
            + len(tokenizer.encode(prompt).ids)
            + len(tokenizer.encode(canonical_json(payload).decode()).ids)
        )

    assert result.embedding == 2 * len(tokenizer.encode(content).ids)
    assert count("predict", {"passages": [content, content]}) <= result.freeform
    assert count("propose", {"passages": [content, content]}) <= result.proposal
    assert count("score", {"passage": content, "predicate": predicate}) <= result.score
    assert escaped_content_bytes(content) == len(json.dumps(content, ensure_ascii=False).encode()) - 2


def test_lossy_byte_decoder_expansion_at_generated_token_seams() -> None:
    t = byte_bpe()
    prefix = t.encode('{"predicate":{"context":"').ids
    suffix = t.encode('","outcome":"ok"}}').ids
    byte_ff = t.token_to_id("ÿ")
    assert byte_ff is not None
    ids = prefix + [byte_ff] * 160 + suffix
    output = t.decode(ids)
    predicate = json.loads(output)["predicate"]
    assert predicate["context"] == "\ufffd" * 160
    body = canonical_json({"predicate": predicate, "passage": "a"}).decode()
    actual = chat_overhead(t) + len(t.encode("score").ids) + len(t.encode(body).ids)
    assert len(output.encode()) > 2 * len(ids)
    assert actual <= bounds(t, "a", "score", cap=len(ids)).score


@pytest.mark.parametrize(
    "change",
    ["normalization", "added", "padding", "truncation", "post_processing", "prefix_space", "missing_alphabet"],
)
def test_unproven_tokenizer_configurations_are_refused(change) -> None:
    t = byte_bpe()
    if change == "normalization":
        t.normalizer = normalizers.Replace("x", "expanded " * 1000)
    elif change == "added":
        t.add_special_tokens(["<invented>"])
    elif change == "padding":
        t.enable_padding(length=4096)
    elif change == "truncation":
        t.enable_truncation(max_length=1)
    elif change == "post_processing":
        t.post_processor = processors.TemplateProcessing(single="$0 special", special_tokens=[("special", 1)])
    elif change == "prefix_space":
        t.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=True)
    else:
        t.model = models.BPE({"a": 0}, [])
    with pytest.raises(ValueError, match="unsupported_p_"):
        bounds(t, "x", "score")
