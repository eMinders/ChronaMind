"""Replay recorded synthetic Ergo extractions offline against disposable engine databases."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tarfile
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha1, sha256
from io import BytesIO
from itertools import product
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter
from typing import Any
from uuid import uuid4

from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

import custom_memory_engine
from custom_memory_engine.api.entry import Engine
from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.config import TestDatabaseConfig
from custom_memory_engine.engine.ingest import TurnInput, persist_turn
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.integrations.openai_compatible import OpenAiCompatibleAdjudicator, parse_extraction
from custom_memory_engine.security import provision_runtime_role
from custom_memory_engine.semantic import judgements
from custom_memory_engine.semantic.contracts import Embedder, RelationAdjudicator
from custom_memory_engine.semantic.entities import EntityAdjudicator
from custom_memory_engine.semantic.ingestor import IngestionReport, apply_extraction
from evaluation.pilot.ergo_live import BAZAAR, inputs
from evaluation.pilot.luna_relation import LunaRelationClient
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_structure import caller
from tests.integration.test_migration_m1 import connect

STREAMS = ("feedback", "notifications", "notes", "captions")
ARMS = ("extract-v3", "extract-v4")
TURNS = range(1, 5)
MODEL = "ergo-1-0"
ENGINE_REV = "40215cf287add6f66ef622285cd6944f3269ba6d"


LUNA_MODEL = LunaRelationClient.model
ENGINE_DIR = Path(__file__).resolve().parents[2]


def verify_source(revision: str = ENGINE_REV) -> None:
    """Verify the package actually imported, including migration and rollback SQL."""
    package = Path(custom_memory_engine.__file__).resolve().parent
    prefix = "src/custom_memory_engine/"
    tree = subprocess.check_output(["git", "ls-tree", "-r", revision, "--", prefix], cwd=ENGINE_DIR).decode()
    expected = {}
    for line in tree.splitlines():
        metadata, path = line.split("\t")
        expected[path.removeprefix(prefix)] = metadata.split()[-1]
    actual = {}
    for path in package.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            data = path.read_bytes()
            actual[path.relative_to(package).as_posix()] = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if actual != expected:
        raise ValueError("unverified_engine_source")


def paired_rows(source: Any, model: str = MODEL) -> dict[tuple[str, str, int], dict]:
    """Validate all pairs before provisioning or publishing any observations."""
    if not isinstance(source, list):
        raise ValueError("expected_response_list")
    if model not in (MODEL, BAZAAR, LUNA_MODEL):
        raise ValueError("unsupported_model")
    frozen = inputs() if model != MODEL else {}
    indexed = {}
    for row in source:
        if not isinstance(row, dict) or any(
            not isinstance(row.get(k), str) or not row[k].strip()
            for k in ("text", "stream", "language", "arm", "reason")
        ):
            raise ValueError("invalid_response_fields")
        key = row["stream"], row["arm"], row.get("turn")
        if type(key[2]) is not int or row.get("model") != model or key in indexed:
            raise ValueError("invalid_response_identity")
        if (row["reason"] == "ok") != ("document" in row):
            raise ValueError("invalid_document_status")
        if frozen and (key[2], row["language"], row["text"]) not in frozen.get(key[0], ()):
            raise ValueError("unauthorized_turn")
        if (
            frozen
            and row["reason"] == "ok"
            and (row.get("http") != 200 or row.get("returned_model") != model or row.get("finish") != "stop")
        ):
            raise ValueError("unverified_completion")
        indexed[key] = row
    if set(indexed) != set(product(STREAMS, ARMS, TURNS)):
        raise ValueError("incomplete_or_unexpected_group")
    for stream, turn in product(STREAMS, TURNS):
        if len({(indexed[stream, arm, turn]["language"], indexed[stream, arm, turn]["text"]) for arm in ARMS}) != 1:
            raise ValueError("unpaired_input")
    return indexed


async def replay_turn(
    runtime: Runtime,
    engine: Engine,
    row: dict,
    user: str,
    client: LunaRelationClient | None = None,
    *,
    repair: bool = False,
) -> dict:
    number, text, language = row["turn"], row["text"], row["language"]
    when = datetime(2026, 3, 10 + number, 12, tzinfo=UTC)
    turn = TurnInput(f"t{number}", user, "s1", number, "user", text, when)
    scope = f"/u/{user}/"
    decoder = "extract-v4-anchored" if repair else row["arm"]
    version = f"{row['model']}/{decoder}"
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
    offset = len(client.events) if client else 0
    asked = 0
    if row["reason"] == "ok":
        decoder_options: dict[str, Any] = (
            {"decoder_version": decoder, "occurred_at": when.isoformat()} if repair else {}
        )
        extraction = parse_extraction(
            row["document"], version=version, fallback_language=language, source=text, **decoder_options
        )
        recall_options: dict[str, Any] = {"include_current_self_preferences": True} if repair else {}
        started = perf_counter()

        async def apply(relations: RelationAdjudicator | None, *, rollback: bool = False) -> IngestionReport:
            async with runtime.session(user) as conn, conn.transaction(force_rollback=rollback):
                return await apply_extraction(
                    conn,
                    user_id=user,
                    scope_path=scope,
                    turn=turn,
                    episode_id=episode.id,
                    extraction=extraction,
                    schema_name=runtime.schema_name,
                    language=language,
                    adjudicator=relations,
                    **recall_options,
                )

        replay_relations = None
        if client is not None:

            async def dry_run(
                embedder: Embedder | None, relations: RelationAdjudicator | None, entities: EntityAdjudicator | None
            ) -> None:
                await apply(relations, rollback=True)
                if runtime.connection.info.transaction_status != TransactionStatus.IDLE:
                    raise RuntimeError("relation_transaction_open")

            sheet = await judgements.prepare(
                extraction,
                dry_run,
                embedder=None,
                adjudicator=OpenAiCompatibleAdjudicator(client),
                entity_adjudicator=None,
            )
            replay_relations = sheet.replay_relations()
            asked = sheet.asked.get("relations", 0)
        report = await apply(replay_relations)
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
        relation_questions=asked,
        relation_events=client.events[offset:] if client else [],
        embedding_calls=0,
        entity_calls=0,
        write_outcomes=outcomes,
        claims=claims,
    )


def checkpoint(output: Path, result: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as temporary:
        json.dump(result, temporary, ensure_ascii=False, indent=2, allow_nan=False)
        temporary.write("\n")
    Path(temporary.name).replace(output)


def initialize(source: Path, output: Path, model: str = MODEL, revision: str = ENGINE_REV) -> tuple[dict, dict]:
    verify_source(revision)
    raw = source.read_bytes()
    rows = paired_rows(json.loads(raw), model)
    TestDatabaseConfig.from_environment()
    result = dict(engine_revision=revision, source_sha256=sha256(raw).hexdigest(), complete=False, snapshots=[])
    if (
        revision != ENGINE_REV
        and result["source_sha256"] != "e4f88989d4d2f8d745bb8033885037163fcad7ec74565c1b506d1b2b21be0eec"
    ):
        raise ValueError("repair_requires_committed_luna_documents")
    output.touch(exist_ok=False)
    checkpoint(output, result)
    return rows, result


async def replay(
    source: Path,
    output: Path,
    *,
    model: str = MODEL,
    client: LunaRelationClient | None = None,
    revision: str = ENGINE_REV,
) -> None:
    repair = revision != ENGINE_REV
    if repair and (client is None or model != LUNA_MODEL):
        raise ValueError("repair_requires_luna_relation")
    if client and model != LUNA_MODEL:
        raise ValueError("relation_profile_requires_luna")
    rows, result = initialize(source, output, model, revision)
    result.update(
        model=model, mode="anchored_preference_relation" if repair else "lexical_relation" if client else "unassisted"
    )
    for stream, arm in product(STREAMS, ("extract-v4",) if repair else ARMS):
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
                result["snapshots"].append(
                    await replay_turn(runtime, engine, rows[stream, arm, turn], user, client, repair=repair)
                )
                events = client.events if client else []
                result["relation_meter"] = dict(
                    attempted=client.attempted if client else 0,
                    **{
                        status: sum(event["outcome"] == status for event in events)
                        for status in ("successful", "failed", "budget_exhausted")
                    },
                )
                checkpoint(output, result)
    result["complete"] = True
    checkpoint(output, result)


def pinned_python(*args: str, revision: str = ENGINE_REV) -> subprocess.CompletedProcess:
    """Execute a pilot or control with the archived package first on the import path."""
    if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("full_source_commit_required")
    with TemporaryDirectory() as archive:
        data = subprocess.check_output(["git", "archive", revision, "src"], cwd=ENGINE_DIR)
        with tarfile.open(fileobj=BytesIO(data)) as files:
            files.extractall(archive, filter="data")
        env = dict(
            os.environ,
            ERGO_PG_PINNED=revision,
            PYTHONPATH=os.pathsep.join((str(Path(archive) / "src"), str(ENGINE_DIR))),
        )
        return subprocess.run([sys.executable, *args], env=env, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new JSON checkpoint file")
    parser.add_argument("--model", choices=(MODEL, BAZAAR, LUNA_MODEL), default=MODEL)
    parser.add_argument("--relation-key-file", type=Path, help="opt in to direct Luna relation adjudication")
    parser.add_argument(
        "--repair-revision", help="opt in to reviewed anchored-decoder and preference-recall source commit"
    )
    args = parser.parse_args()
    revision = args.repair_revision or ENGINE_REV
    if args.repair_revision and not args.relation_key_file:
        parser.error("--repair-revision requires --relation-key-file")
    if args.relation_key_file and args.model != LUNA_MODEL:
        parser.error("--relation-key-file requires --model gpt-6-luna")
    if os.environ.get("ERGO_PG_PINNED") == revision:

        async def run() -> None:
            client = LunaRelationClient(args.relation_key_file.read_text().strip()) if args.relation_key_file else None
            try:
                await replay(args.source, args.output, model=args.model, client=client, revision=revision)
            finally:
                if client:
                    await client.aclose()

        asyncio.run(run())
    else:
        pinned_python("-m", "evaluation.pilot.ergo_pg", *sys.argv[1:], revision=revision)
