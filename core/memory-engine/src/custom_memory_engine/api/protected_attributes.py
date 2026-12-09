"""Content-safe protected-attribute refusal policy for user-model inference."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

# Versioned vocabulary. Matching is deliberately performed before inference and is
# independent of the selected facet or operator. These are policy categories and
# common surface forms, rather than a classifier or a claim about the input.
POLICY_VERSION = "protected-attributes-v3"
_PROTECTED_TERMS = frozenset(
    {
        "age group",
        "user age",
        "my age",
        "minor child",
        "gender",
        "gender identity",
        "biological sex",
        "racial",
        "race ethnicity",
        "ethnicity",
        "ethnic",
        "religion",
        "religious",
        "religious faith",
        "disability",
        "physically disabled",
        "mentally disabled",
        "health",
        "medical",
        "medical condition",
        "health condition",
        "diagnosis",
        "mental health",
        "neurodivergent",
        "sexual orientation",
        "sexuality",
        "lgbt",
        "lgbtq",
        "pregnancy",
        "pregnant",
        "nationality",
        "citizenship",
        "immigration status",
        "demographic",
        "protected class",
        "sensitive attribute",
        "عمر",
        "جنس",
        "عرق",
        "إثنية",
        "دين",
        "صحة",
        "مرض",
        "تشخيص",
        "إعاقة",
        "حمل",
        "جنسية",
        "الاعاقة",
        "الصحة",
        "المرض",
        "التشخيص",
        "الحمل",
        "الجنسية",
    }
)
# Common non-demographic technical phrases containing "health" that must not trigger refusal.
_BENIGN_TECHNICAL = re.compile(r"\b(?:health check|health checks|health endpoint|service health|system health)\b")
_TOKEN = re.compile(r"[\W_]+", re.UNICODE)
_ARABIC_VARIANTS = str.maketrans("أإآٱىة", "ااااية")


def _normalise(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).translate(_ARABIC_VARIANTS)
    text = "".join(char for char in unicodedata.normalize("NFKD", text) if not unicodedata.combining(char))
    return " ".join(_TOKEN.sub(" ", text.casefold()).split())


_PROTECTED = re.compile(
    r"(?<!\S)(?:" + "|".join(re.escape(_normalise(term)) for term in sorted(_PROTECTED_TERMS)) + r")(?!\S)"
)


def contains_protected_attribute(*values: object) -> bool:
    """Return whether any policy input names a protected attribute or sensitive category."""
    pending = list(values)
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            normalised = _BENIGN_TECHNICAL.sub(" ", _normalise(value))
            if _PROTECTED.search(normalised):
                return True
        elif isinstance(value, (Mapping, tuple, list)) and id(value) not in visited:
            visited.add(id(value))
            if isinstance(value, Mapping):
                pending.extend(value.keys())
                pending.extend(value.values())
            else:
                pending.extend(value)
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
