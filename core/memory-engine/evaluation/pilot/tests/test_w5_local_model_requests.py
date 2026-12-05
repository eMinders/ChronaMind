"""Synthetic HTTPS controls for request validation and per-attempt receipts."""

import json
import ssl
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from evaluation.pilot import w5_local_model_server as provider
from evaluation.pilot.tests.test_w5_prospective_pipeline import _minimal_byte_tokenizer, _self_signed_tls

type Endpoint = tuple[provider.LocalModelServer, httpx.Client]


@pytest.fixture
def endpoint(tmp_path: Path) -> Iterator[Endpoint]:
    cert, key = _self_signed_tls(tmp_path)
    server = provider.LocalModelServer(
        host="127.0.0.1", port=0, certfile=cert, keyfile=key, bearer_token="test", tokenizer=_minimal_byte_tokenizer()
    )
    server.start()
    try:
        with httpx.Client(
            base_url=f"https://127.0.0.1:{server.port}/v1/",
            verify=ssl.create_default_context(cafile=str(cert)),
            headers={"Authorization": "Bearer test"},
            trust_env=False,
        ) as client:
            yield server, client
    finally:
        server.stop()


def _messages(user: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": "example"}, {"role": "user", "content": user}]


def test_each_invalid_call_has_one_static_content_free_receipt_and_healthy_calls_still_work(
    endpoint: Endpoint,
) -> None:
    server, client = endpoint
    embed = {"model": provider.EMBEDDING_MODEL}
    chat = {"model": provider.COMPLETION_MODEL}
    invalid = [
        ("embeddings", embed),
        *(("embeddings", {**embed, "input": value}) for value in ("example", [], [1], [None], {})),
        ("chat/completions", chat),
        *(
            ("chat/completions", {**chat, "messages": value})
            for value in (
                {},
                [],
                [{}],
                [{}, {}],
                _messages("{}") + [{}],
                list(reversed(_messages("{}"))),
                [_messages("{}")[0], {"role": "user", "content": []}],
                _messages("unfinished"),
                _messages("[]"),
                _messages('{"passages":"example"}'),
                _messages('{"passages":[null]}'),
                _messages('{"passage":"example"}'),
                _messages('{"predicate":{},"passage":"example"}'),
                _messages('{"predicate":{"context":"a","outcome":"b"},"passage":null}'),
            )
        ),
    ]
    ids = []
    for path, data in invalid:
        response = client.post(path, json=data)
        assert response.status_code == 400
        assert response.json() == {"error": "invalid_payload"}
        receipt = response.headers["x-request-id"]
        ids.append(receipt)
        assert server.receipts[-1] == {
            "receipt": receipt,
            "operation": "bad_request",
            "model": "",
            "http_status": 400,
            "input_tokens": 0,
            "output_tokens": 0,
            "error": "invalid_payload",
        }

    mismatch = client.post("embeddings", json={"model": "example"})
    assert mismatch.status_code == 400
    assert mismatch.json() == {"error": "model_mismatch", "expected_model": provider.EMBEDDING_MODEL}
    assert server.receipts[-1]["model"] == ""
    ids.append(mismatch.headers["x-request-id"])

    passage = "When a, b."
    predicate = {"context": "a", "outcome": "b"}
    for operation, path, data in (
        ("embed", "embeddings", {**embed, "input": [passage]}),
        ("chat", "chat/completions", {**chat, "messages": _messages(json.dumps({"passages": [passage]}))}),
        (
            "score",
            "chat/completions",
            {**chat, "messages": _messages(json.dumps({"predicate": predicate, "passage": passage}))},
        ),
    ):
        response = client.post(path, json=data)
        assert response.status_code == 200
        body = response.json()
        if operation == "embed":
            assert len(body["data"][0]["embedding"]) == provider.EMBEDDING_DIM
        else:
            answer = json.loads(body["choices"][0]["message"]["content"])
            assert answer == (
                {"predicate": predicate} if operation == "chat" else {"state": "support", "quote": passage}
            )
        ids.append(response.headers["x-request-id"])
        entry = server.receipts[-1]
        assert entry["operation"] == operation
        assert entry["input_tokens"] == body["usage"]["prompt_tokens"] > 0
        assert entry["output_tokens"] == body["usage"].get("completion_tokens", 0)
    assert [r["receipt"] for r in server.receipts] == ids
    assert server.counter == len(set(ids)) == len(ids)


def test_stream_without_a_declared_length_gets_a_static_failure_receipt(endpoint: Endpoint) -> None:
    server, client = endpoint
    response = client.post("embeddings", content=iter([b"{}"]), headers={"Expect": "100-continue"})
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_content_length"}
    assert response.headers["connection"] == "close"
    assert server.counter == len(server.receipts) == 1
    assert server.receipts[0]["receipt"] == response.headers["x-request-id"]
    assert server.receipts[0]["input_tokens"] == server.receipts[0]["output_tokens"] == 0


def test_body_at_limit_is_processed_and_next_byte_is_rejected(
    endpoint: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    server, client = endpoint
    body = json.dumps({"model": provider.EMBEDDING_MODEL, "input": ["hello"]}).encode()
    monkeypatch.setattr(provider, "MAX_REQUEST_BYTES", len(body))
    for suffix, expected in ((b" ", 413), (b"", 200)):
        response = client.post("embeddings", content=body + suffix)
        assert response.status_code == expected
        assert server.receipts[-1]["receipt"] == response.headers["x-request-id"]
        if expected == 413:
            assert response.json() == {"error": "body_too_large"}
            assert response.headers["connection"] == "close"
            assert server.receipts[-1]["input_tokens"] == server.receipts[-1]["output_tokens"] == 0
    assert server.counter == len(server.receipts) == 2
