"""Exercise provider timeouts through the same router and service used by chat."""

import asyncio
from unittest.mock import Mock

import httpx
import pytest

from app.core.config import Settings, settings
from app.services.llm import router
from app.services.llm.service import LLMService


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_invalid_request_timeout(monkeypatch, value):
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", value)
    with pytest.raises(ValueError, match="LLM_REQUEST_TIMEOUT"):
        Settings()


def test_request_timeout_capped_by_total(monkeypatch):
    monkeypatch.setenv("LLM_REQUEST_TIMEOUT", "10.5")
    monkeypatch.setenv("LLM_TOTAL_TIMEOUT", "5")
    assert Settings().LLM_REQUEST_TIMEOUT == 5


def test_settings_parse_streaming_and_anthropic_base_url(monkeypatch):
    monkeypatch.setenv("LLM_STREAMING", "false")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.invalid/messages")
    configured = Settings()
    assert configured.LLM_STREAMING is False
    assert configured.ANTHROPIC_BASE_URL == "https://gateway.invalid/messages"


@pytest.mark.parametrize(
    ("adapter_class", "constructor"),
    [
        (router.OpenAIAdapter, "ChatOpenAI"),
        (router.GroqAdapter, "ChatOpenAI"),
        (router.MistralAdapter, "ChatOpenAI"),
        (router.DeepSeekAdapter, "ChatOpenAI"),
        (router.OpenRouterAdapter, "ChatOpenAI"),
        (router.OllamaAdapter, "ChatOpenAI"),
        (router.AnthropicAdapter, "ChatAnthropic"),
        (router.GeminiAdapter, "ChatGoogleGenerativeAI"),
    ],
)
def test_provider_timeout_and_overrides(monkeypatch, adapter_class, constructor):
    adapter = adapter_class("test")
    factory = Mock()
    monkeypatch.setattr(router, constructor, factory)
    monkeypatch.setattr(router, "_HAS_LANGCHAIN_GOOGLE", True)
    monkeypatch.setitem(router.llm_router._adapters, adapter.provider_name, adapter)
    monkeypatch.setattr(settings, "LLM_REQUEST_TIMEOUT", 7.5)

    for override in ({}, {"timeout": 3}, {"request_timeout": 4}):
        router.llm_router.get_chat_model(provider=adapter.provider_name, **override)
        kwargs = factory.call_args.kwargs
        expected = override or {"timeout": 7.5}
        if adapter_class is router.AnthropicAdapter:
            expected = {"timeout": next(iter(expected.values()))}
        assert {k: kwargs[k] for k in ("timeout", "request_timeout") if k in kwargs} == expected


@pytest.mark.parametrize("alias", ["timeout", "request_timeout", "default_request_timeout"])
def test_anthropic_effective_timeout(monkeypatch, alias):
    monkeypatch.setitem(router.llm_router._adapters, "anthropic", router.AnthropicAdapter("test"))
    model = router.llm_router.get_chat_model(provider="anthropic", **{alias: 4})
    assert model.default_request_timeout == 4
    assert not {"timeout", "default_request_timeout", "request_timeout"} & model.model_kwargs.keys()


@pytest.mark.parametrize("total_expires", [False, True])
def test_service_retries_hung_transport_within_total_budget(monkeypatch, total_expires):
    attempts = 0
    monkeypatch.setattr(settings, "LLM_REQUEST_TIMEOUT", 0.05)
    # With a one-second budget the deadline falls during Tenacity's two-second backoff.
    monkeypatch.setattr(settings, "LLM_TOTAL_TIMEOUT", 1 if total_expires else 8)
    monkeypatch.setitem(router.llm_router._adapters, "openai", router.OpenAIAdapter("test-key"))

    async def transport(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            timeout = request.extensions["timeout"]["connect"]
            assert timeout == settings.LLM_REQUEST_TIMEOUT
            try:
                async with asyncio.timeout(timeout):
                    await asyncio.Event().wait()
            except TimeoutError as exc:
                raise httpx.ConnectTimeout("handshake stalled", request=request) from exc
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "recovered"}, "finish_reason": "stop"}]},
        )

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            service = LLMService()
            # Exercise the service retry independently of the OpenAI SDK's built-in retries.
            service._llm = router.llm_router.get_chat_model(provider="openai", http_async_client=client, max_retries=0)
            if total_expires:
                with pytest.raises(RuntimeError, match="timed out after 1s total budget"):
                    await service.call("hello")
            else:
                assert (await service.call("hello")).content == "recovered"

    asyncio.run(call())
    assert attempts == (1 if total_expires else 2)
