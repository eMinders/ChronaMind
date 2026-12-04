"""Bounded CoArena development comparison. Input the credential through a private file."""

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx

from custom_memory_engine.integrations.openai_compatible import extraction_messages, parse_extraction
from custom_memory_engine.integrations.wire import ModelError, parse_json_text
from custom_memory_engine.semantic.contracts import ExtractionRequest

MODEL = "ergo-1-0"
URL = "https://coarena.ai/api/v1/chat/completions"
REV = "40215cf287add6f66ef622285cd6944f3269ba6d"
PLAN_HASH = "329144184a07d008e3fc48bd34bb05575bcf80a8ddd0c3a9dc8331e19aa23d1c"
PROMPTS = {
    "extract-v3": "687e55606ec4b78a6828ede46c1941c8fbb640030875d03b7d2e9c2668f0f747",
    "extract-v4": "43b6307de006be3ad80b8e7c75f7a77b89a09fcbdb7abc402c1c28e9a8637378",
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def inputs() -> dict[str, list[tuple[int, str, str]]]:
    plan = Path(__file__).with_name("ERGO_PREFERENCE_DEV.md").read_bytes()
    if digest(plan) != PLAN_HASH:
        raise ValueError("study_plan_changed")
    streams: dict[str, list[tuple[int, str, str]]] = {}
    for line in plan.decode().splitlines():
        if line.startswith("| ") and not line.startswith("| Stream"):
            stream, turn, lang, text, _, _ = line.strip("| ").split(" | ")
            streams.setdefault(stream, []).append((int(turn), lang, text))
    if len(streams) != 4 or any([i for i, _, _ in stream] != [1, 2, 3, 4] for stream in streams.values()):
        raise ValueError("incomplete_design")
    return streams


def persist(path: Path, row: Any) -> None:
    tmp = path.with_suffix(".partial")
    tmp.write_text(json.dumps(row, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def paced_inputs() -> dict[str, list[tuple[int, str, str]]]:
    plan = Path(__file__).with_name("ERGO_PACED_DEV.md").read_bytes()
    if digest(plan) != "c3e062242b0eb9515fe97407e7d2609cad06af062d139121eb266d43e9214c7a":
        raise ValueError("paced_plan_changed")
    streams = {}
    for line in plan.decode().splitlines():
        if line.startswith("| ") and not line.startswith("| Case"):
            name, language, text, _ = line.strip("| ").split(" | ")
            streams[name] = [(1, language, text)]
    return streams


def run(key_file: Path, directory: Path, *, paced: bool = False) -> None:
    streams = paced_inputs() if paced else inputs()
    root = Path(__file__).resolve().parents[4]
    subtree = "core/memory-engine/src"
    subprocess.run(["git", "diff", "--quiet", REV, "--", subtree], cwd=root, check=True)
    key = key_file.read_text().strip()
    if not key:
        raise ValueError("credential_missing")
    os.umask(0o077)
    directory.mkdir(mode=0o700, exist_ok=False)
    asyncio.run(publish(key, directory, streams, paced=paced))


async def publish(key: str, directory: Path, streams: dict[str, list[tuple[int, str, str]]], *, paced: bool) -> None:
    limit = asyncio.Semaphore(1 if paced else 2)
    next_dispatch = 0.0
    stopped = False
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=60) as client:

        async def stream(index: int, name: str) -> None:
            nonlocal next_dispatch, stopped
            async with limit:
                context: list[str] = []
                for turn, lang, text in streams[name]:
                    request = ExtractionRequest(
                        text, f"2026-03-{10 + turn}T12:00:00+00:00", lang, context=tuple(context)
                    )
                    arms = list(PROMPTS)
                    if (index + turn) % 2 == 0:
                        arms.reverse()
                    for arm in arms:
                        messages = extraction_messages(request, prompt_version=arm)
                        if digest(messages[0]["content"].encode()) != PROMPTS[arm]:
                            raise ValueError("prompt_changed")
                        row: dict[str, Any] = dict(
                            stream=name, turn=turn, language=lang, text=text, arm=arm, model=MODEL, reason="reserved"
                        )
                        path = directory / f"{name}-{turn}-{arm}.json"
                        if stopped:
                            row["reason"] = "unattempted_retry_after"
                            persist(path, row)
                            rows.append(row)
                            continue
                        if paced:
                            await asyncio.sleep(max(0, next_dispatch - time.monotonic()))
                        persist(path, row)
                        start = time.monotonic()
                        try:
                            async with asyncio.timeout(60):
                                response = await client.post(
                                    URL,
                                    headers={"Authorization": f"Bearer {key}"},
                                    json={"model": MODEL, "messages": messages, "max_tokens": 2048},
                                )
                            row["http"] = response.status_code
                            retry_after = response.headers.get("Retry-After", "")
                            if paced and retry_after.isascii() and retry_after.isdecimal():
                                row["retry_after_s"] = int(retry_after)
                                stopped = row["retry_after_s"] > 300
                            if response.status_code != 200:
                                raise ModelError(f"http_{response.status_code}")
                            if key.encode() in response.content or re.search(
                                rb"coa_[a-zA-Z0-9]{16,}", response.content
                            ):
                                raise ModelError("unsafe_response")
                            body = response.json()
                            identity = body.get("model")
                            row["returned_model"] = (
                                identity
                                if isinstance(identity, str) and re.fullmatch(r"[\w./:-]{1,100}", identity)
                                else None
                            )
                            if identity != MODEL:
                                raise ModelError("model_unverified")
                            choice = body["choices"][0]
                            row["finish"] = "stop" if choice.get("finish_reason") == "stop" else "incomplete"
                            usage = body.get("usage") or {}
                            for field in ("prompt_tokens", "completion_tokens"):
                                row[field] = usage.get(field) if type(usage.get(field)) is int else None
                            if row["finish"] != "stop":
                                raise ModelError("incomplete")
                            document = parse_json_text(choice["message"]["content"])
                            parsed = parse_extraction(
                                document, version=f"{MODEL}/{arm}", fallback_language=lang, source=text
                            )
                            row.update(reason="ok", document=document, accepted=[asdict(c) for c in parsed.claims])
                        except ModelError as exc:
                            row["reason"] = exc.code
                        except Exception as exc:
                            row["reason"] = type(exc).__name__
                        if paced:
                            next_dispatch = time.monotonic() + max(31, row.get("retry_after_s", 0))
                        row["elapsed_seconds"] = round(time.monotonic() - start, 4)
                        persist(path, row)
                        rows.append(row)
                    context.append(text)

        await asyncio.gather(*(stream(i, name) for i, name in enumerate(streams)))
    persist(directory / "rows.json", sorted(rows, key=lambda r: (r["stream"], r["turn"], r["arm"])))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live-key-file", type=Path, required=True)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--paced", action="store_true")
    args = cli.parse_args()
    run(args.live_key_file, args.directory, paced=args.paced)
