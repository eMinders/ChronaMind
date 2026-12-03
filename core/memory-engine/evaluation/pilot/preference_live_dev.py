"""Run from repo root with the engine interpreter and --live NEW_REV UNUSED_DIRECTORY."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

BASE = "d2c4d5cf0296f6b58cd047c99c2ae1e90335ecd7"
CANDIDATE = "e90aef6faee9be7324bc3431f7c1c0187c13bda3"
PLAN_SHA256 = "50e13aa0b976a4f2d59c1ab96bafbae56d454bb1558c7dd3c1a5476d6250c735"
MODEL = "gpt-6.2-sol"
SOURCE = "core/memory-engine/src"
PLAN = Path(__file__).with_name("PREFERENCE_LIVE_DEV.md")


def cases() -> list[tuple[str, str, str]]:
    """Read the exact authored inputs from the precommitted plan."""
    raw = PLAN.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PLAN_SHA256:
        raise ValueError("live_study_plan_changed")
    rows = [line.strip("| ").split(" | ") for line in raw.decode().splitlines() if line.startswith("| ")]
    values = [(case, lang, text) for case, lang, text, _ in rows[1:]]
    assert len(values) == len({item[0] for item in values}) == 8
    return values


def store(path: Path, row: dict[str, Any]) -> None:
    """Keep the pre-dispatch reservation even after a worker timeout."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


async def worker(path: Path, index: int) -> None:
    import httpx
    from dotenv import dotenv_values

    from custom_memory_engine.integrations.openai_compatible import (
        EXTRACTION_SYSTEM,
        ChatClient,
        OpenAiCompatibleExtractor,
    )
    from custom_memory_engine.integrations.wire import Completion
    from custom_memory_engine.semantic.contracts import ExtractionRequest

    row = json.loads(await asyncio.to_thread(path.read_text))
    row["system_sha256"] = hashlib.sha256(EXTRACTION_SYSTEM.encode()).hexdigest()
    store(path, row)
    config = dotenv_values(Path.cwd() / ".env", interpolate=False)
    base = config.get("CME_LLM_BASE_URL") or ""
    key = config.get("CME_LLM_API_KEY") or ""
    approved = urlsplit(base)
    if not (approved.scheme == "https" and approved.hostname and key) or any(
        (approved.username, approved.password, approved.query, approved.fragment)
    ):
        raise ValueError("deployment_config")
    destination = httpx.URL(base.rstrip("/") + "/chat/completions")

    class SinglePost(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url != destination or request.method != "POST" or row["attempts"]:
                raise ValueError("request_boundary")
            payload = json.loads(request.content)
            if payload["model"] != MODEL or payload["max_tokens"] != 640 or len(request.content) > 8192:
                raise ValueError("request_budget")
            row.update(attempts=1, reason="interrupted_after_reservation")
            store(path, row)
            response = await super().handle_async_request(request)
            row["http"] = response.status_code
            store(path, row)
            return response

    class CappedClient(ChatClient):
        async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 640) -> Any:
            return await super().complete_json(messages, max_tokens=min(640, max_tokens))

    def record(value: Completion) -> None:
        row.update(input_tokens=value.prompt_tokens, output_tokens=value.completion_tokens)
        row["complete"] = value.finish_reason == "stop" and value.model == MODEL

    client = CappedClient(
        base,
        key,
        MODEL,
        timeout=30,
        max_attempts=1,
        transport=SinglePost(retries=0),
        on_completion=record,
        capabilities=set(),
    )
    _, lang, text = cases()[index]
    try:
        async with asyncio.timeout(30):
            result = await OpenAiCompatibleExtractor(client).extract(
                ExtractionRequest(text, "2026-05-01T12:00:00Z", lang)
            )
        if result.diagnostics.get("model_error"):
            row["reason"] = result.diagnostics["model_error"]
        elif not row.get("complete"):
            row["reason"] = "incomplete_or_model_mismatch"
        else:
            row.update(
                reason="review", diagnostics=dict(result.diagnostics), claims=[asdict(x) for x in result.claims]
            )
    except Exception as exc:
        row["reason"] = type(exc).__name__
    finally:
        await client.aclose()
        store(path, row)


def run(new: str, folder: Path) -> bool:
    """Import each git revision's source tree ahead of the installed environment."""
    if new != CANDIDATE:
        raise ValueError("live_study_revision_mismatch")
    revisions = (BASE, CANDIDATE)
    authored = cases()
    complete = True
    subprocess.run(["git", "check-ignore", "-q", ".env"], check=True)
    folder.mkdir(mode=0o700, exist_ok=False)
    for arm, rev in zip(("old", "new"), revisions, strict=True):
        with tempfile.TemporaryDirectory() as tmp:
            tree = subprocess.check_output(["git", "archive", rev, SOURCE])
            with tarfile.open(fileobj=io.BytesIO(tree)) as files:
                files.extractall(tmp, filter="data")
            for idx, (name, _, _) in enumerate(authored):
                path = folder / f"{arm}-{name}.json"
                store(path, dict(arm=arm, revision=rev, case=name, attempts=0, reason="worker_setup"))
                try:
                    subprocess.run(
                        [sys.executable, __file__, "--worker", str(path), str(idx)],
                        env={"PATH": os.defpath, "PYTHONPATH": str(Path(tmp) / SOURCE)},
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=35,
                        check=True,
                    )
                except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
                    row = json.loads(path.read_text())
                    row["reason"] = type(exc).__name__
                    store(path, row)
                if json.loads(path.read_text())["reason"] != "review":
                    complete = False
    return complete


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        asyncio.run(worker(Path(sys.argv[2]), int(sys.argv[3])))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--live", action="store_true", required=True)
        parser.add_argument("revision")
        parser.add_argument("directory", type=Path)
        args = parser.parse_args()
        sys.exit(0 if run(args.revision, args.directory) else 1)
