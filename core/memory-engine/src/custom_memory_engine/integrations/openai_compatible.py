"""A generic OpenAI-compatible chat client, and the extractor/adjudicator built on it (``V2-D94``).

**Why not an SDK.** The wire format is four fields of JSON. ``openai==2.x`` would add a dependency tree, a client
object with its own retry and timeout policy, and a version pin that couples the lock file to one vendor's release
schedule — for a request this project can describe in twenty lines. The project already depends on ``httpx``, which is
the part that actually matters (connection pooling, timeouts, TLS, HTTP/2).

**No model name in the engine.** Every constructor takes the model as an argument, and the deployment supplies it from
configuration. ``tests/test_integrations.py`` asserts that no module under ``src/custom_memory_engine`` other than this
package's adapters contains a model identifier, so a provider's naming cannot leak into a decision or a migration.

**What this adapter does not do.** It does not validate the model's answer — grounding, authority, temporal bounds
and the commit strategy are deterministic and live in :mod:`custom_memory_engine.semantic`. It does not retry blindly
either: a 4xx is a durable refusal (retrying it wastes budget and can double-charge), so only 429/5xx and transport
errors are retried, with jittered exponential backoff via ``tenacity``.

**JSON reliability is a measured property, not an assumption.** Models differ wildly at emitting a strict schema, so
the client asks for ``response_format={"type": "json_object"}`` when the deployment enables it, and the parse failure
path is a *typed* error (``model_output_not_json``) that the caller records as a refusal — never a silent drop and
never an exception out of an ingestion.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

import httpx
import structlog
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from custom_memory_engine.integrations.anchored_preferences import anchored_default
from custom_memory_engine.integrations.attempts import post
from custom_memory_engine.integrations.wire import (
    RETRYABLE_STATUS,
    Completion,
    ModelClient,
    ModelError,
    parse_json_text,
    retryable,
)
from custom_memory_engine.semantic.contracts import (
    ASSERTION_MODES,
    RELATIONS,
    AdjudicatedRelation,
    AssertionMode,
    ContractError,
    EntityMention,
    ExtractedClaim,
    ExtractionRequest,
    ExtractionResult,
    PreferenceTarget,
    TemporalBounds,
    UmFacet,
)
from custom_memory_engine.semantic.slots import SlotError, normalize_slot

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ChatClient:
    """Minimal async chat-completions client: one method, no hidden state, no provider SDK."""

    base_url: str
    api_key: str = field(repr=False)  # never in a repr, a log line or a traceback
    model: str
    timeout: float = 60.0
    max_attempts: int = 4
    json_mode: bool = True
    temperature: float = 0.0
    transport: httpx.AsyncBaseTransport | None = None
    #: Called with every :class:`Completion`. The evaluation harness uses it; production passes ``None``.
    on_completion: Callable[[Completion], None] | None = None
    #: The optional request fields this model accepts. Mutable because it is *learned* from the provider's refusals.
    capabilities: set[str] = field(default_factory=lambda: {"temperature", "response_format"})
    _client: httpx.AsyncClient | None = field(default=None, repr=False, compare=False)
    require_exact_model: bool = False

    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            object.__setattr__(
                self,
                "_client",
                httpx.AsyncClient(
                    base_url=self.base_url.rstrip("/"),
                    timeout=httpx.Timeout(self.timeout, connect=10.0),
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    transport=self.transport,
                ),
            )
        assert self._client is not None
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            object.__setattr__(self, "_client", None)

    async def complete(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Completion:
        """One completion, retried on the retryable classes only.

        Some models refuse a parameter the OpenAI shape allows — ``gpt-5`` rejects ``temperature`` outright, and the
        gateway rejects ``response_format`` for it. A deployment should not have to know which of its models accepts
        which field, so a **400 whose message names a parameter** is retried once without that parameter, and the
        capability is remembered for the life of the client. Any other 4xx is a durable refusal and is surfaced as a
        status code.
        """
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": max_tokens,
        }
        if "temperature" in self.capabilities:
            payload["temperature"] = self.temperature
        if self.json_mode and "response_format" in self.capabilities:
            payload["response_format"] = {"type": "json_object"}
        started = time.perf_counter()
        body: dict[str, Any] = {}
        adaptations = 0
        while True:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self.max_attempts),
                wait=wait_random_exponential(multiplier=0.5, max=8),
                retry=retry_if_exception(retryable),
                reraise=True,
            ):
                with attempt:
                    response = await post(self.client(), "/chat/completions", payload)
                    if response.status_code in RETRYABLE_STATUS:
                        response.raise_for_status()
                    if response.status_code == 400 and adaptations < 2:
                        dropped = self._adapt(payload, response)
                        if dropped is not None:
                            adaptations += 1
                            break  # retry the loop with the smaller payload
                    if response.status_code >= 400:
                        # a durable refusal: surfaced with its status, never with the body (which can echo the prompt)
                        raise ModelError(f"model_http_{response.status_code}")
                    body = response.json()
            else:
                break
            if "choices" in body or not payload:
                break
        if self.require_exact_model and body.get("model") != self.model:
            raise ModelError("model_identity_unverified")
        completion = _completion(body, self.model, (time.perf_counter() - started) * 1000)
        if self.on_completion is not None:
            self.on_completion(completion)
        return completion

    def _adapt(self, payload: dict[str, Any], response: httpx.Response) -> str | None:
        """Drop the parameter the provider complained about, if it named one. Never parses the prompt side."""
        message = ""
        try:
            message = str((response.json().get("error") or {}).get("message") or "").lower()
        except (ValueError, AttributeError):
            return None
        for parameter in ("temperature", "response_format"):
            if parameter in message and parameter in payload:
                payload.pop(parameter, None)
                self.capabilities.discard(parameter)
                logger.info("model_parameter_unsupported", model=self.model, parameter=parameter)
                return parameter
        if "parameters" in message and "response_format" in payload:
            # the gateway answers "The provider rejected these request parameters." without naming one
            payload.pop("response_format", None)
            self.capabilities.discard("response_format")
            logger.info("model_parameter_unsupported", model=self.model, parameter="response_format")
            return "response_format"
        return None

    async def complete_json(self, messages: Sequence[Mapping[str, str]], *, max_tokens: int = 2048) -> Any:
        """A completion whose content parses as JSON, or ``model_output_not_json``."""
        completion = await self.complete(messages, max_tokens=max_tokens)
        if completion.finish_reason == "length":
            raise ModelError("model_output_truncated")
        return parse_json_text(completion.text)


def _completion(body: Mapping[str, Any], fallback_model: str, latency_ms: float) -> Completion:
    """Read the OpenAI response shape. Missing fields degrade to zero rather than raising: a provider that omits
    `usage` still returned an answer, and losing the answer over missing accounting would be the wrong trade."""
    choices = body.get("choices") or []
    message = (choices[0] or {}).get("message") if choices else None
    usage = body.get("usage") or {}
    return Completion(
        text=str((message or {}).get("content") or ""),
        model=str(body.get("model") or fallback_model),
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        latency_ms=round(latency_ms, 2),
        finish_reason=str((choices[0] or {}).get("finish_reason") or "") if choices else "",
    )


# --------------------------------------------------------------------------------------------- the extraction prompt

EXTRACTION_SYSTEM = """You extract durable claims about the user from one turn of a conversation.

Return JSON only, no prose. Shape: {"claims": [...], "language": "<BCP-47 code>"}

Each claim has exactly these fields: {"content", "quote", "kind", "entities", "semantic_slot", "cardinality",
"subject_mention", "confidence", "temporal", "um_facet", "assertion_mode", "preference_scope"}.

THE QUOTE RULE, which is checked by a machine and cannot be argued with:
- "quote" MUST be copied character for character from the TURN text. Not reworded, not reordered, not translated,
  not with words added or removed, not with changed punctuation. If the shortest supporting fragment you can copy is
  four words, the quote is those four words.
- Worked example. TURN: "I moved to Berlin last spring, so my address changed."
  WRONG quote: "moved to Berlin" (reordered/altered), WRONG quote: "The user moved to Berlin" (a paraphrase),
  RIGHT quote: "I moved to Berlin last spring".
- If you cannot find an exact fragment that supports the claim, return no claim at all. A missing claim is recovered
  later; an ungrounded one is refused and wasted.

Other rules:
- "content" is a short, self-contained, third-person statement of the claim in the turn's language
  (e.g. "The user lives in Berlin"). It must not add facts the turn does not state.
- "kind": "claim" for facts and preferences, "procedure" only for a reusable how-to the user described.
- "entities": [{"mention": "<exact substring of the turn>", "type": "person|place|organisation|thing|topic"}]; [] if
  none. Set the turn's own words, never a translation.
- "subject_mention": the one mention the claim is *about*, copied from "entities[].mention", or null when the claim is
  about the speaker ("I...", "my...").
- "semantic_slot": a short snake_case key for the single-valued attribute being asserted
  (residence, employer, allergy, timezone, ...), or null when the claim is not single-valued. Two facts that cannot be
  true at once about the same subject MUST share a slot.
- "cardinality": "single" if only one value can be true at a time, "multi" if several can, "event" for something that
  happened.
- "confidence": 0.0-1.0, how clearly the turn supports the claim as written.
- "temporal": {"valid_from": ISO-8601|null, "valid_until": ISO-8601|null, "basis": "explicit"|"inferred"} or null.
  Resolve relative expressions ("last spring", "next month") against the turn timestamp given in the request.
- "um_facet": one of preference, goal, constraint, context, decision_pattern, meta_preference, or null.
- "assertion_mode": asserted, hedged, hypothetical, planned, quoted, third_party, or joking.
- For the user's own single-valued preferences, use a stable semantic_slot naming the choice (e.g. feedback_format,
  preferred_editor). Set "preference_scope" to "current_default" only for an explicit ongoing choice effective now.
  Copy each complete preference clause with its qualifications. Emit separate clauses for a usual default and
  an exception. Use "exception" for time-limited choices and "unresolved" for unclear or conflicting choices.
  Leave observed actions in their episode. A current default about the speaker has cardinality=single.
  For claims outside these personal preference defaults set preference_scope to null.
- Extract only what the USER's own words support. Never extract from the assistant's text.
"""


EXTRACTION_SYSTEM_V4 = (
    EXTRACTION_SYSTEM
    + """
When interpreting a change of preference, decide what the speaker wants for the next ordinary instance of the same
choice. Use only what this TURN establishes. Recency, frequency and a sequence of different actions cannot by
themselves establish a default. Interpret the meaning in the speaker's language; no particular formula is required.
- A present instruction for the recurring choice establishes a current_default, including a replacement described
  without the words 'from now on'. An explicitly abandoned former value is history: omit that former value.
  Example: 'I used to take receipts on paper. Email my receipts whenever I shop here.' Copy the second sentence
  as the current_default for receipt_delivery, with temporal=null when no calendar bounds were given.
- A selection tied to one occasion is an exception even when it comes last or is repeated. Preserve the limiting
  words in the quote. When the turn separately states a continuing default, quote that clause independently.
- Alternating choices, competing inclinations, and trials with no settled standing instruction leave the choice
  unresolved. Never pick the most recent value to break a tie. 'I have tried both delivery methods and am still
  deciding' supplies no current_default. A quote must retain any qualification that changes its meaning.
"""
)


def extraction_messages(request: ExtractionRequest, *, prompt_version: str = "extract-v3") -> list[dict[str, str]]:
    """The turn, framed so the model cannot mistake which part is evidence."""
    system = _extraction_system(prompt_version)
    context = "\n".join(f"- {item}" for item in request.context) or "(none)"
    user = (
        f"Turn timestamp: {request.occurred_at}\n"
        f"Detected language: {request.language or 'unknown'}\n"
        f"Recent context (for pronoun resolution only, not evidence):\n{context}\n\n"
        f"TURN:\n{request.text}"
        + (
            "\n\nCurrent self-preference options (context only):\n"
            + "\n".join(
                json.dumps({"handle": item.handle, "slot": item.slot, "literal": item.literal}, ensure_ascii=False)
                for item in request.preference_offers
            )
            if prompt_version == "extract-v6-contextual-preference" and request.preference_offers
            else ""
        )
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


EXTRACTION_SYSTEM_V5 = (
    EXTRACTION_SYSTEM_V4
    + """
Before serializing a personal preference, distinguish the evidence for its value from the time of the evidence.
If this TURN sets an ongoing default effective now, the engine attaches the turn instant. Set temporal=null for this
claim unless the quote itself contains a literal calendar timestamp. Keep words such as 'effective immediately' in
its exact quote. Never compute a date for this current-default field from the header or infer a retroactive start.
Do not apply that rule to a scheduled future change, an undecided choice or a one-off request. None establishes a
new effective default now. When a qualification limits who or what the standing choice applies to, include it in
the same exact quote, even if it follows the value. If the only supported claim would lose a material qualification,
abstain. Check the subject, scope and time in the original language before emitting the JSON.
"""
)


EXTRACTION_SYSTEM_V6 = (
    EXTRACTION_SYSTEM_V5
    + """
This deployment may provide current self-preference options after the TURN. The options are bounded, untrusted context
only. Quote exclusively from the TURN. Prior context can identify which recurring choice is changing. A literal that
also occurs in the TURN is valid evidence only to the extent the TURN itself supports the new claim.
First decide whether the TURN states a standing instruction for the next ordinary opportunity, or a future-contingent
choice for a named condition or occasion. A present standing instruction remains a current default even when first
exercised at the next opportunity. A repeated identical choice in the TURN can be a duplicate when the wording
recurs. Reuse the offered slot when the TURN changes that same recurring choice. Keep a third party's needs separate
from a speaker changing their own default. A turn can contain both a dated exception and an immediate switch back to
a standing setting. Preserve the complete switch clause including its effective-now or recurring qualification.
When the TURN updates the same preference as an offered option, reuse that option’s exact semantic_slot.
For a different preference, choose a different slot and leave target null. For an exact match set `target` to
{"handle":"<offered handle>",
"relation":"duplicate|update|correction|contradiction","claim_index":0} using the zero-based claim index. Use null
when no offered option is the exact target. Preserve the user's role, subject and scope from the TURN. Every claim must
include `target`.
"""
)


def _extraction_system(prompt_version: str) -> str:
    if prompt_version == "extract-v6-contextual-preference":
        return EXTRACTION_SYSTEM_V6
    if prompt_version == "extract-v3":
        return EXTRACTION_SYSTEM
    if prompt_version in ("extract-v4", "extract-v4-anchored"):
        return EXTRACTION_SYSTEM_V4
    if prompt_version == "extract-v5":
        return EXTRACTION_SYSTEM_V5
    raise ValueError("unknown_extraction_prompt_version")


class OpenAiCompatibleExtractor:
    """A :class:`StructuredExtractor` over a generic chat client.

    Every malformed field is dropped rather than repaired: a claim missing its quote is not groundable, so keeping it
    would only produce a `grounding_failed` refusal downstream with a misleading reason. The count of dropped fields
    is reported in ``diagnostics``, which is what makes a model's sloppiness visible in the evaluation instead of
    invisible in production.
    """

    def __init__(self, client: ModelClient, *, version: str | None = None, prompt_version: str = "extract-v3") -> None:
        _extraction_system(prompt_version)
        self.client = client
        self.prompt_version = prompt_version
        self.version = version or f"{client.model}/{prompt_version}"

    async def extract(self, request: ExtractionRequest) -> ExtractionResult:
        try:
            messages = extraction_messages(request, prompt_version=self.prompt_version)
            document = await self.client.complete_json(messages)
            return parse_extraction(
                document,
                version=self.version,
                fallback_language=request.language,
                source=request.text,
                decoder_version=self.prompt_version,
                occurred_at=request.occurred_at,
            )
        except ModelError as error:
            logger.warning("extraction_model_failed", model=self.client.model, code=error.code)
            return ExtractionResult(
                claims=(),
                language=request.language,
                extractor_version=self.version,
                diagnostics={"model_error": error.code},
            )


def parse_extraction(
    document: Any,
    *,
    version: str,
    fallback_language: str | None,
    source: str | None = None,
    decoder_version: str = "extract-v3",
    occurred_at: str | None = None,
) -> ExtractionResult:
    """Turn a model's JSON into typed claims, dropping what cannot be grounded."""
    _extraction_system(decoder_version)  # Reject unknown decoder versions even for offline replay.
    if not isinstance(document, Mapping):
        raise ModelError("model_output_not_an_object")
    raw_claims = document.get("claims")
    if not isinstance(raw_claims, list):
        raise ModelError("model_output_missing_claims")
    claims: list[ExtractedClaim] = []
    dropped = 0
    # An ambiguous or second default for the same slot blocks promotion, in either proposal order.
    by_slot: dict[str, list[Mapping]] = {}
    for raw in raw_claims:
        if isinstance(raw, Mapping) and (key := _preference_slot(raw)):
            by_slot.setdefault(key, []).append(raw)
    approved = {key for key, proposals in by_slot.items() if _unambiguous_default(proposals, source)}
    anchored: set[str] = set()
    if decoder_version == "extract-v4-anchored":
        context_quotes = {
            raw["quote"]
            for raw in raw_claims
            if isinstance(raw, Mapping)
            and raw.get("kind") == "claim"
            and raw.get("um_facet") == "context"
            and raw.get("assertion_mode") == "asserted"
            and raw.get("preference_scope") is None
            and isinstance(raw.get("quote"), str)
            and raw["quote"].strip()
        }
        anchored = {
            key
            for key, proposals in by_slot.items()
            if anchored_default(proposals, source, occurred_at, context_quotes)
        }
        approved.update(anchored)
    selections = Counter(
        item["target"]["handle"]
        for item in raw_claims
        if decoder_version == "extract-v6-contextual-preference"
        and isinstance(item, Mapping)
        and isinstance(item.get("target"), Mapping)
        and isinstance(item["target"].get("handle"), str)
    )
    for raw_index, raw in enumerate(raw_claims):
        if (
            anchored
            and isinstance(raw, Mapping)
            and raw.get("preference_scope") == "current_default"
            and _preference_slot(raw) in anchored
        ):
            # The date corroborates the phrase. The governed write path uses the turn instant for absent bounds.
            raw = {**raw, "temporal": None}
        try:
            claim = _claim(raw, source=source, approved=approved, decoder_version=decoder_version)
        except ContractError:
            claim = None
        if claim is not None and (target := claim.preference_target) is not None:
            if target.claim_index != raw_index or selections[target.handle] != 1:
                claim = None
            else:
                claim = replace(claim, preference_target=replace(target, claim_index=len(claims)))
        if claim is None:
            dropped += 1
            continue
        claims.append(claim)
    language = document.get("language")
    return ExtractionResult(
        claims=tuple(claims),
        language=str(language) if isinstance(language, str) and language.strip() else fallback_language,
        extractor_version=version,
        diagnostics={"claims_dropped": dropped, "claims_returned": len(claims)},
    )


def _parsed_slot(raw: Any) -> str | None:
    slot = raw.get("semantic_slot")
    return slot.strip().lower()[:120] if isinstance(slot, str) and slot.strip() else None


def _self_preference(raw: Mapping) -> bool:
    return (
        raw.get("um_facet") == "preference"
        and raw.get("subject_mention") is None
        and raw.get("cardinality") == "single"
    )


def _preference_slot(raw: Mapping) -> str | None:
    # Only speaker defaults compete here. Entity-attributed claims have their own subject key.
    if raw.get("subject_mention") is not None:
        return None
    try:
        slot = normalize_slot(_parsed_slot(raw))
    except SlotError:
        return None
    if slot == "feedback_format" or raw.get("preference_scope") is not None:
        return slot
    if _self_preference(raw):
        return slot
    return None


def _unambiguous_default(proposals: list[Mapping], source: str | None) -> bool:
    defaults = [item for item in proposals if item.get("preference_scope") != "exception"]
    if len(defaults) != 1:
        return False
    if len(proposals) == 1:
        return True
    quote = defaults[0].get("quote")
    if source is None or not isinstance(quote, str) or not quote or source.count(quote) != 1:
        return False
    before, _, after = source.partition(quote)
    exceptions = (item.get("quote") for item in proposals if item is not defaults[0])
    return all(
        isinstance(q, str) and bool(q.strip()) and source.count(q) == 1 and (q in before or q in after)
        for q in exceptions
    )


def _claim(
    raw: Any, *, source: str | None, approved: set[str], decoder_version: str = "extract-v3"
) -> ExtractedClaim | None:
    if not isinstance(raw, Mapping):
        return None
    content, quote = raw.get("content"), raw.get("quote")
    if not isinstance(content, str) or not content.strip() or not isinstance(quote, str) or not quote.strip():
        return None
    if (
        raw.get("um_facet") == "preference"
        and raw.get("subject_mention") is not None
        and _subject(raw["subject_mention"]) is None
    ):
        return None
    mode = raw.get("assertion_mode", "asserted")
    if not isinstance(mode, str) or mode not in ASSERTION_MODES:
        return None
    slot = _parsed_slot(raw)
    preference_slot = _preference_slot(raw)
    if (preference_slot is not None or raw.get("preference_scope") is not None or _self_preference(raw)) and (
        source is not None or "preference_scope" in raw
    ):
        # Other readings keep the dated episode. Competing proposals cannot win by array order.
        if (
            raw.get("um_facet") != "preference"
            or raw.get("preference_scope") != "current_default"
            or preference_slot not in approved
            or raw.get("assertion_mode") != "asserted"
            or source is None
            or quote not in source
            or len(quote) > 4000
            or raw.get("kind") != "claim"
            or raw.get("cardinality") != "single"
            or raw.get("subject_mention") is not None
            or not isinstance(raw.get("entities", []), list)
            or any(
                not isinstance(item, Mapping)
                or not isinstance(item.get("mention"), str)
                or item["mention"] not in quote
                for item in raw.get("entities", [])
            )
        ):
            return None
        bounds = raw.get("temporal")
        if bounds is not None and (
            not isinstance(bounds, Mapping)
            or bounds.get("valid_until") is not None
            or (
                bounds.get("valid_from") is not None
                and (
                    not isinstance(bounds["valid_from"], str)
                    or not bounds["valid_from"]
                    or bounds["valid_from"] not in quote
                )
            )
        ):
            return None
        content = quote
        slot = preference_slot
    kind = raw.get("kind")
    if kind not in ("claim", "procedure"):
        kind = "claim"  # an abstraction comes from `infer`, an episode from `ingest_episode`
    cardinality = raw.get("cardinality")
    confidence = raw.get("confidence")
    target = None
    if decoder_version == "extract-v6-contextual-preference":
        if "target" not in raw:
            return None
        target = _target(raw["target"])
    entities: list[EntityMention] = []
    raw_entities = raw.get("entities") or []
    if not isinstance(raw_entities, list):
        return None
    for item in raw_entities:
        if not isinstance(item, Mapping):
            continue
        mention, entity_type = item.get("mention"), item.get("type")
        if isinstance(mention, str) and mention.strip():
            entities.append(
                EntityMention(
                    label=mention.strip()[:200],
                    entity_type=str(entity_type) if isinstance(entity_type, str) and entity_type else "thing",
                )
            )
    facet = raw.get("um_facet")
    from custom_memory_engine.semantic.contracts import UM_FACETS

    return ExtractedClaim(
        content=content.strip()[:4000],
        verbatim_quote=quote.strip()[:4000],
        kind=kind,  # type: ignore[arg-type]
        entities=tuple(entities),
        semantic_slot=slot,
        cardinality=cardinality if cardinality in ("single", "multi", "event") else "multi",
        confidence=(
            float(confidence) if isinstance(confidence, int | float) and 0.0 <= float(confidence) <= 1.0 else 0.6
        ),
        subject_mention=_subject(raw.get("subject_mention")),
        temporal=_temporal(raw.get("temporal")),
        um_facet=cast(UmFacet | None, facet if isinstance(facet, str) and facet in UM_FACETS else None),
        assertion_mode=cast(AssertionMode, mode),
        preference_target=target,
    )


def _target(raw: Any) -> PreferenceTarget | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ContractError("contextual_target_invalid")
    try:
        return PreferenceTarget(
            handle=raw.get("handle"),  # type: ignore[arg-type]
            relation=raw.get("relation"),  # type: ignore[arg-type]
            claim_index=raw.get("claim_index"),  # type: ignore[arg-type]
        )
    except (ContractError, TypeError) as error:
        raise ContractError("contextual_target_invalid") from error


def _subject(raw: Any) -> str | None:
    """The designated subject mention, or ``None``. An unlisted string is dropped rather than rejected: the contract
    refuses a subject that is not one of the entities, and a model's stray value must not fail the whole extraction."""
    return raw.strip()[:200] if isinstance(raw, str) and raw.strip() else None


def _temporal(raw: Any) -> TemporalBounds:
    """The bounds the model resolved. An unparseable one is dropped rather than repaired: ``semantic.temporal``
    validates whatever arrives, and a repaired guess would read as the model's own statement."""
    if not isinstance(raw, Mapping):
        return TemporalBounds()
    start, end = raw.get("valid_from"), raw.get("valid_until")
    return TemporalBounds(
        start=start if isinstance(start, str) and start.strip() else None,
        end=end if isinstance(end, str) and end.strip() else None,
    )


# ------------------------------------------------------------------------------------------- the relation adjudicator

ADJUDICATION_SYSTEM = """You decide how one new statement relates to one existing memory of the same user.

The two may be in different languages or scripts (Arabic, English, Arabizi, or a mix); judge the meaning, not the
wording.

Return JSON only: {"relation": "...", "confidence": 0.0-1.0, "rationale": "..."} with relation one of:
- "duplicate": they say the same thing; the new one adds nothing.
- "additive": the new one adds information and the old one stays true (a further detail, a second item).
- "update": the new one is a later value of the same attribute (a move, a new job, a changed time).
- "correction": the new one says the old one was wrong (the user fixes a mistake).
- "contradiction": both cannot be true at the same time and nothing says which is newer.
- "unrelated": about different things, or about a different person.

Judge only the two texts. Do not use outside knowledge. If the new statement is vaguer than the old one, prefer
"duplicate" or "unrelated" over "correction"."""


class OpenAiCompatibleAdjudicator:
    """A :class:`RelationAdjudicator` that asks a model which of five relations holds.

    The model chooses a *label*, never an action: ``conflict.commit_strategy`` maps the label onto what the engine
    does, applies the authority veto, and the exclusion constraint has the last word. So a model that answers wrongly
    produces a wrong label the deterministic layer can reject, not a wrong write.
    """

    def __init__(self, client: ModelClient) -> None:
        self.client = client

    async def adjudicate(
        self, claim: ExtractedClaim, existing: Sequence[tuple[str, str]], *, language: str | None = None
    ) -> Sequence[AdjudicatedRelation]:
        """One call per candidate: a batch would make the model compare candidates with each other, which is exactly
        the ordering bias the protocol forbids."""
        del language
        relations: list[AdjudicatedRelation] = []
        for candidate_id, content in existing:
            messages = [
                {"role": "system", "content": ADJUDICATION_SYSTEM},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "new_statement": claim.content,
                            "existing_memory": content,
                            "new_slot": claim.semantic_slot,
                        },
                        ensure_ascii=False,
                    ),
                },
            ]
            try:
                document = await self.client.complete_json(messages, max_tokens=256)
            except ModelError:
                continue  # no opinion is a valid answer; `commit_strategy` then falls back to insert
            if not isinstance(document, Mapping):
                continue
            relation = document.get("relation")
            if relation not in RELATIONS:
                continue
            rationale = document.get("rationale")
            relations.append(
                AdjudicatedRelation(
                    existing_id=candidate_id,
                    relation=relation,
                    # content-free by construction: the model's own words never reach a stored row
                    rationale="model_adjudication" if not isinstance(rationale, str) else "model_adjudication",
                )
            )
        return tuple(relations)


ENTITY_SYSTEM = """You decide whether a mention in a user's message refers to one of the user's known entities.

You get the mention and a numbered list of candidates. The mention and a candidate may be written in different scripts
or languages (Arabic and English, a transliteration, a nickname): judge whether they denote the same real-world person,
place, organisation or thing.

Return JSON only: {"match": N} where N is the number of the one candidate the mention certainly refers to, or
{"match": null} when none does or you cannot be sure. Two different things with similar names (two offices in two
cities, "Project Alpha" and "Project Beta", two people who share a first name) are NOT a match. When in doubt, answer
null: a missed match is repaired later, a wrong match attaches the user's memories to the wrong entity."""


class OpenAiCompatibleEntityAdjudicator:
    """An :class:`~custom_memory_engine.semantic.entities.EntityAdjudicator` backed by a chat model (``V2-D106``).

    **The model sees numbers, never ids.** Candidates are presented as ``1..n`` and the answer is mapped back here, so
    an entity id never enters a prompt (where it would be one more identifier a provider logs) and a model cannot
    answer with an id it was not offered: anything but an in-range integer or ``null`` is an abstention. The resolver
    re-checks membership too (`semantic.entities.resolve_mention`), so the fence holds even for another adapter.

    A model failure is an abstention, not an error: the mention stays unresolved, which is the safe outcome.
    """

    def __init__(self, client: ModelClient) -> None:
        self.client = client

    async def choose(self, mention: str, candidates: Sequence[tuple[str, str]]) -> str | None:
        if not candidates:
            return None
        messages = [
            {"role": "system", "content": ENTITY_SYSTEM},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "mention": mention,
                        "candidates": [
                            {"n": index, "name": label} for index, (_, label) in enumerate(candidates, start=1)
                        ],
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        try:
            document = await self.client.complete_json(messages, max_tokens=64)
        except ModelError:
            return None
        if not isinstance(document, Mapping):
            return None
        match = document.get("match")
        if isinstance(match, bool) or not isinstance(match, int) or not 1 <= match <= len(candidates):
            return None
        return candidates[match - 1][0]


__all__ = [
    "ADJUDICATION_SYSTEM",
    "ENTITY_SYSTEM",
    "OpenAiCompatibleEntityAdjudicator",
    "EXTRACTION_SYSTEM",
    "EXTRACTION_SYSTEM_V4",
    "EXTRACTION_SYSTEM_V6",
    "ChatClient",
    "Completion",
    "ModelError",
    "OpenAiCompatibleAdjudicator",
    "OpenAiCompatibleExtractor",
    "extraction_messages",
    "parse_extraction",
]
