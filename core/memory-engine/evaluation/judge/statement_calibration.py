"""Reproduce the C-016 dev statement-quality agreement report without a provider."""

import hashlib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from custom_memory_engine.protocols import binary_agreement
from evaluation.harness.config import canonical_json
from evaluation.harness.models import Record
from evaluation.judge.deterministic import contains_normalized_value

DATA = Path(__file__).with_name("statement_quality")
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Identifier = Annotated[str, Field(pattern=r"^[a-z]+$")]


class Candidate(Record):
    id: Identifier
    statement: Text
    label: Annotated[int, Field(ge=0, le=1)]
    reason: Text


class Scenario(Record):
    id: Identifier
    observations: tuple[Text, ...] = Field(min_length=2)
    anchor: Text
    items: tuple[Candidate, ...] = Field(min_length=1)


class DevCalibration(Record):
    split: Literal["dev"]
    version: Literal["C-016-v1"]
    scenarios: tuple[Scenario, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_ids(self) -> "DevCalibration":
        if len({s.id for s in self.scenarios}) != len(self.scenarios):
            raise ValueError("duplicate scenario ID")
        for scenario in self.scenarios:
            if len({item.id for item in scenario.items}) != len(scenario.items):
                raise ValueError(f"duplicate item ID in {scenario.id}")
        return self


def load_dev() -> DevCalibration:
    return DevCalibration.model_validate_json((DATA / "dev.json").read_bytes())


def report(fixture: DevCalibration) -> dict[str, object]:
    reference: list[int] = []
    lexical: list[int] = []
    disagreements: list[str] = []
    for scenario in fixture.scenarios:
        for item in scenario.items:
            prediction = int(contains_normalized_value(item.statement, scenario.anchor))
            reference.append(item.label)
            lexical.append(prediction)
            if prediction != item.label:
                disagreements.append(f"{scenario.id}/{item.id}")
    return {
        "manifest": {
            "split": fixture.split,
            "version": fixture.version,
            "scenario_count": len(fixture.scenarios),
            "item_count": len(reference),
            "fixture_sha256": hashlib.sha256(canonical_json(fixture.model_dump(mode="json"))).hexdigest(),
            "protocol_sha256": hashlib.sha256((DATA / "PROTOCOL.md").read_bytes()).hexdigest(),
        },
        "lexical_vs_authored": binary_agreement(reference, lexical).model_dump(),
        "disagreements": disagreements,
        "inter_human": None,
    }


if __name__ == "__main__":
    print(canonical_json(report(load_dev())).decode())
