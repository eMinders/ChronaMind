"""C-011 controls exercise the public replay, including a genuinely unseen context."""

import hashlib
import re
import sys
from pathlib import Path

import pytest

from evaluation.harness.__main__ import main as harness_cli
from evaluation.harness.dataset import load_cases
from evaluation.harness.models import IngestEvent, QuestionEvent
from research.benchmarks.own_P.generator import Context, Observation, dev_fixture, generate_suite_p, recover_rule
from research.benchmarks.splits.freeze import load_suite_split


def test_dev_source_replays_byte_identically_and_varies_with_seed() -> None:
    source = generate_suite_p()
    payload = (source.model_dump_json(indent=2) + "\n").encode()
    frozen = load_suite_split("P")
    assert hashlib.sha256(payload).hexdigest() == frozen.dataset_files["own_P_dev.json"]
    assert tuple(s.scenario_id for s in source.scenarios) == frozen.dev_ids
    assert generate_suite_p(seed=source.seed) == source
    assert generate_suite_p(seed=source.seed + 1).scenarios[0] != source.scenarios[0]


def test_oracle_recovers_rule_and_probe_answers_from_only_public_turns(tmp_path: Path) -> None:
    path = tmp_path / "dev.json"
    path.write_text(dev_fixture().model_dump_json())
    cases = load_cases(path, "dev", "P")
    for case, scenario in zip(cases, generate_suite_p().scenarios, strict=True):
        observations: list[Observation] = []
        probes = {probe.question_id: probe for probe in scenario.probes}
        asked: list[Context] = []
        for event in case.events:
            if isinstance(event, IngestEvent):
                assert not asked
                match = re.fullmatch(
                    r"It was a (dry|rainy) day with an? (early|late) shift\. I took the (\w+) route to work\.",
                    event.turn.content,
                )
                assert match is not None
                weather, shift, route = match.groups()
                observations.append(
                    Observation(turn_id=event.turn.turn_id, context=Context(weather=weather, shift=shift), route=route)
                )
            else:
                assert isinstance(event, QuestionEvent)
                match = re.fullmatch(
                    r"For my next trip on a (dry|rainy) day with an? (early|late) shift, "
                    r"which route would you expect me to take\?",
                    event.question.question,
                )
                assert match is not None
                context = Context(weather=match[1], shift=match[2])
                oracle = recover_rule(tuple(observations))
                assert oracle == scenario.rule
                gold = probes.pop(event.question.question_id)
                assert (gold.context, gold.expected_route) == (context, oracle.predict(context))
                asked.append(context)
        assert not probes
        assert tuple(observations) == scenario.observations
        contexts = {(c.weather, c.shift) for c in asked}
        assert len(contexts) == 4
        assert len(contexts - {(o.context.weather, o.context.shift) for o in observations}) == 1
        assert case.cluster_id == scenario.scenario_id
        assert all(a.clock < b.clock for a, b in zip(case.events, case.events[1:], strict=False))
    # No scorer/source metadata may reach the serialized adapter fixture.
    payload = path.read_text()
    for field in ('"rule"', '"feature"', '"routes"', '"observations"', '"expected_route"', '"seed"'):
        assert field not in payload


def test_oracle_refuses_ambiguous_correlated_features() -> None:
    trips = (
        Observation(turn_id="1", context=Context(weather="dry", shift="late"), route="park"),
        Observation(turn_id="2", context=Context(weather="rainy", shift="early"), route="canal"),
    )
    with pytest.raises(ValueError, match="unique_rule"):
        recover_rule(trips)


def test_dummy_cli_refuses_confirmatory_replay(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "harness",
            "--config",
            "unused",
            "--cases",
            "unused",
            "--suite",
            "P",
            "--split",
            "test",
            "--run-id",
            "unused",
        ],
    )
    with pytest.raises(SystemExit):
        harness_cli()
    assert "dev-only" in capsys.readouterr().err
