"""Prospective paired development run on independently archived engine revisions and disposable PostgreSQL."""

import argparse
import asyncio
import fcntl
import json
import os
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
from psycopg.rows import dict_row

from custom_memory_engine.api.runtime import Receipt, Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.config import TestDatabaseConfig
from custom_memory_engine.engine.ingest import TurnInput, persist_turn
from custom_memory_engine.grounding.sources import canonical_hash
from custom_memory_engine.queue.worker import enqueue
from custom_memory_engine.security import provision_runtime_role
from custom_memory_engine.semantic.ingestor import apply_extraction
from custom_memory_engine.semantic.slow_lane import enqueue_slow_lane
from custom_memory_engine.worker.loop import run_once, settings_from_environment
from evaluation.pilot import contextual_score, contextual_wire
from evaluation.pilot.ai_pg_paired import store
from evaluation.pilot.contextual_score import ARMS, BASELINE, CASES, cases, digest, score
from evaluation.pilot.contextual_wire import StudyClient, span
from evaluation.pilot.ergo_live import LUNA, persist
from evaluation.pilot.ergo_pg import ENGINE_DIR, pinned_python, verify_source
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_structure import caller
from tests.integration.test_migration_m1 import connect

USER = "study"
T0 = datetime(2026, 5, 1, 12, tzinfo=UTC)
PROTOCOL = CASES.with_name("CONTEXTUAL_DEV.md")


def manifest(candidate: str, runner: str | None = None) -> dict:
    runner = runner or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ENGINE_DIR, text=True).strip()
    return dict(
        runner_revision=runner,
        baseline=BASELINE,
        candidate=candidate,
        cases_sha256=digest(CASES.read_bytes()),
        score_sha256=digest(Path(contextual_score.__file__).read_bytes()),
        protocol_sha256=digest(PROTOCOL.read_bytes()),
        runner_sha256=digest(Path(__file__).read_bytes()),
        wire_sha256=digest(Path(contextual_wire.__file__).read_bytes()),
        model=LUNA,
        max_physical_posts=45,
        max_extraction=30,
        max_relation=15,
    )


def frozen_commit(candidate: str, runner: str) -> str:
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", candidate + "^{commit}"], cwd=ENGINE_DIR, text=True
    ).strip()
    if revision == BASELINE:
        raise ValueError("candidate_must_be_distinct")
    subprocess.run(["git", "merge-base", "--is-ancestor", BASELINE, revision], cwd=ENGINE_DIR, check=True)
    files = [
        Path(p).resolve().relative_to(ENGINE_DIR)
        for p in (CASES, PROTOCOL, __file__, contextual_score.__file__, contextual_wire.__file__)
    ]
    subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", *files], cwd=ENGINE_DIR, check=True, stdout=subprocess.DEVNULL
    )
    files.extend(
        [
            Path("evaluation/pilot/ergo_pg.py"),
            Path("evaluation/pilot/ergo_live.py"),
            Path("evaluation/pilot/ai_pg_paired.py"),
            Path("tests/integration"),
        ]
    )
    subprocess.run(["git", "diff", "--quiet", runner, "--", *files], cwd=ENGINE_DIR, check=True)
    subprocess.run(["git", "diff", "--quiet", runner, revision, "--", "src"], cwd=ENGINE_DIR, check=True)
    return revision


async def snapshot(database, role: str, turns: list[dict], when: datetime) -> dict:
    """Use a newly opened, tenant-scoped connection after commit. Record only exact source offsets and opaque tags."""
    async with connect(database, user=USER) as reader:
        runtime = Runtime(reader, role, database[1])
        async with runtime.session(USER), reader.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""SELECT t.sequence_no,t.content FROM turn t WHERE EXISTS (
                SELECT 1 FROM memory_version v JOIN memory_evidence e ON e.version_id=v.id
                WHERE e.turn_id=t.id AND v.kind='episode' AND v.status='active' AND upper_inf(v.recorded_range)
                AND v.content=t.content AND e.evidence_span=t.content) ORDER BY t.sequence_no""")
            episodes = [
                r["sequence_no"]
                for r in await cursor.fetchall()
                if r["content"] == turns[r["sequence_no"] - 1]["text"]
            ]
            await cursor.execute(
                """SELECT id,content,status,lifecycle,retention,um_facet,subject_key,semantic_slot,
                event_range @> %s::timestamptz AND (upper_inf(recorded_range) OR status='conflict_pending') AS current,
                COALESCE((SELECT jsonb_agg(jsonb_build_object('n',t.sequence_no,'q',e.evidence_span)
                                          ORDER BY t.sequence_no,e.evidence_span)
                  FROM memory_evidence e LEFT JOIN turn t ON t.id=e.turn_id WHERE e.version_id=v.id),'[]') AS evidence
                FROM memory_version v WHERE kind='claim' ORDER BY id""",
                (when,),
            )
            claims = []
            for v in await cursor.fetchall():
                evidence = [
                    dict(
                        turn=e["n"],
                        span=span(turns[e["n"] - 1]["text"], e["q"]) if e["n"] else None,
                        content_equals_span=v["content"] == e["q"],
                    )
                    for e in v["evidence"]
                ]
                claims.append(
                    dict(
                        tag=digest(v["id"].encode())[:16],
                        slot_hash=digest(str(v["semantic_slot"]).encode())[:16],
                        content_hash=digest(v["content"].encode())[:16],
                        status=v["status"],
                        lifecycle=v["lifecycle"],
                        retention=v["retention"],
                        facet=v["um_facet"],
                        self=v["subject_key"] == "self",
                        current=v["current"],
                        evidence=evidence,
                    )
                )
            await cursor.execute(
                "SELECT candidate_version_id,existing_version_id,relation,decision,reason_code "
                "FROM memory_conflict ORDER BY decided_at,id"
            )
            relations = [
                dict(
                    proposed=digest(r["candidate_version_id"].encode())[:16],
                    target=digest(r["existing_version_id"].encode())[:16] if r["existing_version_id"] else None,
                    relation=r["relation"],
                    decision=r["decision"],
                    reason=r["reason_code"],
                )
                for r in await cursor.fetchall()
            ]
    return dict(exact_episodes=episodes, claims=claims, governed_decisions=relations)


async def history(
    directory: Path, stream: str, arm: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> None:
    turns = cases()[stream]["turns"]
    path = directory / f"{stream}-{arm}.json"
    store(path, b"[]\n")
    rows: list[dict[str, Any]] = []
    async with (
        engine_database() as database,
        connect(database, user=USER) as conn,
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {key}"},
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=90,
        ) as http,
    ):
        role = "cme_rt_" + uuid4().hex[:12]
        await conn.execute("INSERT INTO app_user (id,external_ref,created_at) VALUES (%s,%s,%s)", (USER, USER, T0))
        await provision_runtime_role(conn, database[1], role)
        runtime = Runtime(conn, role, database[1])
        engine = wire_engine(runtime)
        extraction = StudyClient(directory, stream, arm, "extraction", conn, http)
        relation = StudyClient(directory, stream, arm, "relation", conn, http)
        env = dict(
            CME_WORKER_USERS=USER,
            CME_SCHEMA=database[1],
            CME_RUNTIME_ROLE=role,
            CME_LLM_BASE_URL="https://coarena.ai/api/v1",
            CME_LLM_API_KEY="study-transport-injected",
            CME_EXTRACTOR_MODEL=LUNA,
            CME_LLM_REQUIRE_EXACT_MODEL="1",
            CME_SELF_PREFERENCE_RECALL="1",
            CME_EXTRACTOR_PROMPT_VERSION="extract-v4-anchored",
        )
        if arm == "candidate":
            env["CME_CONTEXTUAL_PREFERENCE_EXTRACTION"] = "1"
        # Use the deployment's composition and replace only its network transport client.
        with patch("custom_memory_engine.integrations.provider.client_for", return_value=extraction):
            settings = replace(settings_from_environment(env), entity_adjudicator=None)
        expected_profile = "extract-v6-contextual-preference" if arm == "candidate" else "extract-v4-anchored"
        if getattr(settings.extractor, "prompt_version", None) != expected_profile:
            raise ValueError("unexpected_extractor_profile")
        if settings.adjudicator is not None:
            settings.adjudicator.client = relation  # type: ignore[attr-defined]
        for number, case in enumerate(turns, 1):
            text = case["text"]
            when = T0 + timedelta(days=number - 1)
            turn = TurnInput(f"t{number}", USER, "s1", number, "user", text, when)
            job = enqueue_slow_lane(
                job_id=f"j{number}",
                user_id=USER,
                turn_id=turn.turn_id,
                extractor_version=arm,
                candidate_fingerprint=canonical_hash(text),
            )
            for client in (extraction, relation):
                client.number, client.text = number, text
            start = perf_counter()
            async with runtime.session(USER):
                await persist_turn(conn, turn, schema_name=database[1])
            receipt = await engine.call(
                caller(USER, "B"),
                "ingest_episode",
                dict(
                    content=text,
                    scope=f"/u/{USER}/",
                    source=dict(type="turn", ref=turn.turn_id, span=text, content_hash=canonical_hash(text)),
                    event_time=when.isoformat(),
                    idempotency_key=turn.turn_id,
                ),
            )
            if not isinstance(receipt, Receipt):
                raise RuntimeError("missing_episode_receipt")
            async with runtime.session(USER):
                await enqueue(conn, job, schema_name=database[1])
            observed_writes = []

            async def record_write(*args, observed_writes=observed_writes, text=text, **kwargs):
                report = await apply_extraction(*args, **kwargs)
                if kwargs.get("clock_tick") is not None:
                    observed_writes.append(
                        dict(
                            extractor=report.extractor_version,
                            diagnostics=report.diagnostics,
                            accepted=[
                                dict(
                                    facet=c.um_facet,
                                    self=c.subject_mention is None,
                                    span=span(text, c.verbatim_quote),
                                    content_equals_span=c.content == c.verbatim_quote,
                                )
                                for c in kwargs["extraction"].claims
                            ],
                            outcomes=[
                                dict(
                                    outcome=o.outcome,
                                    reason=o.reason_code,
                                    tag=digest(o.version_id.encode())[:16] if o.version_id else None,
                                    target=digest(o.existing_version_id.encode())[:16]
                                    if o.existing_version_id
                                    else None,
                                )
                                for o in report.claims
                            ],
                        )
                    )
                return report

            extraction_observation: dict[str, Any] = {}
            extract = settings.extractor.extract

            async def record_extract(request, observed=extraction_observation, extract=extract):
                observed["offers"] = [
                    dict(
                        handle=o.handle,
                        version_tag=digest(o.version_id.encode())[:16],
                        slot_hash=digest(o.slot.encode())[:16],
                        literal_hash=digest(o.literal.encode())[:16],
                    )
                    for o in getattr(request, "preference_offers", ())
                ]
                result = await extract(request)
                observed["profile"] = result.extractor_version
                observed["diagnostics"] = dict(result.diagnostics)
                return result

            with (
                patch("custom_memory_engine.worker.loop.apply_extraction", new=record_write),
                patch.object(settings.extractor, "extract", new=record_extract),
            ):
                outcome = await run_once(conn, USER, settings)
            elapsed = (perf_counter() - start) * 1000
            if not outcome.endswith(":" + job.id):
                raise RuntimeError("worker_claimed_unexpected_job")
            async with runtime.session(USER):
                state = await (await conn.execute("SELECT status,attempts FROM job WHERE id=%s", (job.id,))).fetchone()
                if state is None or state[1] != 1:
                    raise RuntimeError("unexpected_job_attempts")
                if state[0] == "queued":
                    # A measured provider failure must never let the next ordinary turn replay this job.
                    await conn.execute(
                        "UPDATE job SET next_run_at='infinity' WHERE id=%s AND status='queued'", (job.id,)
                    )
            row = dict(
                turn=number,
                stream=stream,
                arm=arm,
                job=dict(status=state[0], attempts=state[1]),
                elapsed_ms=round(elapsed - extraction.pacing_ms - relation.pacing_ms, 2),
                wall_ms=round(elapsed, 2),
                extraction=extraction_observation,
                write_passes=observed_writes,
                snapshot=await snapshot(database, role, turns[:number], when),
            )
            extraction.pacing_ms = relation.pacing_ms = 0.0
            rows.append(row)
            persist(path, rows)
            if number == len(turns):
                row["retention_snapshot"] = await snapshot(database, role, turns, when + timedelta(days=7))
                persist(path, rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("run", "history", "score"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--candidate-revision")
    parser.add_argument("--live-key-file", type=Path)
    parser.add_argument("--stream", choices=tuple(cases()))
    parser.add_argument("--arm", choices=ARMS)
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.mode == "score":
        print(json.dumps(score(directory), sort_keys=True, indent=2))
        return
    if not args.live_key_file or not args.candidate_revision:
        parser.error("run requires a candidate revision and --live-key-file")
    os.umask(0o077)
    TestDatabaseConfig.from_environment()
    runner = (
        json.loads((directory / "manifest.json").read_bytes())["runner_revision"]
        if args.mode == "history"
        else subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ENGINE_DIR, text=True).strip()
    )
    revision = frozen_commit(args.candidate_revision, runner)
    plan = manifest(revision, runner)
    if args.mode == "history":
        if (
            not args.arm
            or not args.stream
            or json.loads((directory / "manifest.json").read_bytes()) != plan
            or os.environ.get("ERGO_PG_PINNED") != plan[args.arm]
        ):
            raise ValueError("unverified_history")
        verify_source(plan[args.arm])
        key = args.live_key_file.read_text().strip()
        if not key:
            raise ValueError("empty_key")
        with (directory / "manifest.json").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            asyncio.run(history(directory, args.stream, args.arm, key))
        return
    directory.mkdir(mode=0o700, exist_ok=False)
    persist(directory / "manifest.json", plan)
    for i, stream in enumerate(cases()):
        for arm in ARMS if i % 2 == 0 else tuple(reversed(ARMS)):
            pinned_python(
                "-m",
                "evaluation.pilot.contextual_dev",
                "history",
                str(directory),
                "--candidate-revision",
                revision,
                "--live-key-file",
                str(args.live_key_file.resolve()),
                "--stream",
                stream,
                "--arm",
                arm,
                revision=plan[arm],
            )
    persist(directory / "report.json", score(directory))


if __name__ == "__main__":
    main()
