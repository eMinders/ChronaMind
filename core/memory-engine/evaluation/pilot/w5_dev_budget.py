"""Single flat tariff projection from reconciled physical-attempt receipts, including failures."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveFloat

from evaluation.pilot.w5_paired import arms_for


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Name = Annotated[str, Field(min_length=1)]
Money = Annotated[float, Field(ge=0)]


class Tariff(Record):
    revision: Name
    provider_model_revision: Name
    input_usd_per_million: Money
    output_usd_per_million: Money
    max_extra_usd_per_attempt: Money
    retention_policy: Name
    rate_limit_per_minute: PositiveFloat


class Attempt(Record):
    receipt: Name
    operation: Name
    latency_seconds: PositiveFloat
    outcome: Literal["complete", "failed"]
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    extra_usd: Money


class Unit(Record):
    cluster: Name
    noise: str
    arm: Name
    attempts: list[Attempt]  # Empty represents a fully accounted local trace.


U_ARMS = arms_for("U")
NOISE = ("consistent", "violation", "change")


def budget(
    units: list[Unit], scenarios: list[str], users: list[str], n_p: int, n_u: int, tariff: Tariff, seconds: float
) -> dict:
    """Extrapolate complete suite-specific grids at observed campaign wall-clock throughput."""
    p_grid = {(c, "scenario", a) for c in scenarios for a in arms_for("P")}
    u_grid = {(c, noise, a) for c in users for noise in NOISE for a in U_ARMS}
    keys = {(u.cluster, u.noise, u.arm) for u in units}
    if len(keys) != len(units) or keys != p_grid | u_grid:
        raise ValueError("incomplete_or_duplicate_meter_grid")
    receipts = set()
    totals = {}
    breaches = 0
    operation_counts: dict[str, int] = {}
    latency = []
    for unit in units:
        suite = "P" if unit.noise == "scenario" else "U"
        row = totals.setdefault(suite, dict(attempts=0, failed=0, input_tokens=0, output_tokens=0, extra_usd=0.0))
        breaches += len(unit.attempts) > (32 if suite == "P" else 96)
        for a in unit.attempts:
            if a.receipt in receipts:
                raise ValueError("duplicate_receipt")
            receipts.add(a.receipt)
            operation_counts[a.operation] = operation_counts.get(a.operation, 0) + 1
            latency.append(a.latency_seconds)
            breaches += (
                a.input_tokens > 4096 or a.output_tokens > 512 or a.extra_usd > tariff.max_extra_usd_per_attempt
            )
            row["attempts"] += 1
            row["failed"] += a.outcome == "failed"
            row["input_tokens"] += a.input_tokens
            row["output_tokens"] += a.output_tokens
            row["extra_usd"] += a.extra_usd
    if not receipts:
        raise ValueError("no_metered_attempts")
    projected = {k: totals["P"][k] * n_p / len(scenarios) + totals["U"][k] * n_u / len(users) for k in totals["P"]}

    def charge(ins: float, outs: float, extra: float) -> float:
        return (ins * tariff.input_usd_per_million + outs * tariff.output_usd_per_million) / 1e6 + extra

    projected["usd"] = charge(projected["input_tokens"], projected["output_tokens"], projected["extra_usd"])
    rate = len(receipts) * 60 / seconds
    projected["hours_at_capped_observed_throughput"] = (
        projected["attempts"] / min(rate, tariff.rate_limit_per_minute) / 60
    )
    ceiling = n_p * 2 * 32 + n_u * len(NOISE) * len(U_ARMS) * 96
    return dict(
        observed_by_suite=totals,
        observed_attempts_by_operation=operation_counts,
        observed_mean_attempt_seconds=sum(latency) / len(latency),
        observed_max_attempt_seconds=max(latency),
        measured_attempts_per_minute=rate,
        projected=projected,
        cap_violations=breaches,
        proposed_max_attempts=ceiling,
        proposed_max_usd=charge(ceiling * 4096, ceiling * 512, ceiling * tariff.max_extra_usd_per_attempt),
        tariff=tariff.model_dump(),
    )
