"""Observe physical provider POSTs for one development unit and operation."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from custom_memory_engine.integrations.attempts import AttemptObserver, AttemptUsage, observer
from evaluation.pilot.w5_dev_budget import Attempt


@dataclass(frozen=True)
class _Capture:
    sink: Callable[[AttemptUsage], None]
    outer: AttemptObserver | None

    def reserve(self) -> Callable[[AttemptUsage], None]:
        outer_finish = self.outer.reserve() if self.outer is not None else None

        def finish(usage: AttemptUsage) -> None:
            try:
                self.sink(usage)
            finally:
                if outer_finish is not None:
                    outer_finish(usage)

        return finish


@contextmanager
def observe_provider_attempts(sink: Callable[[AttemptUsage], None]) -> Iterator[None]:
    """Use a unit-bound sink for every completed transport attempt, including failures."""
    token = observer.set(_Capture(sink, observer.get()))
    try:
        yield
    finally:
        observer.reset(token)


def metered_attempt(usage: AttemptUsage, operation: str, *, extra_usd: float) -> Attempt:
    """Convert resolved response metadata to an export row, retaining the HTTP outcome."""
    if not usage.provider_request_id or usage.input_tokens is None or usage.output_tokens is None:
        raise ValueError("unresolved_provider_attempt")
    return Attempt(
        receipt=usage.provider_request_id,
        operation=operation,
        latency_seconds=usage.elapsed_ns / 1e9,
        outcome="complete" if usage.success else "failed",
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        extra_usd=extra_usd,
    )
