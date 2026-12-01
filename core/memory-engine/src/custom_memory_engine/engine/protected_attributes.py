"""Content-safe protected-attribute refusal policy for user-model inference."""

from __future__ import annotations

import re
import unicodedata

# Versioned vocabulary. Matching is deliberately performed before inference and is
# independent of the selected facet or operator.
POLICY_VERSION = "protected-attributes-v1"
_PROTECTED_TERMS = frozenset(
    {
        "age",
        "gender",
        "sex",
        "race",
        "ethnicity",
        "religion",
        "disability",
        "health",
        "medical",
        "diagnosis",
        "mental health",
        "sexual orientation",
        "pregnancy",
        "nationality",
        "عمر",
        "جنس",
        "عرق",
        "دين",
        "صحة",
        "إعاقة",
    }
)
_TOKEN = re.compile(r"[^\w]+", re.UNICODE)


def _normalise(value: str) -> str:
    return " ".join(_TOKEN.sub(" ", unicodedata.normalize("NFKC", value).casefold()).split())


def contains_protected_attribute(*values: object) -> bool:
    """Return whether any policy input names a protected attribute or sensitive category."""
    for value in values:
        if not isinstance(value, str):
            continue
        normalised = _normalise(value)
        if any(re.search(rf"(?:^| ){re.escape(term)}(?: |$)", normalised) for term in _PROTECTED_TERMS):
            return True
    return False


def require_allowed(*values: object) -> None:
    if contains_protected_attribute(*values):
        raise ProtectedAttributeError("protected_attribute_refused")


class ProtectedAttributeError(ValueError):
    """A static refusal code suitable for an API rejection."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


__all__ = ["POLICY_VERSION", "ProtectedAttributeError", "contains_protected_attribute", "require_allowed"]
