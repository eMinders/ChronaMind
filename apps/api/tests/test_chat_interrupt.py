"""An interrupted JSON reply and a history reload both include the visible conversation."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.api.v1.chatbot import agent
from app.core.langgraph import graph as graph_module
from app.schemas.chat import Message


def test_interrupt_preserves_prior_turns_and_latest_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    history = [HumanMessage(content="Hello"), AIMessage(content="Hi"), HumanMessage(content="Make a booking")]
    pending = SimpleNamespace(
        values={"messages": history},
        next=("tool_call",),
        interrupts=(SimpleNamespace(value="Which day?"),),
    )
    graph = AsyncMock()
    running = SimpleNamespace(values={"messages": history}, next=("chat",), interrupts=())
    graph.aget_state.side_effect = [SimpleNamespace(next=(), interrupts=(), tasks=()), pending, pending, running]
    monkeypatch.setattr(agent, "_get_graph", AsyncMock(return_value=graph))
    monkeypatch.setattr(graph_module.memory_engine, "search", AsyncMock(return_value=""))
    reply = asyncio.run(agent.get_response([Message(role="user", content="Make a booking")], "interrupt", "1"))
    assert [m.content for m in reply] == ["Hello", "Hi", "Make a booking", "Which day?"]
    assert asyncio.run(agent.get_chat_history("interrupt")) == reply
    assert asyncio.run(agent.get_chat_history("running")) == reply[:-1]
