"""Session titles use the deployment's model and preserve the claimed placeholder on failure."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx2
import pytest

from app.core.config import settings
from app.schemas.chat import Message
from app.services import session_naming
from app.services.llm import registry
from app.services.llm.router import DynamicLLMRouter

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_title_uses_configured_chat_completions_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    model = "local-title-capable-model"
    base_url = "https://gateway.invalid/v1"
    monkeypatch.setattr(settings, "DEFAULT_PROVIDER", "openai")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", base_url)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "DEFAULT_LLM_MODEL", model)
    monkeypatch.setattr(settings, "LANGFUSE_TRACING_ENABLED", False)
    monkeypatch.setattr(registry, "llm_router", DynamicLLMRouter())
    monkeypatch.setattr(registry.LLMRegistry, "LLMS", [])
    requests: list[httpx2.Request] = []

    async def respond(client: httpx2.AsyncClient, request: httpx2.Request, **kwargs: object) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200,
            request=request,
            json={
                "id": "title",
                "object": "chat.completion",
                "created": 1,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps({"title": "A useful title."})},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx2.AsyncClient, "send", respond)
    update = AsyncMock()
    monkeypatch.setattr(session_naming.database_service, "update_session_name", update)
    message = "A long first message " * 30
    await session_naming._persist_session_name("session", message)

    assert len(requests) == 1
    request = requests[0]
    assert (request.method, str(request.url)) == ("POST", f"{base_url}/chat/completions")
    body = json.loads(request.content)
    assert body["model"] == model
    assert "reasoning" not in body
    assert body["messages"][-1] == {"role": "user", "content": message[:500]}
    assert body["response_format"]["json_schema"]["name"] == "SessionTitle"
    update.assert_awaited_once_with("session", "A useful title")


@pytest.mark.parametrize("tracing", [True, False])
async def test_failed_title_leaves_placeholder_on_claimed_session(
    monkeypatch: pytest.MonkeyPatch, tracing: bool
) -> None:
    monkeypatch.setattr(settings, "LANGFUSE_TRACING_ENABLED", tracing)
    call = AsyncMock(side_effect=RuntimeError("model unavailable"))
    monkeypatch.setattr(session_naming.llm_service, "call", call)
    update = AsyncMock()
    monkeypatch.setattr(session_naming.database_service, "update_session_name", update)
    claim = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(session_naming, "_claim_session", claim)
    messages = [Message(role="user", content="  First   message about choosing a session name  ")]

    await session_naming.maybe_name_session("session", "", messages)
    await session_naming.maybe_name_session("session", "", messages)
    await asyncio.gather(*session_naming._background_tasks)

    claim.assert_called_with("session", "First message about choosing a session n")
    call.assert_awaited_once()
    assert call.call_args.kwargs["fallback"] is False
    callbacks = call.call_args.kwargs["config"]["callbacks"]
    assert callbacks == ([session_naming.langfuse_callback_handler] if tracing else [])
    update.assert_not_awaited()
