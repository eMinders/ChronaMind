"""Coverage is local to the rendered page and independent of its order."""

from custom_memory_engine.engine.channels import Assembly, EvidenceCoverage, GroundedFact
from custom_memory_engine.engine.evidence_coverage import evidence_coverage
from custom_memory_engine.engine.predicates import ScopedRow
from custom_memory_engine.scope.provenance import OpaqueReference, VisibleReference

ROOT = "/u/alice/"


def test_only_distinct_readable_sources_close_their_own_gaps() -> None:
    rows = {
        key: ScopedRow(key, "claim", "asserted", "", ROOT if key != "z" else ROOT + "work/", "private")
        for key in "abcdz"
    }
    subjects = {"a": "first", "b": "first", "c": "second", "d": "first"}

    def report(keys: str):
        facts = tuple(
            GroundedFact(
                key,
                "claim",
                "",
                (
                    VisibleReference("a" if key == "b" else key, rows[key].scope_path, "turn", "support"),
                    OpaqueReference(key, "support"),
                ),
            )
            for key in keys
        )
        return evidence_coverage(Assembly(facts, (), (), (), (), 0), rows, subjects, scope=ROOT)

    assert report("").evidence == (EvidenceCoverage(ROOT, None, 0, 2, True),)
    assert report("ab").abstained_ids == ("a", "b")
    assert report("abc").evidence == (
        EvidenceCoverage(ROOT, None, 2, 2, False),
        EvidenceCoverage(ROOT, "first", 1, 2, True),
        EvidenceCoverage(ROOT, "second", 1, 2, True),
    )
    assert report("abcdz") == report("zdcba")
    assert report("abcdz").abstained_ids == ("c", "z")
