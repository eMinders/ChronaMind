"""Exercise the SSE route, OpenAI SDK, and compiled graph across provider stream endings."""

import json
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from tenacity import stop_after_attempt

from app.api.v1 import chatbot
from app.core.config import settings
from app.core.langgraph import graph
from app.models.session import Session
from app.services.llm import registry
from app.services.llm.router import DynamicLLMRouter
from app.services.llm.service import LLMService
from app.utils import graph as graph_utils


class _ProviderStream(httpx2.AsyncByteStream):
    def __init__(self, ending: str):
        self.ending = ending

    async def __aiter__(self) -> AsyncIterator[bytes]:
        base = {"id": "reply", "object": "chat.completion.chunk", "created": 1, "model": "demo"}
        for part in ["Hel", "lo"]:
            choice = {"index": 0, "delta": {"content": part}, "finish_reason": None}
            yield f"data: {json.dumps({**base, 'choices': [choice]})}\n\n".encode()
        if self.ending == "exception":
            raise httpx2.ReadError("provider connection reset")
        if self.ending == "torn":
            yield b'data: {"choices":['
        if self.ending == "complete":
            choice = {"index": 0, "delta": {}, "finish_reason": "stop"}
            yield f"data: {json.dumps({**base, 'choices': [choice]})}\n\ndata: [DONE]\n\n".encode()


@pytest.mark.parametrize("ending", ["eof", "torn", "exception", "complete", "streaming_disabled"])
def test_stream_outcome_controls_history_and_memory(monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    streaming = ending != "streaming_disabled"
    monkeypatch.setattr(settings, "DEFAULT_PROVIDER", "openai")
    monkeypatch.setattr(settings, "DEFAULT_LLM_MODEL", "demo")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "https://gateway.invalid/v1")
    monkeypatch.setattr(settings, "LLM_STREAMING", streaming)
    monkeypatch.setattr(settings, "LANGFUSE_TRACING_ENABLED", False)
    router = DynamicLLMRouter()
    monkeypatch.setattr(registry, "llm_router", router)
    model = router.get_chat_model(provider="openai", model="demo")
    monkeypatch.setattr(registry.LLMRegistry, "LLMS", [{"name": "demo", "provider": "openai", "llm": model}])
    monkeypatch.setattr(LLMService._invoke_with_retry.retry, "stop", stop_after_attempt(1))
    monkeypatch.setattr(graph, "llm_service", LLMService())
    monkeypatch.setattr(graph, "AsyncPostgresSaver", lambda _: InMemorySaver())
    monkeypatch.setattr(InMemorySaver, "setup", AsyncMock(), raising=False)
    monkeypatch.setattr(graph.LangGraphAgent, "_get_connection_pool", AsyncMock())
    monkeypatch.setattr(graph_utils, "_get_encoding", lambda: None)
    monkeypatch.setattr(graph.memory_engine, "search", AsyncMock(return_value=""))
    add = AsyncMock()
    monkeypatch.setattr(graph.memory_engine, "add", add)
    monkeypatch.setattr(chatbot, "agent", graph.LangGraphAgent())

    async def send(client, request, **kwargs):
        assert json.loads(request.content).get("stream", False) is streaming
        if streaming:
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, stream=_ProviderStream(ending), request=request
            )
        choice = {"index": 0, "message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}
        completion = {"id": "reply", "created": 1, "model": "demo", "object": "chat.completion", "choices": [choice]}
        return httpx2.Response(200, json=completion, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    app = FastAPI()
    prefix = "/api/v1/chatbot"
    app.include_router(chatbot.router, prefix=prefix)
    app.dependency_overrides[chatbot.get_current_session] = lambda: Session(id="s", user_id=1, name="Named")
    with TestClient(app) as client:
        response = client.post(f"{prefix}/chat/stream", json={"messages": [{"role": "user", "content": "Hi"}]})
        history = client.get(f"{prefix}/messages")

    assert response.status_code == history.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    *deltas, terminal = [json.loads(frame.removeprefix("data: ")) for frame in response.text.strip().split("\n\n")]
    assert terminal["done"] is True
    assert all(frame["done"] is False for frame in deltas)
    assert "".join(frame["content"] for frame in deltas) == "Hello"
    assistants = [message["content"] for message in history.json()["messages"] if message["role"] == "assistant"]
    if ending in {"complete", "streaming_disabled"}:
        assert terminal["content"] == "" and "error" not in terminal
        assert assistants == ["Hello"]
        add.assert_awaited_once()
        assert add.await_args.args[1] == [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
    else:
        assert (terminal.get("error"), assistants, add.call_count) == ("chat_stream_failed", [], 0)
        assert terminal["content"]
