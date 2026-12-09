"""Shared ONNX model asset fingerprinting helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path


def fingerprint_files(directory: Path, filenames: Sequence[str], *, length: int = 32) -> str:
    """Return a short content-addressed SHA-256 hex digest over ``filenames`` inside ``directory``."""
    digest = hashlib.sha256()
    for name in filenames:
        with (directory / name).open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
    return digest.hexdigest()[:length]


__all__ = ["fingerprint_files"]
