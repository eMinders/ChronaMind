"""A failed chat node can be retried or followed by a different submission on the same session."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, convert_to_openai_messages
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import PregelTask, StateSnapshot

from app.core.langgraph import graph
from app.schemas.chat import Message


@pytest.mark.parametrize("failure", ["first_model", "tool", "model_after_tool"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("follow_up", ["First request", "Different request"])
def test_next_submission_after_failure(
    monkeypatch: pytest.MonkeyPatch, stream: bool, follow_up: str, failure: str
) -> None:
    monkeypatch.setattr(graph, "AsyncPostgresSaver", lambda _: InMemorySaver())
    monkeypatch.setattr(InMemorySaver, "setup", AsyncMock(), raising=False)
    monkeypatch.setattr(graph.LangGraphAgent, "_get_connection_pool", AsyncMock())
    monkeypatch.setattr(graph.memory_engine, "search", AsyncMock(return_value=""))
    save = AsyncMock()
    monkeypatch.setattr(graph.memory_engine, "add", save)
    monkeypatch.setattr(graph.settings, "LANGFUSE_TRACING_ENABLED", False)
    agent = graph.LangGraphAgent()
    error = ValueError("interrupted reply")
    request_tool = AIMessage(
        content="Looking it up" if stream else "", tool_calls=[{"name": "lookup", "args": {}, "id": "tool-1"}]
    )
    answer = AIMessage(content="Recovered")
    responses = {
        "first_model": [error, answer],
        "tool": [request_tool, answer],
        "model_after_tool": [request_tool, error, answer],
    }
    call = AsyncMock(side_effect=responses[failure])
    tool = AsyncMock()
    tool.ainvoke.side_effect = [error, "Found"] if failure == "tool" else ["Found"]
    monkeypatch.setitem(agent.tools_by_name, "lookup", tool)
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
        assert [m.content for m in history if m.role == "user"] == expected
        assert history[-1].content == "Recovered"
        if failure != "first_model" and stream:
            assert [m.content for m in history].count("Looking it up") == 1
        wire = convert_to_openai_messages(call.await_args.args[0])
        assert [m["content"] for m in wire if m["role"] == "user"] == expected
        for index, message in enumerate(wire):
            if calls := message.get("tool_calls"):
                assert wire[index + 1]["role"] == "tool"
                assert wire[index + 1]["tool_call_id"] == calls[0]["id"]
        if failure == "tool":
            assert tool.ainvoke.await_count == (2 if follow_up == "First request" else 1)
        if failure == "model_after_tool":
            tool.ainvoke.assert_awaited_once()
            assert any(m["role"] == "tool" and m["content"] == "Found" for m in wire)
        await asyncio.sleep(0)  # Let the background memory write run.
        save.assert_awaited_once()

    asyncio.run(exercise())


def test_only_the_whole_submitted_batch_is_a_retry() -> None:
    batch = [Message(role="user", content="First"), Message(role="user", content="Second")]
    values = {"messages": [HumanMessage(content=m.content) for m in batch], "submission_size": 2}
    state = StateSnapshot(
        values, ("chat",), {}, None, None, None, (PregelTask("node", "chat", (), error="failed"),), ()
    )
    assert graph._turn_input(state, batch, "") is None
    assert graph._turn_input(state, batch[1:], "") is not None
    # Checkpoints written before submission_size was introduced can still resume a matching prompt.
    del values["submission_size"]
    assert graph._turn_input(state, batch, "") is None
