"""Compare committed frozen artifact identities without opening benchmark data.

Run locally before W5. A match covers committed paths, modes and Git object IDs
only. The separate authorized G-TS regeneration and full CI remain outstanding.
"""

import subprocess
from pathlib import Path

BASELINE = "51072c67980f8a06b9dfa273f60385dbfbbca655"  # Merged pre-W5 baseline (PR #341).
BENCHMARKS = "core/memory-engine/research/benchmarks"
ROOT = Path(__file__).resolve().parents[3]
CACHE_DIR = "core/memory-engine/reference/sources/pages"
CACHED_CORPORA = (f"{CACHE_DIR}/lme_oracle.json", f"{CACHE_DIR}/locomo_data.txt")
SUITE_DIRS = ("locomo", "longmemeval", "own_C", "own_D", "own_G", "own_I", "own_P", "own_T", "own_U")


def frozen_entries(root: Path, commit: str) -> dict[str, bytes]:
    """Read commit and tree objects only, including modes and all matching names."""
    manifests = [f"{BENCHMARKS}/{suite}/MANIFEST.txt" for suite in SUITE_DIRS]
    paths = [f"{BENCHMARKS}/splits/", *manifests, *CACHED_CORPORA]
    result = subprocess.run(
        ["git", "--no-replace-objects", "--no-lazy-fetch", "ls-tree", "-z", commit, "--", *paths],
        cwd=root,
        capture_output=True,
        check=True,
    )
    entries = {}
    for record in result.stdout.split(b"\0"):
        if record:
            metadata, raw_path = record.split(b"\t", 1)
            name = raw_path.decode("utf-8", "surrogateescape")
            if name in CACHED_CORPORA or name in manifests or name.endswith((".yaml", "/FREEZE_LIST.md")):
                entries[name] = metadata
    return entries


def check_identity(root: Path, baseline: str) -> bool:
    """Fail closed on missing history and report all path, type, mode or OID changes."""
    expected = frozen_entries(root, baseline)
    if f"{BENCHMARKS}/splits/FREEZE_LIST.md" not in expected:
        raise ValueError("missing reference tree entries")
    actual = frozen_entries(root, "HEAD")
    changed = sorted(name for name in expected.keys() | actual.keys() if expected.get(name) != actual.get(name))
    if changed:
        print("Frozen Git entries changed:", *changed, sep="\n")
        return False
    print(f"{len(expected)} frozen Git entries match {baseline}. G-TS regeneration and full CI are withheld.")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if check_identity(ROOT, BASELINE) else 1)
