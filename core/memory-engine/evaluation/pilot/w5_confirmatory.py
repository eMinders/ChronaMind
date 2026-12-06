"""Run one fresh W5 confirmatory edition: generate, publish, commit, score, report.

Invoke as ``python -m evaluation.pilot.w5_confirmatory <phase> <root>`` from ``core/memory-engine``.
The publisher never reads the sealed partition, the commitment is written exactly once with ``O_EXCL``
before any scoring, and the scorer reads only the committed bytes. Provider traffic is metered into a
durable ledger whose reconciliation is part of the report.
"""

from __future__ import annotations

import asyncio
import fcntl
import gzip
import json
import os
import sys
import traceback
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from custom_memory_engine.api.runtime import DbTargets
from evaluation.harness.config import canonical_json
from evaluation.pilot.custody import PartitionBinding
from evaluation.pilot.w5_execution_evidence import ExecutionAudit
from evaluation.pilot.w5_execution_observer import _build_p_arm, _build_u_arm
from evaluation.pilot.w5_external_provider import (
    ExternalModelPlan,
    ExternalProviderBudget,
    reconcile_ledger,
)
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_pattern_publisher import P_ARMS, PatternSchedule, PublicPatterns
from evaluation.pilot.w5_prospective_generator import (
    GeneratedCohort,
    draw_prospective_seed,
    generate_p_edition,
    generate_u_edition,
)
from evaluation.pilot.w5_publisher import (
    PatternConfig,
    PublisherConfig,
    _reserve_observer_trace_dir,
    execute,
    execute_pattern,
    slot_id,
)
from evaluation.pilot.w5_sealed_scorer import _score
from evaluation.pilot.w5_user_publisher import PublicUsers
from tests.integration.schema import engine_database
from tests.integration.test_api_wiring_lifecycle_db import caller, world

EDITION_P = "own_P_prospective_v8"
EDITION_U = "own_U_prospective_v2"
P_SCENARIOS = int(os.environ.get("W5_P_SCENARIOS", "120"))
U_USERS = int(os.environ.get("W5_U_USERS", "24"))
ZERO = "0" * 64
SCHEDULE = PatternSchedule(
    discovery_passages=4,
    proposal_groups=3,
    escaped_bytes_per_discovery_passage=256,
    tokens_per_discovery_passage=256,
    support_passages=40,
    held_passages=136,
    control_passages=10,
)
PROBE = {"context": "the anchor locks", "outcome": "the beacon holds"}

# Published catalogue rates for the chat model, used as a reference tariff only. The embedding
# provider is on a free tier, so its reference rate is zero and no invoice is claimed.
CHAT_INPUT_USD_PER_MILLION = Decimal("0.06")
CHAT_OUTPUT_USD_PER_MILLION = Decimal("0.30")
EMBEDDING_USD_PER_MILLION = Decimal("0")

PROPOSAL_PROMPT = (
    'Extract the recurring conditional rule from passages as JSON {"predicate":{"context":"...","outcome":"..."}}.'
)
FREEFORM_PROMPT = (
    "Free-form reflection: state the recurring conditional rule from passages as JSON"
    ' {"predicate":{"context":"...","outcome":"..."}}.'
)
SCORE_PROMPT = (
    'Score passage against predicate as JSON {"state":"support|counter|undetermined|outside_context","quote":"..."}.'
)


def now() -> str:
    return datetime.now(UTC).isoformat()


def digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def trace_tag() -> str:
    """The scope suffix for this process's attempts, ledgers and traces.

    An explicit ``W5_TRACE_TAG`` wins. Otherwise a sharded launch derives one from its own slice, because
    a fixed default would have every process reserve the same scope: the first would publish and the
    rest would fail before reaching their scenarios.
    """
    explicit = os.environ.get("W5_TRACE_TAG", "").strip()
    if explicit:
        return explicit
    index, count = shard()
    return "1" if count == 1 else f"shard{index}of{count}"


def journal(root: Path, tag: str, entry: dict[str, Any]) -> None:
    """Append-only attempt record; never rewritten by a resumed run."""
    path = root / f"attempts-{trace_tag()}.jsonl"
    with path.open("a") as handle:
        handle.write(canonical_json({"tag": tag, "at": now(), **entry}).decode())
        handle.flush()
        os.fsync(handle.fileno())


def write(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(canonical_json(value))
    temporary.replace(path)


def read(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _json(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _p_traces(root: Path, package: str, cluster: str) -> list[Path]:
    """Every retained P trace for one scenario, across all launches of this edition."""
    found = []
    for path in root.glob(f"traces-*/{package}-P/*.json"):
        if _json(path).get("cluster") == cluster:
            found.append(path)
    return found


def root_of(location: str) -> Path:
    root = Path(location).resolve()
    if not root.is_dir():
        raise SystemExit(f"missing run directory {root}")
    return root


def chat_credentials() -> tuple[str, ...]:
    """The signed chat credentials, in a fixed order, read from files by path.

    ``W5_PROVIDER_TOKEN_FILES`` names one file per credential and the plan binds their count, so a
    launch cannot quietly run with fewer keys (and less throughput) than the edition assumed.
    ``W5_PROVIDER_TOKEN_FILE`` stays the single-key form every earlier edition used.
    """
    listed = [part for part in os.environ.get("W5_PROVIDER_TOKEN_FILES", "").split(os.pathsep) if part]
    paths = listed or [part for part in [os.environ.get("W5_PROVIDER_TOKEN_FILE", "")] if part]
    tokens = tuple(Path(path).read_text().strip() for path in paths)
    if not tokens or not all(tokens):
        raise ValueError("provider_credential_required")
    if len(set(tokens)) != len(tokens):
        raise ValueError("distinct_provider_credentials_required")
    return tokens


def embedding_credentials() -> tuple[str, ...]:
    """The signed embedding credentials, in a fixed order, read from files by path.

    The embedding provider meters its own quota, which no amount of pacing can stretch past, so it
    rotates on its own count and never borrows a chat key. ``W5_EMBEDDING_TOKEN_FILES`` names one
    file per credential; ``W5_EMBEDDING_TOKEN`` stays the single-key form every earlier edition used.
    """
    listed = [part for part in os.environ.get("W5_EMBEDDING_TOKEN_FILES", "").split(os.pathsep) if part]
    paths = listed or [part for part in [os.environ.get("W5_EMBEDDING_TOKEN", "")] if part]
    tokens = tuple(Path(path).read_text().strip() for path in paths)
    if not tokens or not all(tokens):
        raise ValueError("provider_credential_required")
    if len(set(tokens)) != len(tokens):
        raise ValueError("distinct_provider_credentials_required")
    return tokens


def shard() -> tuple[int, int]:
    """The positional slice of the cohort this process publishes, as ``index/count``.

    A scenario is an independent unit — its own database, scope, ledger and trace — so one cohort can
    be published by several processes at once, and the provider sees overlapping requests instead of
    one every ten seconds. The slice is positional and fixed at launch, so which process published a
    cell can never depend on how another cell turned out.
    """
    raw = os.environ.get("W5_SHARD", "0/1")
    parts = raw.split("/")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError(f"invalid_w5_shard:{raw}")
    index, count = (int(part) for part in parts)
    if not 0 <= index < count <= 16:
        raise ValueError(f"invalid_w5_shard:{raw}")
    return index, count


def model_plan() -> ExternalModelPlan:
    return ExternalModelPlan(
        completion_url=os.environ["W5_COMPLETION_URL"],
        embedding_url=os.environ["W5_EMBEDDING_URL"],
        completion_model=os.environ["W5_COMPLETION_MODEL"],
        embedding_model=os.environ["W5_EMBEDDING_MODEL"],
        chat_style="openai-chat-json-object-v1",
        embedding_style="gemini-batch-embed-contents-v1",
        embedding_dimensions=1024,
        temperature=0,
        seed=20261204,
        max_output_tokens=1024,
        # The relay in front of this endpoint prepends its own preamble to every request, so the
        # bound that guards settlement has to cover the preamble as well as this edition's prompt.
        max_input_tokens_per_attempt=int(os.environ.get("W5_MAX_INPUT_TOKENS", "8192")),
        max_attempts_per_call=4,
        min_interval_seconds=Decimal(os.environ.get("W5_MIN_INTERVAL_SECONDS", "6.2")),
        chat_credential_count=int(os.environ.get("W5_CHAT_CREDENTIAL_COUNT", "1")),
        embedding_credential_count=int(os.environ.get("W5_EMBEDDING_CREDENTIAL_COUNT", "1")),
        proposal_prompt=PROPOSAL_PROMPT,
        freeform_prompt=FREEFORM_PROMPT,
        score_prompt=SCORE_PROMPT,
        input_usd_per_million=CHAT_INPUT_USD_PER_MILLION,
        output_usd_per_million=CHAT_OUTPUT_USD_PER_MILLION,
        embedding_usd_per_million=EMBEDDING_USD_PER_MILLION,
        budget=ExternalProviderBudget(
            calls=40,
            input_tokens=int(os.environ.get("W5_BUDGET_INPUT_TOKENS", "163840")),
            output_tokens=40_960,
            cost_usd=Decimal("1"),
        ),
    )


def trace_root(root: Path) -> Path:
    """One retained trace scope per launch, so a resumed run never collides with earlier bytes."""
    return root / ("traces-" + trace_tag())


def generation(root: Path) -> dict[str, Any]:
    return read(root / "generation.json")


def package_of(root: Path, suite: str) -> str:
    return digest((root / f"{suite}.manifest.json").read_bytes())


# ---------------------------------------------------------------- generation
def generate(root: Path) -> None:
    if (root / "generation.json").exists():
        raise SystemExit("edition already generated")
    seed_p, salt_p = draw_prospective_seed()
    seed_u, salt_u = draw_prospective_seed()
    plan = model_plan()
    p: GeneratedCohort = generate_p_edition(
        EDITION_P, seed=seed_p, salt=salt_p, n_scenarios=P_SCENARIOS, observer_allowed_signers_sha256=ZERO
    )
    u: GeneratedCohort = generate_u_edition(
        EDITION_U, seed=seed_u, salt=salt_u, n_users=U_USERS, observer_allowed_signers_sha256=ZERO
    )
    for cohort in (p, u):
        (root / f"{cohort.suite}.public.json").write_bytes(cohort.public_bytes)
        (root / f"{cohort.suite}.sealed.json").write_bytes(cohort.sealed_bytes)
        write(root / f"{cohort.suite}.manifest.json", cohort.manifest)
    secrets = root / "sealed-secrets"
    secrets.mkdir(mode=0o700, exist_ok=False)
    write(
        secrets / "seeds.json",
        {
            "P": {"seed": seed_p, "salt": p.seed_commitment_salt_hex},
            "U": {"seed": seed_u, "salt": u.seed_commitment_salt_hex},
        },
    )
    write(
        root / "generation.json",
        {
            "generated_utc": now(),
            "provider_plan": plan.model_dump(mode="json"),
            "provider_plan_sha256": digest(canonical_json(plan.model_dump(mode="json"))),
            "schedule": SCHEDULE.model_dump(mode="json"),
            "P": {**p.manifest, "roster": list(p.roster)},
            "U": {**u.manifest, "roster": list(u.roster)},
        },
    )
    print(json.dumps({"generated": True, "P": p.manifest["public_sha256"], "U": u.manifest["public_sha256"]}))


# ---------------------------------------------------------------- engine
@asynccontextmanager
async def engine_world() -> AsyncIterator[Any]:
    """One migrated engine database and its non-superuser runtime role, reused by every unit."""
    async with engine_database() as db, world(db) as (_, engine, schema):
        assert isinstance(engine.resolver, DbTargets)
        role = engine.resolver.runtime.role
        methods = {}
        for key in ("option", "form", "probe"):
            params = digest(key.encode())
            method = await engine.call(
                caller("alice", admin=True),
                "register_method",
                dict(name=key, version="1", params_schema_hash=params, idempotency_key=key),
            )
            methods[key] = dict(id=str(method), version="1", params_hash=params)
        conninfo = dict(conninfo=db[0].database_url.get_secret_value(), autocommit=True, options=f"-c role={role}")
        yield conninfo, role, schema, db[0].database_url.get_secret_value(), methods


def pattern_config(root: Path, role: str, schema: str, roster: list[str], method: dict[str, Any]) -> PatternConfig:
    return PatternConfig.model_validate(
        dict(
            version=1,
            edition=EDITION_P,
            adapter="p-public-v2",
            custody_authority="internal://confirmatory",
            custody=dict(host="db.invalid", port=5432, database="custody", login="publisher"),
            engine=dict(host="db.invalid", port=5432, database="engine", login="engine_login"),
            engine_schema=schema,
            engine_role=role,
            provider="external-" + os.environ["W5_COMPLETION_MODEL"],
            endpoints=(os.environ["W5_COMPLETION_URL"], os.environ["W5_EMBEDDING_URL"]),
            ca_sha256=ZERO,
            queue_directory=str(root),
            roster=tuple(roster),
            max_public_calls_per_arm=1400,
            max_seconds_per_arm=1200,
            model=model_plan(),
            method=method,
            probe_predicate=PROBE,
            schedule=SCHEDULE.model_dump(mode="json"),
        )
    )


# ---------------------------------------------------------------- P publication
async def publish_p(root: Path) -> None:
    gen = generation(root)
    roster = gen["P"]["roster"]
    package = package_of(root, "P")
    # The public partition is what the cohort actually is. Parsing it without checking it against the
    # manifest it was generated from would let a changed input publish under unchanged provenance.
    public_raw = (root / "P.public.json").read_bytes()
    if digest(public_raw) != read(root / "P.manifest.json")["public_sha256"]:
        raise ValueError("public_partition_digest_mismatch")
    public = PublicPatterns.model_validate_json(public_raw)
    cells = root / "cells-p"
    cells.mkdir(mode=0o700, exist_ok=True)
    ledgers = root / ("ledgers-" + trace_tag())
    ledgers.mkdir(mode=0o700, exist_ok=True)
    tokens = chat_credentials()
    embeddings = embedding_credentials()
    index, count = shard()
    slice_of = [case for position, case in enumerate(public.scenarios) if position % count == index]
    if count > 1:
        write(root / f"shard-{index}of{count}.json", dict(index=index, count=count, scenarios=len(slice_of)))
    deadline = datetime.now(UTC) + timedelta(hours=long_hours())
    os.environ["W5_OBSERVER_TRACE_DIR"] = str(trace_root(root))
    async with engine_world() as (conninfo, role, schema, _url, methods):
        config = pattern_config(root, role, schema, roster, methods["probe"])
        with _reserve_observer_trace_dir(package, "P") as trace:
            for case in slice_of:
                path = cells / f"{case.cluster}.json"
                if path.exists() and _json(path)["status"] == "predicted":
                    # A resumed run must find the retained trace before it trusts the cell;
                    # a hash alone cannot reconstruct the decisions the scorer needs.
                    if not _p_traces(root, package, case.cluster):
                        raise ValueError(f"predicted_cell_without_trace:{case.cluster}")
                    continue
                journal(root, "p", dict(cluster=case.cluster, status="started"))
                write(path, dict(cluster=case.cluster, status="started", started=now()))
                try:
                    rows = await execute_pattern(
                        config,
                        conninfo,
                        package,
                        case,
                        ledgers,
                        deadline,
                        None,
                        tokens,
                        True,
                        trace,
                        embedding_token=embeddings,
                    )
                    journal(root, "p", dict(cluster=case.cluster, status="predicted", rows=len(rows)))
                    write(
                        path,
                        dict(
                            cluster=case.cluster,
                            status="predicted",
                            rows=rows,
                            prediction_sha256=digest(canonical_json(rows)),
                            ended=now(),
                        ),
                    )
                except Exception as error:  # noqa: BLE001 - the cell records its own failure
                    # The message is recorded with the cell, because a type alone cannot tell a
                    # spent provider budget from an answer this edition cannot use, and a failed
                    # cell is never replaced. Nothing sealed or secret is in these messages.
                    detail = str(error)[:200]
                    journal(
                        root,
                        "p",
                        dict(cluster=case.cluster, status="failed", error=type(error).__name__, detail=detail),
                    )
                    write(
                        path,
                        dict(
                            cluster=case.cluster,
                            status="failed",
                            error=type(error).__name__,
                            error_detail=detail,
                            ended=now(),
                        ),
                    )
                    traceback.print_exc()
                print(case.cluster, read(path)["status"], now(), flush=True)


def long_hours() -> int:
    return int(os.environ.get("W5_RUN_HOURS", "10"))


# ---------------------------------------------------------------- U publication
async def publish_u(root: Path) -> None:
    gen = generation(root)
    roster = gen["U"]["roster"]
    package = package_of(root, "U")
    public_raw = (root / "U.public.json").read_bytes()
    if digest(public_raw) != read(root / "U.manifest.json")["public_sha256"]:
        raise ValueError("public_partition_digest_mismatch")
    public = PublicUsers.model_validate_json(public_raw)
    cells = root / "cells-u"
    cells.mkdir(mode=0o700, exist_ok=True)
    deadline = datetime.now(UTC) + timedelta(hours=long_hours())
    os.environ["W5_OBSERVER_TRACE_DIR"] = str(trace_root(root))
    async with engine_world() as (conninfo, role, schema, _url, methods):
        config = PublisherConfig.model_validate(
            dict(
                version=1,
                edition=EDITION_U,
                adapter="u-public-v3",
                custody_authority="internal://confirmatory",
                custody=dict(host="db.invalid", port=5432, database="custody", login="publisher"),
                engine=dict(host="db.invalid", port=5432, database="engine", login="engine_login"),
                engine_schema=schema,
                engine_role=role,
                provider="frozen",
                endpoints=("https://provider.invalid/",),
                ca_sha256=ZERO,
                queue_directory=str(root),
                roster=tuple(roster),
                methods=methods,
                max_public_calls_per_arm=1200,
                max_seconds_per_arm=900,
                max_provider_calls=0,
            )
        )
        limit = asyncio.Semaphore(int(os.environ.get("W5_U_WORKERS", "6")))
        with _reserve_observer_trace_dir(package, "U") as trace:

            async def run(case: Any, arm: str) -> None:
                async with limit:
                    path = cells / f"{case.cluster}-{case.noise}-{arm}.json"
                    # The journal is a small local file inside one scenario's critical section.
                    if path.exists() and _json(path)["status"] == "predicted":  # noqa: ASYNC240
                        return
                    principal = "w5-" + digest(canonical_json([package, case.cluster, case.noise, arm]))
                    write(
                        path,
                        dict(
                            cluster=case.cluster,
                            noise=case.noise,
                            arm=arm,
                            principal=principal,
                            status="started",
                            started=now(),
                        ),
                    )
                    try:
                        rows = await execute(
                            config, conninfo, package, case, arm, root, closes_at=deadline, trace=trace
                        )
                        write(
                            path,
                            dict(
                                cluster=case.cluster,
                                noise=case.noise,
                                arm=arm,
                                principal=principal,
                                status="predicted",
                                prediction_sha256=digest(canonical_json(rows)),
                                ended=now(),
                            ),
                        )
                    except Exception as error:  # noqa: BLE001
                        write(
                            path,
                            dict(
                                cluster=case.cluster,
                                noise=case.noise,
                                arm=arm,
                                principal=principal,
                                status="failed",
                                error=type(error).__name__,
                                ended=now(),
                            ),
                        )
                    print(case.cluster, case.noise, arm, read(path)["status"], now(), flush=True)

            await asyncio.gather(*(run(case, arm) for case in public.conditions for arm in ARMS))


# ---------------------------------------------------------------- commitment
PATTERN_STEPS = 9


def p_trace_manifest(root: Path) -> list[dict[str, Any]]:
    """One retained trace per scenario arm, bound to this edition, package and principal.

    The scorer reads a trace's own events, so a trace that merely sits in the right directory proves
    nothing about what produced it. Every expected trace is located by its derived principal and its
    identity is checked against the bytes it claims to describe before a commitment may exist.
    """
    package = package_of(root, "P")
    manifest: list[dict[str, Any]] = []
    for cluster in generation(root)["P"]["roster"]:
        payload = read(root / "cells-p" / f"{cluster}.json")["rows"]
        for arm_index, arm in enumerate(P_ARMS):
            principal = "w5-" + digest(canonical_json([package, cluster, "scenario", arm]))
            matches = sorted(root.glob(f"traces-*/{package}-P/{principal}.json"))
            if len(matches) != 1:
                raise ValueError(f"missing_or_duplicate_trace:{cluster}:{arm}")
            raw = matches[0].read_bytes()
            trace = json.loads(raw)
            expected = dict(
                edition=EDITION_P,
                package_sha256=package,
                suite="P",
                cluster=cluster,
                noise="scenario",
                arm=arm,
                principal=principal,
            )
            for field, value in expected.items():
                if trace.get(field) != value:
                    raise ValueError(f"trace_identity_mismatch:{cluster}:{arm}:{field}")
            if trace.get("slots") != payload[arm_index][:4]:
                raise ValueError(f"trace_slot_mismatch:{cluster}:{arm}")
            manifest.append(dict(principal=principal, cluster=cluster, arm=arm, sha256=digest(raw)))
    return manifest


def p_grid(root: Path) -> list[dict[str, Any]]:
    gen = generation(root)
    roster = gen["P"]["roster"]
    rows: list[dict[str, Any]] = []
    for cluster in roster:
        cell = read(root / "cells-p" / f"{cluster}.json")
        if cell["status"] != "predicted":
            raise ValueError(f"incomplete_p_cell:{cluster}:{cell['status']}")
        payload = cell["rows"]
        if digest(canonical_json(payload)) != cell["prediction_sha256"]:
            raise ValueError(f"cell_digest_mismatch:{cluster}")
        # A short or over-long cell would commit a grid the sealed reader rejects only after gold is
        # open, so the exact ordered shape is required before a commitment can exist at all.
        if len(payload) != len(P_ARMS):
            raise ValueError(f"p_cell_arm_count_mismatch:{cluster}:{len(payload)}")
        if any(len(arm_rows) != PATTERN_STEPS for arm_rows in payload):
            raise ValueError(f"p_cell_step_count_mismatch:{cluster}")
        for arm_index, arm in enumerate(P_ARMS):
            for step, decision in enumerate(payload[arm_index]):
                rows.append(
                    dict(
                        id=canonical_json(["P", EDITION_P, cluster, "scenario", arm, step]).decode().strip(),
                        decision=decision,
                    )
                )
    if len(rows) != len(roster) * len(P_ARMS) * PATTERN_STEPS:
        raise ValueError(f"p_grid_shape_mismatch:{len(rows)}")
    return rows


def u_grid(root: Path) -> list[dict[str, Any]]:
    gen = generation(root)
    rows: list[dict[str, Any]] = []
    for cluster in gen["U"]["roster"]:
        for noise in NOISE:
            for arm in ARMS:
                cell = read(root / "cells-u" / f"{cluster}-{noise}-{arm}.json")
                if cell["status"] != "predicted":
                    raise ValueError(f"incomplete_u_cell:{cluster}:{noise}:{arm}:{cell['status']}")
                package = package_of(root, "U")
                principal = "w5-" + digest(canonical_json([package, cluster, noise, arm]))
                matches = sorted(root.glob(f"traces-*/{package}-U/{principal}.json"))
                if len(matches) != 1:
                    raise ValueError(f"missing_or_duplicate_trace:{cluster}:{noise}:{arm}")
                trace = read(matches[0])
                if digest(canonical_json(trace["rows"])) != cell["prediction_sha256"]:
                    raise ValueError(f"cell_digest_mismatch:{cluster}:{noise}:{arm}")
                for step, decision in enumerate(trace["rows"], 20):
                    rows.append(dict(id=slot_id(EDITION_U, cluster, noise, arm, step), decision=decision))
    return rows


def suites() -> tuple[Literal["P", "U"], ...]:
    selected = [part.strip() for part in os.environ.get("W5_SUITES", "P,U").split(",") if part.strip()]
    if not selected or any(part not in ("P", "U") for part in selected):
        raise SystemExit("W5_SUITES must name P, U or both")
    return tuple(selected)  # type: ignore[return-value]


def _revision() -> str:
    import subprocess

    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover - checkout-free runs
        return "unknown"


def _assert_signed_plan(root: Path) -> None:
    """The provider envelope built at run time must be the one the generation record froze."""
    recorded = generation(root)["provider_plan_sha256"]
    current = digest(canonical_json(model_plan().model_dump(mode="json")))
    if current != recorded:
        raise ValueError("provider_plan_changed_since_generation")


def commit(root: Path) -> None:
    """Commit one suite at a time, binding every input the verdict depends on."""
    wanted = suites()
    _assert_signed_plan(root)
    for suite, builder in (("P", p_grid), ("U", u_grid)):
        if suite not in wanted:
            continue
        marker = root / f"commitment-{suite}.json"
        payload = root / f"predictions-{suite}.json.gz"
        # Check-then-write was a race: two callers could both pass the existence check and both stage a
        # payload before either created the marker. The lock serialises the whole commitment instead.
        with (root / f".commitment-{suite}.lock").open("a") as serialise:
            fcntl.flock(serialise.fileno(), fcntl.LOCK_EX)
            if marker.exists():
                raise SystemExit(f"{suite} predictions already committed")
            grid = builder(root)
            traces = p_trace_manifest(root) if suite == "P" else []
            raw = canonical_json(grid)
            temporary = payload.with_suffix(".tmp")
            temporary.write_bytes(gzip.compress(raw, mtime=0))
            temporary.replace(payload)
            _commit_record(root, suite, marker, raw, traces, len(grid))


def _commit_record(
    root: Path,
    suite: str,
    marker: Path,
    raw: bytes,
    traces: list[dict[str, Any]],
    rows: int,
) -> None:
    """Write the one-shot commitment, including the traces and the grid it binds."""
    if marker.exists():  # pragma: no cover - the caller holds the lock
        raise SystemExit(f"{suite} predictions already committed")
    manifest = read(root / f"{suite}.manifest.json")
    record = dict(
        suite=suite,
        edition=EDITION_P if suite == "P" else EDITION_U,
        package_sha256=package_of(root, suite),
        public_sha256=manifest["public_sha256"],
        sealed_sha256=manifest["sealed_sha256"],
        generation_sha256=digest((root / "generation.json").read_bytes()),
        provider_plan_sha256=generation(root)["provider_plan_sha256"],
        revision=_revision(),
        grid_sha256=digest(raw),
        rows=rows,
        traces_sha256=digest(canonical_json(traces)),
        trace_count=len(traces),
        time=now(),
    )
    with marker.open("x") as handle:
        handle.write(canonical_json(record).decode())
        handle.flush()
        os.fsync(handle.fileno())
    print(json.dumps({"suite": suite, "committed": digest(raw), "rows": rows}))


# ---------------------------------------------------------------- scoring
def score(root: Path) -> None:
    wanted = suites()
    _assert_signed_plan(root)
    results = {}
    for suite, builder in (("P", _build_p_arm), ("U", _build_u_arm)):
        if suite not in wanted:
            continue
        record = read(root / f"commitment-{suite}.json")
        raw = gzip.decompress((root / f"predictions-{suite}.json.gz").read_bytes())
        if digest(raw) != record["grid_sha256"]:
            raise ValueError("prediction_digest_mismatch")
        if suite == "P" and record.get("trace_count"):
            # The commitment binds the traces the grid rests on. Reading whatever is on disk at scoring
            # time would let a trace edited after the commitment change the verdict, so the manifest is
            # rebuilt and compared before the sealed bytes are touched.
            traces = p_trace_manifest(root)
            if len(traces) != record["trace_count"] or digest(canonical_json(traces)) != record["traces_sha256"]:
                raise ValueError("committed_traces_changed")
        edition = EDITION_P if suite == "P" else EDITION_U
        manifest = read(root / f"{suite}.manifest.json")
        package = package_of(root, suite)
        if (record["package_sha256"], record["public_sha256"], record["sealed_sha256"]) != (
            package,
            manifest["public_sha256"],
            manifest["sealed_sha256"],
        ):
            raise ValueError("commitment_partition_mismatch")
        if record["generation_sha256"] != digest((root / "generation.json").read_bytes()):
            raise ValueError("generation_changed_after_commitment")
        binding = PartitionBinding(suite, edition, package, manifest["public_sha256"], manifest["sealed_sha256"])
        sealed = (root / f"{suite}.sealed.json").read_bytes()
        if digest(sealed) != binding.sealed_sha256:
            raise ValueError("sealed_digest_mismatch")
        arms = []
        traces = []
        for pattern in sorted(root.glob(f"traces-*/{package}-{suite}/*.json")):
            traces.append(pattern)
        if not traces:
            raise ValueError("no_observer_traces_for_suite")
        for path in traces:
            trace = read(path)
            if suite == "P":
                retained = [canonical_json(event) for event in trace.get("events", [])]
                arm_audit, _v2 = builder(trace, retained)
            else:
                # The dissent record is the evidence the builder scores, so it is bound by
                # principal and passed explicitly instead of being reconstructed.
                correction = root / f"{trace['principal']}.correction.json"
                retained = [correction.read_bytes()] if correction.exists() else []
                arm_audit = builder(trace, retained)
            arms.append(arm_audit)
        arms.sort(key=lambda arm: (arm.cluster, arm.noise, arm.arm))
        audit = ExecutionAudit(
            version=2 if suite == "P" else 1,
            suite=suite,
            edition=edition,
            package_sha256=package,
            public_sha256=binding.public_sha256,
            sealed_sha256=binding.sealed_sha256,
            prediction_sha256=record["grid_sha256"],
            observer_allowed_signers_sha256=ZERO,
            arms=tuple(arms),
        )
        audit_bytes = canonical_json(audit.model_dump(mode="json"))
        audit_path = root / f"{suite}.audit.json.gz"
        if audit_path.exists() and gzip.decompress(audit_path.read_bytes()) != audit_bytes:
            raise ValueError("conflicting_execution_audit")
        audit_path.write_bytes(gzip.compress(audit_bytes, mtime=0))
        outcome = _score(raw, sealed, binding, record["grid_sha256"], audit, digest(audit_bytes))
        scores_path = root / f"{suite}.scores.json.gz"
        encoded = gzip.compress(canonical_json(outcome), mtime=0)
        if scores_path.exists() and scores_path.read_bytes() != encoded:
            raise ValueError("conflicting_scored_result")
        scores_path.write_bytes(encoded)
        results[suite] = outcome["decision"]
        print(suite, json.dumps(outcome["decision"]), flush=True)
    write(root / "decisions.json", {"scored_utc": now(), "revision": _revision(), "suites": results})


# ---------------------------------------------------------------- report
def report(root: Path) -> None:
    ledgers = sorted(root.glob("ledgers*/*.jsonl"))
    reconciled = reconcile_ledger(ledgers) if ledgers else {}
    gen = generation(root)
    p_expected = gen["P"]["n_scenarios"]
    u_expected = len(gen["U"]["roster"]) * len(NOISE) * len(ARMS)
    p_cells = [read(path) for path in (root / "cells-p").glob("*.json")] if (root / "cells-p").is_dir() else []
    u_cells = [read(path) for path in (root / "cells-u").glob("*.json")] if (root / "cells-u").is_dir() else []
    summary = {
        "generated_utc": gen["generated_utc"],
        "revision": _revision(),
        "provider": {
            "completion_model": os.environ["W5_COMPLETION_MODEL"],
            "completion_url": os.environ["W5_COMPLETION_URL"],
            "embedding_model": os.environ["W5_EMBEDDING_MODEL"],
            "embedding_url": os.environ["W5_EMBEDDING_URL"],
            "embedding_dimensions": 1024,
            "min_interval_seconds": str(model_plan().min_interval_seconds),
        },
        "cells": {
            "P": {
                "expected": p_expected,
                "observed": len(p_cells),
                "predicted": sum(1 for cell in p_cells if cell["status"] == "predicted"),
                "failed": sum(1 for cell in p_cells if cell["status"] == "failed"),
            },
            "U": {
                "expected": u_expected,
                "observed": len(u_cells),
                "predicted": sum(1 for cell in u_cells if cell["status"] == "predicted"),
                "failed": sum(1 for cell in u_cells if cell["status"] == "failed"),
            },
        },
        "ledger": reconciled,
        "decisions": read(root / "decisions.json") if (root / "decisions.json").exists() else None,
        "commitments": {
            suite: read(root / f"commitment-{suite}.json")
            for suite in ("P", "U")
            if (root / f"commitment-{suite}.json").exists()
        },
    }
    write(root / "summary.json", summary)
    print(json.dumps(summary, indent=2))


PHASES = {
    "generate": generate,
    "publish-p": lambda root: asyncio.run(publish_p(root)),
    "publish-u": lambda root: asyncio.run(publish_u(root)),
    "commit": commit,
    "score": score,
    "report": report,
}

if __name__ == "__main__":
    command, location = sys.argv[1:]
    PHASES[command](root_of(location))
