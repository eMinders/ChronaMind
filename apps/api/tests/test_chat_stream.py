"""Exercise the SSE wire contract through the chat route."""

import json
from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import chatbot
from app.models.session import Session


@pytest.mark.parametrize("fail", [False, True])
def test_stream_terminates_once_and_marks_only_failures(monkeypatch: pytest.MonkeyPatch, fail: bool) -> None:
    async def chunks(*args: object, **kwargs: object) -> AsyncIterator[str]:
        yield "partial\nanswer"
        if fail:
            raise RuntimeError("internal provider detail")

    app = FastAPI()
    app.include_router(chatbot.router)
    app.dependency_overrides[chatbot.get_current_session] = lambda: Session(id="s", user_id=1, name="Named")
    monkeypatch.setattr(chatbot.agent, "get_stream_response", chunks)
    response = TestClient(app).post("/chat/stream", json={"messages": [{"role": "user", "content": "Hello"}]})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    delta, terminal = [json.loads(frame.removeprefix("data: ")) for frame in response.text.strip().split("\n\n")]
    assert delta["content"] == "partial\nanswer" and delta["done"] is False and "error" not in delta
    assert terminal["done"] is True
    if fail:
        assert terminal["error"] == "chat_stream_failed"
        assert terminal["content"]  # Older clients identify failure by a nonempty terminal frame.
        assert "internal provider detail" not in response.text
    else:
        assert terminal["content"] == "" and "error" not in terminal
