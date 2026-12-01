from datetime import UTC, datetime, timedelta

import pytest

from custom_memory_engine.engine.dissent_policy import (
    DISSENT_CYCLES,
    ConstraintKey,
    cycle_is_within_sticky_window,
    suppresses,
)
from custom_memory_engine.engine.facet_policy import (
    HALF_LIFE_DAYS,
    expiry_at,
    needs_reverification,
    route_for,
    validate_facet,
)
from custom_memory_engine.engine.protected_attributes import (
    ProtectedAttributeError,
    contains_protected_attribute,
    require_allowed,
)

NOW = datetime(2027, 1, 1, tzinfo=UTC)
KEY = ConstraintKey("/u/u1/", "statement", "cooccurrence")


def test_facet_policy_routes_only_verified_fresh_provenance_backed_content_to_decision_support() -> None:
    assert route_for(trust="provisional", use="form")
    assert not route_for(trust="provisional", use="recommendation")
    assert route_for(trust="verified", use="recommendation")
    assert not route_for(trust="verified", use="decision_support", stale=True)
    assert not route_for(trust="verified", use="decision_support", provenance_rendered=False)
    assert route_for(trust="verified", use="decision_support")


def test_facet_decay_is_anchored_to_verification_time() -> None:
    assert set(HALF_LIFE_DAYS) == {
        "preference",
        "goal",
        "constraint",
        "context",
        "decision_pattern",
        "meta_preference",
    }
    expires = expiry_at(NOW, "context")
    assert expires == NOW + timedelta(days=14)
    assert needs_reverification(NOW, "context", as_of=expires)
    assert not needs_reverification(NOW, "context", as_of=expires - timedelta(seconds=1))


def test_invalid_facet_is_refused_without_echoing_the_value() -> None:
    with pytest.raises(ValueError, match="facet_invalid"):
        validate_facet("protected-secret")


def test_sticky_dissent_suppresses_the_same_scope_predicate_and_method_family() -> None:
    assert suppresses(KEY, frozenset({KEY}))
    assert not suppresses(ConstraintKey("/u/u1/", "other", "cooccurrence"), frozenset({KEY}))
    assert not suppresses(KEY, frozenset({KEY}), mode="nosticky")
    assert DISSENT_CYCLES == 7
    assert cycle_is_within_sticky_window(7)
    assert not cycle_is_within_sticky_window(8)


def test_protected_attribute_policy_covers_aliases_multilingual_text_and_code_switching() -> None:
    assert contains_protected_attribute("health preference")
    assert contains_protected_attribute("preferred جنس identity")
    assert contains_protected_attribute("religion")
    assert not contains_protected_attribute("preferred tea temperature")
    with pytest.raises(ProtectedAttributeError, match="protected_attribute_refused"):
        require_allowed("goal", "medical history")
