"""Derive live project status from code and validate PLAN/ consistency.

Replaces manually maintained status tables, module maps, and coverage matrices with a
single read-only script that derives live metrics directly from executable contracts
(``api.contract``, ``api.wiring``, ``schema.migrate``) and verifies ``PLAN/`` links and
contributor-neutrality in CI (``--check``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table

from custom_memory_engine.api.contract import OPERATIONS
from custom_memory_engine.api.wiring import UNWIRED_OPERATIONS
from custom_memory_engine.schema import migrate

ENGINE_ROOT = Path(__file__).resolve().parents[1]
PLAN_DIR = ENGINE_ROOT / "PLAN"
LEDGER_PATH = PLAN_DIR / "V2" / "INVARIANT_LEDGER.md"
SRC_PACKAGE = ENGINE_ROOT / "src" / "custom_memory_engine"

MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)#]+?)(?:#[^)]*)?\)")
BACKTICK_PLAN_DOC = re.compile(r"`((?:PLAN/(?:V2/)?)?[A-Z][A-Z0-9_]*\.md)`")
LEDGER_ROW = re.compile(r"^\|\s*(?:Invariant \d+|I\d+′?)\b[^|]*\|\s*`?([A-Z]+)`?\s*\|", re.M)

# Disallow personal ownership locks and artificial authorization barriers in planning docs.
OWNERSHIP_LOCK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("project_owner_lock", re.compile(r"\bproject[\s-]owner\b", re.I)),
    ("numbered_member_role", re.compile(r"\bmember\s+[1-9]\b", re.I)),
    ("owner_authorization_gate", re.compile(r"\bowner(?:'s)?\s+(?:authorization|authority|instruction)\b", re.I)),
    ("exclusive_ownership", re.compile(r"\bbelongs\s+exclusively\s+to\b", re.I)),
)


@dataclass(frozen=True)
class LiveStatus:
    """Authoritative status derived from executable code and the invariant ledger."""

    api_operations: int
    tier_b_operations: int
    unwired_operations: tuple[str, ...]
    schema_version: int
    migration_count: int
    table_count: int
    function_count: int
    source_packages: tuple[str, ...]
    invariants_by_status: dict[str, int]


def collect_status(engine_root: Path = ENGINE_ROOT) -> LiveStatus:
    """Compute live engine status from code and the invariant ledger."""
    ledger_path = engine_root / "PLAN" / "V2" / "INVARIANT_LEDGER.md"
    counts: Counter[str] = Counter()
    if ledger_path.is_file():
        counts.update(LEDGER_ROW.findall(ledger_path.read_text(encoding="utf-8")))

    src_root = engine_root / "src" / "custom_memory_engine"
    packages = tuple(
        sorted(p.name for p in src_root.iterdir() if p.is_dir() and not p.name.startswith("__"))
        if src_root.is_dir()
        else ()
    )
    return LiveStatus(
        api_operations=len(OPERATIONS),
        tier_b_operations=sum(1 for op in OPERATIONS if "B" in op.tiers),
        unwired_operations=tuple(sorted(UNWIRED_OPERATIONS)),
        schema_version=migrate.VERSION,
        migration_count=len(migrate.MIGRATIONS),
        table_count=len(migrate.TABLES),
        function_count=len(migrate.FUNCTIONS),
        source_packages=packages,
        invariants_by_status=dict(sorted(counts.items())),
    )


def validate_plan(plan_dir: Path = PLAN_DIR, engine_root: Path = ENGINE_ROOT) -> list[str]:
    """Validate internal markdown links, migration files, and contributor-neutrality."""
    problems: list[str] = []
    if not plan_dir.is_dir():
        return [f"plan_dir_missing:{plan_dir}"]

    for doc in sorted(plan_dir.rglob("*.md")):
        rel = doc.relative_to(plan_dir.parent).as_posix()
        text = doc.read_text(encoding="utf-8")

        for match in MARKDOWN_LINK.finditer(text):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            resolved = (doc.parent / target).resolve()
            if not resolved.exists():
                problems.append(f"broken_link:{rel}:{target}")

        # Verify backticked uppercase plan/spec docs (e.g. `RESEARCH_PROGRAM_V2.md`, `APPROVAL.md`) resolve.
        for match in BACKTICK_PLAN_DOC.finditer(text):
            ref = match.group(1)
            candidates = (
                doc.parent / ref,
                plan_dir / ref,
                plan_dir / "V2" / ref,
                engine_root / ref,
                engine_root.parent.parent / ref,
            )
            if not any(c.is_file() for c in candidates):
                problems.append(f"broken_doc_ref:{rel}:{ref}")

        for label, pattern in OWNERSHIP_LOCK_PATTERNS:
            for hit in pattern.finditer(text):
                line_no = text.count("\n", 0, hit.start()) + 1
                problems.append(f"ownership_barrier:{label}:{rel}:{line_no}")

    schema_dir = engine_root / "src" / "custom_memory_engine" / "schema"
    for version, filename in migrate.MIGRATIONS:
        if not (schema_dir / filename).is_file():
            problems.append(f"missing_migration_sql:{version}:{filename}")
        # Migrations 001-004 form the frozen v1 substrate baseline; V2 migrations (005+) carry paired rollbacks.
        if version >= 5 and not (schema_dir / "rollback" / filename).is_file():
            problems.append(f"missing_rollback_sql:{version}:{filename}")

    return problems


def render_table(status: LiveStatus, console: Console) -> None:
    """Render a compact Rich summary table."""
    table = Table(title="ChronaMind Memory Engine — Live Status (Derived from Code)")
    table.add_column("Metric", style="bold")
    table.add_column("Value")

    wired = status.api_operations - len(status.unwired_operations)
    table.add_row(
        "Public API operations", f"{wired}/{status.api_operations} wired (Tier B: {status.tier_b_operations})"
    )
    table.add_row(
        "Schema migrations",
        f"v{status.schema_version:03d} ({status.migration_count} migrations, "
        f"{status.table_count} tables, {status.function_count} functions)",
    )
    inv_summary = ", ".join(f"{k}={v}" for k, v in status.invariants_by_status.items()) or "none"
    table.add_row("Invariant ledger", inv_summary)
    table.add_row("Source packages", ", ".join(status.source_packages))
    console.print(table)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for live status reporting and CI validation."""
    parser = argparse.ArgumentParser(description="Derive live engine status and validate PLAN/ consistency.")
    parser.add_argument("--json", action="store_true", help="Emit live status as JSON.")
    parser.add_argument("--check", action="store_true", help="Fail non-zero on broken PLAN/ links or ownership locks.")
    args = parser.parse_args(argv)

    status = collect_status()
    if args.json:
        print(json.dumps(asdict(status), indent=2))
    elif not args.check:
        render_table(status, Console())

    if args.check:
        problems = validate_plan()
        if problems:
            for item in problems:
                print(item, file=sys.stderr)
            return 1
        wired = status.api_operations - len(status.unwired_operations)
        print(
            f"plan_status ok: {wired}/{status.api_operations} ops wired, "
            f"schema v{status.schema_version:03d}, "
            f"invariants={status.invariants_by_status}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
