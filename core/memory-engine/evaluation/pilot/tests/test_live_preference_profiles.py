"""Content-free controls for exact origins, output completeness, and early stopping."""

import json

import httpx
import pytest

from evaluation.pilot import ergo_live as live


@pytest.mark.parametrize("model, url", [(live.BAZAAR, live.BAZAAR_URL), (live.LUNA, live.URL)])
@pytest.mark.parametrize("reason", ["ok", "model_unverified", "incomplete", "unsafe_response", "http_429"])
async def test_one_physical_attempt_checks_its_origin_and_response(model, url, reason):
    calls = []
    key = "synthetic-test-credential"

    def handler(request):
        calls.append(request)
        assert str(request.url) == url
        assert json.loads(request.content)["model"] == model
        assert request.headers["Authorization"] == "Bearer " + key
        if reason == "http_429":
            return httpx.Response(429, headers={"Retry-After": "61"})
        body = {
            "model": "wrong" if reason == "model_unverified" else model,
            "choices": [
                {
                    "finish_reason": "length" if reason == "incomplete" else "stop",
                    "message": {"content": key if reason == "unsafe_response" else '{"claims": []}'},
                }
            ],
        }
        return httpx.Response(200, json=body)

    row = dict(arm="extract-v4", text="A synthetic turn", language="en")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await live.measure_attempt(client, key, [], row, model=model, max_tokens=128, deadline_seconds=2)
    assert len(calls) == 1 and row["reason"] == reason
    assert ("document" in row) == (reason == "ok")
    assert key not in json.dumps(row)
    if reason == "http_429":
        assert row["retry_after_s"] == 61


async def test_overload_stops_the_full_roster_without_replacing_a_turn(tmp_path, monkeypatch):
    dispatched = []

    async def refused(client, key, messages, row, **kwargs):
        dispatched.append((row["stream"], row["turn"], row["arm"]))
        row.update(http=429, reason="http_429")

    async def skip_sleep(_):
        pass

    monkeypatch.setattr(live, "measure_attempt", refused)
    monkeypatch.setattr(live.asyncio, "sleep", skip_sleep)
    await live.publish("fixture", tmp_path, live.inputs(), paced=False, model=live.BAZAAR, prompts=live.PROMPTS)
    rows = json.loads((tmp_path / "rows.json").read_bytes())
    assert len(dispatched) == 3
    assert len(rows) == len({(r["stream"], r["arm"], r["turn"]) for r in rows}) == 32
    assert sum(r["reason"] == "unattempted_provider_stop" for r in rows) == 29
