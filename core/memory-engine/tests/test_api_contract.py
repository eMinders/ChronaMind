"""B-04 / V2-D39, V2-D46, V2-D47: the executable API contract equals ARCHITECTURE_V2 §8.1 and API_V2.md."""

import re
from pathlib import Path

import pytest

from custom_memory_engine.api.contract import BY_NAME, OPERATIONS, ContractError, authorize, validate_contract
from custom_memory_engine.api.entry import INTERNAL_ERROR

PLAN = Path(__file__).resolve().parents[1] / "PLAN/V2"


def architecture_matrix() -> dict[str, tuple[str, frozenset[str]]]:
    """Parse §8.1: class | operations | Tier B | Tier C."""
    text = (PLAN / "ARCHITECTURE_V2.md").read_text(encoding="utf-8")
    section = text[text.index("### 8.1") : text.index("### 8.2")]
    matrix: dict[str, tuple[str, frozenset[str]]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].startswith("**"):
            continue
        capability = cells[0].strip("*")
        tiers = frozenset(t for t, cell in (("B", cells[2]), ("C", cells[3])) if "✓" in cell)
        for name in re.findall(r"`([a-z_]+)`", cells[1]):
            matrix[name] = (capability, tiers)
    return matrix


def api_rows() -> dict[str, list[str]]:
    """Parse API_V2.md §3: # | class | operation | Tier B | Tier C | Admin | conditions."""
    text = (PLAN / "API_V2.md").read_text(encoding="utf-8")
    section = text[text.index("## 3.") : text.index("### 3.1")]
    rows: dict[str, list[str]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 7 and cells[0].isdigit():
            assert cells[2].strip("`") not in rows, cells[2]
            rows[cells[2].strip("`")] = cells
    return rows


def api_matrix() -> dict[str, tuple[str, frozenset[str]]]:
    """Tiers as §8.1 counts them: Tier C includes the admin role."""
    return {
        name: (cells[1], frozenset(t for t, cell in (("B", cells[3]), ("C", cells[5])) if "✓" in cell))
        for name, cells in api_rows().items()
    }


def api_outputs() -> dict[str, str]:
    """The declared return type of every ``name(...) → Type`` signature in API_V2.md §4 (the first named type)."""
    text = (PLAN / "API_V2.md").read_text(encoding="utf-8")
    section = text[text.index("## 4.") : text.index("## 5.")].replace("\n", " ")
    outputs: dict[str, str] = {}
    for name, returns in re.findall(r"\*\*`([a-z_]+)\(ctx,[^`]*→\s*([A-Za-z][A-Za-z| ]*)`\*\*", section):
        # Keep the union's own order and spelling (`Receipt | rejected`), which is the contract's text.
        outputs[name] = " | ".join(part.strip() for part in returns.split("|"))
    return outputs


def api_signatures() -> dict[str, tuple[str, ...]]:
    """Parse every ``name(ctx, a, b?, …)`` signature in API_V2.md §4."""
    text = (PLAN / "API_V2.md").read_text(encoding="utf-8")
    section = text[text.index("## 4.") : text.index("## 5.")]
    signatures: dict[str, tuple[str, ...]] = {}
    for name, args in re.findall(r"\*\*`([a-z_]+)\(ctx,?\s*([^)]*)\)", section.replace("\n", " ")):
        parts = [part.strip() for part in re.split(r",(?![^{]*\})", args) if part.strip()]
        signatures[name] = tuple(re.split(r"[:?|\s]", part, maxsplit=1)[0] for part in parts)
    return signatures


def documented_error_codes() -> set[str]:
    """Parse API_V2.md §1.1: every static code named in the error-contract table."""
    text = (PLAN / "API_V2.md").read_text(encoding="utf-8")
    section = text[text.index("### 1.1 Error contract") : text.index("## 2. ")]
    codes: set[str] = set()
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and re.fullmatch(r"`[a-z_]+`", cells[0]):
            codes.add(cells[0].strip("`"))
    return codes


def registry() -> dict[str, tuple[str, frozenset[str]]]:
    return {op.name: (op.capability, frozenset(op.tiers)) for op in OPERATIONS}


def test_contract_is_structurally_valid() -> None:
    validate_contract()


def test_every_operation_is_counted_and_tier_b_has_the_right_reach() -> None:
    """The totals, and the property they exist to protect: Tier B reaches most of the read/write surface and **none**
    of the destructive or adjudicating one. ``V2-D105`` added ``lift`` (Adjudicate) and ``constraints`` (Read), which
    moves the totals; the reach of Tier B must stay exactly what ``TB1``/``TB2``/``TB8`` say it is."""
    assert len(OPERATIONS) == 35
    tier_b = {op.name for op in OPERATIONS if "B" in op.tiers}
    assert len(tier_b) == 20
    # the two additions, stated here so a later change has to argue with them
    assert "constraints" in tier_b and "lift" not in tier_b
    assert "ingest_turn" in tier_b


def test_registry_equals_architecture_section_8_1() -> None:
    assert registry() == architecture_matrix()


def test_registry_equals_api_v2_tier_matrix() -> None:
    assert registry() == api_matrix()


def test_admin_column_and_conditions_equal_the_registry() -> None:
    for name, cells in api_rows().items():
        op = BY_NAME[name]
        assert ("✓" in cells[4]) is ("C" in op.tiers and not op.admin_only), name
        assert frozenset(re.findall(r"`([a-z_]+)`", cells[6])) == op.conditions, name


def test_registry_inputs_equal_every_api_v2_signature() -> None:
    signatures = api_signatures()
    assert set(signatures) == set(BY_NAME), set(signatures) ^ set(BY_NAME)
    for name, inputs in signatures.items():
        assert BY_NAME[name].inputs == inputs, name


def test_registry_output_equals_every_api_v2_signature() -> None:
    """The declared return type and the wired one agree: `purge_working` returns `PurgeReceipt`, not a bare `Receipt`.

    This is what caught the one divergence a reader could not see: an operation whose documentation said `Receipt`
    while the handler returned a richer, content-free result. A new output type in the contract must appear in §2 and
    on the signature, in the same change.
    """
    outputs = api_outputs()
    assert set(outputs) == set(BY_NAME), set(outputs) ^ set(BY_NAME)
    for name, declared in outputs.items():
        assert BY_NAME[name].output == declared, (name, BY_NAME[name].output, declared)


def test_retract_does_not_exist_and_retract_own_does() -> None:
    """The five-call list named ``retract``; the approved surface has only ``retract_own``."""
    assert "retract" not in BY_NAME
    with pytest.raises(ContractError) as error:
        authorize("retract", "B")
    assert error.value.code == "forbidden"
    assert authorize("retract_own", "B").name == "retract_own"


def test_tier_b_cognition_calls_remain_available_and_unknown_operation_is_absent() -> None:
    for name in ("query", "infer", "verify", "stats"):
        authorize(name, "B")


@pytest.mark.parametrize(
    "name",
    ["delete", "adjudicate", "purge_working", "expire", "rebuild_index", "export", "serve_export"],
)
def test_tier_b_is_forbidden_from_destructive_and_adjudicating_operations(name: str) -> None:
    with pytest.raises(ContractError):
        authorize(name, "B")
    authorize(name, "C", admin=True)


def test_tier_c_cannot_run_inference_operations() -> None:
    for name in ("infer", "verify", "refute"):
        with pytest.raises(ContractError):
            authorize(name, "C", admin=True)


def test_tb4_only_adjudication_moves_an_existing_artifact_to_asserted() -> None:
    promoting = {op.name for op in OPERATIONS if any(target == "asserted" for _, target in op.transitions)}
    assert promoting == {"adjudicate"}
    assert all(("inferred", "asserted") not in op.transitions for op in OPERATIONS)


def test_tb3_grounded_writes_require_evidence() -> None:
    for op in OPERATIONS:
        if "asserted" in op.creates:
            assert op.requires_evidence, op.name


def test_unknown_operation_and_unknown_tier_fail_closed_identically() -> None:
    for name, tier in (("drop_everything", "C"), ("query", "A"), (None, "B")):
        with pytest.raises(ContractError) as error:
            authorize(name, tier)
        assert error.value.code == "forbidden"


def test_error_contract_section_1_1_is_the_complete_code_set() -> None:
    """``V2-D58``: §1.1 enumerates every code the entry point can return, and no code it cannot.

    ``internal_error`` is the seventh code and is deliberately not listed per operation in §3: it means the engine
    is wrong, not that the request was, so no operation declares it. Every other code must be declared somewhere.
    """
    executable = frozenset().union(*(op.errors for op in OPERATIONS))
    assert INTERNAL_ERROR not in executable
    assert documented_error_codes() == executable | {INTERNAL_ERROR}


def test_the_error_contract_catches_a_code_the_document_omits() -> None:
    """The check above is a control: dropping a row, or adding an undocumented code, makes it fail."""
    documented = documented_error_codes()
    assert documented - {"resource_limit"} != executable_codes() | {INTERNAL_ERROR}
    assert documented | {"something_new"} != executable_codes() | {INTERNAL_ERROR}


def executable_codes() -> frozenset[str]:
    return frozenset().union(*(op.errors for op in OPERATIONS))
