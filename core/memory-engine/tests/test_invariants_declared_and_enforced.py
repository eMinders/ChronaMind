"""Declared invariants must be enforced or explicitly marked with a gap and follow-up reference.

Declarations are parsed from their source documents (``schema/README.md`` and ``ARCHITECTURE_V2.md`` §11)
so an invariant cannot be silently dropped by editing only ``INVARIANT_LEDGER.md``.
"""

import ast
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "PLAN" / "V2" / "INVARIANT_LEDGER.md"
SCHEMA_README = ROOT / "src" / "custom_memory_engine" / "schema" / "README.md"
ARCHITECTURE = ROOT / "PLAN" / "V2" / "ARCHITECTURE_V2.md"

STATUSES = ("ENFORCED", "PARTIAL", "UNENFORCED", "PLANNED")
V1_DECLARATION = re.compile(r"^\|\s*\*\*(Invariant \d+)\*\*\s*\|", re.M)
V2_SECTION = re.compile(r"^## 11\. Invariants.*?(?=^## 12\.)", re.M | re.S)
V2_DECLARATION = re.compile(r"^\|\s*(I\d+′?)\s*\|", re.M)
CODE_SPAN = re.compile(r"`([^`]+)`")
FOLLOW_UP_REF = re.compile(r"^#\d+$|^[a-z0-9][a-z0-9_.-]+$", re.I)


@dataclass(frozen=True)
class Row:
    """One ledger row."""

    invariant: str
    status: str
    sites: tuple[str, ...]
    tests: tuple[str, ...]
    gap: str
    follow_ups: tuple[str, ...]

    @property
    def base(self) -> str:
        """The declared invariant this row belongs to (``Invariant 7 / policies`` -> ``Invariant 7``)."""
        return self.invariant.split(" / ")[0].strip()


def parse_ledger(text: str) -> list[Row]:
    """Parse every invariant row of the ledger tables."""
    rows: list[Row] = []
    for line in text.splitlines():
        if not re.match(r"^\|\s*(Invariant \d+|I\d+′?)\b", line):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 6:
            raise AssertionError(f"ledger_row_must_have_six_cells: {line[:60]}")
        invariant, status, sites, tests, gap, follow_up = cells
        refs = tuple(CODE_SPAN.findall(follow_up)) or tuple(r for r in follow_up.split() if r)
        rows.append(
            Row(
                invariant,
                status.strip("`"),
                tuple(CODE_SPAN.findall(sites)),
                tuple(CODE_SPAN.findall(tests)),
                gap,
                refs,
            )
        )
    return rows


def declared_invariants() -> set[str]:
    """Invariants declared by their source documents, never by the ledger."""
    v1 = set(V1_DECLARATION.findall(SCHEMA_README.read_text(encoding="utf-8")))
    section = V2_SECTION.search(ARCHITECTURE.read_text(encoding="utf-8"))
    assert section is not None, "architecture_section_11_not_found"
    return v1 | set(V2_DECLARATION.findall(section.group(0)))


def _split(citation: str) -> tuple[str, str]:
    path, _, symbol = citation.partition("::")
    return path, symbol


def _test_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}


def unresolved(row: Row, root: Path = ROOT) -> list[str]:
    """Citations that do not resolve to a real file and symbol."""
    problems: list[str] = []
    for site in row.sites:
        path, symbol = _split(site)
        target = root / path
        if not target.is_file():
            problems.append(f"site_file_missing:{site}")
        elif symbol and symbol not in target.read_text(encoding="utf-8"):
            problems.append(f"site_symbol_missing:{site}")
    for test in row.tests:
        path, symbol = _split(test)
        target = root / path
        if not target.is_file():
            problems.append(f"test_file_missing:{test}")
        elif not symbol:
            problems.append(f"test_symbol_required:{test}")
        elif target.suffix == ".py" and (not symbol.startswith("test") or symbol not in _test_names(target)):
            problems.append(f"test_not_defined:{test}")
    return problems


def validate(rows: Iterable[Row], declared: set[str], root: Path = ROOT) -> list[str]:
    """Return every way the ledger fails to account for the declared invariants."""
    rows = list(rows)
    problems = [f"declared_without_ledger_row:{i}" for i in sorted(declared - {r.base for r in rows})]
    for row in rows:
        label = row.invariant
        if row.base not in declared:
            problems.append(f"ledger_row_for_undeclared_invariant:{label}")
        if row.status not in STATUSES:
            problems.append(f"unknown_status:{label}:{row.status}")
            continue
        problems += [f"{label}:{p}" for p in unresolved(row, root)]
        if row.status in ("ENFORCED", "PARTIAL") and not (row.sites and row.tests):
            problems.append(f"{label}:{row.status.lower()}_requires_site_and_test")
        if row.status in ("PARTIAL", "UNENFORCED", "PLANNED"):
            if not row.gap:
                problems.append(f"{label}:gap_required")
            if not row.follow_ups:
                problems.append(f"{label}:follow_up_required")
        if row.status == "ENFORCED" and (row.gap or row.follow_ups):
            problems.append(f"{label}:enforced_row_must_not_carry_a_gap")
        problems += [f"{label}:invalid_follow_up:{ref}" for ref in row.follow_ups if not FOLLOW_UP_REF.fullmatch(ref)]
    return problems


@pytest.fixture(scope="module")
def rows() -> list[Row]:
    return parse_ledger(LEDGER.read_text(encoding="utf-8"))


def test_declarations_are_parsed_from_their_sources() -> None:
    declared = declared_invariants()
    assert {f"Invariant {n}" for n in range(1, 11)} <= declared
    assert {f"I{n}" for n in range(2, 18)} <= declared
    assert "I1′" in declared


def test_every_declared_invariant_is_enforced_or_explicitly_marked(rows: list[Row]) -> None:
    assert validate(rows, declared_invariants()) == []


def test_all_v1_invariants_are_enforced_with_tests(rows: list[Row]) -> None:
    """Every frozen substrate invariant must remain enforced with active tests."""
    by_name = {r.invariant: r for r in rows}
    for name in (
        "Invariant 7 / runtime role",
        "Invariant 8 / scanner channels 3, 5-7",
        "Invariant 8 / content-free audit",
        "Invariant 9 / end-to-end replay",
        "Invariant 10 / T1-T5 harness",
    ):
        assert by_name[name].status == "ENFORCED" and by_name[name].tests, name
    assert all(r.status == "ENFORCED" for r in rows if r.base.startswith("Invariant ")), "every v1 row is enforced"


def test_all_v2_invariants_are_enforced_with_sharing_tests_named(rows: list[Row]) -> None:
    """Every declared V2 invariant must be enforced with its end-to-end tests cited."""
    by_name = {r.invariant: r for r in rows}
    for name in ("I1′", "I7", "I8", "I13", "I14", "I17"):
        assert by_name[name].status == "ENFORCED" and by_name[name].sites and by_name[name].tests, name
    assert any("test_visibility_sharing_db.py" in test for test in by_name["I7"].tests)


def test_removing_a_ledger_row_is_detected(rows: list[Row]) -> None:
    mutated = [r for r in rows if r.base != "Invariant 7"]
    assert "declared_without_ledger_row:Invariant 7" in validate(mutated, declared_invariants())


def test_removing_an_enforcement_site_is_detected(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "Invariant 1")
    broken = replace(target, sites=("src/custom_memory_engine/schema/001_full_schema.sql::no_such_trigger",))
    mutated = [broken if r is target else r for r in rows]
    problems = validate(mutated, declared_invariants())
    assert any("site_symbol_missing" in p and p.startswith("Invariant 1:") for p in problems)


def test_citing_a_test_that_does_not_exist_is_detected(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "Invariant 2")
    broken = replace(target, tests=("tests/integration/test_full_schema.py::test_this_was_deleted",))
    mutated = [broken if r is target else r for r in rows]
    assert any("test_not_defined" in p for p in validate(mutated, declared_invariants()))


def test_an_unenforced_row_must_say_what_is_missing_and_record_follow_up(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "Invariant 8 / content-free audit")
    mutated = [replace(target, status="UNENFORCED", gap="", follow_ups=()) if r is target else r for r in rows]
    problems = validate(mutated, declared_invariants())
    assert "Invariant 8 / content-free audit:gap_required" in problems
    assert "Invariant 8 / content-free audit:follow_up_required" in problems


def test_an_enforced_claim_without_a_test_is_detected(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "Invariant 4")
    mutated = [replace(target, tests=()) if r is target else r for r in rows]
    assert "Invariant 4:enforced_requires_site_and_test" in validate(mutated, declared_invariants())


def test_invalid_follow_up_reference_is_detected(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "I11")
    mutated = [
        replace(target, status="PARTIAL", gap="gap", follow_ups=("not valid!",)) if r is target else r for r in rows
    ]
    assert "I11:invalid_follow_up:not valid!" in validate(mutated, declared_invariants())


def test_a_ledger_row_for_an_undeclared_invariant_is_detected(rows: list[Row]) -> None:
    phantom = Row("Invariant 99", "PLANNED", (), (), "x", ("#76",))
    assert "ledger_row_for_undeclared_invariant:Invariant 99" in validate([*rows, phantom], declared_invariants())


def test_citing_a_helper_instead_of_a_test_is_detected(rows: list[Row]) -> None:
    target = next(r for r in rows if r.invariant == "Invariant 2")
    broken = replace(target, tests=("tests/test_invariants_declared_and_enforced.py::parse_ledger",))
    mutated = [broken if r is target else r for r in rows]
    assert any("test_not_defined" in p for p in validate(mutated, declared_invariants()))
