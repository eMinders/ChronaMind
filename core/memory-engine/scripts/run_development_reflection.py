"""Run one Tier-B development reflection from JSON on stdin.

    uv run --env-file .env python scripts/run_development_reflection.py --queue dev.db --principal alice < work.json

The principal must be a configured CME_WORKER_USERS entry. The input is a pipeline.Work specification
containing a public anchor and sealed development block fingerprints. Discovery uses the configured model and
local embedding assets. Restart with the same queue and request to resume an expired lease or due retry.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from psycopg import AsyncConnection, sql

from chronamind_cognition.accounting import Configuration
from chronamind_cognition.pipeline import WORK, Discover, Work, run_development_reflection
from chronamind_cognition.provider import SemanticProvider
from chronamind_cognition.scheduler import ReflectionLimits, ReflectionQueue
from custom_memory_engine.api.entry import CallerContext, Credential
from custom_memory_engine.api.runtime import Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.host.service import embedder_from_environment
from custom_memory_engine.integrations.provider import client_for, protocol_for
from custom_memory_engine.profile import load_profile
from custom_memory_engine.scope.access import Selector, resolve_read_set
from custom_memory_engine.scope.paths import user_scope


async def run(principal: str, path: Path, work: Work) -> int:
    if principal not in (item.strip() for item in os.environ.get("CME_WORKER_USERS", "").split(",")):
        raise ValueError("unconfigured_principal")
    scope = user_scope(principal).text
    ctx = CallerContext.from_credential(
        Credential(principal, "B"),
        write_scope=scope,
        read_set=resolve_read_set(principal, [Selector.exact(scope)], []),
    )
    profile_file = os.environ.get("CME_COGNITION_PROFILE")
    profile = load_profile(profile_file) if profile_file else None
    profile_id = profile.name if profile else "default"
    config_id = sha256(profile.model_dump_json().encode()).hexdigest() if profile else "default"
    config = Configuration(profile=profile_id, configuration_id=config_id)
    embedder = provider = client = None
    if isinstance(work, Discover):
        embedder = embedder_from_environment(os.environ)
        if embedder is None:
            raise ValueError("embedding_assets_required")
        model = os.environ["CME_EXTRACTOR_MODEL"]
        protocol = protocol_for(model, explicit=os.environ.get("CME_LLM_PROTOCOL"))
        config = Configuration(profile_id, protocol, model, config_id, embedder.model)
        client = client_for(
            base_url=os.environ["CME_LLM_BASE_URL"],
            api_key=os.environ["CME_LLM_API_KEY"],
            model=model,
            protocol=protocol,
        )
        provider = SemanticProvider(client)
    queue = ReflectionQueue(
        path,
        ReflectionLimits(
            jobs=256,
            attempts=3,
            lease_seconds=300,
            backoff_seconds=5,
            max_blocks=4096,
            new_blocks=2,
            calls_per_attempt=320,
        ),
    )
    schema = os.environ.get("CME_SCHEMA", "cme_engine")
    async with await AsyncConnection.connect(
        os.environ["CME_DATABASE_URL"], autocommit=True, connect_timeout=5
    ) as conn:
        await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
        engine = wire_engine(Runtime(conn, os.environ["CME_RUNTIME_ROLE"], schema), profile=profile, embedder=embedder)
        try:
            result = await run_development_reflection(
                engine,
                ctx,
                work,
                queue=queue,
                clock=lambda: int(time.time()),
                provider=provider,
                embedder=embedder,
                configuration=config,
            )
        finally:
            if client is not None:
                await client.aclose()
    print(json.dumps(asdict(result)))
    return 0 if result.state in {"completed", "duplicate", "suppressed", "obsolete"} else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--principal", required=True)
    parser.add_argument("--queue", required=True, type=Path)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("work_too_large")
        return asyncio.run(run(args.principal, args.queue, WORK.validate_json(raw)))
    except Exception:
        print("development_reflection_failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
