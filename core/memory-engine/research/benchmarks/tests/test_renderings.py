"""UM-016 equivalence and replay controls for linguistic renderings."""

from collections import defaultdict

from evaluation.harness.models import IngestEvent, QuestionEvent
from research.benchmarks.own_P.generator import generate_suite_p
from research.benchmarks.own_U.generator import generate_suite_u
from research.benchmarks.renderings import REGISTER_NAMES, render_dev_p, render_dev_u
from research.benchmarks.renderings.manifest import check_manifest


def test_each_own_p_dev_scenario_has_five_deterministic_registers() -> None:
    source = generate_suite_p()
    first = render_dev_p(source.scenarios)
    second = render_dev_p(source.scenarios)

    assert first == second
    assert len(first) == len(source.scenarios) * len(REGISTER_NAMES)
    grouped = defaultdict(list)
    for rendering in first:
        grouped[rendering.scenario_id].append(rendering)
    for scenario in source.scenarios:
        variants = grouped[scenario.scenario_id]
        assert tuple(item.render_register for item in variants) == REGISTER_NAMES
        assert all(item.source_sha256 == variants[0].source_sha256 for item in variants)
        for variant in variants:
            assert len(variant.case.events) == len(scenario.case.events)
            for original, rendered in zip(scenario.case.events, variant.case.events, strict=True):
                assert original.kind == rendered.kind
                assert original.clock == rendered.clock
                if isinstance(original, IngestEvent) and isinstance(rendered, IngestEvent):
                    assert original.turn.model_copy(update={"content": rendered.turn.content}) == rendered.turn
                    assert original.turn.turn_id == rendered.turn.turn_id
                    assert original.turn.user_id == rendered.turn.user_id
                if isinstance(original, QuestionEvent) and isinstance(rendered, QuestionEvent):
                    assert original.question.question_id == rendered.question.question_id
                    assert original.question.user_id == rendered.question.user_id


def test_each_own_u_rendering_preserves_observable_labels_and_temporal_order() -> None:
    source = generate_suite_u("dev")
    first = render_dev_u(source.scenarios)
    second = render_dev_u(source.scenarios)

    assert first == second
    assert len(first) == len(source.scenarios) * len(REGISTER_NAMES)
    source_by_id = {scenario.scenario_id: scenario for scenario in source.scenarios}
    for rendering in first:
        original = source_by_id[rendering.scenario_id]
        assert tuple(event.event_id for event in rendering.events) == tuple(
            event.event_id for event in original.events
        )
        assert tuple(event.turn_index for event in rendering.events) == tuple(
            event.turn_index for event in original.events
        )
        assert tuple(event.occurred_at for event in rendering.events) == tuple(
            event.occurred_at for event in original.events
        )
        assert tuple(event.context for event in rendering.events) == tuple(event.context for event in original.events)
        assert tuple(event.action for event in rendering.events) == tuple(event.action for event in original.events)
        assert tuple(event.explicit_facet for event in rendering.events) == tuple(
            event.explicit_facet for event in original.events
        )
        assert all("latent_user" not in event.model_dump_json() for event in rendering.events)


def test_registers_are_linguistically_distinct_without_changing_event_structure() -> None:
    p = render_dev_p(generate_suite_p().scenarios[:1])
    u = render_dev_u(generate_suite_u("dev", scenario_count=1).scenarios)
    first_turns = [
        next(event.turn.content for event in item.case.events if isinstance(event, IngestEvent)) for item in p
    ]
    assert len(set(first_turns)) == len(REGISTER_NAMES)
    assert len({item.events[0].content for item in u}) == len(REGISTER_NAMES)
    arabic = next(item for item in p if item.render_register == "arabic")
    mixed = next(item for item in p if item.render_register == "code_switched")
    assert any("طريق" in event.turn.content for event in arabic.case.events if isinstance(event, IngestEvent))
    assert any(
        "route" in event.turn.content and "إلى" in event.turn.content
        for event in mixed.case.events
        if isinstance(event, IngestEvent)
    )


def test_um016_manifest_is_current() -> None:
    check_manifest()
