"""Shared public-engine protocol for Tier-B cognition modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from custom_memory_engine.api.entry import CallerContext


class PublicAPI[C](Protocol):
    """Generic Tier-A engine call interface parameterized by caller context."""

    async def call(self, ctx: C, operation: str, arguments: Mapping[str, object], /) -> object: ...


type PublicEngine = PublicAPI[CallerContext]

__all__ = ["PublicAPI", "PublicEngine"]
