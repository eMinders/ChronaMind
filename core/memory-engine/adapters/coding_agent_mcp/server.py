"""Minimal MCP stdio server for coding-agent memory tools.

This implements the MCP JSON-RPC messages needed by a coding client without
adding an SDK dependency. The only outgoing engine request is the client's
``POST /v1/call`` call.
"""

from __future__ import annotations

import hmac
import json
import sys
from collections.abc import Mapping
from typing import Any, Protocol, TextIO

from .client import AdapterConfig, CallClient, TransportError

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "coding_memory_read",
        "description": "Read repository-scoped memory through the Tier B engine API.",
        "inputSchema": {
            "type": "object",
            "properties": {"request": {"type": "object"}},
            "required": ["request"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_memory_write",
        "description": "Record a coding-agent episode through the Tier B engine API.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "source": {"type": "object"},
                "content": {"type": "string"},
                "event_time": {"type": "string"},
                "idempotency_key": {"type": "string"},
                "visibility": {"type": "string"},
            },
            "required": ["scope", "source", "content", "event_time", "idempotency_key", "visibility"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_memory_refute",
        "description": "Refute an inferred coding memory through the Tier B engine API.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string"},
                "counter_evidence": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 32,
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "ref": {"type": "string", "minLength": 1, "maxLength": 256},
                            "span": {"type": "string"},
                            "content_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                            "association_id": {"type": "string"},
                        },
                        "required": ["type", "ref"],
                        "additionalProperties": False,
                    },
                },
                "reason": {"type": "string"},
            },
            "required": ["artifact_id", "counter_evidence", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_memory_delete",
        "description": "Delete repository-scoped memory through the Tier C engine API.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {"type": "string"},
                "target_ref": {"type": "string"},
                "deletion_epoch": {"type": "integer"},
                "confirmation": {"type": "string", "minLength": 1},
            },
            "required": ["scope", "target_ref", "deletion_epoch", "confirmation"],
            "additionalProperties": False,
        },
    },
)

TOOL_CALLS: dict[str, tuple[str, str]] = {
    "coding_memory_read": ("query", "B"),
    "coding_memory_write": ("ingest_episode", "B"),
    "coding_memory_refute": ("refute", "B"),
    "coding_memory_delete": ("delete", "C"),
}


class _CallClient(Protocol):
    def call(self, operation: str, arguments: dict[str, Any], *, tier: str) -> Any: ...


def dispatch(
    message: Mapping[str, Any], client: _CallClient, *, delete_confirmation: str | None = None
) -> dict[str, Any] | None:
    """Dispatch one JSON-RPC request or notification."""
    method = message.get("method")
    request_id = message.get("id")
    if not isinstance(method, str):
        return _error(request_id, -32600, "invalid_request")
    if request_id is None and method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _response(
            request_id,
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "chronamind-coding-memory", "version": "1"},
            },
        )
    if method == "tools/list":
        tools = tuple(
            tool for tool in TOOLS if tool["name"] != "coding_memory_delete" or delete_confirmation is not None
        )
        return _response(request_id, {"tools": list(tools)})
    if method != "tools/call":
        return _error(request_id, -32601, "method_not_found")
    params = message.get("params")
    if not isinstance(params, Mapping) or not isinstance(params.get("name"), str):
        return _error(request_id, -32602, "tool_name_required")
    name = params["name"]
    call = TOOL_CALLS.get(name)
    arguments = params.get("arguments", {})
    if call is None or not isinstance(arguments, dict):
        return _error(request_id, -32602, "invalid_tool_arguments")
    if name == "coding_memory_delete":
        supplied = arguments.get("confirmation")
        if delete_confirmation is None:
            return _response(
                request_id,
                {"content": [{"type": "text", "text": "delete_confirmation_required"}], "isError": True},
            )
        try:
            confirmed = isinstance(supplied, str) and hmac.compare_digest(
                supplied.encode("utf-8"), delete_confirmation.encode("utf-8")
            )
        except UnicodeEncodeError:
            confirmed = False
        if not confirmed:
            return _response(
                request_id,
                {"content": [{"type": "text", "text": "delete_confirmation_invalid"}], "isError": True},
            )
        arguments = {key: value for key, value in arguments.items() if key != "confirmation"}
    operation, tier = call
    try:
        result = client.call(operation, arguments, tier=tier)
    except TransportError as error:
        return _response(request_id, {"content": [{"type": "text", "text": str(error)}], "isError": True})
    return _response(
        request_id,
        {"content": [{"type": "text", "text": json.dumps(result, sort_keys=True)}], "structuredContent": result},
    )


def serve(
    in_stream: TextIO, out_stream: TextIO, client: _CallClient, *, delete_confirmation: str | None = None
) -> None:
    """Serve newline-delimited MCP JSON-RPC messages over stdio."""
    for line in in_stream:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except (TypeError, json.JSONDecodeError):
            response = _error(None, -32700, "parse_error")
        else:
            response = (
                dispatch(message, client, delete_confirmation=delete_confirmation)
                if isinstance(message, Mapping)
                else _error(None, -32600, "invalid_request")
            )
        if response is not None:
            out_stream.write(json.dumps(response, separators=(",", ":")) + "\n")
            out_stream.flush()


def main() -> int:
    return _serve_from_environment()


def _serve_from_environment() -> int:
    try:
        config = AdapterConfig.from_environment()
    except TransportError as error:
        print(str(error), file=sys.stderr)
        return 2
    serve(sys.stdin, sys.stdout, CallClient(config), delete_confirmation=config.delete_confirmation)
    return 0


def _response(request_id: object, result: object) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: object, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


if __name__ == "__main__":
    raise SystemExit(main())
