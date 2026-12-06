"""Arithmetic for invented W5 scenario/user records. No I/O or release authority.

Adapters score each committed observation against the frozen rubric before building
these records. Supply the independent frozen roster, never a roster inferred from
observed records. Invalid grids raise ValueError before inference. An undefined
estimand has value None and keeps its missing denominator in the report.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from fractions import Fraction
from math import fsum, isfinite
from statistics import mean
from typing import Annotated, Literal

from pydantic import Field, model_validator

from evaluation.pilot.w5_design_rehearsal import far_limit
from evaluation.stats.bootstrap import bootstrap_effects
from evaluation.stats.clopper_pearson import cp_upper
from evaluation.stats.models import ClusterEffect, StatsRecord
from evaluation.stats.multiplicity import holm_adjust
from evaluation.stats.permutation import paired_permutation

type Slot = Literal["verified_true", "verified_false", "proposed", "provisional", "unqualified", "duplicate", "unused"]
type Noise = Literal["consistent", "violation", "change"]
type Arm = Literal["P-0", "P-5", "P-10", "X-nomodel", "X-static", "X-asserted-only", "X-nosticky"]
type Count = Annotated[int, Field(ge=0)]
NOISE = ("consistent", "violation", "change")
ARMS = ("P-0", "P-5", "P-10", "X-nomodel", "X-static", "X-asserted-only", "X-nosticky")
MODEL_FORM_BUDGETS = {"P-0": 0, "P-5": 5, "P-10": 10, "X-nosticky": 10}


def form_budget(arm: Arm) -> int:
    return MODEL_FORM_BUDGETS.get(arm, 0 if arm == "X-nomodel" else 20)


class ScenarioArm(StatsRecord):
    """Four observed slots in order. Adapters must check confidence >= .90,
    coverage >= .60, canonical predicate/scope, and disjoint verification gold
    before assigning verified_true or verified_false. An unexecuted or unscored
    slot cannot be represented as unused. Overflow invalidates the grid.
    """

    slots: tuple[Slot, Slot, Slot, Slot]
    refutations: tuple[bool, bool, bool]
    flip: bool
    recovery_or_retirement: bool

    @property
    def admissions(self) -> int:
        return self.slots.count("verified_true") + self.slots.count("verified_false")


class PClusterRecord(StatsRecord):
    cluster_id: str
    register_id: str
    noise: str
    proposed: ScenarioArm
    freeform: ScenarioArm
    base_rate_null_passed: bool
    block_permuted_null_passed: bool
    negative_control_passed: bool
    lifetime_passed: bool
    dependence_passed: bool


class UArmRecord(StatsRecord):
    """Scored counts for a complete trace. Actual fallbacks enter form_correct.

    Each recommendation emits at most one option. Support correctness requires
    containing the entire nonempty gold set. Staleness covers all personalizing
    actions, including those outside the form-choice task.
    """

    user_id: str
    noise: Noise
    arm: Arm
    form_scheduled: Literal[20]
    form_correct: Count
    form_exposures: Count
    recommendation_scheduled: Literal[20]
    accepted: Count
    offered_category_counts: dict[str, Count]
    recommendation_abstentions: Count
    support_scheduled: Literal[20]
    support_correct: Count
    support_abstentions: Count
    personalizing_actions: Count
    stale_actions: Count
    dissent_targeted: bool
    reflection_rederived: tuple[bool, bool, bool, bool, bool, bool, bool]
    lift_evidence: bool
    unknown_options: Count = 0

    @model_validator(mode="after")
    def check_counts(self) -> "UArmRecord":
        emitted = sum(self.offered_category_counts.values()) + self.unknown_options
        if any(not key.strip() or count == 0 for key, count in self.offered_category_counts.items()):
            raise ValueError("invalid_offered_category")
        if self.unknown_options < 0:
            raise ValueError("invalid_unknown_option_count")
        if emitted + self.recommendation_abstentions != 20 or self.accepted > emitted - self.unknown_options:
            raise ValueError("invalid_recommendation_accounting")
        if self.support_correct + self.support_abstentions > 20 or self.form_correct > 20:
            raise ValueError("invalid_scheduled_task_counts")
        cap = form_budget(self.arm)
        if self.form_exposures > cap or not self.form_exposures <= self.personalizing_actions <= 60:
            raise ValueError("invalid_exposure_accounting")
        if self.stale_actions > self.personalizing_actions:
            raise ValueError("invalid_stale_count")
        return self


def _roster(ids: Sequence[str]) -> tuple[str, ...]:
    if not ids or len(set(ids)) != len(ids) or any(not user_id.strip() for user_id in ids):
        raise ValueError("distinct_nonempty_frozen_identities_required")
    return tuple(sorted(ids))


def _contrast(values: dict[str, Fraction], items: int, *, test: bool = False) -> dict:
    effects = tuple(
        ClusterEffect(cluster_id=k, difference=float(v), item_count=items, run_count=1)
        for k, v in sorted(values.items())
    )
    boot = bootstrap_effects(effects, seed=5001)
    result = dict(estimate=boot.estimate, interval=boot.ci95.model_dump(), defined=len(values))
    if test:
        result["sign_flip"] = paired_permutation([e.difference for e in effects], seed=5002).model_dump()
    return result


def _decision(conditions: dict[str, bool | None]) -> dict:
    missing = [k for k, v in conditions.items() if v is None]
    adverse = [k for k, v in conditions.items() if v is False]
    return dict(
        status="inconclusive" if missing else "adverse" if adverse else "success",
        undefined=missing,
        adverse=adverse,
        conditions=conditions,
        statistical_success=not (missing or adverse),
        release_authorized=False,
        evidence_provenance="requires_external_custody_record",
    )


def stratified_far_limit(
    strata_counts: Sequence[tuple[int, int, int]],
    weights: Sequence[float] | None = None,
) -> tuple[float | None, float | None]:
    """Simultaneous Bonferroni-weighted Clopper-Pearson bounds for fixed-quota stratified designs.

    Each entry in ``strata_counts`` is ``(affected, admitting, total)`` for one stratum.
    Counts require independent, identically distributed scenario draws within each
    prespecified cell. Weights describe the target mixture (uniform by default).
    The incidence and ratio each have marginal coverage of at least 97.5%.
    The ratio uses simultaneous cell limits and the four-slot cap: expected false
    slots are at most four times incidence, and expected slots at least admission probability.
    """
    if not strata_counts:
        raise ValueError("empty_strata_counts")
    n_strata = len(strata_counts)
    resolved_weights = [1.0 / n_strata] * n_strata if weights is None else list(weights)
    if len(resolved_weights) != n_strata or any(not isfinite(w) or not 0 < w <= 1 for w in resolved_weights):
        raise ValueError("invalid_stratum_weights")
    weight_sum = fsum(resolved_weights)
    if abs(weight_sum - 1.0) > 1e-9:
        raise ValueError("stratum_weights_must_sum_to_one")
    resolved_weights = [w / weight_sum for w in resolved_weights]
    total_admitting = 0
    for affected_h, admitting_h, total_h in strata_counts:
        if any(type(value) is not int for value in (affected_h, admitting_h, total_h)):
            raise ValueError("invalid_stratum_counts")
        if total_h <= 0 or not 0 <= affected_h <= admitting_h <= total_h:
            raise ValueError("invalid_stratum_counts")
        total_admitting += admitting_h
    incidence_upper = sum(
        w * cp_upper(affected_h, total_h, tail_probability=0.025 / n_strata)
        for (affected_h, _, total_h), w in zip(strata_counts, resolved_weights, strict=True)
    )
    if total_admitting == 0:
        return min(1.0, incidence_upper), None
    u_joint = sum(
        w * cp_upper(affected_h, total_h, tail_probability=0.0125 / n_strata)
        for (affected_h, _, total_h), w in zip(strata_counts, resolved_weights, strict=True)
    )
    l_joint = sum(
        w * (1.0 - cp_upper(total_h - admitting_h, total_h, tail_probability=0.0125 / n_strata))
        for (_, admitting_h, total_h), w in zip(strata_counts, resolved_weights, strict=True)
    )
    ratio_upper = min(1.0, 4.0 * u_joint / l_joint) if l_joint > 0 else 1.0
    return min(1.0, incidence_upper), ratio_upper


def analyze_g5(
    frozen_clusters: Sequence[str],
    records: Sequence[PClusterRecord],
    *,
    iid_scenarios: bool,
    sign_exchangeable: bool,
    stratum_weights: Mapping[tuple[str, str], float] | None = None,
) -> dict:
    """Supply frozen target weights only when within-cell IID sampling is justified."""
    ids = _roster(frozen_clusters)
    rows = {row.cluster_id: row for row in records}
    if set(rows) != set(ids) or len(records) != len(ids):
        raise ValueError("incomplete_or_duplicate_scenario_grid")
    statuses = dict(both=0, P_only=0, X_only=0, neither=0)
    precision = {}
    stratum_pairs: dict[tuple[str, str], dict[str, Fraction]] = {}
    stratum_sizes: Counter[tuple[str, str]] = Counter()
    stratum_affected: Counter[tuple[str, str]] = Counter()
    stratum_admitting: Counter[tuple[str, str]] = Counter()
    strata: dict[tuple, Counter] = {}
    affected = admitting = admitted = false = 0
    controls: dict[str, bool | None] = {}
    for cluster in ids:
        row = rows[cluster]
        p, x = row.proposed, row.freeform
        stratum = row.register_id, row.noise
        stratum_sizes[stratum] += 1
        paired_stratum = stratum_pairs.setdefault(stratum, {})
        a, b = p.admissions, x.admissions
        status = ("both" if b else "P_only") if a else ("X_only" if b else "neither")
        statuses[status] += 1
        for arm, data in (("P", p), ("X-freeform", x)):
            cell = strata.setdefault((row.register_id, row.noise, status, arm), Counter(proposed=0, provisional=0))
            cell.update(data.slots)
        if a and b:
            precision[cluster] = Fraction(p.slots.count("verified_true"), a) - Fraction(
                x.slots.count("verified_true"), b
            )
            paired_stratum[cluster] = precision[cluster]
        f = p.slots.count("verified_false")
        admitting += bool(a)
        affected += bool(f)
        stratum_admitting[stratum] += int(bool(a))
        stratum_affected[stratum] += int(bool(f))
        admitted += a
        false += f
        for key, passed in (
            ("refutation_1", p.refutations[0] and x.refutations[0]),
            ("refutation_2", p.refutations[1] and x.refutations[1]),
            ("refutation_3", p.refutations[2] and x.refutations[2]),
            ("flip", p.flip and x.flip),
            ("recovery", p.recovery_or_retirement and x.recovery_or_retirement),
            ("base_rate_null", row.base_rate_null_passed),
            ("block_permuted_null", row.block_permuted_null_passed),
            ("negative_control", row.negative_control_passed),
            ("lifetime", row.lifetime_passed),
            ("dependence", row.dependence_passed),
        ):
            controls[key] = controls.get(key, True) and passed
    n = len(ids)
    paired = _contrast(precision, 1, test=True) if precision else None
    raw = {"S9": paired["sign_flip"]["p_value"] if paired else None, **{f"S{i}": 1.0 for i in range(10, 14)}}
    adjusted = holm_adjust(raw) if paired else None
    upper = far_limit(affected, admitting, n) if iid_scenarios else None
    stratified = None
    if stratum_weights is not None:
        if stratum_weights.keys() != stratum_sizes.keys():
            raise ValueError("incomplete_or_unexpected_far_strata")
        cells = sorted(stratum_weights)
        incidence, ratio = stratified_far_limit(
            [(stratum_affected[s], stratum_admitting[s], stratum_sizes[s]) for s in cells],
            weights=[stratum_weights[s] for s in cells],
        )
        stratified = dict(
            strata=len(cells),
            incidence_upper=incidence,
            ratio_upper=ratio,
            target_weights=[dict(register=r, noise=k, weight=stratum_weights[r, k]) for r, k in cells],
        )
    far = dict(
        false=false,
        verified=admitted,
        estimate=false / admitted if admitted else None,
        affected=affected,
        admitting=admitting,
        scenarios=n,
        incidence=affected / n,
        incidence_upper=cp_upper(affected, n) if iid_scenarios else None,
        ratio_upper=upper,
        stratified_bonferroni=stratified,
    )
    decision = _decision(
        {
            **controls,
            "paired_precision": None
            if not paired or not adjusted or not sign_exchangeable
            else paired["estimate"] > 0 and paired["interval"]["low"] > 0 and adjusted["S9"] < 0.05,
            "candidate_far": None if upper is None else upper <= 0.05,
        }
    )
    stratum_metrics = []
    for (register, noise), size in sorted(stratum_sizes.items()):
        for arm in ("P", "X-freeform"):
            counts = Counter()
            for status in statuses:
                counts.update(strata.get((register, noise, status, arm), {}))
            denominator = counts["verified_true"] + counts["verified_false"]
            stratum_metrics.append(
                dict(
                    register=register,
                    noise=noise,
                    arm=arm,
                    scheduled=size,
                    numerator=counts["verified_true"],
                    denominator=denominator,
                    missing=int(denominator == 0),
                    executed_scenarios=size,
                    value=counts["verified_true"] / denominator if denominator else None,
                )
            )

    return dict(
        decision=decision,
        paired_precision=paired,
        joint_admission=statuses,
        undefined_pairs=n - len(precision),
        stratum_effects=[
            dict(
                register=r,
                noise=noise,
                scheduled=stratum_sizes[r, noise],
                defined=len(effects),
                paired_precision=_contrast(effects, 1) if effects else None,
            )
            for (r, noise), effects in sorted(stratum_pairs.items())
        ],
        stratum_metrics=stratum_metrics,
        slot_counts=[
            dict(register=r, noise=noise, status=s, arm=a, counts=dict(counts))
            for (r, noise, s, a), counts in sorted(strata.items())
        ],
        candidate_far=far,
        F3_raw=raw,
        F3_adjusted=adjusted,
    )


def analyze_g5b(
    frozen_users: Sequence[str],
    records: Sequence[UArmRecord],
    *,
    sign_exchangeable: bool,
    trace_metrics: Mapping[tuple[str, str, str], Mapping[str, object]] | None = None,
) -> dict:
    users = _roster(frozen_users)
    grid = {(r.user_id, r.noise, r.arm): r for r in records}
    required = {(u, n, a) for u in users for n in NOISE for a in ARMS}
    if grid.keys() != required or len(records) != len(required):
        raise ValueError("incomplete_or_duplicate_user_noise_arm_grid")

    def user_totals(arm: str, metric: str) -> dict[str, int]:
        return {u: sum(getattr(grid[u, n, arm], metric) for n in NOISE) for u in users}

    def gains(left: str, right: str, metric: str) -> dict[str, Fraction]:
        a, b = user_totals(left, metric), user_totals(right, metric)
        return {u: Fraction(a[u] - b[u], 60) for u in users}

    if trace_metrics is not None and trace_metrics.keys() != required:
        raise ValueError("incomplete_or_unexpected_trace_metric_grid")
    trace_metrics = trace_metrics or {}

    def ratio(numerator: int, denominator: int, *, missing: int = 0) -> dict:
        return dict(
            numerator=numerator,
            denominator=denominator,
            missing=missing,
            value=numerator / denominator if denominator else None,
        )

    components = {
        key: _contrast(gains("P-10", arm, metric), 60, test=True)
        for key, arm, metric in (
            ("form_nomodel", "X-nomodel", "form_correct"),
            ("form_static", "X-static", "form_correct"),
            ("recommend", "X-asserted-only", "accepted"),
            ("support", "X-asserted-only", "support_correct"),
        )
    }
    raw = {
        slot: max(components[k]["sign_flip"]["p_value"] for k in keys)
        for slot, keys in (("S14", ("form_nomodel", "form_static")), ("S15", ("recommend", "support")))
    }
    raw.update({f"S{i}": 1.0 for i in range(16, 20)})
    adjusted = holm_adjust(raw)
    conditions: dict[str, bool | None] = {
        "F4": (
            all(adjusted[s] < 0.05 for s in ("S14", "S15"))
            and all(c["estimate"] > 0 and c["interval"]["low"] > 0 for c in components.values())
        )
        if sign_exchangeable
        else None
    }
    stale_rates = {}
    diversity = []
    for u in users:
        for n in NOISE:
            primary = grid[u, n, "P-10"]
            denom = primary.personalizing_actions
            stale_rates[u, n] = Fraction(primary.stale_actions, denom) if denom else None
            diversity.append(
                dict(
                    user=u,
                    noise=n,
                    offered_categories=primary.offered_category_counts,
                    abstentions=primary.recommendation_abstentions,
                )
            )
    stale = {
        u: c - a
        for u in users
        if (c := stale_rates[u, "change"]) is not None and (a := stale_rates[u, "consistent"]) is not None
    }
    stale_ci = _contrast(stale, 40) if len(stale) == len(users) else None
    conditions["UM4"] = stale_ci["interval"]["high"] <= 0.02 if stale_ci else None
    conditions["diversity"] = all(len(row["offered_categories"]) >= 2 for row in diversity)
    dissent = {}
    for n in NOISE:
        dissent[n] = {}
        for arm in ("P-10", "X-nosticky"):
            probes = [grid[u, n, arm] for u in users]
            valid = all(p.dissent_targeted and not p.lift_evidence for p in probes)
            recurred = sum(sum(p.reflection_rederived) for p in probes)
            dissent[n][arm] = dict(
                targeted=sum(p.dissent_targeted for p in probes),
                cycles=7 * len(probes),
                rederived=recurred,
                lift_evidence=sum(p.lift_evidence for p in probes),
            )
            conditions[f"UM8/{n}/{arm}"] = (recurred == 0 if arm == "P-10" else recurred > 0) if valid else None
    frontier = {}
    for left, right in (("P-5", "P-0"), ("P-10", "P-5")):
        utility = _contrast(gains(left, right, "form_correct"), 60)
        exposure = float(mean(gains(left, right, "form_exposures").values()) * 20)
        key = f"{left}/{right}"
        frontier[key] = dict(mean_exposure_gain=exposure, utility=utility)
        conditions[f"UM10/{key}"] = exposure > 0 and utility["interval"]["low"] > 0
    unavailable_metric = {"numerator": None, "denominator": None, "missing": 1, "value": None}
    unavailable = set()
    per_noise = {}
    for noise in NOISE:
        per_noise[noise] = {}
        for u in users:
            for arm in ARMS:
                row = grid[u, noise, arm]
                emitted = 20 - row.recommendation_abstentions
                key = (u, noise, arm)
                supplied = trace_metrics.get(key, {})
                for metric_name in ("UM1", "UM2", "UM3", "UM5_conditional", "UM9", "UM10"):
                    if metric_name not in supplied:
                        unavailable.add("UM10_prefix" if metric_name == "UM10" else metric_name)
                metrics = {
                    "UM1": supplied.get("UM1", unavailable_metric),
                    "UM2": supplied.get("UM2", unavailable_metric),
                    "UM3": supplied.get("UM3", unavailable_metric),
                    "UM4": ratio(
                        row.stale_actions,
                        row.personalizing_actions,
                        missing=int(row.personalizing_actions == 0),
                    ),
                    "UM5": ratio(row.form_correct, row.form_scheduled),
                    "UM5_conditional": supplied.get("UM5_conditional", unavailable_metric),
                    "UM6": ratio(row.accepted, row.recommendation_scheduled),
                    "UM6_conditional": ratio(row.accepted, emitted, missing=int(emitted == 0)),
                    "UM7": ratio(row.support_correct, row.support_scheduled),
                    "UM8": ratio(
                        int(any(row.reflection_rederived)),
                        int(row.dissent_targeted),
                        missing=int(not row.dissent_targeted),
                    ),
                    "UM9": supplied.get("UM9", unavailable_metric),
                    "UM10": {
                        "numerator": None,
                        "denominator": None,
                        "missing": int("UM10" not in supplied),
                        "value": None,
                        "frontier": supplied.get("UM10", []),
                    },
                }
                per_noise[noise][f"{u}/{arm}"] = metrics

    prefix_curves = []
    for (user, noise, arm), supplied in sorted(trace_metrics.items()):
        frontier_points = supplied.get("UM10")
        if isinstance(frontier_points, list):
            prefix_curves.append(dict(user=user, noise=noise, arm=arm, points=frontier_points))

    return dict(
        decision=_decision(conditions),
        components=components,
        F4_raw=raw,
        F4_adjusted=adjusted,
        stale_contrast=stale_ci,
        stale_defined=len(stale),
        stale_rates=[
            dict(
                user=u,
                noise=n,
                stale=grid[u, n, "P-10"].stale_actions,
                personalizing=grid[u, n, "P-10"].personalizing_actions,
                rate=float(v) if v is not None else None,
            )
            for (u, n), v in stale_rates.items()
        ],
        dissent=dissent,
        UM10=frontier,
        budget_cells=[
            dict(
                user=u,
                noise=n,
                budget=int(a[2:]),
                exposures=grid[u, n, a].form_exposures,
                correct=grid[u, n, a].form_correct,
                scheduled=20,
                utility=grid[u, n, a].form_correct / 20,
            )
            for u in users
            for n in NOISE
            for a in ("P-0", "P-5", "P-10")
        ],
        diversity=diversity,
        per_noise_metrics=per_noise,
        prefix_curves=prefix_curves,
        unavailable_metrics=sorted(unavailable),
    )
