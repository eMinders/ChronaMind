"""Unit tests for dependency-free Prometheus /metrics rendering and privacy invariants (``#255``, ``V2-D119``)."""

from __future__ import annotations

import re

import pytest

from custom_memory_engine.host.metrics import (
    FORBIDDEN_LABELS,
    METRIC_LABELS,
    PROMETHEUS_CONTENT_TYPE,
    HostMetrics,
    JournalTelemetry,
    MaintenanceTelemetry,
)
from custom_memory_engine.host.service import _InstrumentedEmbedder, _InstrumentedJudge


class FailingEmbedder:
    model = "fake/embed"
    dimensions = 1024

    async def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        del texts, query
        raise RuntimeError("onnx_session_failed")


class FailingJudge:
    model = "fake/judge"

    async def relevance(self, query: str, documents: list[str]) -> list[float]:
        del query, documents
        raise RuntimeError("judge_failed")


def test_prometheus_text_format_renders_all_families_and_counts() -> None:
    assert PROMETHEUS_CONTENT_TYPE == "text/plain; version=0.0.4; charset=utf-8"
    metrics = HostMetrics(buckets=(0.01, 0.1, 1.0))

    metrics.record_call(operation="query", tier="B", status=200, duration_seconds=0.05)
    metrics.record_call(operation="query", tier="B", status=429, duration_seconds=0.002, rate_limited=True)
    metrics.record_call(operation="no_such_op", tier=None, status=403, duration_seconds=0.001)
    metrics.record_degradation("embedder")
    metrics.record_degradation("judge")

    rendered = metrics.render(
        queue_counts={
            ("semantic_extraction", "queued"): 4,
            ("semantic_extraction", "dead_letter"): 2,
            ("index_rebuild", "dead_letter"): 1,
        },
        journal=JournalTelemetry(
            completed_deletions=5,
            exported_deletions=3,
            unexported_deletions=2,
            lag_seconds=12.5,
            last_export_timestamp_seconds=1700000000.0,
        ),
        maintenance=MaintenanceTelemetry(
            status="ok",
            last_run_timestamp_seconds=1700000100.0,
            last_success_timestamp_seconds=1700000100.0,
            duration_seconds=1.25,
            tenants_total=2,
            failed_tenants=0,
            runs_total=4,
            failures_total=1,
        ),
    )

    for metric in METRIC_LABELS:
        assert f"# HELP {metric} " in rendered
        assert f"# TYPE {metric} " in rendered

    assert 'cme_host_calls_total{operation="query",tier="B",status="200"} 1' in rendered
    assert 'cme_host_calls_total{operation="query",tier="B",status="429"} 1' in rendered
    # Unknown operation collapses to _unknown and missing tier becomes none (cardinality bound).
    assert 'cme_host_calls_total{operation="_unknown",tier="none",status="403"} 1' in rendered
    assert 'cme_host_rate_limited_total{operation="query",tier="B"} 1' in rendered

    # Histogram buckets are cumulative (0.002 <= 0.01 -> 1; 0.05 <= 0.1 -> 2; +Inf -> 2).
    assert 'cme_host_call_duration_seconds_bucket{operation="query",tier="B",le="0.01"} 1' in rendered
    assert 'cme_host_call_duration_seconds_bucket{operation="query",tier="B",le="0.1"} 2' in rendered
    assert 'cme_host_call_duration_seconds_bucket{operation="query",tier="B",le="+Inf"} 2' in rendered
    assert 'cme_host_call_duration_seconds_count{operation="query",tier="B"} 2' in rendered

    assert 'cme_queue_depth{kind="semantic_extraction",status="queued"} 4' in rendered
    assert "cme_queue_dead_letters_total 3" in rendered
    assert "cme_queue_dead_letter_ratio 0.428571" in rendered
    assert "cme_queue_metrics_available 1" in rendered
    assert "cme_erasure_journal_metrics_available 1" in rendered
    assert "cme_erasure_journal_lag_seconds 12.500000" in rendered
    assert "cme_erasure_journal_unexported_deletions 2" in rendered
    assert "cme_erasure_journal_completed_deletions_total 5" in rendered
    assert "cme_maintenance_metrics_available 1" in rendered
    assert "cme_maintenance_healthy 1" in rendered
    assert "cme_maintenance_failed_tenants 0" in rendered
    assert "cme_maintenance_runs_total 4" in rendered
    assert "cme_maintenance_failures_total 1" in rendered
    assert 'cme_degradations_total{component="embedder"} 1' in rendered
    assert 'cme_degradations_total{component="judge"} 1' in rendered


def test_metrics_forbid_tenant_token_and_content_labels() -> None:
    metrics = HostMetrics()
    for metric_name, labels in METRIC_LABELS.items():
        assert not FORBIDDEN_LABELS.intersection(labels), metric_name

    for forbidden in sorted(FORBIDDEN_LABELS):
        with pytest.raises(ValueError, match="forbidden_metric_label"):
            metrics.record_degradation(forbidden)

    # Even if an arbitrary string is passed as operation or queue status, it never emits user_id/content values.
    metrics.record_call(operation="alice_secret_passport", tier="B", status=403, duration_seconds=0.01)
    metrics.set_queue_snapshot({("semantic_extraction", "bob/private/note"): 1})
    rendered = metrics.render()
    assert "alice_secret_passport" not in rendered
    assert "bob/private/note" not in rendered
    # Verify no forbidden label key appears in `{...}` label blocks.
    label_blocks = re.findall(r"\{([^}]*)\}", rendered)
    for block in label_blocks:
        keys = {pair.split("=")[0].strip() for pair in block.split(",") if "=" in pair}
        assert not FORBIDDEN_LABELS.intersection(keys), block


async def test_instrumented_proxies_record_embedder_and_judge_degradations() -> None:
    metrics = HostMetrics()
    embedder = _InstrumentedEmbedder(FailingEmbedder(), metrics)  # type: ignore[arg-type]
    judge = _InstrumentedJudge(FailingJudge(), metrics)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="onnx_session_failed"):
        await embedder.embed(["hello world"], query=True)
    with pytest.raises(RuntimeError, match="judge_failed"):
        await judge.relevance("hello", ["world"])

    rendered = metrics.render()
    assert 'cme_degradations_total{component="embedder"} 1' in rendered
    assert 'cme_degradations_total{component="judge"} 1' in rendered
    assert "hello" not in rendered
    assert "world" not in rendered


def test_an_unmeasured_queue_is_reported_unavailable_never_as_zero_dead_letters() -> None:
    """Unmeasured queue, journal, and maintenance sections must render unavailable (0), never false zeros."""
    rendered = HostMetrics().render(queue_counts=None, journal=None, maintenance=None)
    assert "cme_queue_metrics_available 0" in rendered
    assert "cme_queue_dead_letters_total" not in rendered
    assert "cme_queue_dead_letter_ratio" not in rendered
    assert "cme_queue_depth" not in rendered
    assert "cme_erasure_journal_metrics_available 0" in rendered
    assert "cme_erasure_journal_lag_seconds" not in rendered
    assert "cme_maintenance_metrics_available 0" in rendered
    assert "cme_maintenance_healthy" not in rendered
    # a measured empty queue is a real zero, and says so
    measured = HostMetrics().render(queue_counts={})
    assert "cme_queue_metrics_available 1" in measured
    assert "cme_queue_dead_letters_total 0" in measured
    assert "cme_queue_dead_letter_ratio 0.000000" in measured
