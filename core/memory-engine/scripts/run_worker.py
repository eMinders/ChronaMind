"""Run the slow-lane worker: pooled concurrency + ``/healthz``/``/metrics`` (``E-047``, ``V2-D106``, ``V2-D144``).

The loop, the model calls, the writes, and the HTTP probes live in ``custom_memory_engine.worker``, where they are
tested. What is here is only what a process needs: read the environment, open the connection pool with reconnect
backoff, optionally start the ``/healthz`` + ``/metrics`` server, turn ``SIGTERM``/``SIGINT`` into the stop event,
and exit with the loop's status. A stop finishes all in-flight jobs and returns cleanly; it never abandons a held
lease, and if the process is killed instead, the next live worker returns the lease within one idle cycle.

Environment (see ``deploy/README.md`` for the full table):

``CME_DATABASE_URL``              owner-level DSN (``REINDEX`` needs the owner; every tenant write runs under the role)
``CME_RUNTIME_ROLE``              the restricted role each tenant transaction runs as
``CME_WORKER_USERS``              comma-separated principals this worker serves
``CME_WORKER_CONCURRENCY``        bounded parallel tenant jobs (default ``2``)
``CME_WORKER_POOL_MIN``/``_MAX``  async connection pool sizing (default ``1`` / ``concurrency + 1``)
``CME_WORKER_HOST``/``_PORT``     HTTP ``/healthz`` + ``/metrics`` bind address (default ``127.0.0.1:8101``; ``0`` off)
``CME_LLM_BASE_URL``/``_API_KEY`` provider credentials, from the env file only
``CME_EXTRACTOR_MODEL``           extraction model; ``CME_ADJUDICATOR_MODEL`` for both adjudicators (default: same)
``CME_EMBEDDING_PROVIDER``        shared with the host, defaults to ONNX (unset asset for lexical-only)

    python scripts/run_worker.py           # serve until SIGTERM
    python scripts/run_worker.py --once    # one pass over every user, then exit
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from contextlib import nullcontext

import structlog
from psycopg import OperationalError
from psycopg_pool import AsyncConnectionPool

from custom_memory_engine.worker import (
    WorkerMetrics,
    WorkerSettings,
    create_worker_app,
    open_worker_pool,
    serve,
    settings_from_environment,
)

logger = structlog.get_logger(__name__)


async def _wait_for_pool(
    pool: AsyncConnectionPool,
    settings: WorkerSettings,
    stop: asyncio.Event,
    metrics: WorkerMetrics,
    *,
    once: bool,
) -> bool:
    """Wait for the first usable connection, backing off exponentially on failure."""
    attempt = 0
    delay = settings.reconnect_initial_delay
    while not stop.is_set():
        try:
            # pool.wait() permanently closes the pool on timeout. A timed checkout leaves it retryable.
            async with pool.connection(timeout=5.0):
                pass
            metrics.set_db_connected(True)
            return True
        except OperationalError:
            metrics.set_db_connected(False)
            if once:
                logger.error("slow_lane_pool_startup_failed")
                return False
            attempt += 1
            metrics.record_reconnect()
            logger.warning("slow_lane_pool_startup_retry", attempt=attempt, backoff_seconds=round(delay, 3))
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
                return False
            except TimeoutError:
                delay = min(settings.reconnect_max_delay, delay * 2)
    return False


async def main(*, once: bool = False) -> int:
    structlog.configure(processors=[structlog.processors.add_log_level, structlog.processors.JSONRenderer()])
    try:
        settings = settings_from_environment(os.environ)
    except ValueError as error:
        print(str(error), file=sys.stderr)  # a static code naming the variable, never its value
        return 2
    dsn = os.environ.get("CME_DATABASE_URL", "").strip()
    if not dsn:
        print("cme_database_url_required", file=sys.stderr)
        return 2
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signal_name, stop.set)

    metrics = WorkerMetrics(concurrency_limit=settings.concurrency)
    pool = open_worker_pool(dsn, settings)
    await pool.open(wait=False)

    http_server = None
    http_task: asyncio.Task[None] | None = None
    if not once and settings.http_port > 0:
        import uvicorn

        app = create_worker_app(pool, settings, metrics)
        http_server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=settings.http_host,
                port=settings.http_port,
                log_config=None,
                access_log=False,
            )
        )
        # Keep SIGINT/SIGTERM owned by this process so the loop finishes in-flight jobs before HTTP shuts down.
        http_server.capture_signals = nullcontext  # type: ignore[method-assign]
        http_task = asyncio.create_task(http_server.serve())

    try:
        if not await _wait_for_pool(pool, settings, stop, metrics, once=once):
            return 0 if stop.is_set() else 1
        return await serve(pool, settings, stop, once=once, metrics=metrics)
    finally:
        if http_server is not None and http_task is not None:
            http_server.should_exit = True
            try:
                await asyncio.wait_for(http_task, timeout=10.0)
            except TimeoutError:
                http_server.force_exit = True
                await asyncio.wait_for(http_task, timeout=5.0)
        await pool.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(once="--once" in sys.argv)))
