"""Transport-only tests for the optional coding-agent adapter."""

from __future__ import annotations

import ast
import io
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request

import pytest

from adapters.coding_agent_mcp.client import AdapterConfig, CallClient, TransportError
from adapters.coding_agent_mcp.server import dispatch, serve

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "adapters" / "coding_agent_mcp"


class _Response:
    def __init__(self, payload: object) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._payload


def test_coding_workflow_uses_post_v1_call_and_separated_credentials() -> None:
    config = AdapterConfig("http://memory.test/v1/call", "tier-b-secret", "tier-c-secret")
    client = CallClient(config)
    requests: list[tuple[Request, float]] = []

    def fake_urlopen(request: Request, *, timeout: float) -> _Response:
        requests.append((request, timeout))
        return _Response({"result": {"ok": True}})

    with patch("adapters.coding_agent_mcp.client.urlopen", fake_urlopen):
        assert client.call("query", {"request": {"text": "failing tests"}}, tier="B") == {"ok": True}
        assert client.call("delete", {"scope": "/u/a/", "target_ref": "x", "deletion_epoch": 1}, tier="C") == {
            "ok": True
        }

    assert len(requests) == 2
    first_request = requests[0][0]
    second_request = requests[1][0]
    assert first_request.full_url == "http://memory.test/v1/call"
    assert second_request.full_url == "http://memory.test/v1/call"
    assert first_request.method == second_request.method == "POST"
    assert first_request.headers["Authorization"] == "Bearer tier-b-secret"
    assert second_request.headers["Authorization"] == "Bearer tier-c-secret"


def test_tool_dispatch_maps_read_write_refute_to_tier_b_and_delete_to_tier_c() -> None:
    calls: list[tuple[str, dict[str, object], str]] = []

    class FakeClient:
        def call(self, operation: str, arguments: dict[str, object], *, tier: str) -> object:
            calls.append((operation, arguments, tier))
            return {"operation": operation}

    for name in (
        "coding_memory_read",
        "coding_memory_write",
        "coding_memory_refute",
        "coding_memory_delete",
    ):
        result = dispatch(
            {"jsonrpc": "2.0", "id": name, "method": "tools/call", "params": {"name": name}}, FakeClient()
        )
        assert result is not None
        result_payload = result["result"]
        assert isinstance(result_payload, dict)
        assert "isError" not in result_payload

    assert calls == [
        ("query", {}, "B"),
        ("ingest_episode", {}, "B"),
        ("refute", {}, "B"),
        ("delete", {}, "C"),
    ]


def test_stdio_transport_uses_newline_delimited_json_rpc() -> None:
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    in_stream = io.TextIOWrapper(io.BytesIO(json.dumps(request).encode("utf-8") + b"\n"), encoding="utf-8")
    out_buffer = io.BytesIO()
    out_stream = io.TextIOWrapper(out_buffer, encoding="utf-8")

    serve(in_stream, out_stream, client=None)  # type: ignore[arg-type]
    out_stream.flush()

    lines = out_buffer.getvalue().split(b"\n")
    assert lines[-1] == b""
    response = json.loads(lines[0])
    assert response["id"] == 1
    assert response["result"]["serverInfo"]["name"] == "chronamind-coding-memory"


def test_config_rejects_any_endpoint_other_than_v1_call() -> None:
    with patch.dict(
        "os.environ",
        {
            "CHRONAMIND_API_URL": "http://memory.test/healthz",
            "CHRONAMIND_TIER_B_TOKEN": "b",
            "CHRONAMIND_TIER_C_TOKEN": "c",
        },
    ):
        with pytest.raises(TransportError, match="endpoint_must_be_v1_call"):
            AdapterConfig.from_environment()


def test_config_requires_distinct_tier_credentials() -> None:
    with pytest.raises(TransportError, match="tier_credentials_must_be_separated"):
        AdapterConfig("http://memory.test/v1/call", "same-secret", "same-secret")


def test_adapter_has_no_direct_engine_or_database_imports() -> None:
    forbidden = {"custom_memory_engine", "psycopg", "asyncpg", "sqlalchemy"}
    for path in ADAPTER.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imports = {
            alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
        }
        imports.update(
            node.module.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        )
        assert imports.isdisjoint(forbidden), path


def test_reference_docs_are_current_and_have_expected_source_links() -> None:
    completed = subprocess.run(
        [sys.executable, "scripts/generate_reference_docs.py", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    api = (ROOT / "docs" / "reference" / "API.md").read_text(encoding="utf-8")
    profiles = (ROOT / "docs" / "reference" / "PROFILES.md").read_text(encoding="utf-8")
    assert "../../PLAN/V2/API_V2.md" in api
    assert "../../src/custom_memory_engine/profiles/coding.json" in profiles
