"""Exercise native SDK payloads and the compiled graph's messages callback without a network."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx2
import pytest
from anthropic import APIConnectionError
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.config import settings
from app.core.langgraph import graph
from app.schemas.chat import Message
from app.services.llm import registry
from app.services.llm.router import DynamicLLMRouter
from app.services.llm.service import LLMService
from app.services.llm.stream_completion import IncompleteProviderStream
from app.utils import graph as graph_utils


def _response(provider: str, stream: bool) -> httpx2.Response:
    parts = ["ha", "ha", "!"]
    if provider == "openai":
        base = {"id": "completion", "created": 1, "model": "demo"}
        if not stream:
            choice = {"index": 0, "message": {"role": "assistant", "content": "haha!"}, "finish_reason": "stop"}
            return httpx2.Response(200, json={**base, "object": "chat.completion", "choices": [choice]})
        events = []
        for part in parts:
            choice = {"index": 0, "delta": {"content": part}, "finish_reason": None}
            events.append({**base, "object": "chat.completion.chunk", "choices": [choice]})
        data = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
    else:
        message = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "demo",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 3, "output_tokens": 0},
        }
        if not stream:
            message.update(content=[{"type": "text", "text": part} for part in parts], stop_reason="end_turn")
            return httpx2.Response(200, json=message)
        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            *(
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": part}}
                for part in parts
            ),
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 3},
            },
            {"type": "message_stop"},
        ]
        data = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=data)


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("stream", [False, True])
def test_graph_answer_matches_upstream_protocol(monkeypatch, provider, stream):
    root = "https://gateway.invalid/proxy"
    is_openai = provider == "openai"
    monkeypatch.setattr(settings, "DEFAULT_PROVIDER", provider)
    monkeypatch.setattr(settings, "DEFAULT_LLM_MODEL", "demo")
    monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY", "test-key")
    monkeypatch.setattr(settings, f"{provider.upper()}_BASE_URL", root + ("/v1" if is_openai else ""))
    monkeypatch.setattr(settings, "LLM_STREAMING", stream)
    monkeypatch.setattr(settings, "LANGFUSE_TRACING_ENABLED", False)
    monkeypatch.setattr(registry, "llm_router", DynamicLLMRouter())
    monkeypatch.setattr(registry.LLMRegistry, "LLMS", [])
    monkeypatch.setattr(graph, "llm_service", LLMService())
    monkeypatch.setattr(graph, "AsyncPostgresSaver", lambda _: InMemorySaver())
    monkeypatch.setattr(InMemorySaver, "setup", AsyncMock(), raising=False)
    monkeypatch.setattr(graph.LangGraphAgent, "_get_connection_pool", AsyncMock())
    monkeypatch.setattr(graph_utils, "_get_encoding", lambda: None)
    monkeypatch.setattr(graph.memory_engine, "search", AsyncMock(return_value=""))
    monkeypatch.setattr(graph.memory_engine, "add", AsyncMock())
    requests = []

    async def send(client, request, **kwargs):
        requests.append(request)
        body = json.loads(request.content)
        assert body.get("stream", False) is stream
        assert body["model"] == "demo"
        assert body["tools"]
        assert body["messages"][-1]["content"] == "hello"
        if is_openai:
            assert request.headers["authorization"] == "Bearer test-key"
            assert body["messages"][0]["role"] == "system"
        else:
            assert request.headers["x-api-key"] == "test-key"
            assert request.headers["anthropic-version"]
            assert body["system"]
        response = _response(provider, stream)
        response.request = request
        return response

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)

    async def chat():
        agent = graph.LangGraphAgent()
        chunks = [part async for part in agent.get_stream_response([Message(role="user", content="hello")], "thread")]
        assert "".join(chunks) == "haha!"
        assert (await agent.get_chat_history("thread"))[-1].content == "haha!"
        if not stream:
            assert chunks == ["haha!"]

    asyncio.run(chat())
    assert len(requests) == 1
    assert str(requests[0].url) == root + ("/v1/chat/completions" if is_openai else "/v1/messages")


def test_anthropic_stop_reason_cannot_substitute_for_message_stop(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "test-key")
    model = DynamicLLMRouter().get_chat_model(provider="anthropic", model="demo")

    async def send(client, request, **kwargs):
        events = _response("anthropic", True).text.split("event: message_stop")[0]
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=events, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)

    async def read():
        with pytest.raises(IncompleteProviderStream):
            async for _ in model.astream("hi"):
                pass

    asyncio.run(read())


@pytest.mark.parametrize("terminal", [None, "response.completed", "response.incomplete", "response.failed", "error"])
def test_responses_api_stream_requires_successful_completion(monkeypatch, terminal):
    model = DynamicLLMRouter().get_chat_model(provider="openai", model="demo", use_responses_api=True)

    async def send(client, request, **kwargs):
        assert request.url.path.endswith("/responses")
        events = [
            {
                "type": "response.output_text.delta",
                "content_index": 0,
                "output_index": 0,
                "item_id": "message",
                "sequence_number": 1,
                "delta": "hello",
            }
        ]
        if terminal == "error":
            events.append(
                {"type": "error", "code": "server_error", "message": "failed", "param": None, "sequence_number": 2}
            )
        elif terminal:
            events.append(
                {
                    "type": terminal,
                    "sequence_number": 2,
                    "response": {
                        "id": "resp_test",
                        "created_at": 1,
                        "object": "response",
                        "model": "demo",
                        "status": terminal.removeprefix("response."),
                        "output": [],
                    },
                }
            )
        data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, text=data, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)

    async def read():
        return "".join([chunk.text async for chunk in model.astream("hi")])

    if terminal == "response.completed":
        assert asyncio.run(read()) == "hello"
    else:
        with pytest.raises(IncompleteProviderStream):
            asyncio.run(read())


def test_anthropic_connection_error_retries_then_falls_back(monkeypatch):
    first, second = AsyncMock(), AsyncMock()
    first.ainvoke.side_effect = APIConnectionError(
        request=httpx2.Request("POST", "https://gateway.invalid/v1/messages")
    )
    second.ainvoke.return_value = AIMessage(content="recovered")
    monkeypatch.setattr(
        registry.LLMRegistry,
        "LLMS",
        [
            {"name": "first", "llm": first},
            {"name": "second", "llm": second},
        ],
    )
    monkeypatch.setattr(settings, "DEFAULT_LLM_MODEL", "first")
    assert asyncio.run(LLMService().call("hello")).content == "recovered"
    assert first.ainvoke.await_count == settings.MAX_LLM_CALL_RETRIES
    second.ainvoke.assert_awaited_once()
