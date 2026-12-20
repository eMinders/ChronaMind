"""The slow-lane worker loop, pooled concurrency, and HTTP probes as engine code (``V2-D106``, ``V2-D144``).

What remains in ``scripts/run_worker.py`` is the process: signal handlers, the connection pool lifecycle, optional
HTTP probe server startup, and :func:`serve`.
"""

from custom_memory_engine.worker.loop import (
    KINDS,
    WorkerSettings,
    open_worker_pool,
    run_once,
    serve,
    settings_from_environment,
)
from custom_memory_engine.worker.probe import WORKER_METRIC_LABELS, WorkerMetrics, create_worker_app
from custom_memory_engine.worker.reembedding import JOB_KIND as EMBEDDING_BACKFILL_KIND
from custom_memory_engine.worker.reembedding import job_for

__all__ = [
    "KINDS",
    "WORKER_METRIC_LABELS",
    "WorkerMetrics",
    "WorkerSettings",
    "create_worker_app",
    "EMBEDDING_BACKFILL_KIND",
    "job_for",
    "open_worker_pool",
    "run_once",
    "serve",
    "settings_from_environment",
]
