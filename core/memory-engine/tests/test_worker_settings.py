"""``worker.settings_from_environment``: which adapter gets which model, and what refuses to start (``V2-D107``)."""

import pytest

from custom_memory_engine.worker import WorkerSettings, settings_from_environment

BASE = {
    "CME_RUNTIME_ROLE": "cme_rt",
    "CME_WORKER_USERS": "alice, bob",
    "CME_LLM_BASE_URL": "http://127.0.0.1:9/v1",
    "CME_LLM_API_KEY": "test-key-not-real",  # pragma: allowlist secret
    "CME_LLM_PROTOCOL": "openai",
    "CME_EXTRACTOR_MODEL": "extract-model",
}


def test_each_capability_gets_the_model_selected_for_it() -> None:
    settings = settings_from_environment(
        {**BASE, "CME_ADJUDICATOR_MODEL": "relation-model", "CME_ENTITY_ADJUDICATOR_MODEL": "entity-model"}
    )
    assert settings.users == ("alice", "bob")
    assert settings.extractor.client.model == "extract-model"  # type: ignore[attr-defined]
    assert settings.adjudicator.client.model == "relation-model"  # type: ignore[union-attr]
    assert settings.entity_adjudicator.client.model == "entity-model"  # type: ignore[union-attr]
    assert settings.embedder is None  # no asset named: lexical-only, said rather than guessed


def test_an_existing_positional_poll_interval_keeps_its_meaning() -> None:
    extractor = settings_from_environment(BASE).extractor
    settings = WorkerSettings("role", ("user",), extractor, "schema", None, None, None, 3.0)
    assert settings.idle_poll == 3.0
    assert not settings.include_current_self_preferences


@pytest.mark.parametrize("version", [None, "extract-v4", "extract-v5", "extract-v6-contextual-preference"])
def test_the_selected_extractor_prompt_is_part_of_its_version(version: str | None) -> None:
    environment = BASE if version is None else {**BASE, "CME_EXTRACTOR_PROMPT_VERSION": version}
    extractor = settings_from_environment(environment).extractor
    assert extractor.version == f"extract-model/{version or 'extract-v3'}"  # type: ignore[attr-defined]


def test_an_unknown_extractor_prompt_refuses_to_start() -> None:
    with pytest.raises(ValueError, match="^unknown_extraction_prompt_version$"):
        settings_from_environment({**BASE, "CME_EXTRACTOR_PROMPT_VERSION": "unknown"})


def test_unset_adjudicator_models_fall_back_in_order() -> None:
    settings = settings_from_environment(BASE)
    assert settings.adjudicator.client.model == "extract-model"  # type: ignore[union-attr]
    assert settings.entity_adjudicator.client.model == "extract-model"  # type: ignore[union-attr]


def test_adjudication_can_be_switched_off() -> None:
    settings = settings_from_environment({**BASE, "CME_ADJUDICATE": "0"})
    assert settings.adjudicator is None and settings.entity_adjudicator is None


@pytest.mark.parametrize("missing", ["CME_RUNTIME_ROLE", "CME_WORKER_USERS", "CME_LLM_API_KEY", "CME_EXTRACTOR_MODEL"])
def test_a_missing_variable_refuses_to_start_and_names_only_the_variable(missing: str) -> None:
    environment = {key: value for key, value in BASE.items() if key != missing}
    with pytest.raises(ValueError) as refused:
        settings_from_environment(environment)
    assert missing.lower() in str(refused.value)
    assert "test-key-not-real" not in str(refused.value)


def test_pooled_concurrency_reconnect_and_probe_settings_parse_and_validate() -> None:
    settings = settings_from_environment(
        {
            **BASE,
            "CME_WORKER_CONCURRENCY": "4",
            "CME_WORKER_POOL_MIN": "2",
            "CME_WORKER_POOL_MAX": "6",
            "CME_WORKER_RECONNECT_INITIAL_SECONDS": "0.25",
            "CME_WORKER_RECONNECT_MAX_SECONDS": "10",
            "CME_WORKER_HOST": "0.0.0.0",
            "CME_WORKER_PORT": "9101",
        }
    )
    assert (settings.concurrency, settings.pool_min, settings.effective_pool_max) == (4, 2, 6)
    assert (settings.reconnect_initial_delay, settings.reconnect_max_delay) == (0.25, 10.0)
    assert (settings.http_host, settings.http_port) == ("0.0.0.0", 9101)

    defaulted = settings_from_environment(BASE)
    assert defaulted.concurrency == 2
    assert defaulted.effective_pool_max == 3  # reserves 1 slot for /healthz and /metrics

    # Pool max must exceed concurrency by at least 1 so probes are never starved.
    with pytest.raises(ValueError, match="cme_worker_pool_max_invalid"):
        settings_from_environment({**BASE, "CME_WORKER_CONCURRENCY": "4", "CME_WORKER_POOL_MAX": "4"})

    for var, bad in (
        ("CME_WORKER_CONCURRENCY", "0"),
        ("CME_WORKER_POOL_MIN", "0"),
        ("CME_WORKER_RECONNECT_INITIAL_SECONDS", "0"),
        ("CME_WORKER_RECONNECT_MAX_SECONDS", "0.1"),
        ("CME_WORKER_PORT", "70000"),
    ):
        with pytest.raises(ValueError, match=f"^{var.lower()}_invalid$"):
            settings_from_environment({**BASE, var: bad})


def test_worker_metrics_renders_prometheus_text_without_tenant_labels() -> None:
    from custom_memory_engine.host.metrics import FORBIDDEN_LABELS
    from custom_memory_engine.queue.health import QueueHealth
    from custom_memory_engine.queue.telemetry import OperationalTelemetry
    from custom_memory_engine.worker import WORKER_METRIC_LABELS, WorkerMetrics

    for name, labels in WORKER_METRIC_LABELS.items():
        assert not FORBIDDEN_LABELS.intersection(labels), name

    metrics = WorkerMetrics(concurrency_limit=3)
    metrics.set_db_connected(True)
    metrics.record_reconnect()
    metrics.record_recoveries(2)
    metrics.record_job(kind="semantic_extraction", outcome="done", duration_seconds=0.12)
    rendered = metrics.render(
        health=QueueHealth("healthy", due=1, stale_leases=0, oldest_due_seconds=2.5),
        telemetry=OperationalTelemetry(queue_counts={("semantic_extraction", "queued"): 1}),
    )
    assert 'cme_worker_jobs_total{kind="semantic_extraction",outcome="done"} 1' in rendered
    assert "cme_worker_concurrency_limit 3" in rendered
    assert "cme_worker_db_connected 1" in rendered
    assert "cme_worker_db_reconnects_total 1" in rendered
    assert "cme_worker_recoveries_total 2" in rendered
    assert "cme_worker_queue_due 1" in rendered
    assert "cme_queue_metrics_available 1" in rendered


def test_duplicate_tenants_do_not_run_concurrently_or_double_probe_counts() -> None:
    settings = settings_from_environment({**BASE, "CME_WORKER_USERS": "alice, bob, alice"})
    assert settings.users == ("alice", "bob")


async def test_prolonged_outage_keeps_backoff_bounded_and_interruptible() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from custom_memory_engine.worker.loop import _wait_for_reconnect

    stop = asyncio.Event()
    stop.set()
    assert not await _wait_for_reconnect(AsyncMock(), settings_from_environment(BASE), stop, 2048, None)
