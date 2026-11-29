"""Hash metadata for the frozen UM-016 development renderings."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from research.benchmarks.own_P.generator import generate_suite_p
from research.benchmarks.own_U.generator import generate_suite_u
from research.benchmarks.splits.freeze import load_suite_split

from .models import REGISTER_NAMES
from .renderer import render_dev_p, render_dev_u

MANIFEST_PATH = Path(__file__).with_name("MANIFEST.txt")


def _digest(items: object) -> str:
    payload = [item.model_dump(mode="json") for item in items]  # type: ignore[union-attr]
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, separators=(",", ": "))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def current_manifest() -> tuple[str, ...]:
    own_p = generate_suite_p()
    own_u = generate_suite_u("dev")
    p_renderings = render_dev_p(own_p.scenarios)
    u_renderings = render_dev_u(own_u.scenarios)
    p_split = load_suite_split("P")
    u_split = load_suite_split("U")
    return (
        f"schema=1 registers={','.join(REGISTER_NAMES)}\n",
        f"own_P source_seed={own_p.seed} split_sha256={p_split.split_payload_sha256}\n",
        f"own_P rendered_sha256={_digest(p_renderings)} count={len(p_renderings)}\n",
        f"own_U source_seed={own_u.seed} split_sha256={u_split.split_payload_sha256}\n",
        f"own_U rendered_sha256={_digest(u_renderings)} count={len(u_renderings)}\n",
    )


def write_manifest() -> None:
    MANIFEST_PATH.write_text("".join(current_manifest()), encoding="utf-8")


def check_manifest() -> None:
    expected = "".join(current_manifest())
    actual = MANIFEST_PATH.read_text(encoding="utf-8")
    if actual != expected:
        raise ValueError("linguistic_rendering_manifest_drift")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.write:
        write_manifest()
    elif args.check:
        check_manifest()
    else:
        print("".join(current_manifest()), end="")
