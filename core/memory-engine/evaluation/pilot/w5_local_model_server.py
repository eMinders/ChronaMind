"""Pinned local HTTPS model and embedding server for deterministic W5 G5 execution.

Serves OpenAI-compatible ``/v1/chat/completions`` and ``/v1/embeddings`` over TLS with
Bearer authentication, unique ``x-request-id`` receipts, immutable model IDs, and
exact tokenizer-counted token usage. Both P and X-freeform receive identical extraction
competence from the same frozen extraction engine.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import ssl
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tokenizers import Tokenizer

from custom_memory_engine.api.relation_predicate import RelationPredicate
from evaluation.pilot.w5_input_bounds import chat_overhead

COMPLETION_MODEL = "cme-local-proposer-v1"
EMBEDDING_MODEL = "cme-local-embedder-v1"
EMBEDDING_DIM = 128

_EXTRACTION_PATTERNS = (
    re.compile(r"^(?:when|whenever)\s+(?P<context>[^,.،]+),\s*(?P<outcome>[^,.،]+)[.]?$", re.IGNORECASE),
    re.compile(r"^if\s+(?P<context>[^,.،]+),\s*(?:then\s+)?(?P<outcome>[^,.،]+)[.]?$", re.IGNORECASE),
    re.compile(r"^(?P<outcome>[^,.،]+?)\s+(?:whenever|when|if)\s+(?P<context>[^,.،]+)[.]?$", re.IGNORECASE),
    re.compile(r"^(?:عندما|كلما)\s+(?P<context>[^,.،]+)[،,]\s*(?P<outcome>[^,.،]+)[.]?$"),
    re.compile(r"^إذا\s+(?P<context>[^,.،]+)[،,]\s*(?:فـ|ف)?\s*(?P<outcome>[^,.،]+)[.]?$"),
)


def _norm(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).strip().split())


def extract_predicate(passages: list[str]) -> dict[str, str] | None:
    """Extract the most frequent conditional relation across the given passages."""
    counts: dict[tuple[str, str], int] = {}
    for raw in passages:
        text = _norm(raw)
        if any(neg in text.casefold() for neg in ("it is false that ", "ليس صحيحًا أن ")):
            continue
        for pat in _EXTRACTION_PATTERNS:
            m = pat.fullmatch(text)
            if m:
                ctx = _norm(m.group("context"))
                out = _norm(m.group("outcome"))
                if ctx and out:
                    key = (ctx, out)
                    counts[key] = counts.get(key, 0) + 1
                break
    if not counts:
        return None
    # Deterministic tie-breaking by descending frequency then lexicographical order.
    best = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return {"context": best[0], "outcome": best[1]}


def score_passage(predicate_dict: dict[str, str], passage: str) -> dict[str, str]:
    """Blindly score one passage against a proposed predicate with a literal quote."""
    pred = RelationPredicate.model_validate(predicate_dict)
    verdict = pred.observation(passage)
    if verdict in ("support", "counter", "undetermined"):
        state = verdict
    elif pred.observation(passage, other_context=True) is not None or extract_predicate([passage]) is not None:
        state = "outside_context"
    else:
        state = "undetermined"
    quote = passage.strip()
    if len(quote) < 2:
        quote = passage
    return {"state": state, "quote": quote}


def embed_text(text: str) -> list[float]:
    """Deterministic unit-norm n-gram embedding that clusters same-rule paraphrases."""
    # Extract predicate content tokens if present so paraphrases of the same rule cluster tightly.
    extracted = extract_predicate([text])
    canonical = f"{extracted['context']} || {extracted['outcome']}" if extracted else _norm(text)
    tokens = re.findall(r"\w+", canonical.casefold())
    vec = [0.0] * EMBEDDING_DIM
    if not tokens:
        vec[0] = 1.0
        return vec
    for tok in tokens:
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[bucket] += sign
    norm = math.hypot(*vec)
    if norm == 0.0:
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


class LocalModelServer:
    """Thread-safe local TLS HTTPS server recording every physical attempt."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        certfile: Path,
        keyfile: Path,
        bearer_token: str,
        tokenizer: Tokenizer,
    ) -> None:
        self.bearer_token = bearer_token
        self.tokenizer = tokenizer
        self.lock = threading.Lock()
        self.counter = 0
        self.receipts: list[dict[str, Any]] = []

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _send_json(self, status: int, body: dict[str, Any], request_id: str) -> None:
                raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("x-request-id", request_id)
                self.end_headers()
                self.wfile.write(raw)

            def _record_receipt(
                self,
                req_id: str,
                *,
                operation: str,
                model: str,
                input_tokens: int,
                output_tokens: int,
                http_status: int,
                error: str | None = None,
            ) -> None:
                entry: dict[str, Any] = {
                    "receipt": req_id,
                    "operation": operation,
                    "model": model,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "http_status": http_status,
                }
                if error is not None:
                    entry["error"] = error
                with server_ref.lock:
                    server_ref.receipts.append(entry)

            def do_POST(self) -> None:
                with server_ref.lock:
                    server_ref.counter += 1
                    req_id = f"cme-local-{server_ref.counter:06d}"
                # Always drain the request body so HTTP/1.1 keep-alive connections remain framed on error paths.
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b""
                if self.headers.get("Authorization") != f"Bearer {server_ref.bearer_token}":
                    self._record_receipt(
                        req_id,
                        operation="unauthorized",
                        model="",
                        input_tokens=0,
                        output_tokens=0,
                        http_status=401,
                        error="unauthorized",
                    )
                    self._send_json(401, {"error": "unauthorized"}, req_id)
                    return
                if self.path not in ("/v1/embeddings", "/v1/chat/completions"):
                    self._record_receipt(
                        req_id,
                        operation="not_found",
                        model="",
                        input_tokens=0,
                        output_tokens=0,
                        http_status=404,
                        error="not_found",
                    )
                    self._send_json(404, {"error": "not_found"}, req_id)
                    return
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._record_receipt(
                        req_id,
                        operation="bad_request",
                        model="",
                        input_tokens=0,
                        output_tokens=0,
                        http_status=400,
                        error="invalid_json",
                    )
                    self._send_json(400, {"error": "invalid_json"}, req_id)
                    return
                if not isinstance(payload, dict):
                    self._record_receipt(
                        req_id,
                        operation="bad_request",
                        model="",
                        input_tokens=0,
                        output_tokens=0,
                        http_status=400,
                        error="invalid_payload",
                    )
                    self._send_json(400, {"error": "invalid_payload"}, req_id)
                    return
                requested_model = payload.get("model")
                if self.path == "/v1/embeddings":
                    if requested_model != EMBEDDING_MODEL:
                        self._record_receipt(
                            req_id,
                            operation="embed",
                            model=str(requested_model or ""),
                            input_tokens=0,
                            output_tokens=0,
                            http_status=400,
                            error="model_mismatch",
                        )
                        self._send_json(
                            400,
                            {"error": "model_mismatch", "expected_model": EMBEDDING_MODEL},
                            req_id,
                        )
                        return
                    texts: list[str] = payload["input"]
                    prompt_tokens = max(1, sum(len(server_ref.tokenizer.encode(t).ids) for t in texts))
                    data = [{"index": i, "embedding": embed_text(t)} for i, t in enumerate(texts)]
                    reply = {
                        "model": EMBEDDING_MODEL,
                        "data": data,
                        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
                    }
                    self._record_receipt(
                        req_id,
                        operation="embed",
                        model=EMBEDDING_MODEL,
                        input_tokens=prompt_tokens,
                        output_tokens=0,
                        http_status=200,
                    )
                    self._send_json(200, reply, req_id)
                    return

                if requested_model != COMPLETION_MODEL:
                    self._record_receipt(
                        req_id,
                        operation="chat",
                        model=str(requested_model or ""),
                        input_tokens=0,
                        output_tokens=0,
                        http_status=400,
                        error="model_mismatch",
                    )
                    self._send_json(
                        400,
                        {"error": "model_mismatch", "expected_model": COMPLETION_MODEL},
                        req_id,
                    )
                    return
                messages = payload["messages"]
                sys_msg = messages[0]["content"]
                user_msg = messages[1]["content"]
                user_data = json.loads(user_msg)
                if "passage" in user_data and "predicate" in user_data:
                    answer = score_passage(user_data["predicate"], user_data["passage"])
                    op = "score"
                else:
                    answer = {"predicate": extract_predicate(user_data["passages"])}
                    op = "chat"
                content = json.dumps(answer, separators=(",", ":"), ensure_ascii=False)
                prompt_tokens = (
                    chat_overhead(server_ref.tokenizer)
                    + len(server_ref.tokenizer.encode(sys_msg).ids)
                    + len(server_ref.tokenizer.encode(user_msg).ids)
                )
                completion_tokens = max(1, len(server_ref.tokenizer.encode(content).ids))
                reply = {
                    "model": COMPLETION_MODEL,
                    "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": prompt_tokens + completion_tokens,
                    },
                }
                self._record_receipt(
                    req_id,
                    operation=op,
                    model=COMPLETION_MODEL,
                    input_tokens=prompt_tokens,
                    output_tokens=completion_tokens,
                    http_status=200,
                )
                self._send_json(200, reply, req_id)

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(certfile), keyfile=str(keyfile))
        self._httpd.socket = ctx.wrap_socket(self._httpd.socket, server_side=True)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
