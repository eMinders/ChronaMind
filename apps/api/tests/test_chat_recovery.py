"""A failed chat node can be retried or followed by a different submission on the same session."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, convert_to_openai_messages
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import PregelTask, StateSnapshot

from app.core.langgraph import graph
from app.schemas.chat import Message


@pytest.fixture
def chat_session(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(graph, "AsyncPostgresSaver", lambda _: InMemorySaver())
    monkeypatch.setattr(InMemorySaver, "setup", AsyncMock(), raising=False)
    monkeypatch.setattr(graph.LangGraphAgent, "_get_connection_pool", AsyncMock())
    monkeypatch.setattr(graph.memory_engine, "search", AsyncMock(return_value=""))
    save = AsyncMock()
    monkeypatch.setattr(graph.memory_engine, "add", save)
    monkeypatch.setattr(graph.settings, "LANGFUSE_TRACING_ENABLED", False)
    return graph.LangGraphAgent(), save


@pytest.mark.parametrize("failure", ["first_model", "tool", "model_after_tool"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("follow_up", ["First request", "Different request"])
def test_next_submission_after_failure(
    monkeypatch: pytest.MonkeyPatch, stream: bool, follow_up: str, failure: str, chat_session
) -> None:
    agent, save = chat_session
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


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("follow_up", ["Tuesday", "Wednesday"])
def test_recover_after_resolving_human_interrupt(monkeypatch, chat_session, stream, follow_up):
    agent, save = chat_session
    ask = AIMessage(content="", tool_calls=[{"name": "ask_human", "args": {"question": "Which day?"}, "id": "day"}])
    call = AsyncMock(side_effect=[ask, ValueError("interrupted reply"), AIMessage(content="Recovered")])
    monkeypatch.setattr(agent.llm_service, "call", call)

    async def send(text):
        messages = [Message(role="user", content=text)]
        if stream:
            return "".join([part async for part in agent.get_stream_response(messages, "session", "1")])
        return (await agent.get_response(messages, "session", "1"))[-1].content

    async def exercise():
        assert await send("Book lunch") == "Which day?"
        with pytest.raises(Exception, match="interrupted reply"):
            await send("Tuesday")
        save.assert_not_called()
        assert await send(follow_up) == "Recovered"
        await asyncio.sleep(0)
        save.assert_awaited_once()
        expected = ["Tuesday"] if follow_up == "Tuesday" else ["Tuesday", follow_up]
        for transcript in (convert_to_openai_messages(call.await_args.args[0]), save.await_args.args[1]):
            assert [m["content"] for m in transcript if m["content"] in {"Tuesday", "Wednesday"}] == expected

    asyncio.run(exercise())


def test_only_the_whole_submitted_batch_is_a_retry() -> None:
    batch = [Message(role="user", content="First"), Message(role="user", content="Second")]
    fresh = StateSnapshot({}, (), {}, None, None, None, (), ())
    values = graph._turn_input(fresh, batch, "")
    assert isinstance(values, dict)
    values["messages"] = [HumanMessage(content=m.content) for m in batch]
    state = StateSnapshot(
        values, ("chat",), {}, None, None, None, (PregelTask("node", "chat", (), error="failed"),), ()
    )
    assert graph._turn_input(state, batch, "") is None
    assert graph._turn_input(state, batch[1:], "") is not None
    # Checkpoints written before submission tracking can still resume a matching prompt.
    del values["submission_digest"]
    assert graph._turn_input(state, batch, "") is None
