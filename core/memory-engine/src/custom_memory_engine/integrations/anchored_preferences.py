"""Post-hoc English deictic date validation for the opt-in v4 decoder."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

# Limit the waiver to simple affirmative clauses. Open-ended scope classification is still the model's job.
_NOUN = r"[a-z]+(?:-[a-z]+)*(?: [a-z]+(?:-[a-z]+)*){0,2}"
_CURRENT = re.compile(
    rf"(from this week onward|starting today),? (?:I want an? {_NOUN} for my regular {_NOUN}|"
    rf"my normal {_NOUN} is an? {_NOUN})\.?",
    re.I | re.ASCII,
)
_QUALIFIED = re.compile(
    r"\b(if|unless|when|once|until|except|only if|not|never|no longer|maybe|perhaps|might|would|could|"
    r"unsure|uncertain|undecided|deciding|torn|hypothetical|possibly|potentially|tentative|tomorrow|next|later|"
    r"either|or|instead|but only)\b|n['’]t\b",
    re.I,
)


def anchored_default(
    proposals: list[Mapping], source: str | None, occurred_at: str | None, context_quotes: set[str]
) -> bool:
    """Validate one new date waiver, including any competing proposals for the normalized slot."""
    if not source or not occurred_at or _QUALIFIED.search(source):
        return False
    try:
        instant = datetime.fromisoformat(occurred_at)
        if instant.utcoffset() is None:
            return False
        day = instant.astimezone(UTC).date()
    except (ValueError, OverflowError):
        return False
    defaults = [item for item in proposals if item.get("preference_scope") == "current_default"]
    if len(defaults) != 1:
        return False
    current = defaults[0]
    quote, bounds = current.get("quote"), current.get("temporal")
    if not isinstance(quote, str) or not (match := _CURRENT.fullmatch(quote)) or source.count(quote) != 1:
        return False
    before, _, after = source.partition(quote)
    if after.strip() not in ("", "."):
        return False
    expected = day - timedelta(days=day.weekday()) if match[1].lower() == "from this week onward" else day
    if not isinstance(bounds, Mapping) or dict(bounds) != {
        "valid_from": expected.isoformat(),
        "valid_until": None,
        "basis": "explicit",
    }:
        return False
    # Require distinct, grounded prior spans. A null scope may stand aside only for a complete closed-history sentence.
    spans: list[tuple[int, int]] = []
    exception_ends: list[int] = []
    for item in proposals:
        if item is current:
            continue
        q = item.get("quote")
        if not isinstance(q, str) or not q.strip() or source.count(q) != 1 or q not in before:
            return False
        start = before.index(q)
        end = start + len(q)
        if any(start < other_end and other_start < end for other_start, other_end in spans):
            return False
        spans.append((start, end))
        if item.get("preference_scope") == "exception":
            exception_ends.append(end)
            continue
        history = item.get("temporal")
        if not (
            "preference_scope" in item
            and item["preference_scope"] is None
            and item.get("assertion_mode") == "asserted"
            and item.get("kind") == "claim"
            and item.get("um_facet") == "preference"
            and item.get("cardinality") == "single"
            and isinstance(history, Mapping)
            and history.get("valid_from") is None
            and history.get("valid_until") == day.isoformat()
            and re.fullmatch(rf"I used to prefer {_NOUN}\.?", q, re.I | re.ASCII)
            and (not before[:start].strip() or before[:start].rstrip().endswith("."))
            and (q.endswith(".") or before[end:].startswith("."))
        ):
            return False
    # Account for every earlier clause before accepting the new waiver. A clipped qualification or an
    # unclassified competing choice cannot disappear simply because the model omitted it from its proposals.
    for context in context_quotes:
        if context in before and source.count(context) == 1:
            start = before.index(context)
            spans.append((start, start + len(context)))
    cursor = 0
    for start, end in sorted(spans):
        if start < cursor or before[cursor:start].strip() not in ("", "."):
            return False
        cursor = end
    tail = before[cursor:].strip()
    return (
        tail == "."
        or (not tail and (not before.strip() or before.rstrip().endswith(".")))
        or (cursor in exception_ends and tail.lower() == ", but")
    )
