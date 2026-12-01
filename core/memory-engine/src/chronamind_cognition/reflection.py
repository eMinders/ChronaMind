"""Dispatch a named reflection opportunity after consulting the user's current dissent."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol, cast

from chronamind_cognition.candidates import Context, PublicAPI


@dataclass(frozen=True, slots=True)
class ReflectionTarget:
    scope_path: str
    predicate_key: str
    method_family: str


class _Listing(Protocol):
    constraints: tuple[ReflectionTarget, ...]


async def reflect[C: Context, R](
    engine: PublicAPI[C], ctx: C, target: ReflectionTarget, propose: Callable[[], Awaitable[R]]
) -> R | None:
    """Run eligible work once per dispatch. Every retry reads the current constraint set.

    The caller supplies the registered family name and the predicate scheduled for consideration.
    Its callback uses a stable public write idempotency key for this opportunity. A dissent
    committed during generation is independently enforced by infer in its write transaction.
    """
    if ctx.tier != "B" or ctx.write_scope != target.scope_path:
        raise PermissionError("tier_b_target_scope_required")
    listing = cast(_Listing, await engine.call(ctx, "constraints", {"include_lifted": False}))
    for row in listing.constraints:
        if (row.scope_path, row.predicate_key, row.method_family) == (
            target.scope_path,
            target.predicate_key,
            target.method_family,
        ):
            return None
    return await propose()
