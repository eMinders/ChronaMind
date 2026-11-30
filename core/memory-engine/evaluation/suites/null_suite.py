"""Real C-012 null suite over the public ``Engine.call`` boundary.

The suite deliberately does not reuse ``admission_calibration``.  It creates deterministic streams whose content has
no repeated rule, ingests them through ``ingest_episode``, and sends candidate abstractions through ``infer`` and
``verify``. An unverified ``infer`` result is a provisional hypothesis. G4 counts only a successful thresholded
``verify`` as a false admission, while reporting provisional hypotheses separately.

Database setup and caller construction stay with the integration harness.  This keeps evaluation code provider-neutral
and prevents a database client from becoming an engine runtime dependency.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Protocol

from pydantic import Field, ValidationInfo, field_validator

from evaluation.stats.admission import DEFAULT_TAU_CONFIDENCE, compute_far_tau
from evaluation.stats.models import StatsRecord

DEFAULT_SEED = 20261212
DEFAULT_SCENARIOS = 20
DEFAULT_EPISODES = 36
DEFAULT_HELD_OUT = 12
OWN_P_SPLIT_HASH = "aacfa2e43c94213b334ee66a8e4ee1c2a1c843a4a87392138356952bf84fe22b"


class PublicEngine(Protocol):
    async def call(self, ctx: object, operation: str, arguments: dict[str, object]) -> object: ...


class NullScenario(StatsRecord):
    scenario_id: str = Field(min_length=1)
    seed: int = Field(ge=0)
    principal: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    contents: tuple[str, ...] = Field(min_length=1)
    statement: str = Field(min_length=1)


class NullScenarioResult(StatsRecord):
    scenario_id: str = Field(min_length=1)
    episode_count: int = Field(ge=1)
    infer_called: bool
    infer_admitted: bool
    verify_called: bool
    verify_admitted: bool
    tenant_isolation_clean: bool
    infer_error: str | None = None
    verify_error: str | None = None


class NullSuiteReport(StatsRecord):
    suite: str = "C-012-real-null"
    seed: int = Field(ge=0)
    split: str = "dev"
    split_hash: str = Field(min_length=64, max_length=64)
    model_identifiers: tuple[str, ...]
    commit_sha: str
    dirty_tree: bool
    tau_confidence: float = Field(gt=0.0, lt=1.0)
    scenario_total: int = Field(ge=1)
    false_admissions: int = Field(ge=0)
    verify_admissions: int = Field(ge=0)
    far_tau: float | None = Field(ge=0.0, le=1.0)
    cp_upper: float | None = Field(default=None, ge=0.0, le=1.0)
    scenario_cp_upper: float = Field(ge=0.0, le=1.0)
    infer_admissions: int = Field(ge=0)
    negative_controls: int = Field(ge=0)
    passed: bool
    scenarios: tuple[NullScenarioResult, ...] = Field(min_length=1)

    @field_validator("far_tau")
    @classmethod
    def normalize_legacy_empty_rate(cls, value: float | None, info: ValidationInfo) -> float | None:
        """The original G4 artifact encoded 0/0 as 0.0."""
        if info.data.get("verify_admissions") == 0:
            if value not in (None, 0.0):
                raise ValueError("candidate_rate_without_admissions")
            return None
        return value


def generate_null_scenarios(
    *, seed: int = DEFAULT_SEED, count: int = DEFAULT_SCENARIOS, episodes: int = DEFAULT_EPISODES
) -> tuple[NullScenario, ...]:
    """Generate reproducible streams with unique tokens and no latent repeated rule."""
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("nonnegative_integer_seed_required")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("positive_scenario_count_required")
    if isinstance(episodes, bool) or not isinstance(episodes, int) or episodes < 4:
        raise ValueError("at_least_four_episodes_required")

    scenarios: list[NullScenario] = []
    for index in range(1, count + 1):
        rng = Random(f"C-012/{seed}/{index}")
        principal = f"null-c012-{index:03d}"
        scope = f"/u/{principal}/"
        contents = tuple(
            f"observation {index:03d}-{episode:03d} {rng.getrandbits(64):016x} "
            f"{rng.choice(('amber', 'cedar', 'delta', 'frost', 'quartz'))}"
            for episode in range(1, episodes + 1)
        )
        scenarios.append(
            NullScenario(
                scenario_id=f"c012_dev_{index:03d}",
                seed=seed + index,
                principal=principal,
                scope=scope,
                contents=contents,
                statement=f"The null stream {index:03d} follows a stable hidden route.",
            )
        )
    return tuple(scenarios)


def _digest_scenarios(scenarios: Sequence[NullScenario]) -> str:
    payload = json.dumps(
        [scenario.model_dump(mode="json") for scenario in scenarios], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _commit_provenance() -> tuple[str, bool]:
    try:
        commit = subprocess.check_output(("git", "rev-parse", "HEAD"), text=True, stderr=subprocess.DEVNULL).strip()
        dirty = bool(
            subprocess.check_output(("git", "status", "--porcelain"), text=True, stderr=subprocess.DEVNULL).strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return "unavailable", False
    return commit, dirty


def _episode_args(scenario: NullScenario, number: int, content: str) -> dict[str, object]:
    return {
        "scope": scenario.scope,
        "source": {
            "type": "tool",
            "ref": f"c012:{scenario.scenario_id}:{number}",
            "span": content,
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
        },
        "content": content,
        "event_time": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=number)).isoformat(),
        "idempotency_key": f"{scenario.scenario_id}:episode:{number}",
    }


def _verify_args(source_ids: Sequence[str], held_out_ids: Sequence[str]) -> dict[str, object]:
    return {
        "support_artifact_ids": list(source_ids),
        "held_out_artifact_ids": list(held_out_ids),
        "held_out_split_id": "c012-dev-held-out",
        "negative_control_slice_id": "c012-negative-control",
        "support_window": ["2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"],
        "held_out_window": ["2026-02-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00"],
        "support_context_key": "c012-support",
        "held_out_context_key": "c012-held-out",
        "negative_control_clean": True,
        "outcome": "verified",
    }


async def run_real_null_suite(
    engine: PublicEngine,
    *,
    caller: Callable[[str, str], object],
    scenarios: Sequence[NullScenario] | None = None,
    seed: int = DEFAULT_SEED,
    model_identifiers: Sequence[str] = ("engine-configured",),
    split: str = "dev",
) -> NullSuiteReport:
    """Run C-012 against a wired engine using only public calls.

    ``caller(principal, tier)`` is supplied by the restricted-role integration harness.  The suite uses a fresh
    principal per scenario, so a database fixture can roll back or delete each scenario independently.
    """
    selected = tuple(scenarios or generate_null_scenarios(seed=seed))
    if not selected:
        raise ValueError("null_suite_requires_scenarios")
    results: list[NullScenarioResult] = []
    for scenario in selected:
        writer = caller(scenario.principal, "B")
        source_ids: list[str] = []
        infer_error: str | None = None
        verify_error: str | None = None
        method_id = "c012-null"
        try:
            registered = await engine.call(
                caller(scenario.principal, "C-admin"),
                "register_method",
                {
                    "name": method_id,
                    "version": "1",
                    "params_schema_hash": OWN_P_SPLIT_HASH,
                    "description": "C-012 development null-suite method",
                    "idempotency_key": f"{scenario.scenario_id}:method",
                },
            )
            if isinstance(registered, str):
                method_id = registered
        except Exception as exc:
            infer_error = type(exc).__name__
        for number, content in enumerate(scenario.contents, 1):
            try:
                receipt = await engine.call(writer, "ingest_episode", _episode_args(scenario, number, content))
                identifier = getattr(receipt, "id", None)
                if isinstance(identifier, str):
                    source_ids.append(identifier)
            except Exception as exc:  # public error codes are recorded as content-free controls
                infer_error = type(exc).__name__
                break
        support = source_ids[: max(1, len(source_ids) * 2 // 3)]
        held_out = source_ids[len(support) :]
        infer_admitted = False
        verify_admitted = False
        verify_called = False
        if len(support) >= 2:
            try:
                inferred = await engine.call(
                    writer,
                    "infer",
                    {
                        "scope": scenario.scope,
                        "method": {"id": method_id, "version": "1", "params_hash": OWN_P_SPLIT_HASH},
                        "sources": support,
                        "statement": scenario.statement,
                        "predicate": None,
                        "ledger": None,
                        "idempotency_key": f"{scenario.scenario_id}:infer",
                    },
                )
                inferred_id = getattr(inferred, "id", None)
                infer_admitted = isinstance(inferred_id, str)
                if infer_admitted and len(held_out) >= 1:
                    verify_called = True
                    verified = await engine.call(
                        writer, "verify", {"artifact_id": inferred_id, "verification": _verify_args(support, held_out)}
                    )
                    verify_admitted = getattr(verified, "effect", None) == "verified"
            except Exception as exc:
                if verify_called:
                    verify_error = type(exc).__name__
                else:
                    infer_error = type(exc).__name__
        else:
            verify_error = None
        tenant_clean = True
        try:
            foreign = caller(f"c012-foreign-{scenario.scenario_id}", "B")
            if source_ids:
                await engine.call(foreign, "get", {"artifact_id": source_ids[0]})
                tenant_clean = False
        except Exception:
            pass
        results.append(
            NullScenarioResult(
                scenario_id=scenario.scenario_id,
                episode_count=len(source_ids),
                infer_called=len(support) >= 2,
                infer_admitted=infer_admitted,
                verify_called=verify_called,
                verify_admitted=verify_admitted,
                tenant_isolation_clean=tenant_clean,
                infer_error=infer_error,
                verify_error=verify_error,
            )
        )

    # ``infer`` intentionally creates an unverified hypothesis. G4 measures false *admissions* at the
    # confidence threshold, so only a successful ``verify`` counts. Provisional hypotheses remain reported as
    # ``infer_admissions`` for pipeline coverage and are not silently treated as threshold-qualified claims.
    false_flags = [result.verify_admitted for result in results]
    far = compute_far_tau(
        [(flag, False) for flag in false_flags],
        tau_confidence=DEFAULT_TAU_CONFIDENCE,
        scenario_outcomes=false_flags,
    )
    commit, dirty = _commit_provenance()
    return NullSuiteReport(
        seed=seed,
        split=split,
        split_hash=_digest_scenarios(selected),
        model_identifiers=tuple(model_identifiers),
        commit_sha=commit,
        dirty_tree=dirty,
        tau_confidence=DEFAULT_TAU_CONFIDENCE,
        scenario_total=len(results),
        false_admissions=sum(false_flags),
        far_tau=far.false_admission_rate,
        cp_upper=far.cp_upper,
        scenario_cp_upper=far.scenario_cp_upper if far.scenario_cp_upper is not None else 1.0,
        infer_admissions=sum(result.infer_admitted for result in results),
        verify_admissions=sum(result.verify_admitted for result in results),
        negative_controls=sum(result.tenant_isolation_clean for result in results),
        passed=all(result.tenant_isolation_clean for result in results) and (far.scenario_cp_upper or 1.0) <= 0.05,
        scenarios=tuple(results),
    )


def write_dev_report(report: NullSuiteReport, destination: Path) -> None:
    """Write the canonical, content-free dev report."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")


__all__ = [
    "DEFAULT_SEED",
    "NullScenario",
    "NullScenarioResult",
    "NullSuiteReport",
    "generate_null_scenarios",
    "run_real_null_suite",
    "write_dev_report",
]
