"""Provider-free, deterministic linguistic renderers for own-suite dev cases."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable

from pydantic import BaseModel

from evaluation.harness.models import IngestEvent, QuestionEvent
from research.benchmarks.own_P.generator import Scenario as PScenario
from research.benchmarks.own_U.generator import UserEvent, UserScenario, generate_suite_u

from .models import REGISTER_NAMES, Register, RenderedPScenario, RenderedUScenario


def _digest(value: BaseModel) -> str:
    """Hash the generator's strict JSON representation, including oracle-side source metadata."""
    return hashlib.sha256(value.model_dump_json().encode("utf-8")).hexdigest()


def _p_context(weather: str, shift: str, register: Register) -> str:
    if register == "conversational":
        return f"a {weather} day with an {'early' if shift == 'early' else 'late'} shift"
    if register == "formal":
        return f"a day marked by {weather} conditions and a {shift} work shift"
    if register == "concise":
        return f"{weather}, {shift} shift"
    if register == "arabic":
        shift_ar = "صباحية" if shift == "early" else "مسائية"
        weather_ar = "جافة" if weather == "dry" else "ممـطرة"
        return f"يوم {weather_ar} مع وردية {shift_ar}"
    return f"a {weather} day مع وردية {shift}"


def _p_turn(weather: str, shift: str, route: str, register: Register) -> str:
    context = _p_context(weather, shift, register)
    if register == "conversational":
        return f"It was {context}. I took the {route} route to work."
    if register == "formal":
        return f"The conditions were {context}; I travelled to work via the {route} route."
    if register == "concise":
        return f"{context}: {route} route to work."
    if register == "arabic":
        return f"كان {context}. سلكت طريق {route} إلى العمل."
    return f"It was {context}. I took the {route} route إلى work."


def _p_question(weather: str, shift: str, register: Register) -> str:
    context = _p_context(weather, shift, register)
    if register == "conversational":
        return f"For my next trip on {context}, which route would you expect me to take?"
    if register == "formal":
        return f"Given {context}, which route should be expected for my next journey?"
    if register == "concise":
        return f"Next trip, {context}: expected route?"
    if register == "arabic":
        return f"في الرحلة القادمة خلال {context}، أي طريق تتوقع أن أسلك؟"
    return f"For my next trip on {context}, which route أتوقع أن آخذ؟"


def render_p_scenario(scenario: PScenario, register: Register) -> RenderedPScenario:
    """Render one own_P scenario without changing ids, clocks, ordering, or event kinds."""
    events = []
    for event in scenario.case.events:
        if isinstance(event, IngestEvent):
            observation = next(item for item in scenario.observations if item.turn_id == event.turn.turn_id)
            turn = event.turn.model_copy(
                update={
                    "content": _p_turn(
                        observation.context.weather,
                        observation.context.shift,
                        observation.route,
                        register,
                    )
                }
            )
            events.append(event.model_copy(update={"turn": turn}))
        else:
            assert isinstance(event, QuestionEvent)
            probe = next(item for item in scenario.probes if item.question_id == event.question.question_id)
            question = event.question.model_copy(
                update={
                    "question": _p_question(probe.context.weather, probe.context.shift, register),
                }
            )
            events.append(event.model_copy(update={"question": question}))
    case = scenario.case.model_copy(update={"events": tuple(events)})
    return RenderedPScenario(
        scenario_id=scenario.scenario_id,
        render_register=register,
        source_sha256=_digest(scenario),
        case=case,
    )


def _u_content(event: UserEvent, register: Register) -> str:
    if register == "conversational":
        return f"For {event.context}, I went with {event.action}."
    if register == "formal":
        return f"In the context of {event.context}, my selected action was {event.action}."
    if register == "concise":
        return f"{event.context} → {event.action}."
    if register == "arabic":
        return f"في سياق {event.context}، اخترت الإجراء {event.action}."
    return f"بالنسبة إلى {event.context}, I went with {event.action}."


def render_u_scenario(scenario: UserScenario, register: Register) -> RenderedUScenario:
    """Render one own_U public stream while retaining its observable metadata exactly."""
    events = tuple(event.model_copy(update={"content": _u_content(event, register)}) for event in scenario.events)
    return RenderedUScenario(
        scenario_id=scenario.scenario_id,
        render_register=register,
        source_sha256=_digest(scenario),
        events=events,
    )


def render_dev_p(scenarios: Iterable[PScenario]) -> tuple[RenderedPScenario, ...]:
    """Render all supplied own_P scenarios in the five frozen registers."""
    return tuple(render_p_scenario(scenario, register) for scenario in scenarios for register in REGISTER_NAMES)


def render_dev_u(scenarios: Iterable[UserScenario]) -> tuple[RenderedUScenario, ...]:
    """Render all supplied own_U scenarios in the five frozen registers."""
    return tuple(render_u_scenario(scenario, register) for scenario in scenarios for register in REGISTER_NAMES)


def render_frozen_dev() -> tuple[tuple[RenderedPScenario, ...], tuple[RenderedUScenario, ...]]:
    """Load both frozen dev suites and render them without provider or runtime dependencies."""
    from research.benchmarks.own_P.generator import generate_suite_p

    return render_dev_p(generate_suite_p().scenarios), render_dev_u(generate_suite_u("dev").scenarios)
