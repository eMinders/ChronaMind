"""Run the fixed two-model delivery probe with one bounded capacity failover per cell."""

import argparse
import asyncio
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from custom_memory_engine.integrations.openai_compatible import extraction_messages
from custom_memory_engine.semantic.contracts import ExtractionRequest
from evaluation.pilot.ergo_live import MODEL, PROMPTS, REV, digest, measure_attempt, persist

FALLBACK = "deepseek-v4-1-flash-1017"
CONTEXT = "For our weekly check-in, my normal format is a written update."


def cases() -> list[tuple[str, str, str]]:
    raw = Path(__file__).with_name("ERGO_DELIVERY_DEV.md").read_bytes()
    if digest(raw) != "2bc0e6dd775fbd2b560aba229239ccca3068ceda9cb70949648f1d7f2805a0c9":
        raise ValueError("delivery_plan_changed")
    planned = []
    for line in raw.decode().splitlines():
        if line.startswith("| ") and not line.startswith("| Case"):
            name, lang, text, _ = line.strip("| ").split(" | ")
            planned.append((name, lang, text))
    return planned


async def publish(directory: Path, key: str, inputs: list[tuple[str, str, str]]) -> None:
    ready = 0.0
    stopped = False
    rows = []
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=90) as client:
        for i, (name, lang, text) in enumerate(inputs):
            arms = list(PROMPTS) if i % 2 == 0 else list(reversed(PROMPTS))
            request = ExtractionRequest(text, "2026-03-11T12:00:00+00:00", lang, context=(CONTEXT,))
            for arm in arms:
                messages = extraction_messages(request, prompt_version=arm)
                if digest(messages[0]["content"].encode()) != PROMPTS[arm]:
                    raise ValueError("prompt_changed")
                attempts = []
                path = directory / f"{name}-{arm}.json"
                cell: dict[str, Any] = dict(
                    stream=name, turn=1, text=text, arm=arm, language=lang, reason="unattempted", attempts=attempts
                )
                for model in (MODEL, FALLBACK):
                    if stopped:
                        break
                    await asyncio.sleep(max(0, ready - time.monotonic()))
                    attempt: dict[str, Any] = dict(arm=arm, language=lang, text=text, model=model, reason="reserved")
                    attempts.append(attempt)
                    persist(path, cell)
                    await measure_attempt(
                        client, key, messages, attempt, model=model, max_tokens=8192, deadline_seconds=90
                    )
                    delay = attempt.get("retry_after_s", 0)
                    status = attempt.get("http")
                    eligible = model == MODEL and status in (429, 502, 503, 504)
                    stopped = delay > 120 or status in (401, 402, 403)
                    ready = time.monotonic() + max(20 if eligible else 12, delay)
                    cell.update(reason=attempt["reason"], model=model)
                    persist(path, cell)
                    if not eligible:
                        break
                rows.append(cell)
                persist(path, cell)
    persist(directory / "rows.json", rows)


def run(directory: Path, key_file: Path) -> None:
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
    subprocess.run(["git", "diff", "--quiet", REV, "--", *sources], cwd=root, check=True)
    key = key_file.read_text().strip()
    if not key:
        raise ValueError("credential_missing")
    planned = cases()
    os.umask(0o077)
    directory.mkdir(mode=0o700, exist_ok=False)
    asyncio.run(publish(directory, key, planned))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live-key-file", type=Path, required=True)
    cli.add_argument("directory", type=Path)
    args = cli.parse_args()
    run(args.directory, args.live_key_file)
