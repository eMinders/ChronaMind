"""Prospective P decisions from paired blind discovery and witnessed public verification."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, replace
from datetime import UTC, timedelta
from itertools import pairwise
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator
from scipy.stats import binom

from chronamind_cognition.candidates import Embedder, Method, Predicate, Provider, Score, generate_candidates
from chronamind_cognition.facets import PublicEngine
from custom_memory_engine.api.entry import CallerContext, EntryError
from custom_memory_engine.api.protected_attributes import contains_protected_attribute
from custom_memory_engine.api.read_handlers import Artifact, QueryResult
from custom_memory_engine.api.runtime import Receipt, Rejected
from custom_memory_engine.engine.statistics import ArtifactStats
from custom_memory_engine.soundness.admission import TAIL_PROBABILITY, cp_upper
from custom_memory_engine.soundness.blocks import block_history, week_fingerprint
from evaluation.harness.models import Record
from evaluation.pilot.w5_input_bounds import escaped_content_bytes
from evaluation.pilot.w5_public_personalization import ingest
from evaluation.pilot.w5_user_publisher import Event, Key

type ProposalSlot = tuple[Predicate | None, bool]
type AuditWriter = Callable[[dict], None]

P_ARMS = ("P", "X-freeform")
FAMILY = 20  # Two arms × five scheduled targets × observed and alternate verification looks.


class Followup(Record):
    held: tuple[Event, ...] = Field(min_length=3, max_length=256)
    controls: tuple[Event, ...] = Field(min_length=1, max_length=256)

    def timeline(self) -> list[Event]:
        return sorted((*self.held, *self.controls), key=lambda e: (e.time, e.key))

    def challenges(self) -> tuple[Event, Event, Event]:
        return self.held[0], self.held[len(self.held) // 2], self.held[-1]


class Trial(Record):
    support: tuple[Event, ...] = Field(min_length=2, max_length=256)
    observed: Followup
    alternate: Followup

    @model_validator(mode="after")
    def paired_windows(self) -> Self:
        groups = (self.support, self.observed.timeline(), self.alternate.timeline())
        keys = [e.key for g in groups for e in g]
        if (
            len(keys) != len(set(keys))
            or any(a.time > b.time for g in (*groups, self.observed.held, self.alternate.held) for a, b in pairwise(g))
            or any(a[-1].time >= b[0].time for a, b in pairwise(groups))
        ):
            raise ValueError("invalid_p_windows")

        def design(f: Followup) -> list[tuple[bool, timedelta]]:
            # Match the whole schedule including UTC-week boundaries and control placement.
            rows = f.timeline()
            start = rows[0].time.astimezone(UTC)
            monday = start.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=start.weekday())
            held = {e.key for e in f.held}
            return [(e.key in held, e.time.astimezone(UTC) - monday) for e in rows]

        if design(self.observed) != design(self.alternate):
            raise ValueError("unmatched_counter_world_schedule")
        return self


class Scenario(Trial):
    cluster: Key
    discovery: tuple[Event, ...] = Field(min_length=2, max_length=32)
    probe: Trial

    @model_validator(mode="after")
    def separate_trials(self) -> Self:
        all_events = (
            *self.discovery,
            *self.support,
            *self.observed.timeline(),
            *self.alternate.timeline(),
            *self.probe.support,
            *self.probe.observed.timeline(),
            *self.probe.alternate.timeline(),
        )
        if (
            len({e.key for e in all_events}) != len(all_events)
            or any(a.time > b.time for a, b in pairwise(all_events))
            or self.discovery[-1].time >= self.support[0].time
            or self.alternate.timeline()[-1].time >= self.probe.support[0].time
            or self.discovery[-1].time - self.discovery[0].time >= timedelta(days=7)
        ):
            raise ValueError("overlapping_discovery_or_scenario_probe")
        return self


class PatternSchedule(Record):
    """Bounds signed before generation; the publisher never truncates a public slice."""

    discovery_passages: int = Field(ge=2, le=32)
    proposal_groups: int = Field(ge=1, le=4)
    escaped_bytes_per_discovery_passage: int = Field(gt=0, le=6 * 8192)
    tokens_per_discovery_passage: int = Field(gt=0, le=4096)
    support_passages: int = Field(ge=2, le=256)
    held_passages: int = Field(ge=3, le=256)
    control_passages: int = Field(ge=1, le=256)

    @model_validator(mode="after")
    def covers_recall_groups(self) -> Self:
        # No entities or procedures enter this adapter. Semantic components are disjoint
        # and contain at least two rows. Scope and week both add the same full-page group.
        n = self.discovery_passages
        possible = 1 if n == 2 else n // 2 + 1
        if self.proposal_groups < possible:
            raise ValueError("schedule_understates_possible_groups")
        return self

    @property
    def public_call_bound(self) -> int:
        # One discovery query and all ingests. Per target: infer, two verify+stats,
        # observed stats+get, three challenge reads and refute+stats.
        ingests = self.discovery_passages + 2 * (
            self.support_passages + 2 * (self.held_passages + self.control_passages)
        )
        return 1 + ingests + 12 * (self.proposal_groups + 1)

    def validate_case(self, case: Scenario, tokens: Callable[[str], int]) -> None:
        if len(case.discovery) > self.discovery_passages or any(
            tokens(e.text) > self.tokens_per_discovery_passage
            or escaped_content_bytes(e.text) > self.escaped_bytes_per_discovery_passage
            for e in case.discovery
        ):
            raise ValueError("public_discovery_exceeds_signed_schedule")
        for trial in (case, case.probe):
            if len(trial.support) > self.support_passages or any(
                len(f.held) > self.held_passages or len(f.controls) > self.control_passages
                for f in (trial.observed, trial.alternate)
            ):
                raise ValueError("public_trial_exceeds_signed_schedule")


class PublicPatterns(Record):
    version: Literal[1]
    suite: Literal["P"]
    edition: str
    scenarios: tuple[Scenario, ...]


class DiscoveryProvider(Provider, Embedder, Protocol): ...


class Freeform(Protocol):
    async def predict(self, passages: tuple[str, ...]) -> Predicate | None: ...


@dataclass
class ArmRuntime:
    engine: PublicEngine
    user: CallerContext
    agent: CallerContext

    async def load(self, events: Sequence[Event]) -> dict[str, str]:
        return {e.key: await ingest(self.engine, self.user, e.turn()) for e in events}

    async def get(self, aid: str) -> Artifact:
        item = await self.engine.call(self.agent, "get", {"artifact_id": aid})
        if not isinstance(item, Artifact) or item.artifact_id != aid or item.scope_path != self.agent.write_scope:
            raise ValueError("unbound_public_artifact")
        return item

    async def stats(self, aid: str) -> ArtifactStats:
        stats = await self.engine.call(self.agent, "stats", {"artifact_id": aid})
        if not isinstance(stats, ArtifactStats) or stats.artifact_id != aid:
            raise ValueError("unbound_public_stats")
        return stats


class DiscoveryPage:
    def __init__(self, page: QueryResult) -> None:
        self.page = page

    async def call(self, ctx: CallerContext, operation: str, arguments: Mapping[str, object]) -> QueryResult:
        if operation != "query":
            raise ValueError("invalid_discovery_operation")
        return self.page


async def page(run: ArmRuntime, case: Scenario) -> QueryResult:
    ids = await run.load(case.discovery)
    result = await run.engine.call(
        run.agent,
        "query",
        {
            "request": {
                "mode": "historical_window",
                "scope": run.agent.write_scope,
                "window_start": case.discovery[0].time,
                "window_end": case.discovery[-1].time + timedelta(microseconds=1),
                "limit": 32,
            }
        },
    )
    if (
        not isinstance(result, QueryResult)
        or result.is_audit
        or set(ids.values()) != {r.artifact_id for r in result.facts}
    ):
        raise ValueError("incomplete_discovery_exposure")
    by_id = {row.artifact_id: row for row in result.facts}
    facts = []
    for e in case.discovery:
        r = by_id[ids[e.key]]
        if (
            r.content != e.text
            or r.kind != "episode"
            or r.lifecycle != "observed"
            or r.scope_path != run.agent.write_scope
            or not r.provenance
            or not all(p.readable and getattr(p, "scope_path", None) == r.scope_path for p in r.provenance)
        ):
            raise ValueError("unmatched_discovery_witness")
        # The generator sorts IDs; public stable keys give both tenants the same tie order.
        view = copy(r)
        view.artifact_id = e.key
        facts.append(view)
    return QueryResult(facts=tuple(facts))


class Proposals:
    def __init__(self, model: Provider, group_limit: int) -> None:
        self.model = model
        self.group_limit = group_limit
        self.calls: list[tuple[tuple[str, ...], Predicate | None]] = []
        # The engine discards an attempt on any provider failure and reports only "abstained", which
        # cannot tell a spent provider budget from an answer the edition cannot use. Keeping the last
        # cause here lets the cell record which one it was, without the engine logging source content.
        self.failure: str | None = None

    async def propose(self, passages: tuple[str, ...]) -> Predicate | None:
        if len(self.calls) >= self.group_limit:
            raise ValueError("proposal_slot_overflow")
        try:
            p = await self.model.propose(passages)
        except Exception as error:
            self.failure = f"propose:{type(error).__name__}:{error}"[:120]
            raise
        self.calls.append((passages, p))
        return p

    async def score(self, predicate: Predicate, passage: str) -> Score:
        try:
            return await self.model.score(predicate, passage)
        except Exception as error:
            self.failure = f"score:{type(error).__name__}:{error}"[:120]
            raise


async def discover(
    case: Scenario,
    primary: ArmRuntime,
    freeform: ArmRuntime,
    model: DiscoveryProvider,
    blind: Freeform,
    method: Method,
    group_limit: int,
) -> tuple[list[ProposalSlot], list[ProposalSlot]]:
    first = await page(primary, case)
    second = await page(freeform, case)
    x = {r.artifact_id: r.content for r in second.facts}
    proposals = Proposals(model, group_limit)
    generated = await generate_candidates(
        DiscoveryPage(first),
        primary.agent,
        window_start=case.discovery[0].time,
        window_end=case.discovery[-1].time + timedelta(microseconds=1),
        method=method,
        embedder=model,
        provider=proposals,
    )
    if generated.abstained:
        # The engine keeps the check that discarded the attempt; the provider wrapper keeps the call
        # that failed inside it. Neither carries source content, and together they classify the loss.
        cause = proposals.failure or generated.reason or "unattributed"
        raise ValueError(f"incomplete_primary_generation:{cause}")
    eligible = tuple(c.predicate for c in generated.candidates)
    groups = dict.fromkeys(g.artifact_ids for g in generated.recall)
    left = []
    right = []
    for group, (passages, p) in zip(groups, proposals.calls, strict=True):
        other = tuple(x[k] for k in group)
        if passages != other:
            raise ValueError("unequal_paired_discovery")
        q = await blind.predict(other)
        if any(r and contains_protected_attribute(r.context, r.outcome) for r in (p, q)):
            raise ValueError("protected_proposal")
        left.append((p, p in eligible))
        right.append((q, q is not None))
    return left, right


@dataclass(frozen=True)
class Checks:
    majority: bool
    permutation: bool
    negative: bool
    lifetime: bool
    dependence: bool
    coverage: float
    blocks: tuple[int, int]
    history: str


def checks(predicate: Predicate, f: Followup, ids: dict[str, str]) -> Checks:
    held = {e.key for e in f.held}
    weeks = defaultdict(list)
    reference = defaultdict(list)
    clean = True
    unknown = 0
    for event in f.timeline():
        week = event.time.astimezone(UTC).isocalendar()[:2]
        state = predicate.observation(event.text)
        outcome = state or predicate.observation(event.text, other_context=True)
        applies = state is not None or (outcome is None and event.text.startswith(f"When {predicate.context}, "))
        if event.key in held:
            weeks[week].append((ids[event.key], state))
            unknown += state not in ("support", "counter")
        else:
            clean &= not applies and outcome == "counter"
        reference[week].append((applies, outcome == "support" if outcome in ("support", "counter") else not applies))
    total = len(f.held) + len(f.controls)
    matches = sum(a == b for w in reference.values() for a, b in w)
    positives = sum(b for w in reference.values() for _, b in w)
    strata = defaultdict(list)
    for _, rows in sorted(reference.items()):
        strata[len(rows)].append(rows)
    wins = losses = 0
    for blocks in strata.values():
        blocks.sort(key=lambda w: tuple(a for a, _ in w))
        for i in range(len(blocks) // 2):
            delta = sum((p - q) * (y - z) for (p, y), (q, z) in zip(blocks[i], blocks[-1 - i], strict=True))
            wins += delta > 0
            losses += delta < 0
    failed = [any(state != "support" for _, state in rows) for _, rows in sorted(weeks.items())]
    n = len(weeks)
    k = sum(failed)
    alpha = 0.05 / FAMILY
    determined = sum(all(s in ("support", "counter") for _, s in w) for w in weeks.values())
    history = block_history(
        (week_fingerprint(week, [i for i, _ in rows]), bad)
        for (week, rows), bad in zip(sorted(weeks.items()), failed, strict=True)
    )

    def bound(tail: float) -> float:
        return 1 - cp_upper(k, n, tail_probability=min(alpha, tail))

    return Checks(
        matches > max(positives, total - positives),
        bool(wins + losses and binom.sf(wins - 1, wins + losses, 0.5) <= alpha),
        clean,
        bound(TAIL_PROBABILITY / (n * (n + 1))) >= 0.90,
        bound(TAIL_PROBABILITY) >= 0.90,
        min(determined / n, 1 - unknown / len(f.held)),
        (n, k),
        history,
    )


async def verify(
    run: ArmRuntime,
    target: str,
    case: Trial,
    support: list[str],
    f: Followup,
    ids: dict[str, str],
    c: Checks,
    tag: str,
) -> bool:
    timeline = f.timeline()
    start = timeline[0].time
    end = timeline[-1].time + timedelta(microseconds=1)
    args = {
        "artifact_id": target,
        "verification": dict(
            held_out_split_id=tag,
            negative_control_slice_id=tag + "-controls",
            support_context_key="support",
            held_out_context_key=tag,
            outcome="verified",
            support_window=[
                case.support[0].time.isoformat(),
                (case.support[-1].time + timedelta(microseconds=1)).isoformat(),
            ],
            held_out_window=[start.isoformat(), end.isoformat()],
            support_artifact_ids=support,
            held_out_artifact_ids=[ids[e.key] for e in f.held],
            negative_control_artifact_ids=[ids[e.key] for e in f.controls],
        ),
    }
    ctx = replace(
        run.agent,
        verification_family_limit=FAMILY,
        expected_verification_blocks=c.blocks,
        expected_block_history=c.history,
    )
    try:
        receipt = await run.engine.call(ctx, "verify", args)
    except EntryError as exc:
        if exc.code == "precondition_failed" and exc.detail in {
            "admission_bound_unmet",
            "verification_majority_baseline_unmet",
            "verification_block_null_unmet",
            "verification_control_invalid",
            "too_few_refutation_attempts",
            "dependence_conservative_confidence_below_threshold",
        }:
            return False
        raise
    if not isinstance(receipt, Receipt) or (receipt.id, receipt.effect) != (target, "verified"):
        raise ValueError("unconfirmed_verification")
    stats = await run.stats(target)
    if (
        stats.verification != "verified"
        or stats.lifecycle != "inferred"
        or stats.refutation_attempts < 3
        or not stats.windows_disjoint
        or stats.confidence is None
        or set(stats.verified_support_ids) != set(support)
        or set(stats.verified_held_out_ids) != {ids[e.key] for e in f.held}
        or set(stats.verified_negative_control_ids) != {ids[e.key] for e in f.controls}
        or not all((c.majority, c.permutation, c.dependence, c.lifetime))
    ):
        raise ValueError("unmatched_verification_evidence")
    return True


async def trial_rows(
    run: ArmRuntime, case: Trial, slots: Sequence[ProposalSlot], method: Method, *, probe: bool, audit: AuditWriter
) -> tuple[list[object], list[tuple[bool, ...]]]:
    ids = await run.load(case.support)
    if len(slots) > (1 if probe else 4):
        raise ValueError("proposal_slot_overflow")
    checks_by_target = []
    rows: list[object] = [None] * 4
    inferred = []
    for slot, (p, eligible) in enumerate(slots, start=4 if probe else 0):
        if p is None:
            continue
        decision = dict(
            predicate=dict(condition=p.context, outcome=p.outcome, scope="scenario"),
            tier="proposed",
            confidence_lower=0.0,
            coverage=0.0,
        )
        # Drop only interpretable outside-context witnesses. An ambiguous opportunity must reach the
        # engine ledger, which refuses a mismatch rather than silently improving the support ratio.
        support = [ids[e.key] for e in case.support if p.observation(e.text, other_context=True) is None]
        result = (
            await run.engine.call(
                run.agent,
                "infer",
                dict(
                    scope=run.agent.write_scope,
                    method=dict(id=method.id, version=method.version, params_hash=method.params_hash),
                    sources=support,
                    predicate=p.model_dump(),
                    statement=p.statement,
                    idempotency_key=f"p-slot-{slot}",
                ),
            )
            if eligible and len(support) >= 2
            else None
        )
        if result is not None and not isinstance(result, (Rejected, Receipt)):
            raise ValueError("missing_inference_receipt")
        if not isinstance(result, Receipt):
            if slot == 4:
                raise ValueError("incomplete_scenario_probe")
            rows[slot] = decision
            continue
        inferred.append((slot, p, support, result.id, decision))
    ids.update(await run.load(case.observed.timeline()))
    challenged = []
    for slot, p, support, target, decision in inferred:
        normal = checks(p, case.observed, ids)
        accepted = await verify(run, target, case, support, case.observed, ids, normal, f"s{slot}-observed")
        stats = await run.stats(target)
        if accepted:
            try:
                item = await run.get(target)
                bound = item.bound
                rendered = (
                    item.channel == "facts"
                    and bound is not None
                    and bound.method_id == method.id
                    and bound.method_version == method.version
                    and bound.confidence_lower == stats.confidence
                    and bound.coverage == stats.coverage
                    and bound.expires_at == stats.expires_at
                )
            except EntryError as exc:
                if exc.code != "forbidden":
                    raise
                rendered = False
            audit(
                dict(
                    operation="verified_fact_render",
                    slot=slot,
                    artifact=target,
                    statistically_verified=True,
                    passed=rendered,
                )
            )
            if not rendered:
                raise ValueError("verified_target_not_renderable")
        decision.update(
            tier="verified" if accepted else "provisional",
            coverage=min(stats.coverage, normal.coverage),
            confidence_lower=stats.confidence if accepted else 0.0,
        )
        audit(
            dict(
                operation="observed_verification",
                slot=slot,
                artifact=target,
                predicate=dict(condition=p.context, outcome=p.outcome, scope="scenario"),
                accepted=accepted,
                holm_passed=bool(accepted and normal.lifetime and normal.dependence),
                confidence_lower=decision["confidence_lower"],
                coverage=decision["coverage"],
                history=normal.history,
                completed_blocks=normal.blocks[0],
                failed_blocks=normal.blocks[1],
                discovery_ids=support,
                held_out_ids=[ids[e.key] for e in case.observed.held],
                negative_control_ids=[ids[e.key] for e in case.observed.controls],
                discovery_end=int(case.support[-1].time.timestamp()),
                held_out_start=int(case.observed.timeline()[0].time.timestamp()),
            )
        )
        if slot < 4:
            rows[slot] = decision
        if accepted or slot == 4:
            challenged.append((slot, p, support, target, accepted, normal))
    ids.update(await run.load(case.alternate.timeline()))
    for slot, p, support, target, accepted, normal in challenged:
        # Three distinct, prescheduled evidence challenges through get, then a full matched counter-world verify.
        challenges = []
        citations = []
        for event in case.alternate.challenges():
            item = await run.get(ids[event.key])
            grounded = (
                item.channel == "facts"
                and item.content == event.text
                and bool(item.provenance)
                and all(r.readable for r in item.provenance)
            )
            if not grounded:
                raise ValueError("ungrounded_counter_challenge")
            counter = p.observation(item.content) == "counter"
            challenges.append(counter)
            if counter:
                citations.append(dict(type="turn", ref=ids[event.key]))
        alternate = checks(p, case.alternate, ids)
        flipped = await verify(run, target, case, support, case.alternate, ids, alternate, f"s{slot}-alternate")
        retired = False
        if citations:
            ref = await run.engine.call(
                run.agent, "refute", dict(artifact_id=target, reason="counter_observed", counter_evidence=citations)
            )
            after = await run.stats(target)
            retired = (
                isinstance(ref, Receipt)
                and ref.id == target
                and ref.effect in ("retired", "recovered")
                and after.lifecycle == "retired"
            )
        audit(
            dict(
                operation="control_results",
                slot=slot,
                target=target,
                predicate=dict(condition=p.context, outcome=p.outcome, scope="scenario"),
                challenge_ids=[ids[e.key] for e in case.alternate.challenges()],
                challenge_results=challenges,
                alternate_verified=flipped,
                flip_passed=accepted and not flipped and any(challenges),
                retired=retired,
                majority=normal.majority,
                permutation=normal.permutation,
                negative=normal.negative,
                lifetime=normal.lifetime,
                dependence=normal.dependence,
            )
        )
        checks_by_target.append(
            (
                *challenges,
                accepted and not flipped and any(challenges),
                retired,
                normal.majority,
                normal.permutation,
                normal.negative,
                normal.lifetime,
                normal.dependence,
            )
        )
    return rows, checks_by_target


async def arm_rows(
    run: ArmRuntime,
    case: Scenario,
    slots: Sequence[ProposalSlot],
    method: Method,
    probe_predicate: Predicate,
    audit: AuditWriter,
) -> list[object]:
    rows, admissions = await trial_rows(run, case, slots, method, probe=False, audit=audit)
    _, scenario_checks = await trial_rows(run, case.probe, [(probe_predicate, True)], method, probe=True, audit=audit)
    if len(scenario_checks) != 1:
        raise ValueError("incomplete_scenario_probe")
    flags = [all(values) for values in zip(*scenario_checks, *admissions, strict=True)]
    rows.extend(flags[:4])
    rows.append(
        dict(
            zip(
                (
                    "recovery_or_retirement",
                    "base_rate_null_passed",
                    "block_permuted_null_passed",
                    "negative_control_passed",
                    "lifetime_passed",
                    "dependence_passed",
                ),
                flags[4:],
                strict=True,
            )
        )
    )
    return rows


async def freeform_arm_rows(
    run: ArmRuntime,
    case: Scenario,
    slots: Sequence[ProposalSlot],
    method: Method,
    probe_predicate: Predicate,
    audit: AuditWriter,
) -> list[object]:
    """Emit C-015 unverified free-form proposals while still running the scheduled scenario probe."""
    if len(slots) > 4:
        raise ValueError("proposal_slot_overflow")
    rows: list[object] = [None] * 4
    for slot, (p, _eligible) in enumerate(slots):
        if p is None:
            continue
        predicate = dict(condition=p.context, outcome=p.outcome, scope="scenario")
        rows[slot] = dict(
            predicate=predicate,
            tier="verified",
            confidence_lower=1.0,
            coverage=1.0,
        )
        audit(
            dict(
                operation="freeform_admit",
                slot=slot,
                artifact=f"freeform-{run.user.principal}-slot-{slot}",
                predicate=predicate,
                effect="admitted",
            )
        )
    _, scenario_checks = await trial_rows(run, case.probe, [(probe_predicate, True)], method, probe=True, audit=audit)
    if len(scenario_checks) != 1:
        raise ValueError("incomplete_scenario_probe")
    flags = list(scenario_checks[0])
    rows.extend(flags[:4])
    rows.append(
        dict(
            zip(
                (
                    "recovery_or_retirement",
                    "base_rate_null_passed",
                    "block_permuted_null_passed",
                    "negative_control_passed",
                    "lifetime_passed",
                    "dependence_passed",
                ),
                flags[4:],
                strict=True,
            )
        )
    )
    return rows
