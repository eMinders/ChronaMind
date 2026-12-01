"""Canonical identities for scheduled held-out UTC weeks and their ordered history."""

import hashlib
import json
from collections.abc import Iterable, Sequence


def digest(parts: Sequence[str]) -> str:
    return hashlib.sha256(json.dumps(list(parts), separators=(",", ":")).encode()).hexdigest()


def week_fingerprint(week: tuple[int, int], held_out_ids: Iterable[str]) -> str:
    """Bind the ISO year and week and the immutable held-out artifact version IDs."""
    year, number = week
    return digest([f"{year:04d}-W{number:02d}", *sorted(held_out_ids)])


def block_history(blocks: Iterable[tuple[str, bool]]) -> str:
    """Seal the chronological prefix, including the outcome of each week."""
    return digest([fingerprint + str(int(failed)) for fingerprint, failed in blocks])
