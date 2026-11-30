from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_22 = ROOT / "src/custom_memory_engine/schema/022_deletion_through_cognition.sql"
ROLLBACK_35 = ROOT / "src/custom_memory_engine/schema/rollback/035_fail_closed_provenance.sql"


def _function_definition(source: str) -> str:
    start = source.index("CREATE OR REPLACE FUNCTION enforce_provenance()")
    end = source.index("$$;", start) + len("$$;")
    return source[start:end]


def test_migration_035_rollback_restores_the_version_34_provenance_function() -> None:
    assert _function_definition(ROLLBACK_35.read_text(encoding="utf-8")) == _function_definition(
        MIGRATION_22.read_text(encoding="utf-8")
    )
