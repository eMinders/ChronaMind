"""A failed chat node can be retried or followed by a different submission on the same session."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.core.langgraph import graph
from app.schemas.chat import Message


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("follow_up", ["First request", "Different request"])
def test_next_submission_after_failed_chat(monkeypatch: pytest.MonkeyPatch, stream: bool, follow_up: str) -> None:
    monkeypatch.setattr(graph, "AsyncPostgresSaver", lambda _: InMemorySaver())
    monkeypatch.setattr(InMemorySaver, "setup", AsyncMock(), raising=False)
    monkeypatch.setattr(graph.LangGraphAgent, "_get_connection_pool", AsyncMock())
    monkeypatch.setattr(graph.memory_engine, "search", AsyncMock(return_value=""))
    save = AsyncMock()
    monkeypatch.setattr(graph.memory_engine, "add", save)
    monkeypatch.setattr(graph.settings, "LANGFUSE_TRACING_ENABLED", False)
    agent = graph.LangGraphAgent()
    call = AsyncMock(side_effect=[RuntimeError("interrupted reply"), AIMessage(content="Recovered")])
    monkeypatch.setattr(agent.llm_service, "call", call)

    async def send(text: str) -> None:
        messages = [Message(role="user", content=text)]
        if stream:
            async for _ in agent.get_stream_response(messages, "session", "1"):
                pass
        else:
            await agent.get_response(messages, "session", "1")

    async def exercise() -> None:
        with pytest.raises(Exception, match="interrupted reply"):
            await send("First request")
        save.assert_not_called()
        await send(follow_up)
        history = await agent.get_chat_history("session")
        expected = ["First request"] if follow_up == "First request" else ["First request", follow_up]
        assert [m.content for m in history] == [*expected, "Recovered"]
        assert call.await_args.args[0][-1]["content"] == follow_up
        await asyncio.sleep(0)  # Let the background memory write run.
        save.assert_awaited_once()

    asyncio.run(exercise())
