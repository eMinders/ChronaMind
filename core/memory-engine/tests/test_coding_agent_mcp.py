"""Transport-only tests for the optional coding-agent adapter."""

from __future__ import annotations

import ast
import io
import json
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.request import ProxyHandler, Request

import pytest

from adapters.coding_agent_mcp import client as client_module
from adapters.coding_agent_mcp.client import AdapterConfig, CallClient, TransportError
from adapters.coding_agent_mcp.server import TOOLS, dispatch, serve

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
    config = AdapterConfig("https://memory.test/v1/call", "tier-b-secret", "tier-c-secret")
    client = CallClient(config)
    requests: list[tuple[Request, float]] = []

    def fake_urlopen(request: Request, *, timeout: float) -> _Response:
        requests.append((request, timeout))
        return _Response({"result": {"ok": True}})

    with patch("adapters.coding_agent_mcp.client._NO_REDIRECT_OPENER.open", fake_urlopen):
        assert client.call("query", {"request": {"text": "failing tests"}}, tier="B") == {"ok": True}
        assert client.call("delete", {"scope": "/u/a/", "target_ref": "x", "deletion_epoch": 1}, tier="C") == {
            "ok": True
        }

    assert len(requests) == 2
    first_request = requests[0][0]
    second_request = requests[1][0]
    assert first_request.full_url == "https://memory.test/v1/call"
    assert second_request.full_url == "https://memory.test/v1/call"
    assert first_request.method == second_request.method == "POST"
    assert first_request.headers["Authorization"] == "Bearer tier-b-secret"
    assert second_request.headers["Authorization"] == "Bearer tier-c-secret"


def test_coding_workflow_integration_uses_only_v1_call() -> None:
    requests: list[tuple[str, str, dict[str, object]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            body = json.loads(self.rfile.read(length))
            requests.append((self.path, self.headers["Authorization"], body))
            payload = json.dumps({"result": {"accepted": True, "operation": body["operation"]}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        client = CallClient(
            AdapterConfig(f"http://127.0.0.1:{server.server_port}/v1/call", "tier-b-secret", "tier-c-secret")
        )
        calls = (
            ("query", {"request": {"text": "test failure"}}, "B"),
            ("ingest_episode", {"scope": "/u/a/", "content": "build passed"}, "B"),
            (
                "refute",
                {
                    "artifact_id": "a1",
                    "counter_evidence": [{"type": "file", "ref": "tests/test_app.py"}],
                    "reason": "fixed",
                },
                "B",
            ),
            ("delete", {"scope": "/u/a/", "target_ref": "a1", "deletion_epoch": 1}, "C"),
        )
        for operation, arguments, tier in calls:
            assert client.call(operation, arguments, tier=tier) == {"accepted": True, "operation": operation}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    assert [path for path, _token, _body in requests] == ["/v1/call"] * 4
    assert [token for _path, token, _body in requests] == [
        "Bearer tier-b-secret",
        "Bearer tier-b-secret",
        "Bearer tier-b-secret",
        "Bearer tier-c-secret",
    ]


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
    ):
        result = dispatch(
            {"jsonrpc": "2.0", "id": name, "method": "tools/call", "params": {"name": name}}, FakeClient()
        )
        assert result is not None
        result_payload = result["result"]
        assert isinstance(result_payload, dict)
        assert "isError" not in result_payload

    result = dispatch(
        {
            "jsonrpc": "2.0",
            "id": "coding_memory_delete",
            "method": "tools/call",
            "params": {"name": "coding_memory_delete", "arguments": {"confirmation": "approved"}},
        },
        FakeClient(),
        delete_confirmation="approved",
    )
    assert result is not None
    assert "isError" not in result["result"]

    assert calls == [
        ("query", {}, "B"),
        ("ingest_episode", {}, "B"),
        ("refute", {}, "B"),
        ("delete", {}, "C"),
    ]


def test_standard_stdio_initialize_is_newline_delimited() -> None:
    input_stream = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}) + "\n")
    output_stream = io.StringIO()

    class FakeClient:
        def call(self, operation: str, arguments: dict[str, object], *, tier: str) -> object:
            del operation, arguments
            raise AssertionError(f"unexpected tool call at initialize: {tier}")

    serve(input_stream, output_stream, FakeClient())
    output_lines = output_stream.getvalue().splitlines()
    assert len(output_lines) == 1
    response = json.loads(output_lines[0])
    assert response["id"] == 1
    assert response["result"]["capabilities"] == {"tools": {}}


def test_delete_is_hidden_and_rejected_without_out_of_band_confirmation() -> None:
    class FakeClient:
        def call(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("delete must not reach the client")

    listed = dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, FakeClient())
    assert listed is not None
    assert "coding_memory_delete" not in {tool["name"] for tool in listed["result"]["tools"]}
    refused = dispatch(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "coding_memory_delete"}},
        FakeClient(),
    )
    assert refused is not None
    assert refused["result"]["isError"] is True
    assert refused["result"]["content"][0]["text"] == "delete_confirmation_required"


def test_non_ascii_delete_confirmation_is_rejected_without_stopping_stdio() -> None:
    input_stream = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "coding_memory_delete", "arguments": {"confirmation": "é"}},
            }
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize"})
        + "\n"
    )
    output_stream = io.StringIO()

    class FakeClient:
        def call(self, operation: str, arguments: dict[str, object], *, tier: str) -> object:
            raise AssertionError(f"unexpected {operation} call with {arguments} at tier {tier}")

    serve(input_stream, output_stream, FakeClient(), delete_confirmation="approved")
    responses = [json.loads(line) for line in output_stream.getvalue().splitlines()]
    assert responses[0]["result"]["content"][0]["text"] == "delete_confirmation_invalid"
    assert responses[1]["result"]["serverInfo"]["name"] == "chronamind-coding-memory"


def test_lone_surrogate_confirmation_does_not_stop_stdio() -> None:
    input_stream = io.StringIO(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "coding_memory_delete", "arguments": {"confirmation": "\ud800"}},
            }
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize"})
        + "\n"
    )
    output_stream = io.StringIO()

    class FakeClient:
        def call(self, operation: str, arguments: dict[str, object], *, tier: str) -> object:
            raise AssertionError(f"unexpected {operation} call with {arguments} at tier {tier}")

    serve(input_stream, output_stream, FakeClient(), delete_confirmation="approved")
    responses = [json.loads(line) for line in output_stream.getvalue().splitlines()]
    assert responses[0]["result"]["content"][0]["text"] == "delete_confirmation_invalid"
    assert responses[1]["result"]["serverInfo"]["name"] == "chronamind-coding-memory"


def test_adapter_opener_ignores_http_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8123")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:8123")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    opener = client_module._build_opener()
    proxies = [handler for handler in getattr(opener, "handlers", ()) if isinstance(handler, ProxyHandler)]
    assert proxies == []


def test_refute_schema_accepts_nonempty_citation_array() -> None:
    refute = next(tool for tool in TOOLS if tool["name"] == "coding_memory_refute")
    evidence = refute["inputSchema"]["properties"]["counter_evidence"]
    assert evidence["type"] == "array"
    assert evidence["minItems"] == 1
    assert evidence["maxItems"] == 32
    assert evidence["items"]["required"] == ["type", "ref"]


def test_config_rejects_any_endpoint_other_than_v1_call() -> None:
    with patch.dict(
        "os.environ",
        {
            "CHRONAMIND_API_URL": "https://memory.test/healthz",
            "CHRONAMIND_TIER_B_TOKEN": "b",
            "CHRONAMIND_TIER_C_TOKEN": "c",
        },
    ):
        with pytest.raises(TransportError, match="endpoint_must_be_v1_call"):
            AdapterConfig.from_environment()


def test_config_rejects_remote_plaintext_http_and_allows_loopback_http() -> None:
    with pytest.raises(TransportError, match="remote_http_disallowed"):
        AdapterConfig("http://memory.test/v1/call", "b", "c")
    AdapterConfig("http://127.0.0.1:8100/v1/call", "b", "c")


def test_redirects_are_disabled_before_a_bearer_request_leaves_the_client() -> None:
    client = CallClient(AdapterConfig("https://memory.test/v1/call", "b", "c"))
    with patch(
        "adapters.coding_agent_mcp.client._NO_REDIRECT_OPENER.open",
        side_effect=TransportError("redirect_not_allowed"),
    ):
        with pytest.raises(TransportError, match="redirect_not_allowed"):
            client.call("query", {"request": {}}, tier="B")


def test_config_requires_distinct_tier_credentials() -> None:
    with pytest.raises(TransportError, match="tier_credentials_must_be_separated"):
        AdapterConfig("http://127.0.0.1/v1/call", "same-secret", "same-secret")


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
    rows = [line for line in api.splitlines() if line.startswith("| `")]
    assert len(rows) == 35
    assert all(len(re.split(r"(?<!\\)\|", row)) == 9 for row in rows)
