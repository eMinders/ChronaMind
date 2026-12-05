"""Publish one signed W5 grid through independent custody. No plugin loading or scoring credentials."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import ssl
from collections.abc import Callable, Coroutine, Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import (
    AbstractContextManager,
    AsyncExitStack,
    ExitStack,
    asynccontextmanager,
    closing,
    contextmanager,
    nullcontext,
)
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from itertools import batched
from pathlib import Path
from typing import Annotated, Literal, Self

import httpx
import psycopg
from psycopg import sql
from pydantic import Field, model_validator
from tokenizers import Tokenizer

from chronamind_cognition.candidates import Method as CognitionMethod
from chronamind_cognition.candidates import Predicate
from custom_memory_engine.api.entry import CallerContext, Credential, Engine
from custom_memory_engine.api.handlers import Handlers
from custom_memory_engine.api.lifecycle_handlers import LifecycleHandlers
from custom_memory_engine.api.runtime import Runtime
from custom_memory_engine.api.wiring import wire_engine
from custom_memory_engine.scope.access import Selector, resolve_read_set
from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.harness.paths import reject_links
from evaluation.pilot.custody import PartitionBinding, run_publisher
from evaluation.pilot.w5_external_provider import ExternalMeteredModel, ExternalModelPlan
from evaluation.pilot.w5_gate_analysis import ARMS, NOISE
from evaluation.pilot.w5_input_bounds import request_bounds
from evaluation.pilot.w5_p_provider import MeteredModel, ModelPlan
from evaluation.pilot.w5_pattern_publisher import (
    P_ARMS,
    ArmRuntime,
    PatternSchedule,
    PublicPatterns,
    Scenario,
    arm_rows,
    discover,
    freeform_arm_rows,
)
from evaluation.pilot.w5_release_package import (
    ArtifactPaths,
    EnrollmentMetadata,
    ReleaseMetadata,
    verify_release_package,
)
from evaluation.pilot.w5_user_publisher import Condition, Key, PublicUsers, UserAdapter, run_condition_arm

Identifier = Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{0,62}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Database(Record):
    host: str = Field(pattern=r"^[A-Za-z0-9.-]+$")
    port: int = Field(ge=1, le=65535)
    database: Identifier
    login: Identifier

    def connection(self, password: str, root: Path) -> dict:
        if not password:
            raise ValueError("database_credential_required")
        return dict(
            host=self.host,
            port=self.port,
            dbname=self.database,
            user=self.login,
            password=password,
            sslmode="verify-full",
            sslrootcert=str(root / "postgres-ca.pem"),
            gssencmode="disable",
            connect_timeout=10,
            autocommit=True,
            options="-c statement_timeout=60000",
        )


class Method(Record):
    id: Key
    version: Key
    params_hash: Digest


class Methods(Record):
    form: Method
    option: Method
    probe: Method


class CommonConfig(Record):
    version: Literal[1]
    edition: str = Field(min_length=1)
    custody_authority: str
    custody: Database
    engine: Database
    engine_schema: Identifier
    engine_role: Identifier
    provider: str
    endpoints: tuple[str, ...]
    ca_sha256: Digest
    queue_directory: str
    roster: tuple[Key, ...] = Field(min_length=1)
    max_public_calls_per_arm: int = Field(gt=0)
    max_seconds_per_arm: int = Field(gt=0)

    @model_validator(mode="after")
    def isolated(self) -> Self:
        if len(set(self.roster)) != len(self.roster) or not Path(self.queue_directory).is_absolute():
            raise ValueError("invalid_roster_or_queue_directory")
        if self.engine.login == self.custody.login or self.engine.model_dump(
            exclude={"login"}
        ) == self.custody.model_dump(exclude={"login"}):
            raise ValueError("separate_engine_database_and_login_required")
        return self


class PublisherConfig(CommonConfig):
    adapter: UserAdapter
    methods: Methods
    max_provider_calls: Literal[0]


class PatternConfig(CommonConfig):
    adapter: Literal["p-public-v1", "p-public-v2"]
    method: Method
    probe_predicate: Predicate
    schedule: PatternSchedule
    model: ModelPlan | ExternalModelPlan

    @model_validator(mode="after")
    def provider_matches_adapter(self) -> Self:
        # The external envelope names a real model; the local envelope names the pinned TLS server.
        # Mixing them in either direction would attribute one arm's answers to the wrong provider,
        # and a local plan behind an external label would send the client-wide bearer header to both
        # destinations.
        if isinstance(self.model, ExternalModelPlan) and self.provider == "cme-local-tls-v1":
            raise ValueError("external_model_requires_external_provider")
        if isinstance(self.model, ModelPlan) and self.provider.startswith("external-"):
            raise ValueError("local_model_requires_local_provider")
        return self

    @model_validator(mode="after")
    def authorized_destinations(self) -> Self:
        if self.endpoints != (self.model.completion_url, self.model.embedding_url):
            raise ValueError("provider_endpoints_mismatch")
        self.model.require_schedule_budget(self.schedule.discovery_passages, self.schedule.proposal_groups)
        if self.max_public_calls_per_arm < self.schedule.public_call_bound:
            raise ValueError("insufficient_p_worst_case_engine_budget")
        if (
            self.schedule.discovery_passages * self.schedule.tokens_per_discovery_passage
            > self.model.max_input_tokens_per_attempt
        ):
            raise ValueError("discovery_embedding_exceeds_input_cap")
        return self

    def verified_tokenizer(self, trust: Path) -> Tokenizer:
        if not isinstance(self.model, ModelPlan):
            raise ValueError("tokenizer_not_applicable_to_external_provider")
        tokenizer = self.model.tokenizer(trust)
        bounds = request_bounds(
            tokenizer,
            passages=self.schedule.discovery_passages,
            tokens_per_passage=self.schedule.tokens_per_discovery_passage,
            escaped_bytes_per_passage=self.schedule.escaped_bytes_per_discovery_passage,
            output_cap=self.model.max_output_tokens,
            proposal_prompt=self.model.proposal_prompt,
            freeform_prompt=self.model.freeform_prompt,
            score_prompt=self.model.score_prompt,
        )
        if (
            max(bounds.embedding, bounds.proposal, bounds.freeform, bounds.score)
            > self.model.max_input_tokens_per_attempt
        ):
            raise ValueError("serialized_p_request_exceeds_input_cap")
        return tokenizer


class JointConfig(Record):
    version: Literal[2]
    P: PatternConfig
    U: PublisherConfig


class _UserJointConfig(Record):
    """A separately authorized U run may share an older, signed P design."""

    version: Literal[2]
    P: dict[str, object]
    U: PublisherConfig


def slot_id(edition: str, cluster: str, noise: str, arm: str, step: int) -> str:
    return canonical_json(["U", edition, cluster, noise, arm, step]).decode().strip()


def grid_binding(config: PublisherConfig | PatternConfig) -> tuple[int, str]:
    digest = sha256()
    count = 0
    pattern = isinstance(config, PatternConfig)
    for cluster in config.roster:
        for noise in ("scenario",) if pattern else NOISE:
            for arm in P_ARMS if pattern else ARMS:
                for step in range(9) if pattern else range(20, 88):
                    value = canonical_json(
                        ["P" if pattern else "U", config.edition, cluster, noise, arm, step]
                    ).strip()
                    digest.update(str(len(value)).encode() + b":" + value)
                    count += 1
    return count, digest.hexdigest()


class NoSticky(LifecycleHandlers):
    """Evaluation-only ablation on its own Engine and principal. Dissent still retires the target."""

    async def _record_constraint(
        self,
        connection: psycopg.AsyncConnection,
        user: str,
        artifact_id: str,
        element: tuple[str, str, str],
        reason: str | None,
    ) -> None:
        return None


class LimitedEngine:
    def __init__(self, engine: Engine, principal: str, limit: int, runtime: Runtime) -> None:
        self.runtime = runtime
        self.engine = engine
        self.principal = principal
        self.remaining = limit

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> object:
        if self.remaining <= 0 or ctx.principal != self.principal:
            raise ValueError("arm_budget_or_principal_violation")
        self.remaining -= 1
        if operation == "ingest_episode":
            source = arguments["source"]
            if not isinstance(source, dict):
                raise ValueError("invalid_public_witness")
            ref = source["ref"]
            async with self.runtime.session(self.principal) as conn:
                await conn.execute(
                    "INSERT INTO session(id,user_id,started_at) VALUES (%s,%s,%s)",
                    (ref, self.principal, arguments["event_time"]),
                )
                await conn.execute(
                    "INSERT INTO turn(id,session_id,user_id,sequence_no,role,content,occurred_at) "
                    "VALUES (%s,%s,%s,1,'user',%s,%s)",
                    (ref, ref, self.principal, arguments["content"], arguments["event_time"]),
                )
        return await self.engine.call(ctx, operation, arguments)


@asynccontextmanager
async def public_arm(
    config: CommonConfig,
    database: dict,
    package: str,
    cluster: str,
    noise: str,
    arm: str,
    started: datetime,
    closes_at: datetime,
):
    principal = "w5-" + sha256(canonical_json([package, cluster, noise, arm])).hexdigest()
    scope = f"/u/{principal}/"
    access = resolve_read_set(principal, [Selector.of(scope)], [])
    user = CallerContext.from_credential(Credential(principal, "C"), write_scope=scope, read_set=access)
    agent = replace(user, tier="B", verification_family_limit=12)
    seconds = min(config.max_seconds_per_arm, (closes_at - datetime.now(UTC)).total_seconds())
    if seconds <= 0:
        raise ValueError("execution_window_expired")
    async with asyncio.timeout(seconds), await psycopg.AsyncConnection.connect(**database) as conn:
        await conn.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(config.engine_schema)))
        runtime = Runtime(conn, config.engine_role, config.engine_schema)
        async with runtime.session(principal) as tenant:
            await tenant.execute(
                "INSERT INTO app_user(id, external_ref, created_at) VALUES (%s,%s,%s)",
                (principal, principal, started),
            )
        engine = wire_engine(runtime)
        if arm == "X-nosticky":
            engine.register("dissent", NoSticky(Handlers(runtime)).dissent)
        yield ArmRuntime(LimitedEngine(engine, principal, config.max_public_calls_per_arm, runtime), user, agent)


def _observer_trace_dir() -> Path | None:
    raw = os.environ.get("W5_OBSERVER_TRACE_DIR")
    return Path(raw) if raw else None


def _worker_limit() -> int:
    raw = os.environ.get("W5_PUBLISHER_WORKERS", "1").strip()
    value = int(raw) if raw else 1
    return max(1, min(value, 32))


_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@dataclass(frozen=True)
class _TraceDirectory:
    parent_fd: int
    root: str
    scope: str
    fd: int


@contextmanager
def _reserve_observer_trace_dir(package: str, suite: str) -> Iterator[_TraceDirectory | None]:
    trace_dir = _observer_trace_dir()
    if trace_dir is None:
        yield None
        return
    path = trace_dir.absolute()
    if not path.name or ".." in path.parts:
        raise ValueError("invalid_observer_trace_directory")
    scope = f"{package}-{suite}"
    with ExitStack() as stack:
        try:
            parent = os.open(path.anchor, _DIRECTORY_FLAGS)
            stack.callback(os.close, parent)
            root_parent = parent
            for index, component in enumerate(path.parts[1:], start=1):
                try:
                    os.mkdir(component, 0o700, dir_fd=parent)
                except FileExistsError:
                    pass
                flags = _DIRECTORY_FLAGS
                # Only an ancestor in a directory controlled by root or this user can be an alias.
                owner = os.fstat(parent)
                if index < len(path.parts) - 1 and owner.st_uid in (0, os.geteuid()) and not owner.st_mode & 0o022:
                    flags &= ~os.O_NOFOLLOW
                root_parent = parent
                parent = os.open(component, flags, dir_fd=parent)
                stack.callback(os.close, parent)
            try:
                os.mkdir(scope, 0o700, dir_fd=parent)
            except FileExistsError:
                raise ValueError("non_empty_observer_trace_directory") from None
            fd = os.open(scope, _DIRECTORY_FLAGS, dir_fd=parent)
            stack.callback(os.close, fd)
        except OSError:
            raise ValueError("invalid_observer_trace_directory") from None
        directory = _TraceDirectory(root_parent, path.name, scope, fd)
        _check_trace_directory(directory)
        yield directory


def _check_trace_directory(directory: _TraceDirectory) -> None:
    metadata = os.fstat(directory.fd)
    if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
        raise ValueError("private_observer_trace_directory_required")
    try:
        root = os.open(directory.root, _DIRECTORY_FLAGS, dir_fd=directory.parent_fd)
        try:
            current = os.stat(directory.scope, dir_fd=root, follow_symlinks=False)
        finally:
            os.close(root)
    except OSError:
        raise ValueError("invalid_observer_trace_directory") from None
    if not os.path.samestat(metadata, current):
        raise ValueError("invalid_observer_trace_directory")


def _write_observer_trace(
    directory: _TraceDirectory | None,
    principal: str,
    payload: dict[str, object],
    *,
    edition: str,
    package_sha256: str,
) -> None:
    if directory is None:
        return
    _check_trace_directory(directory)
    data = canonical_json({"edition": edition, "package_sha256": package_sha256, **payload})
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        fd = os.open(f"{principal}.json", flags, 0o600, dir_fd=directory.fd)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
    except OSError:
        raise ValueError("observer_trace_write_failed") from None


async def execute(
    config: PublisherConfig,
    database: dict,
    package: str,
    case: Condition,
    arm: str,
    directory: Path,
    *,
    closes_at: datetime,
    trace: _TraceDirectory | None = None,
) -> list[object]:
    async with public_arm(
        config, database, package, case.cluster, case.noise, arm, case.archive()[0].time, closes_at
    ) as run:
        queue_path = directory / (run.user.principal + ".sqlite")
        rows = await run_condition_arm(
            run.engine,
            run.user,
            run.agent,
            arm,
            case,
            config.methods.model_dump(),
            queue_path,
            adapter=config.adapter,
        )
        correction_path = queue_path.with_suffix(".correction.json")
        correction = json.loads(correction_path.read_text(encoding="utf-8")) if correction_path.exists() else None
        _write_observer_trace(
            trace,
            run.user.principal,
            {
                "suite": "U",
                "cluster": case.cluster,
                "noise": case.noise,
                "arm": arm,
                "principal": run.user.principal,
                "scope": run.user.write_scope,
                "rows": rows,
                "correction": correction,
            },
            edition=config.edition,
            package_sha256=package,
        )
        return rows


def _single_token(token: str | Sequence[str]) -> str:
    """A frozen local model takes exactly one bearer token; rotation is external-provider only."""
    if isinstance(token, str):
        return token
    if len(token) != 1:
        raise ValueError("single_provider_token_required")
    return token[0]


async def execute_pattern(
    config: PatternConfig,
    database: dict,
    package: str,
    case: Scenario,
    directory: Path,
    closes_at: datetime,
    tokenizer: Tokenizer | None,
    token: str | Sequence[str],
    tls: ssl.SSLContext | bool,
    trace: _TraceDirectory | None = None,
    *,
    embedding_token: str | Sequence[str] | None = None,
) -> list[list[object]]:
    method = CognitionMethod(**config.method.model_dump())
    external = isinstance(config.model, ExternalModelPlan)
    async with AsyncExitStack() as stack:
        runs = []
        models: list[MeteredModel | ExternalMeteredModel] = []
        events_by_arm: list[list[dict[str, object]]] = []
        for arm in P_ARMS:
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    headers={} if external else {"Authorization": "Bearer " + _single_token(token)},
                    verify=tls,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=180,
                )
            )
            run = await stack.enter_async_context(
                public_arm(config, database, package, case.cluster, "scenario", arm, case.discovery[0].time, closes_at)
            )
            runs.append(run)
            log = directory / (run.user.principal + ".jsonl")
            if isinstance(config.model, ExternalModelPlan):
                model: MeteredModel | ExternalMeteredModel = ExternalMeteredModel(
                    config.model,
                    client,
                    log,
                    token,
                    embedding_credential=(
                        embedding_token
                        if embedding_token is not None
                        else (os.environ.get("W5_EMBEDDING_TOKEN") or None)
                    ),
                )
            elif tokenizer is not None:
                model = MeteredModel(config.model, tokenizer, client, log)
            else:
                raise ValueError("pinned_tokenizer_required")
            stack.callback(model.log.close)
            models.append(model)
            events_by_arm.append([])
        slots = await discover(case, runs[0], runs[1], models[0], models[1], method, config.schedule.proposal_groups)
        outputs: list[list[object]] = []
        for idx, (arm, run, proposals, model, arm_events) in enumerate(
            zip(P_ARMS, runs, slots, models, events_by_arm, strict=True)
        ):

            def _record(
                data: dict,
                *,
                _model: MeteredModel | ExternalMeteredModel = model,
                _arm_events: list[dict[str, object]] = arm_events,
            ) -> None:
                _model.record(data)
                _arm_events.append(data)

            if idx == 1 and config.adapter == "p-public-v2":
                rows = await freeform_arm_rows(run, case, proposals, method, config.probe_predicate, _record)
            else:
                rows = await arm_rows(run, case, proposals, method, config.probe_predicate, _record)
            _write_observer_trace(
                trace,
                run.user.principal,
                {
                    "suite": "P",
                    "adapter": config.adapter,
                    "cluster": case.cluster,
                    "noise": "scenario",
                    "arm": arm,
                    "principal": run.user.principal,
                    "scope": run.user.write_scope,
                    "slots": rows[:4],
                    "events": arm_events,
                },
                edition=config.edition,
                package_sha256=package,
            )
            outputs.append(rows)
        return outputs


def _ordered_results[Unit, Result](
    units: Iterable[Unit], execute_unit: Callable[[Unit], Coroutine[object, object, Result]]
) -> Generator[tuple[Unit, Result], None, None]:
    """Keep one worker window in flight and yield results in signed order."""
    workers = _worker_limit()
    with asyncio.Runner() as runner:
        loop = runner.get_loop()
        for window in batched(units, workers):
            tasks = [loop.create_task(execute_unit(unit)) for unit in window]
            try:
                for unit, task in zip(window, tasks, strict=True):
                    yield unit, loop.run_until_complete(task)
            finally:
                for task in tasks:
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*tasks, return_exceptions=True))


def pattern_predictions(
    raw: bytes,
    config: PatternConfig,
    database: dict,
    package: str,
    closes_at: datetime,
    tokenizer: Tokenizer | None,
    token: str | Sequence[str],
    tls: ssl.SSLContext | bool = True,
    *,
    directory: Path,
    trace_reservation: AbstractContextManager[_TraceDirectory | None] | None = None,
) -> Iterator[dict]:
    public = PublicPatterns.model_validate_json(raw)
    if public.edition != config.edition or tuple(s.cluster for s in public.scenarios) != config.roster:
        raise ValueError("public_roster_mismatch")
    # A byte is an upper bound on a BPE token, so the same signed bound holds without the
    # pinned tokenizer: the external envelope's input ceiling is what actually constrains traffic.
    count = (
        (lambda text: len(tokenizer.encode(text).ids))
        if tokenizer is not None
        else (lambda text: len(text.encode("utf-8")))
    )
    for case in public.scenarios:
        config.schedule.validate_case(case, count)
    with trace_reservation or _reserve_observer_trace_dir(package, "P") as trace:

        async def run(case: Scenario) -> list[list[object]]:
            return await execute_pattern(
                config, database, package, case, directory, closes_at, tokenizer, token, tls, trace
            )

        with closing(_ordered_results(public.scenarios, run)) as results:
            for case, paired in results:
                for arm, rows in zip(P_ARMS, paired, strict=True):
                    for step, decision in zip(range(9), rows, strict=True):
                        slot = canonical_json(["P", config.edition, case.cluster, "scenario", arm, step])
                        yield {"id": slot.decode().strip(), "decision": decision}


def predictions(
    raw: bytes,
    config: PublisherConfig,
    database: dict,
    package: str,
    closes_at: datetime,
    *,
    directory: Path,
    trace_reservation: AbstractContextManager[_TraceDirectory | None] | None = None,
) -> Iterator[dict]:
    public = PublicUsers.model_validate_json(raw)
    expected = [(u, n) for u in config.roster for n in NOISE]
    if public.edition != config.edition or [(c.cluster, c.noise) for c in public.conditions] != expected:
        raise ValueError("public_roster_mismatch")
    with trace_reservation or _reserve_observer_trace_dir(package, "U") as trace:

        async def run(unit: tuple[Condition, str]) -> list[object]:
            case, arm = unit
            return await execute(config, database, package, case, arm, directory, closes_at=closes_at, trace=trace)

        units = ((case, arm) for case in public.conditions for arm in ARMS)
        with closing(_ordered_results(units, run)) as results:
            for (case, arm), rows in results:
                for step, decision in zip(range(20, 88), rows, strict=True):
                    yield {"id": slot_id(config.edition, case.cluster, case.noise, arm, step), "decision": decision}


def load_config(
    metadata: Path, root: Path, repo: Path, enrollment: EnrollmentMetadata
) -> PublisherConfig | PatternConfig:
    signed = ReleaseMetadata.model_validate_json(metadata.read_bytes())
    if sha256(canonical_json(signed.payload.model_dump(mode="json"))).hexdigest() != enrollment.package_sha256:
        raise ValueError("verified_metadata_changed")
    paths = (root / "artifact_paths.json").read_bytes()
    if sha256(paths).hexdigest() != signed.payload.artifact_paths_sha256:
        raise ValueError("verified_artifact_paths_changed")
    raw = (repo / ArtifactPaths.model_validate_json(paths).config).read_bytes()
    if sha256(raw).hexdigest() != signed.payload.config.sha256:
        raise ValueError("verified_config_changed")
    if json.loads(raw).get("version") == 2:
        config = (
            JointConfig.model_validate_json(raw).P
            if enrollment.suite == "P"
            else _UserJointConfig.model_validate_json(raw).U
        )
    else:
        config = PublisherConfig.model_validate_json(raw)
        if enrollment.suite != "U":
            raise ValueError("joint_p_config_required")
    custody_logins = {login for s in signed.payload.suites for login in (s.publisher_login, s.scorer_login)}
    queue = Path(config.queue_directory)
    reject_links(queue)
    if (
        (config.edition, config.provider, config.endpoints, config.custody_authority, config.custody.login)
        != (
            enrollment.edition,
            enrollment.provider,
            enrollment.endpoints,
            enrollment.custody_authority,
            enrollment.publisher_login,
        )
        or {config.engine.login, config.engine_role} & custody_logins
        or queue.is_relative_to(repo)
        or not queue.is_dir()
        or grid_binding(config) != (enrollment.grid_count, enrollment.grid_sha256)
        or sha256((root / "postgres-ca.pem").read_bytes()).hexdigest() != config.ca_sha256
    ):
        raise ValueError("publisher_envelope_mismatch")
    return config


def reserve_directory(config: CommonConfig, binding: PartitionBinding) -> Path:
    directory = Path(config.queue_directory) / f"{binding.package_sha256}-{binding.suite}"
    reject_links(directory)
    directory.mkdir(mode=0o700, exist_ok=False)
    return directory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    parser.add_argument("--suite", choices=("P", "U"), required=True)
    parser.add_argument("--edition", required=True)
    parser.add_argument("--confirm-package", required=True)
    args = parser.parse_args(argv)
    phase = "release_verification"
    try:
        if any(k.startswith("PG") for k in os.environ):
            raise ValueError("ambient_libpq_settings")
        root = Path(os.environ["W5_PUBLISHER_TRUST_ROOT"])
        repo = Path(__file__).resolve().parents[4]
        (enrollment,) = verify_release_package(args.metadata, root, repo, selected_suite=args.suite)
        if (args.suite, args.edition, args.confirm_package) != (
            enrollment.suite,
            enrollment.edition,
            enrollment.package_sha256,
        ) or not enrollment.opens_at <= datetime.now(UTC) < enrollment.closes_at:
            raise ValueError("invalid_confirmation_or_window")
        phase = "config_binding"
        config = load_config(args.metadata, root, repo, enrollment)
        database = config.engine.connection(os.environ["W5_ENGINE_PASSWORD"], root)
        binding = PartitionBinding(
            enrollment.suite,
            enrollment.edition,
            enrollment.package_sha256,
            enrollment.public_sha256,
            enrollment.sealed_sha256,
        )
        if isinstance(config, PatternConfig):
            tokenizer = config.verified_tokenizer(root) if isinstance(config.model, ModelPlan) else None
            token = os.environ["W5_PROVIDER_TOKEN"]
            if not token:
                raise ValueError("provider_token_required")

            predict = partial(
                pattern_predictions,
                config=config,
                database=database,
                package=binding.package_sha256,
                closes_at=enrollment.closes_at,
                tokenizer=tokenizer,
                token=token,
                tls=(
                    ssl.create_default_context()
                    if isinstance(config.model, ExternalModelPlan)
                    else ssl.create_default_context(cafile=str(root / "postgres-ca.pem"))
                ),
            )
        else:
            predict = partial(
                predictions,
                config=config,
                database=database,
                package=binding.package_sha256,
                closes_at=enrollment.closes_at,
            )

        phase = "custody_connection"
        with psycopg.connect(**config.custody.connection(os.environ["W5_PUBLISHER_PASSWORD"], root)) as conn:
            phase = "workspace_reservation"
            with _reserve_observer_trace_dir(binding.package_sha256, binding.suite) as trace:
                directory = reserve_directory(config, binding)
                phase = "claim_or_publication"
                digest = run_publisher(
                    conn, binding, partial(predict, directory=directory, trace_reservation=nullcontext(trace))
                )
        print(json.dumps({"suite": binding.suite, "edition": binding.edition, "prediction_sha256": digest}))
    except Exception as exc:
        # Validation messages and database detail can contain the visible utterance.
        reason = type(exc).__name__
        if isinstance(exc, psycopg.Error) and exc.sqlstate:
            reason = f"postgres_{exc.sqlstate}"
        elif (
            isinstance(exc, ValueError)
            and exc.args
            and exc.args[0]
            in (
                "invalid_observer_trace_directory",
                "private_observer_trace_directory_required",
                "non_empty_observer_trace_directory",
                "observer_trace_write_failed",
                "arm_budget_or_principal_violation",
                "execution_window_expired",
                "public_roster_mismatch",
                "invalid_confirmation_or_window",
                "publisher_envelope_mismatch",
                "custody_digest_mismatch",
                "serialized_p_request_exceeds_input_cap",
                "unsupported_p_input_tokenizer",
                "unsupported_p_byte_vocabulary",
            )
        ):
            reason = str(exc.args[0])
        parser.exit(1, f"Publication failed ({phase}, {reason}). Reconcile claim and receipts with custody.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
