"""Replay recorded synthetic Ergo extractions offline against disposable engine databases."""

import argparse
import asyncio
import json
import subprocess
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import Any
from uuid import uuid4

from psycopg.rows import dict_row

from custom_memory_engine.api.entry import Engine
from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.config import TestDatabaseConfig
from custom_memory_engine.engine.ingest import TurnInput, persist_turn
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.integrations.openai_compatible import parse_extraction
from custom_memory_engine.security import provision_runtime_role
from custom_memory_engine.semantic.ingestor import apply_extraction
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_structure import caller
from tests.integration.test_migration_m1 import connect

STREAMS = ("feedback", "notifications", "notes", "captions")
ARMS = ("extract-v3", "extract-v4")
TURNS = range(1, 5)
MODEL = "ergo-1-0"
ENGINE_REV = "40215cf287add6f66ef622285cd6944f3269ba6d"


def paired_rows(source: Any) -> dict[tuple[str, str, int], dict]:
    """Validate all pairs before provisioning or publishing any observations."""
    if not isinstance(source, list):
        raise ValueError("expected_response_list")
    indexed = {}
    for row in source:
        if not isinstance(row, dict) or any(
            not isinstance(row.get(k), str) or not row[k].strip()
            for k in ("text", "stream", "language", "arm", "reason")
        ):
            raise ValueError("invalid_response_fields")
        key = row["stream"], row["arm"], row.get("turn")
        if type(key[2]) is not int or row.get("model") != MODEL or key in indexed:
            raise ValueError("invalid_response_identity")
        if (row["reason"] == "ok") != ("document" in row):
            raise ValueError("invalid_document_status")
        indexed[key] = row
    if set(indexed) != set(product(STREAMS, ARMS, TURNS)):
        raise ValueError("incomplete_or_unexpected_group")
    for stream, turn in product(STREAMS, TURNS):
        if len({(indexed[stream, arm, turn]["language"], indexed[stream, arm, turn]["text"]) for arm in ARMS}) != 1:
            raise ValueError("unpaired_input")
    return indexed


async def replay_turn(runtime: Runtime, engine: Engine, row: dict, user: str) -> dict:
    number, text, language = row["turn"], row["text"], row["language"]
    when = datetime(2026, 3, 10 + number, 12, tzinfo=UTC)
    turn = TurnInput(f"t{number}", user, "s1", number, "user", text, when)
    scope = f"/u/{user}/"
    version = f"{MODEL}/{row['arm']}"
    started = perf_counter()
    async with runtime.session(user) as conn:
        await persist_turn(conn, turn, schema_name=runtime.schema_name)
    episode = await engine.call(
        caller(user, "B"),
        "ingest_episode",
        {
            "content": text,
            "scope": scope,
            "source": {"type": "turn", "ref": turn.turn_id, "span": text, "content_hash": canonical_hash(text)},
            "event_time": when.isoformat(),
            "idempotency_key": turn.turn_id,
        },
    )
    if not isinstance(episode, Receipt):
        raise RuntimeError("episode_was_not_written")
    elapsed = perf_counter() - started
    outcomes, diagnostics = [], {}
    if row["reason"] == "ok":
        extraction = parse_extraction(row["document"], version=version, fallback_language=language, source=text)
        started = perf_counter()
        async with runtime.session(user) as conn:
            report = await apply_extraction(
                conn,
                user_id=user,
                scope_path=scope,
                turn=turn,
                episode_id=episode.id,
                extraction=extraction,
                schema_name=runtime.schema_name,
                language=language,
            )
        elapsed += perf_counter() - started
        outcomes = [asdict(outcome) for outcome in report.claims]
        diagnostics = report.diagnostics
    async with runtime.session(user) as conn, conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            "SELECT count(*) AS episodes FROM memory_version WHERE kind = 'episode' "
            "AND status = 'active' AND upper_inf(recorded_range)"
        )
        count = await cursor.fetchone()
        if count is None or count["episodes"] != number:
            raise RuntimeError("episode_count_mismatch")
        await cursor.execute(
            """SELECT v.id, v.semantic_slot, v.um_facet, v.subject_key, v.subject_entity_id, v.content,
                      v.status, v.lifecycle, v.assertion_mode, v.cardinality_hint, v.extractor_version,
                      COALESCE((SELECT jsonb_agg(jsonb_build_object('turn_id', e.turn_id, 'quote', e.evidence_span)
                                                 ORDER BY e.turn_id, e.evidence_span)
                                FROM memory_evidence e WHERE e.version_id = v.id), '[]') AS evidence
               FROM memory_version v WHERE v.kind = 'claim' AND v.event_range @> %s::timestamptz
               AND ((v.status = 'active' AND upper_inf(v.recorded_range)) OR v.status = 'conflict_pending')
               ORDER BY v.semantic_slot, v.content, v.id""",
            (when,),
        )
        claims = await cursor.fetchall()
    return dict(
        stream=row["stream"],
        arm=row["arm"],
        turn=number,
        language=language,
        text=text,
        occurred_at=when.isoformat(),
        scope=scope,
        reason=row["reason"],
        episode_id=episode.id,
        episode_count=number,
        write_latency_ms=1000 * elapsed,
        diagnostics=diagnostics,
        write_outcomes=outcomes,
        claims=claims,
    )


def checkpoint(output: Path, result: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as temporary:
        json.dump(result, temporary, ensure_ascii=False, indent=2, allow_nan=False)
        temporary.write("\n")
    Path(temporary.name).replace(output)


def initialize(source: Path, output: Path) -> tuple[dict, dict]:
    engine_dir = Path(__file__).resolve().parents[2]
    subprocess.run(["git", "diff", "--quiet", ENGINE_REV, "--", "src"], cwd=engine_dir, check=True)
    raw = source.read_bytes()
    rows = paired_rows(json.loads(raw))
    TestDatabaseConfig.from_environment()
    result = dict(engine_revision=ENGINE_REV, source_sha256=sha256(raw).hexdigest(), complete=False, snapshots=[])
    output.touch(exist_ok=False)
    checkpoint(output, result)
    return rows, result


async def replay(source: Path, output: Path) -> None:
    rows, result = initialize(source, output)
    for stream, arm in product(STREAMS, ARMS):
        user = f"{stream}_{arm[-2:]}"
        async with engine_database() as database, connect(database, user=user) as conn:
            await conn.execute(
                "INSERT INTO app_user (id, external_ref, created_at) VALUES (%s, %s, now())", (user, user)
            )
            role = "cme_rt_" + uuid4().hex[:12]
            await provision_runtime_role(conn, database[1], role)
            runtime = Runtime(conn, role, database[1])
            engine = wire_engine(runtime)
            for turn in TURNS:
                result["snapshots"].append(await replay_turn(runtime, engine, rows[stream, arm, turn], user))
                checkpoint(output, result)
    result["complete"] = True
    checkpoint(output, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new JSON checkpoint file")
    args = parser.parse_args()
    asyncio.run(replay(args.source, args.output))
