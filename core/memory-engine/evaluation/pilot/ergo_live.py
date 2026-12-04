"""Bounded CoArena development comparison. Input the credential through a private file."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import subprocess
import time
from dataclasses import asdict
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from custom_memory_engine.integrations.openai_compatible import extraction_messages, parse_extraction
from custom_memory_engine.integrations.wire import ModelError, parse_json_text
from custom_memory_engine.semantic.contracts import ExtractionRequest

MODEL = "ergo-1-0"
URL = "https://coarena.ai/api/v1/chat/completions"
BAZAAR = "deepseek-v4-flash-0731free"
BAZAAR_URL = "https://api.bazaarlink.ai/v1/chat/completions"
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


def single_turn_inputs(filename: str, expected_digest: str) -> dict[str, list[tuple[int, str, str]]]:
    plan = Path(__file__).with_name(filename).read_bytes()
    if digest(plan) != expected_digest:
        raise ValueError("paced_plan_changed")
    streams = {}
    for line in plan.decode().splitlines():
        if line.startswith("| ") and not line.startswith("| Case"):
            name, language, text, _ = line.strip("| ").split(" | ")
            streams[name] = [(1, language, text)]
    return streams


LUNA = "gpt-6-luna"
REPLICATIONS = {
    BAZAAR: ("BAZAAR_PREFERENCE_DEV.md", "279270834cccaafa46c00b42186d17e3c91504a7982ffe2cebb2032f4b07c94f", 45, 12),
    LUNA: ("LUNA_PREFERENCE_DEV.md", "312943863b931dc516b918bee119910fc3f4b3bfa5d2b2a8273082f8aad727b2", 30, 3),
}


def run(key_file: Path, directory: Path, *, paced: bool = False, model: str = MODEL, transfer: bool = False) -> None:
    prompts = PROMPTS
    revision = REV
    if transfer:
        model = LUNA
        revision = "568aadb9161b999056d9bb66a464cdbb6cf77dc1"
        prompts = {
            "extract-v4": PROMPTS["extract-v4"],
            "extract-v5": "0f7e104afe3816fe1de0c8b805b7e17c10647dfc004c9a6f05be945aa71d9a1d",
        }
        streams = single_turn_inputs(
            "LUNA_PROMPT_TRANSFER.md", "24c2b130776ab5d017a43317105e5f30f5dd9edf311d40d63ffb6916cbb9218d"
        )
    elif paced:
        streams = single_turn_inputs(
            "ERGO_PACED_DEV.md", "c3e062242b0eb9515fe97407e7d2609cad06af062d139121eb266d43e9214c7a"
        )
    else:
        streams = inputs()
    if model != MODEL:
        filename, expected, _, _ = REPLICATIONS[model]
        if paced or digest(Path(__file__).with_name(filename).read_bytes()) != expected:
            raise ValueError("replication_plan_changed")
    root = Path(__file__).resolve().parents[4]
    base = "core/memory-engine/src/custom_memory_engine/"
    sources = [
        base + p
        for p in (
            "integrations/openai_compatible.py",
            "integrations/wire.py",
            "semantic/contracts.py",
            "semantic/slots.py",
        )
    ]
    subprocess.run(["git", "diff", "--quiet", revision, "--", *sources], cwd=root, check=True)
    key = key_file.read_text().strip()
    if not key:
        raise ValueError("credential_missing")
    os.umask(0o077)
    directory.mkdir(mode=0o700, exist_ok=False)
    asyncio.run(publish(key, directory, streams, paced=paced, model=model, prompts=prompts))


async def measure_attempt(
    client: httpx.AsyncClient,
    key: str,
    messages: list[dict[str, str]],
    row: dict[str, Any],
    *,
    model: str,
    max_tokens: int,
    deadline_seconds: int,
) -> None:
    arm, lang, text = row["arm"], row["language"], row["text"]
    start = time.monotonic()
    try:
        async with asyncio.timeout(deadline_seconds):
            response = await client.post(
                BAZAAR_URL if model == BAZAAR else URL,
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "messages": messages, "max_tokens": max_tokens},
            )
        row["http"] = response.status_code
        retry_after = response.headers.get("Retry-After", "")
        if retry_after.isascii() and retry_after.isdecimal():
            row["retry_after_s"] = int(retry_after)
        elif retry_after:
            try:
                deadline = parsedate_to_datetime(retry_after).timestamp()
                row["retry_after_s"] = max(0, math.ceil(deadline - time.time()))
            except (ValueError, OverflowError, TypeError):
                pass
        if response.status_code != 200:
            raise ModelError(f"http_{response.status_code}")
        if key.encode() in response.content or re.search(rb"coa_[a-zA-Z0-9]{16,}", response.content):
            raise ModelError("unsafe_response")
        body = response.json()
        identity = body.get("model")
        row["returned_model"] = (
            identity if isinstance(identity, str) and re.fullmatch(r"[\w./:-]{1,100}", identity) else None
        )
        if identity != model:
            raise ModelError("model_unverified")
        choice = body["choices"][0]
        row["finish"] = "stop" if choice.get("finish_reason") == "stop" else "incomplete"
        usage = body.get("usage") or {}
        for field in ("prompt_tokens", "completion_tokens"):
            row[field] = usage.get(field) if type(usage.get(field)) is int else None
        if row["finish"] != "stop":
            raise ModelError("incomplete")
        document = parse_json_text(choice["message"]["content"])
        parsed = parse_extraction(document, version=f"{model}/{arm}", fallback_language=lang, source=text)
        row.update(reason="ok", document=document, accepted=[asdict(c) for c in parsed.claims])
    except ModelError as exc:
        row["reason"] = exc.code
    except Exception as exc:
        row["reason"] = type(exc).__name__
    row["elapsed_seconds"] = round(time.monotonic() - start, 4)


async def publish(
    key: str,
    directory: Path,
    streams: dict[str, list[tuple[int, str, str]]],
    *,
    paced: bool,
    model: str,
    prompts: dict[str, str],
) -> None:
    replication = REPLICATIONS.get(model)
    serial = paced or replication is not None
    limit = asyncio.Semaphore(1 if serial else 2)
    consecutive_overloads = 0
    next_dispatch = 0.0
    stopped = False
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=90 if replication else 60) as client:

        async def stream(index: int, name: str) -> None:
            nonlocal next_dispatch, stopped, consecutive_overloads
            async with limit:
                context: list[str] = []
                for turn, lang, text in streams[name]:
                    request = ExtractionRequest(
                        text, f"2026-03-{10 + turn}T12:00:00+00:00", lang, context=tuple(context)
                    )
                    arms = list(prompts)
                    if (index + turn) % 2 == 0:
                        arms.reverse()
                    for arm in arms:
                        messages = extraction_messages(request, prompt_version=arm)
                        if digest(messages[0]["content"].encode()) != prompts[arm]:
                            raise ValueError("prompt_changed")
                        row: dict[str, Any] = dict(
                            stream=name, turn=turn, language=lang, text=text, arm=arm, model=model, reason="reserved"
                        )
                        path = directory / f"{name}-{turn}-{arm}.json"
                        if stopped:
                            row["reason"] = "unattempted_provider_stop"
                            persist(path, row)
                            rows.append(row)
                            continue
                        if serial:
                            await asyncio.sleep(max(0, next_dispatch - time.monotonic()))
                        persist(path, row)
                        await measure_attempt(
                            client,
                            key,
                            messages,
                            row,
                            model=model,
                            max_tokens=8192 if replication else 2048,
                            deadline_seconds=90 if replication else 60,
                        )
                        if replication:
                            status = row.get("http")
                            overloaded = status in (429, 503)
                            consecutive_overloads = consecutive_overloads + 1 if overloaded else 0
                            delay = row.get("retry_after_s", 0)
                            stopped = consecutive_overloads >= 3 or delay > 180 or status in (401, 402, 403)
                            next_dispatch = time.monotonic() + max(
                                replication[2] if overloaded else replication[3], delay
                            )
                        elif paced:
                            stopped = row.get("retry_after_s", 0) > 300
                            next_dispatch = time.monotonic() + max(31, row.get("retry_after_s", 0))
                        persist(path, row)
                        rows.append(row)
                    context.append(text)

        await asyncio.gather(*(stream(i, name) for i, name in enumerate(streams)))
    persist(directory / "rows.json", sorted(rows, key=lambda r: (r["stream"], r["turn"], r["arm"])))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live-key-file", type=Path, required=True)
    cli.add_argument("directory", type=Path)
    profile = cli.add_mutually_exclusive_group()
    profile.add_argument("--paced", action="store_true")
    profile.add_argument("--bazaar", dest="model", action="store_const", const=BAZAAR)
    profile.add_argument("--luna", dest="model", action="store_const", const=LUNA)
    profile.add_argument("--transfer", action="store_true")
    cli.set_defaults(model=MODEL)
    args = cli.parse_args()
    run(args.live_key_file, args.directory, paced=args.paced, model=args.model, transfer=args.transfer)
