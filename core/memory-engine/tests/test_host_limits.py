"""Unit tests for host transport rate limits, concurrency isolation, and settings validation (``#251``)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import structlog

from custom_memory_engine.api.entry import EntryError
from custom_memory_engine.engine.export import MAX_EXPORT_SELECTORS, ExportError, parse_selector, parse_selectors
from custom_memory_engine.host.limits import ConcurrencyLimiter, RateLimiter, ResourceLimitError
from custom_memory_engine.host.service import (
    MAX_READ_SELECTORS,
    HostService,
    HostSettings,
    settings_from_environment,
)
from custom_memory_engine.profile import conversational
from custom_memory_engine.scope.access import Selector

BASE_ENV = {
    "CME_DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/db",
    "CME_RUNTIME_ROLE": "cme_rt",
    # process-wide and required in non-dev mode (V2-D141, T-10, V2-D122)
    "CME_PROVENANCE_KEY": "p" * 32,
    "CME_DELETION_RECEIPT_KEY": "k" * 32,
}


class FakeClock:
    def __init__(self, initial: float = 100.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_rate_limiter_disabled_at_zero_rps() -> None:
    limiter = RateLimiter(rps=0.0, burst=1)
    assert limiter.enabled is False
    for _ in range(100):
        limiter.check("alice")


def test_rate_limiter_token_bucket_refills_and_isolates_principals() -> None:
    clock = FakeClock()
    limiter = RateLimiter(rps=2.0, burst=3, clock=clock)
    assert limiter.enabled is True

    # Burst of 3 succeeds for alice.
    for _ in range(3):
        limiter.check("alice")

    # 4th call fails with static 429 ResourceLimitError.
    with pytest.raises(ResourceLimitError) as refused:
        limiter.check("alice")
    assert (refused.value.code, refused.value.detail) == ("resource_limit", "rate_limit_exceeded")

    # Bob's bucket is completely independent.
    limiter.check("bob")

    # Advance 0.6s -> 1.2 tokens refilled -> 1 call succeeds, next fails.
    clock.advance(0.6)
    limiter.check("alice")
    with pytest.raises(ResourceLimitError):
        limiter.check("alice")


def test_idle_principals_buckets_are_swept_and_an_active_ones_limit_survives_the_sweep() -> None:
    """Every end user is a principal behind a delegating token: the map must not grow with every user ever seen."""
    clock = FakeClock()
    limiter = RateLimiter(rps=1.0, burst=2, clock=clock)
    for _ in range(2):
        limiter.check("busy")  # "busy" has exhausted its bucket
    for index in range(RateLimiter.SWEEP_FLOOR - 1):  # with "busy", the map reaches the floor
        limiter.check(f"user-{index}")
    clock.advance(1.5)  # every one-call bucket has refilled to the burst; "busy" has 1.5 tokens, not 2
    limiter.check("newcomer")  # the map is at the floor: this insert sweeps it

    assert set(limiter._buckets) == {"busy", "newcomer"}  # pyright: ignore[reportPrivateUsage]
    # the sweep changed no decision: "busy" keeps its partial bucket and is refused on its second call
    limiter.check("busy")
    with pytest.raises(ResourceLimitError):
        limiter.check("busy")
    # a swept principal starts again from a full bucket, exactly as it would have after refilling
    limiter.check("user-0")
    limiter.check("user-0")


@pytest.mark.parametrize(
    ("rps", "burst", "expected"),
    [
        (-1.0, 5, "rate_limit_rps_invalid"),
        (float("nan"), 5, "rate_limit_rps_invalid"),
        (float("inf"), 5, "rate_limit_rps_invalid"),
        (True, 5, "rate_limit_rps_invalid"),
        (1.0, 0, "rate_limit_burst_invalid"),
        (1.0, True, "rate_limit_burst_invalid"),
    ],
)
def test_rate_limiter_rejects_invalid_configuration(rps: object, burst: object, expected: str) -> None:
    with pytest.raises(EntryError) as err:
        RateLimiter(rps=rps, burst=burst)  # type: ignore[arg-type]
    assert (err.value.code, err.value.detail) == ("validation_error", expected)


async def test_concurrency_limiter_isolates_per_principal_saturation() -> None:
    limiter = ConcurrencyLimiter(max_inflight=3, per_principal_max_inflight=2, acquire_timeout=0.02)
    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0

    async def hold() -> None:
        nonlocal active
        async with limiter.acquire("alice"):
            active += 1
            if active == 2:
                entered.set()
            await release.wait()

    t1 = asyncio.create_task(hold())
    t2 = asyncio.create_task(hold())
    await entered.wait()

    # Alice hits her per-principal cap (2) immediately.
    with pytest.raises(ResourceLimitError) as refused:
        async with limiter.acquire("alice"):
            pass
    assert (refused.value.code, refused.value.detail) == ("resource_limit", "concurrency_limit_exceeded")

    # Bob still gets the remaining global slot (3rd slot) unblocked.
    async with limiter.acquire("bob"):
        pass

    release.set()
    await asyncio.gather(t1, t2)

    # Slots are cleanly released after exit.
    async with limiter.acquire("alice"):
        pass


async def test_concurrency_limiter_forgets_a_principal_once_no_call_holds_or_waits_on_its_slot() -> None:
    limiter = ConcurrencyLimiter(max_inflight=4, per_principal_max_inflight=1, acquire_timeout=0.0)
    for n in range(50):
        async with limiter.acquire(f"p-{n}"):
            assert set(limiter._per_principal) == {f"p-{n}"}
    with pytest.raises(RuntimeError, match="boom"):
        async with limiter.acquire("thrower"):
            raise RuntimeError("boom")
    assert limiter._per_principal == {}


async def test_concurrency_limiter_keeps_the_per_principal_bound_while_its_entry_is_pruned() -> None:
    """A waiter keeps the entry alive across the holder's exit, so pruning never hands out a second semaphore."""
    limiter = ConcurrencyLimiter(max_inflight=4, per_principal_max_inflight=1, acquire_timeout=0.5)
    first_in, second_in = asyncio.Event(), asyncio.Event()
    release_first, release_second = asyncio.Event(), asyncio.Event()

    async def first() -> None:
        async with limiter.acquire("alice"):
            first_in.set()
            await release_first.wait()

    async def second() -> None:
        async with limiter.acquire("alice"):
            second_in.set()
            await release_second.wait()

    t1 = asyncio.create_task(first())
    await first_in.wait()
    t2 = asyncio.create_task(second())
    await asyncio.sleep(0)  # `second` is now waiting on alice's semaphore
    assert limiter._per_principal["alice"].users == 2

    release_first.set()
    await t1
    await second_in.wait()
    # the holder left while a waiter was queued: the waiter got the same, single slot, so a third call is refused
    with pytest.raises(ResourceLimitError):
        async with asyncio.timeout(2):
            async with limiter.acquire("alice"):
                pass
    assert limiter._per_principal["alice"].users == 1

    release_second.set()
    await t2
    assert limiter._per_principal == {}
    async with limiter.acquire("alice"):
        assert limiter._per_principal["alice"].users == 1


async def test_concurrency_limiter_releases_slot_on_exception() -> None:
    limiter = ConcurrencyLimiter(max_inflight=1, per_principal_max_inflight=1, acquire_timeout=0.0)
    with pytest.raises(RuntimeError, match="boom"):
        async with limiter.acquire("alice"):
            raise RuntimeError("boom")

    async with limiter.acquire("alice"):
        pass


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"max_inflight": 0}, "max_inflight_invalid"),
        ({"max_inflight": True}, "max_inflight_invalid"),
        ({"max_inflight": 2, "per_principal_max_inflight": 0}, "per_principal_max_inflight_invalid"),
        ({"max_inflight": 2, "per_principal_max_inflight": 3}, "per_principal_max_inflight_invalid"),
        ({"max_inflight": 2, "acquire_timeout": -0.1}, "inflight_timeout_invalid"),
        ({"max_inflight": 2, "acquire_timeout": float("nan")}, "inflight_timeout_invalid"),
    ],
)
def test_concurrency_limiter_rejects_invalid_configuration(kwargs: dict[str, object], expected: str) -> None:
    with pytest.raises(EntryError) as err:
        ConcurrencyLimiter(**kwargs)  # type: ignore[arg-type]
    assert (err.value.code, err.value.detail) == ("validation_error", expected)


def test_host_settings_enforces_pool_headroom_and_default_principal_isolation() -> None:
    default_settings = HostSettings(dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt", provenance_key=b"p" * 32)
    assert default_settings.pool_max == 8
    assert default_settings.max_inflight == 6
    # Default per-principal bound leaves at least 1 slot for a second caller when max_inflight >= 2.
    assert default_settings.per_principal_max_inflight == 5

    small = HostSettings(
        dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt", pool_max=3, max_inflight=2, provenance_key=b"p" * 32
    )
    assert small.per_principal_max_inflight == 1

    single = HostSettings(
        dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt", pool_max=2, max_inflight=1, provenance_key=b"p" * 32
    )
    assert single.per_principal_max_inflight == 1

    # Explicit <= max_inflight is accepted; > max_inflight is rejected; pool_max < max_inflight + 1 is rejected.
    explicit = HostSettings(
        dsn=BASE_ENV["CME_DATABASE_URL"],
        role="cme_rt",
        pool_max=5,
        max_inflight=4,
        per_principal_max_inflight=4,
        provenance_key=b"p" * 32,
    )
    assert explicit.per_principal_max_inflight == 4

    with pytest.raises(EntryError) as pool_err:
        HostSettings(
            dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt", pool_max=4, max_inflight=4, provenance_key=b"p" * 32
        )
    assert (pool_err.value.code, pool_err.value.detail) == ("validation_error", "pool_max_must_exceed_max_inflight")

    with pytest.raises(EntryError) as cap_err:
        HostSettings(
            dsn=BASE_ENV["CME_DATABASE_URL"],
            role="cme_rt",
            pool_max=6,
            max_inflight=4,
            per_principal_max_inflight=5,
            provenance_key=b"p" * 32,
        )
    assert (cap_err.value.code, cap_err.value.detail) == ("validation_error", "per_principal_max_inflight_invalid")

    # Direct HostSettings construction also enforces the non-dev provenance key requirement.
    with pytest.raises(EntryError) as missing_key:
        HostSettings(dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt")
    assert (missing_key.value.code, missing_key.value.detail) == ("validation_error", "cme_provenance_key_required")

    dev_direct = HostSettings(dsn=BASE_ENV["CME_DATABASE_URL"], role="cme_rt", dev_mode=True)
    assert dev_direct.dev_mode is True and dev_direct.provenance_key is None


def test_settings_from_environment_parses_limits_and_never_leaks_secrets() -> None:
    parsed = settings_from_environment(
        {
            **BASE_ENV,
            "CME_HOST_POOL_MIN": "2",
            "CME_HOST_POOL_MAX": "10",
            "CME_HOST_RATE_LIMIT_RPS": "12.5",
            "CME_HOST_RATE_LIMIT_BURST": "25",
            "CME_HOST_MAX_INFLIGHT": "7",
            "CME_HOST_PER_PRINCIPAL_MAX_INFLIGHT": "3",
            "CME_HOST_INFLIGHT_TIMEOUT_SECONDS": "0.1",
        }
    )
    assert parsed.pool_min == 2
    assert parsed.pool_max == 10
    assert parsed.rate_limit_rps == 12.5
    assert parsed.rate_limit_burst == 25
    assert parsed.max_inflight == 7
    assert parsed.per_principal_max_inflight == 3
    assert parsed.inflight_acquire_timeout == 0.1

    with pytest.raises(EntryError) as missing:
        dsn = "postgresql://secret-user:secret-pass@127.0.0.1:5432/db"  # pragma: allowlist secret
        settings_from_environment({"CME_DATABASE_URL": dsn})
    assert (missing.value.code, missing.value.detail) == ("validation_error", "cme_runtime_role_required")
    assert "secret-pass" not in str(missing.value)


def test_the_host_refuses_to_start_without_a_process_wide_deletion_key() -> None:
    """The key cannot default: a random one per process makes every journalled digest unmatchable (V2-D122)."""
    env = {
        "CME_DATABASE_URL": BASE_ENV["CME_DATABASE_URL"],
        "CME_RUNTIME_ROLE": "cme_rt",
        "CME_PROVENANCE_KEY": "p" * 32,
    }
    with pytest.raises(EntryError) as absent:
        settings_from_environment(env)
    assert (absent.value.code, absent.value.detail) == ("validation_error", "cme_deletion_receipt_key_required")

    with pytest.raises(EntryError) as short:
        settings_from_environment({**env, "CME_DELETION_RECEIPT_KEY": "too-short"})
    assert (short.value.code, short.value.detail) == ("validation_error", "cme_deletion_receipt_key_too_short")

    parsed = settings_from_environment({**env, "CME_DELETION_RECEIPT_KEY": "k" * 32})
    assert parsed.deletion_key == b"k" * 32
    assert "k" * 32 not in repr(parsed)


def test_the_host_requires_provenance_key_in_non_dev_mode_and_allows_dev_opt_in() -> None:
    """V2-D141 / T-10: non-dev host fails fast without CME_PROVENANCE_KEY; dev mode opts in explicitly."""
    env = {
        "CME_DATABASE_URL": BASE_ENV["CME_DATABASE_URL"],
        "CME_RUNTIME_ROLE": "cme_rt",
        "CME_DELETION_RECEIPT_KEY": "k" * 32,
    }
    with pytest.raises(EntryError) as absent:
        settings_from_environment(env)
    assert (absent.value.code, absent.value.detail) == ("validation_error", "cme_provenance_key_required")

    with pytest.raises(EntryError) as short:
        settings_from_environment({**env, "CME_PROVENANCE_KEY": "too-short"})
    assert (short.value.code, short.value.detail) == ("validation_error", "cme_provenance_key_too_short")

    # Even in dev mode, a short explicit key is still refused rather than silently downgraded.
    with pytest.raises(EntryError) as short_dev:
        settings_from_environment({**env, "CME_HOST_DEV_MODE": "1", "CME_PROVENANCE_KEY": "too-short"})
    assert (short_dev.value.code, short_dev.value.detail) == ("validation_error", "cme_provenance_key_too_short")

    dev_parsed = settings_from_environment({**env, "CME_HOST_DEV_MODE": "1"})
    assert dev_parsed.dev_mode is True
    assert dev_parsed.provenance_key is None

    with pytest.raises(EntryError) as bad_dev:
        settings_from_environment({**env, "CME_HOST_DEV_MODE": "maybe"})
    assert (bad_dev.value.code, bad_dev.value.detail) == ("validation_error", "cme_host_dev_mode_invalid")

    prod_parsed = settings_from_environment({**env, "CME_PROVENANCE_KEY": "p" * 32})
    assert prod_parsed.dev_mode is False
    assert prod_parsed.provenance_key == b"p" * 32
    assert "p" * 32 not in repr(prod_parsed)


def test_settings_from_environment_loads_profile_by_name_or_path_and_rejects_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V2-D141: CME_PROFILE loads either a packaged profile name or a JSON/TOML file path."""
    # Even if an unrelated entry named "conversational" exists in CWD, packaged name resolution must not be shadowed.
    (tmp_path / "conversational").mkdir()
    monkeypatch.chdir(tmp_path)
    by_name = settings_from_environment({**BASE_ENV, "CME_PROFILE": "conversational"})
    assert by_name.profile == conversational()

    # Scheduled maintenance also inherits CME_PROFILE when CME_MAINTENANCE_PROFILE is unset.
    from custom_memory_engine.worker.maintenance import settings_from_environment as maintenance_from_env

    maint = maintenance_from_env(
        {"CME_RUNTIME_ROLE": "cme_rt", "CME_WORKER_USERS": "alice", "CME_PROFILE": "conversational"}
    )
    assert maint.profile == conversational()

    profile_file = tmp_path / "custom.json"
    profile_file.write_text(conversational().model_dump_json(), encoding="utf-8")
    by_path = settings_from_environment({**BASE_ENV, "CME_PROFILE": str(profile_file)})
    assert by_path.profile == conversational()

    unset = settings_from_environment(BASE_ENV)
    assert unset.profile is None

    with pytest.raises(EntryError) as bad:
        settings_from_environment({**BASE_ENV, "CME_PROFILE": "nonexistent_profile"})
    assert (bad.value.code, bad.value.detail) == ("validation_error", "cme_profile_invalid")

    malformed = tmp_path / "bad.json"
    malformed.write_text("{invalid json", encoding="utf-8")
    with pytest.raises(EntryError) as bad_file:
        settings_from_environment({**BASE_ENV, "CME_PROFILE": str(malformed)})
    assert (bad_file.value.code, bad_file.value.detail) == ("validation_error", "cme_profile_invalid")


def test_settings_from_environment_warns_when_rate_limit_disabled_in_non_dev_mode() -> None:
    """V2-D141: rate_limit_rps=0.0 logs a startup warning in non-dev mode, and stays quiet when > 0 or in dev."""
    with structlog.testing.capture_logs() as prod_zero:
        settings_from_environment(BASE_ENV)
    assert any(rec.get("event") == "host_rate_limit_disabled" for rec in prod_zero)

    with structlog.testing.capture_logs() as prod_enabled:
        settings_from_environment({**BASE_ENV, "CME_HOST_RATE_LIMIT_RPS": "25.0"})
    assert not any(rec.get("event") == "host_rate_limit_disabled" for rec in prod_enabled)

    with structlog.testing.capture_logs() as dev_zero:
        settings_from_environment({**BASE_ENV, "CME_HOST_DEV_MODE": "1"})
    assert not any(rec.get("event") == "host_rate_limit_disabled" for rec in dev_zero)


def test_host_and_export_selector_limits_and_structured_forms_match_api_v2() -> None:
    """V2-D141 / T-16: MAX_READ_SELECTORS == MAX_EXPORT_SELECTORS == 16; overflow is resource_limit."""
    assert MAX_READ_SELECTORS == 16
    assert MAX_EXPORT_SELECTORS == 16

    sixteen = [f"/u/alice/s{i}/" for i in range(16)]
    seventeen = [*sixteen, "/u/alice/s16/"]

    assert len(HostService._selectors({"read_scopes": sixteen}, "/u/alice/")) == 16
    with pytest.raises(EntryError) as host_over:
        HostService._selectors({"read_scopes": seventeen}, "/u/alice/")
    assert (host_over.value.code, host_over.value.detail) == ("resource_limit", "read_prefix_limit_exceeded")

    assert len(parse_selectors(sixteen)) == 16
    with pytest.raises(ExportError) as export_over:
        parse_selectors(seventeen)
    assert export_over.value.code == "read_prefix_limit_exceeded"

    # Structured selector forms: exact, subtree, with_visibility, and canonical dict.
    assert parse_selector("/u/alice/") == Selector.subtree("/u/alice/")
    assert parse_selector({"kind": "exact", "path": "/u/alice/"}) == Selector.exact("/u/alice/")
    assert parse_selector({"exact": "/u/alice/"}) == Selector.exact("/u/alice/")
    assert parse_selector({"kind": "subtree", "path": "/u/alice/"}) == Selector.subtree("/u/alice/")
    assert parse_selector({"subtree": "/u/alice/"}) == Selector.subtree("/u/alice/")
    assert parse_selector(
        {"kind": "with_visibility", "path": "/u/alice/", "visibilities": ["project", "shared"]}
    ) == Selector.with_visibility("/u/alice/", ("project", "shared"))
    assert parse_selector(
        {"with_visibility": {"path": "/u/alice/", "visibilities": ["shared"]}}
    ) == Selector.with_visibility("/u/alice/", ("shared",))
    assert parse_selector({"path": "/u/alice/", "mode": "exact", "visibilities": ["private"]}) == Selector.of(
        "/u/alice/", ("private",), "exact"
    )

    # Malformed structured selectors (including unhashable nested lists/dicts) fail closed with validation_error.
    for bad in (
        {"kind": "exact"},
        {"kind": "exact", "path": "/u/alice/", "extra": 1},
        {"kind": "unknown", "path": "/u/alice/"},
        {"kind": "with_visibility", "path": "/u/alice/", "visibilities": "shared"},
        {"kind": "with_visibility", "path": "/u/alice/", "visibilities": ["secret"]},
        {"kind": "with_visibility", "path": "/u/alice/", "visibilities": [[1]]},
        {"kind": "with_visibility", "path": "/u/alice/", "visibilities": [{}]},
        {"with_visibility": {"path": "/u/alice/", "visibilities": [[1]]}},
        {"path": "/u/alice/", "visibilities": [{}]},
        {"with_visibility": {"path": "/u/alice/"}},
        {},
        123,
    ):
        with pytest.raises(EntryError) as invalid:
            HostService._selectors({"read_scopes": [bad]}, "/u/alice/")
        assert (invalid.value.code, invalid.value.detail) == ("validation_error", "read_scopes_invalid"), bad
        with pytest.raises(ExportError) as export_invalid:
            parse_selectors([bad])
        assert export_invalid.value.code in {"selectors_invalid", "selector_invalid_scope"}, bad
