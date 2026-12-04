"""Check provider completion before LangChain aggregates an async chat stream."""

from collections.abc import AsyncIterator
from typing import Any, TypeVar, override

import anthropic
import openai
from anthropic.types import RawMessageStreamEvent
from anthropic.types.beta import BetaRawMessageStreamEvent
from langchain_anthropic import ChatAnthropic
from langchain_openai import ChatOpenAI
from openai._streaming import ServerSentEvent
from openai.types.chat import ChatCompletionChunk
from openai.types.responses import ResponseStreamEvent


class IncompleteProviderStream(RuntimeError):
    """The provider closed an assistant stream before signaling completion."""


async def _without_replay[T](source: AsyncIterator[T]) -> AsyncIterator[T]:
    """SDK errors may be retried until delivery starts. A second attempt must not append to a partial answer."""
    started = False
    try:
        async for item in source:
            started = True
            yield item
    except (openai.APIError, anthropic.APIError) as exc:
        if started:
            raise IncompleteProviderStream("Provider stream interrupted after delivery started") from exc
        raise


class _ChatCompletionStream(openai.AsyncStream[ChatCompletionChunk]):
    _done = False

    @override
    async def _iter_events(self) -> AsyncIterator[ServerSentEvent]:
        # The SDK consumes [DONE] here, before yielding parsed chunks to LangChain.
        async for event in super()._iter_events():
            if event.data.startswith("[DONE]"):
                if event.data != "[DONE]":
                    raise IncompleteProviderStream("Invalid OpenAI stream terminator")
                self._done = True
            yield event

    @override
    async def __stream__(self) -> AsyncIterator[ChatCompletionChunk]:
        """Accept a dispatched [DONE] or an explicit finish for the assistant choice."""
        finished = False
        async for chunk in _without_replay(super().__stream__()):
            if chunk.choices and chunk.choices[0].index == 0 and chunk.choices[0].finish_reason:
                finished = True
            yield chunk
        if not (finished or self._done):
            raise IncompleteProviderStream("OpenAI stream ended without [DONE] or finish_reason")


class _ResponsesStream(openai.AsyncStream[ResponseStreamEvent]):
    @override
    async def __stream__(self) -> AsyncIterator[ResponseStreamEvent]:
        completed = False
        async for event in _without_replay(super().__stream__()):
            if event.type in ("response.incomplete", "response.failed", "error"):
                raise IncompleteProviderStream(f"OpenAI Responses stream terminated with {event.type}")
            if event.type == "response.completed":
                completed = True
            yield event
        if not completed:
            raise IncompleteProviderStream("OpenAI Responses stream ended without a terminal event")


_Event = TypeVar("_Event", RawMessageStreamEvent, BetaRawMessageStreamEvent)


class _MessageStream(anthropic.AsyncStream[_Event]):
    @override
    async def __stream__(self) -> AsyncIterator[_Event]:
        """Require message_stop even if an earlier message_delta carried stop_reason."""
        stopped = False
        async for event in _without_replay(super().__stream__()):
            if event.type == "message_stop":
                stopped = True
            yield event
        if not stopped:
            raise IncompleteProviderStream("Anthropic stream ended without message_stop")


def _use_stream_class(resource: Any, stream_class: Any) -> None:
    # Generated SDK resources select their stream class in _post. Override only
    # streamed requests on these resources, preserving SDK clients and transport.
    post = resource._post

    async def checked_post(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("stream"):
            kwargs["stream_cls"] = stream_class
        return await post(*args, **kwargs)

    resource._post = checked_post


def check_chat_completion(model: object) -> None:
    """Install completion checks on the SDK resources used by async chat."""
    if isinstance(model, ChatOpenAI):
        _use_stream_class(model.async_client, _ChatCompletionStream)
        if model.root_async_client is not None:
            _use_stream_class(model.root_async_client.beta.chat.completions, _ChatCompletionStream)
            _use_stream_class(model.root_async_client.responses, _ResponsesStream)
    elif isinstance(model, ChatAnthropic):
        _use_stream_class(model._async_client.messages, _MessageStream[RawMessageStreamEvent])
        _use_stream_class(model._async_client.beta.messages, _MessageStream[BetaRawMessageStreamEvent])
