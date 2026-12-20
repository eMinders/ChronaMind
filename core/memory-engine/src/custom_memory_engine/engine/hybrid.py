"""Hybrid multi-arm recall for ``query``: language-agnostic FTS, trigram similarity, and dense vector fusion.

Every arm applies the compiled temporal predicate and caller read predicate *before* LIMIT under tenant RLS, then
combines candidate ranks via deterministic Reciprocal Rank Fusion (``k = 60``). No generative LLM runs on this path.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from math import isfinite
from re import findall
from typing import Literal, LiteralString, Protocol, cast, runtime_checkable
from weakref import WeakKeyDictionary

from psycopg import AsyncConnection, sql
from psycopg.errors import InvalidParameterValue
from psycopg.rows import tuple_row

from custom_memory_engine.engine.predicates import (
    CompiledPredicate,
    TemporalQuery,
    compile_predicate,
    scoped_artifact_filter,
)

RRF_CONSTANT = 60
ARM_DEPTH_FACTOR = 4
MIN_ARM_DEPTH = 20
MIN_TRIGRAM_TOKEN = 3
MIN_TRIGRAM_TOKEN_NON_ASCII = 2

# Dimension -> memory_embedding column; dimensions outside this map are refused at the boundary.
EMBEDDING_SLOTS: Mapping[int, str] = {
    384: "embedding",
    768: "embedding_768",
    1024: "embedding_1024",
    1536: "embedding_1536",
    3072: "embedding_3072",
}
SLOT_TYPES: Mapping[str, str] = {
    "embedding": "vector",
    "embedding_768": "halfvec",
    "embedding_1024": "halfvec",
    "embedding_1536": "halfvec",
    "embedding_3072": "halfvec",
}

type ArmName = Literal["dense", "lexical", "trigram", "graph"]
RANKING_ARMS: tuple[ArmName, ...] = ("dense", "lexical", "trigram")

# Drop query terms matching >35% of the caller's corpus (language-agnostic stopword pruning).
TERM_PRUNING_DF_RATIO = 0.35
MAX_STATISTIC_TERMS = 6

# Minimum cosine similarity for dense recall; tuned on evaluation/retrieval to avoid no-match false positives.
DENSE_SIMILARITY_FLOOR = 0.55
# Keep near-spelling matches while excluding weak sentence-level overlap from the trigram arm.
TRIGRAM_SIMILARITY_FLOOR = 0.19
TRIGRAM_STRICT_WORD_SIMILARITY_FLOOR = 0.40


class RecallError(InvalidParameterValue):
    """Static recall error (SQLSTATE 22023); never carries query text, vectors, or ids."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class RecallQuery:
    """Query text and optional pre-computed embedding for hybrid recall."""

    text: str
    embedding: tuple[float, ...] | None = None
    embedding_model: str | None = None
    fallback_embedding: tuple[float, ...] | None = None
    fallback_embedding_model: str | None = None
    similarity_floor: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise RecallError("nonblank_query_text_required")
        if self.embedding is None:
            if self.embedding_model is not None:
                raise RecallError("embedding_model_without_embedding")
            if self.fallback_embedding is not None or self.fallback_embedding_model is not None:
                raise RecallError("fallback_embedding_requires_primary_embedding")
            return
        if not self.embedding:
            raise RecallError("nonempty_query_embedding_required")
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in self.embedding):
            raise RecallError("query_embedding_must_be_numeric")
        if not all(isfinite(float(value)) for value in self.embedding):
            raise RecallError("query_embedding_must_be_finite")
        if not isinstance(self.embedding_model, str) or not self.embedding_model.strip():
            raise RecallError("nonblank_embedding_model_required")
        slot_for_dimension(len(self.embedding))  # refuses a dimension no slot can index
        if self.fallback_embedding is not None:
            if not self.fallback_embedding_model or not self.fallback_embedding_model.strip():
                raise RecallError("nonblank_fallback_embedding_model_required")
            if self.fallback_embedding_model == self.embedding_model:
                raise RecallError("fallback_embedding_model_must_differ")
            if not self.fallback_embedding or not all(
                isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(float(value))
                for value in self.fallback_embedding
            ):
                raise RecallError("fallback_query_embedding_invalid")
            slot_for_dimension(len(self.fallback_embedding))
        elif self.fallback_embedding_model is not None:
            raise RecallError("fallback_embedding_model_without_embedding")

    @property
    def arms(self) -> tuple[ArmName, ...]:
        """The ranking arms this query can run. Lexical and trigram need text; dense needs a vector."""
        return RANKING_ARMS if self.embedding is not None else ("lexical", "trigram")


@dataclass(frozen=True, slots=True)
class ArmRanking:
    """One arm's ranked ids, best first. ``ids`` is de-duplicated and ordered."""

    arm: ArmName
    ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Recall:
    """The fused result: the page in rank order, plus the per-arm evidence for the cost record."""

    ordered: tuple[str, ...]
    #: ``(id, fused score)`` in the same order as ``ordered``, so a caller can report or test the ranking without
    #: recomputing it.
    scored: tuple[tuple[str, float], ...]
    arms: tuple[ArmRanking, ...]
    #: How many rows the temporal + read predicate admitted, i.e. the size of the population the arms ranked. A dense
    #: arm cannot report this without a second statement, so it is the lexical arm's count when one ran; ``None``
    #: otherwise (a dense-only recall is bounded by the arm depth, not by a counted population).
    candidates: int | None = None


@runtime_checkable
class RelevanceJudge(Protocol):
    """A *calibrated* second stage: it reads a question and a memory together and returns one absolute score.

    The difference from a reranker is the whole point. A reranker's scale is arbitrary, so only its order
    can be used; a relevance judge's score is a decision on a fixed scale, so a floor on it is meaningful and a
    question nothing answers can come back empty instead of merely re-ordered.

    Deliberately **not** an LLM: a generative "is this relevant?" call per candidate would put a model call and a
    per-turn cost inside the hot read. A cross-encoder is one forward pass and one number with no sampling, so the same
    question and the same memory always produce the same verdict.
    """

    @property
    def model(self) -> str: ...

    async def relevance(self, query: str, documents: Sequence[str]) -> Sequence[float]: ...


#: Below this relevance logit a candidate is not an answer to the question. **Measured**, not chosen: on
#: the 64-question labelled set (56 answerable, 8 ``no_match``, 49 memories), judged over the fused page where
#: ``DENSE_SIMILARITY_FLOOR = 0.55`` admitted only ``N = 1`` unanswerable question, the weakest *answerable* question
#: scored ``-6.68`` (``-6.6790``) and the surviving *unanswerable* one ``-11.01`` (``-11.0099``), whose midpoint is
#: ``-8.8`` (2.12 logits below the worst real answer and 2.21 above that surviving non-answer). Across the **full
#: uncensored** labelled set without the dense pre-filter (`evaluation/retrieval/judge_floor.py`), the weakest
#: answerable gold pair scores ``-6.68`` and the strongest unanswerable pair across all 49 memories scores ``-9.41``
#: (``-9.4076``, uncensored midpoint ``-8.04``; separation ``2.73`` logits). ``-8.8`` sits strictly inside both
#: intervals (``0.61`` logits above the uncensored ceiling); a deployment that swaps the judge asset must verify or
#: re-derive the floor with ``scripts/check_judge_floor.py``, and ``CME_RERANKER_FLOOR`` overrides it without editing
#: code.
#:
#: This is what the bi-encoder could not do: its own weakest true match (0.46) sat *below* its strongest false one
#: (0.605), so no cosine floor separated them. The judge exists because ranking and judging are different questions.
JUDGE_RELEVANCE_FLOOR = -8.8
#: How many of the fused candidates the judge reads. A bound, because the judge costs ~28 ms per pair and the page it
#: is guarding is small: a relevance gate over the first page is a decision about whether to answer at all.
JUDGE_CANDIDATES = 10


def slot_for_dimension(dimensions: int) -> tuple[str, str]:
    """``(column, type)`` for a vector width, or ``RecallError`` when no slot can index it."""
    if isinstance(dimensions, bool) or not isinstance(dimensions, int):
        raise RecallError("embedding_dimension_must_be_an_integer")
    column = EMBEDDING_SLOTS.get(dimensions)
    if column is None:
        raise RecallError("embedding_dimension_unsupported")
    return column, SLOT_TYPES[column]


def vector_literal(values: Sequence[float]) -> str:
    """A pgvector text literal for ``values``.

    Built here rather than left to psycopg's ``list`` adapter on purpose: psycopg renders a Python list as a
    PostgreSQL array (``{0.1,0.2}``), which ``vector`` accepts and **``halfvec`` rejects** -- it requires the
    ``[0.1,0.2]`` form. Relying on the adapter would therefore make the legacy 384 arm work and every multilingual arm
    fail at run time, which is exactly the class of defect this phase exists to remove.
    """
    if not values:
        raise RecallError("nonempty_vector_required")
    rendered: list[str] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RecallError("vector_component_must_be_numeric")
        number = float(value)
        if not isfinite(number):
            raise RecallError("vector_component_must_be_finite")
        rendered.append(repr(number))
    return "[" + ",".join(rendered) + "]"


def statistic_terms(text: str, *, limit: int = MAX_STATISTIC_TERMS) -> tuple[str, ...]:
    """The query's distinct word tokens worth a document-frequency probe: the longest, up to ``limit``.

    Length is the only language-agnostic proxy for informativeness this module is allowed to use: a two-character token
    is a word in many scripts and a prefix in Latin ones, so the floor is the same one the trigram arm uses, and the
    ranking heuristic prefers longer tokens rather than applying a stopword list.
    """
    if not isinstance(text, str):
        raise RecallError("nonblank_query_text_required")
    seen: dict[str, int] = {}
    for token in findall(r"\w+", text):
        lowered = token.casefold()
        minimum = MIN_TRIGRAM_TOKEN if lowered.isascii() else MIN_TRIGRAM_TOKEN_NON_ASCII
        if len(lowered) < minimum:
            continue
        seen.setdefault(lowered, len(lowered))
    ordered = sorted(seen, key=lambda token: (-seen[token], token))
    return tuple(ordered[:limit])


#: Cache of whether a connection's PostgreSQL server supports ``hnsw.iterative_scan``.
_HNSW_ITERATIVE_SCAN_SUPPORT: WeakKeyDictionary[AsyncConnection, bool] = WeakKeyDictionary()
#: Maximum query tokens probed by the trigram arm so a single non-topical long word cannot blind recall.
MAX_TRIGRAM_TOKENS = 3


async def _informative_terms_with_total(
    connection: AsyncConnection,
    where: sql.Composable,
    parameters: Mapping[str, object],
    schema_name: str,
    text: str,
    *,
    limit: int = MAX_STATISTIC_TERMS,
) -> tuple[tuple[str, ...], tuple[str, ...], int]:
    """Compute ``(informative, pruned, total_rows)`` in one query to avoid a duplicate corpus count."""
    terms = statistic_terms(text, limit=limit)
    if not terms:
        async with connection.cursor(row_factory=tuple_row) as cursor:
            await cursor.execute(
                sql.SQL("SELECT count(*) FROM {table} AS m WHERE {where}").format(
                    table=sql.Identifier(schema_name, "memory_version"), where=where
                ),
                parameters,
            )
            row = await cursor.fetchone()
        return (), (), int(row[0]) if row is not None else 0
    values = sql.SQL(", ").join(sql.SQL("(%(term_{})s)").format(sql.Literal(index)) for index in range(len(terms)))
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            sql.SQL(
                "SELECT t.term, (SELECT count(*) FROM {table} AS m WHERE {where}"
                " AND m.content_fts_simple @@ pg_catalog.plainto_tsquery('simple', t.term)) AS df,"
                " (SELECT count(*) FROM {table} AS m WHERE {where}) AS total"
                " FROM (VALUES {values}) AS t(term)"
            ).format(table=sql.Identifier(schema_name, "memory_version"), where=where, values=values),
            {**parameters, **{f"term_{index}": term for index, term in enumerate(terms)}},
        )
        rows = await cursor.fetchall()
    total = int(rows[0][2]) if rows else 0
    if not total:
        return (), terms, 0
    # On small corpora (3..9 rows), avoid pruning terms that appear in only 2 rows, while still pruning
    # ubiquitous function words that match every row.
    if total < 10:
        ceiling = max(1, total - 1) if total >= 3 else total
        ceiling = min(ceiling, max(2, int(total * TERM_PRUNING_DF_RATIO)))
    else:
        ceiling = max(1, int(total * TERM_PRUNING_DF_RATIO))
    informative = tuple(str(term) for term, df, _ in rows if int(df) <= ceiling)
    pruned = tuple(term for term in terms if term not in informative)
    return informative, pruned, total


async def informative_terms(
    connection: AsyncConnection,
    where: sql.Composable,
    parameters: Mapping[str, object],
    schema_name: str,
    text: str,
    *,
    limit: int = MAX_STATISTIC_TERMS,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split the query's terms into ``(informative, pruned)`` by their document frequency in the caller's own rows."""
    informative, pruned, _total = await _informative_terms_with_total(
        connection, where, parameters, schema_name, text, limit=limit
    )
    return informative, pruned


def trigram_token(text: str) -> str | None:
    """The longest word of ``text`` worth a trigram probe, or ``None`` when none is long enough.

    Unicode-aware (``\\w`` under Python's default string patterns is not ASCII-only), so an Arabic or CJK token is
    found rather than the ASCII leftovers of one. Length thresholds differ by script for the reason given at
    :data:`MIN_TRIGRAM_TOKEN`: two characters is a word in many scripts and a prefix in Latin ones.
    """
    if not isinstance(text, str):
        return None
    best: str | None = None
    for token in findall(r"\w+", text):
        minimum = MIN_TRIGRAM_TOKEN if token.isascii() else MIN_TRIGRAM_TOKEN_NON_ASCII
        if len(token) < minimum:
            continue
        if best is None or len(token) > len(best):
            best = token
    return best


def fuse(arms: Sequence[ArmRanking], *, limit: int, k: int = RRF_CONSTANT) -> tuple[tuple[str, float], ...]:
    """Reciprocal Rank Fusion over any number of arms: ``Σ 1/(k + rank)``, ties on id ascending.

    ``limit`` is the page size; ``k`` must be a positive integer. An arm with no ids contributes nothing, so a recall
    whose dense arm found nothing fuses exactly like a lexical-only recall rather than failing.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise RecallError("positive_result_limit_required")
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise RecallError("rrf_constant_must_be_positive")
    if not arms:
        return ()
    scores: dict[str, float] = {}
    for arm in arms:
        for rank, version_id in enumerate(dict.fromkeys(arm.ids), start=1):
            scores[version_id] = scores.get(version_id, 0.0) + 1.0 / (k + rank)
    order = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return tuple(order[:limit])


def arm_depth(limit: int) -> int:
    """How deep each arm fetches. Wider than the page so arms can agree, and never below ``MIN_ARM_DEPTH``."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise RecallError("positive_result_limit_required")
    return max(limit * ARM_DEPTH_FACTOR, MIN_ARM_DEPTH)


async def trgm_schema(connection: AsyncConnection) -> str | None:
    """The schema ``pg_trgm`` is installed in, or ``None`` when the extension is absent.

    `similarity` and the `%` operator live in whatever schema the extension was created in. In this project's
    provisioning that is ``public``, precisely so the engine schema's catalog fingerprint stays free of another
    project's functions (migration 23, ``migrate.EXTENSIONS``). Naming them ``pg_catalog.similarity`` therefore does
    not work, and leaving them unqualified binds the query to whatever `search_path` a connection happens to carry.
    Asking the catalog once is the only form that is correct in both places.
    """
    async with connection.cursor(row_factory=tuple_row) as cursor:
        await cursor.execute(
            "SELECT n.nspname FROM pg_catalog.pg_extension AS e "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = e.extnamespace WHERE e.extname = 'pg_trgm'"
        )
        row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def _relax_ann_filter(connection: AsyncConnection) -> None:
    """Enable pgvector 0.8+ ``hnsw.iterative_scan`` when available, caching capability per connection."""
    supported = _HNSW_ITERATIVE_SCAN_SUPPORT.get(connection)
    async with connection.cursor(row_factory=tuple_row) as cursor:
        if supported is None:
            await cursor.execute("SELECT pg_catalog.current_setting('hnsw.iterative_scan', true)")
            row = await cursor.fetchone()
            supported = row is not None and row[0] is not None
            try:
                _HNSW_ITERATIVE_SCAN_SUPPORT[connection] = supported
            except TypeError:
                pass
        if supported:
            await cursor.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")


async def hybrid_recall(
    connection: AsyncConnection,
    temporal: TemporalQuery,
    read_filter: sql.Composable,
    read_parameters: Mapping[str, object],
    query: RecallQuery,
    *,
    limit: int,
    schema_name: str = "cme_engine",
) -> Recall:
    """Rank the caller's authorized rows by relevance to ``query``; return a page of ids in fused order.

    The caller owns the transaction and the ``app.user_id`` context (``api.runtime.Runtime.session``). Every arm
    reuses :func:`~.predicates.compile_predicate` and :func:`~.predicates.scoped_artifact_filter`, so this function
    adds relevance and nothing else: no arm can widen what the caller may read, and no arm can return a row the
    temporal predicate excluded.
    """
    temporal = TemporalQuery.model_validate(temporal.model_dump())
    if temporal.mode == "audit_as_of":
        # An audit shows what the engine believed; ranking it by relevance to a present question would let the
        # question reorder a historical record. ``audit_as_of`` has its own path and must not reach answer recall.
        raise RecallError("audit_not_for_answer_context")
    if read_parameters.keys() & {"user_id", "reference_time", "target_time", "window_start", "window_end"}:
        raise RecallError("read_parameters_collide_with_temporal_parameters")
    depth = arm_depth(limit)
    compiled: CompiledPredicate = compile_predicate(temporal, alias="m", cross_tenant=True)
    where = scoped_artifact_filter(compiled.statement, read_filter)
    table = sql.Identifier(schema_name, "memory_version")
    arms: list[ArmRanking] = []
    candidates: int | None = None

    if "dense" in query.arms:
        assert query.embedding is not None and query.embedding_model is not None
        await _relax_ann_filter(connection)
        dense_queries = [(query.embedding, query.embedding_model)]
        if query.fallback_embedding is not None and query.fallback_embedding_model is not None:
            dense_queries.append((query.fallback_embedding, query.fallback_embedding_model))
        dense_rankings: list[tuple[str, ...]] = []
        for dense_embedding, dense_model in dense_queries:
            column, slot_type = slot_for_dimension(len(dense_embedding))
            async with connection.cursor(row_factory=tuple_row) as cursor:
                await cursor.execute(
                    sql.SQL(
                        "SELECT m.id FROM {table} AS m JOIN {embeddings} AS e "
                        "ON e.version_id = m.id AND e.user_id = m.user_id "
                        "WHERE {where} AND e.embedding_model = %(embedding_model)s AND e.{slot} IS NOT NULL "
                        "AND 1 - (e.{slot} <=> %(embedding)s::{slot_type}({dimensions})) >= %(floor)s "
                        "ORDER BY e.{slot} <=> %(embedding)s::{slot_type}({dimensions}), m.id "
                        "LIMIT %(depth)s"
                    ).format(
                        table=table,
                        embeddings=sql.Identifier(schema_name, "memory_embedding"),
                        where=where,
                        slot=sql.Identifier(column),
                        slot_type=sql.SQL(cast(LiteralString, slot_type)),
                        dimensions=sql.Literal(len(dense_embedding)),
                    ),
                    {
                        **compiled.parameters,
                        **read_parameters,
                        "embedding_model": dense_model,
                        "embedding": vector_literal(dense_embedding),
                        "floor": query.similarity_floor
                        if query.similarity_floor is not None
                        else DENSE_SIMILARITY_FLOOR,
                        "depth": depth,
                    },
                )
                dense_rankings.append(tuple(str(row[0]) for row in await cursor.fetchall()))
        dense_ids = [
            version_id for ranks in zip_longest(*dense_rankings, fillvalue=None) for version_id in ranks if version_id
        ]
        arms.append(ArmRanking("dense", tuple(dict.fromkeys(dense_ids))))

    informative_lexical: tuple[str, ...] | None = None
    if "lexical" in query.arms:
        informative, _pruned, total = await _informative_terms_with_total(
            connection, where, {**compiled.parameters, **read_parameters}, schema_name, query.text
        )
        informative_lexical = informative
        candidates = total
        async with connection.cursor(row_factory=tuple_row) as cursor:
            if informative:
                await cursor.execute(
                    sql.SQL(
                        "SELECT m.id FROM {table} AS m WHERE {where} "
                        "AND m.content_fts_simple @@ pg_catalog.websearch_to_tsquery('simple', %(query_text)s) "
                        "ORDER BY pg_catalog.ts_rank_cd("
                        "m.content_fts_simple, pg_catalog.websearch_to_tsquery('simple', %(query_text)s)"
                        ") DESC, m.id LIMIT %(depth)s"
                    ).format(table=table, where=where),
                    {
                        **compiled.parameters,
                        **read_parameters,
                        "query_text": " ".join(informative),
                        "depth": depth,
                    },
                )
                arms.append(ArmRanking("lexical", tuple(str(row[0]) for row in await cursor.fetchall())))
            else:
                arms.append(ArmRanking("lexical", ()))

    trigram_tokens = (
        informative_lexical[:MAX_TRIGRAM_TOKENS]
        if informative_lexical
        else statistic_terms(query.text, limit=MAX_TRIGRAM_TOKENS)
    )
    if "trigram" in query.arms and trigram_tokens:
        extension_schema = await trgm_schema(connection)
        if extension_schema is not None:
            similarity_expressions = sql.SQL(", ").join(
                sql.SQL("{similarity}(m.content, %(trigram_{index})s)").format(
                    similarity=sql.Identifier(extension_schema, "similarity"), index=sql.Literal(index)
                )
                for index in range(len(trigram_tokens))
            )
            similarity_values = sql.SQL("GREATEST({})").format(similarity_expressions)
            word_similarity_expressions = sql.SQL(", ").join(
                sql.SQL("{strict_word_similarity}(%(trigram_{index})s, m.content)").format(
                    strict_word_similarity=sql.Identifier(extension_schema, "strict_word_similarity"),
                    index=sql.Literal(index),
                )
                for index in range(len(trigram_tokens))
            )
            best_word_similarity = sql.SQL("GREATEST({})").format(word_similarity_expressions)
            candidate_predicate = sql.SQL(" OR ").join(
                sql.SQL(
                    "m.content ILIKE ('%%' || %(trigram_{index})s || '%%') "
                    "OR %(trigram_{index})s OPERATOR({operator_schema}.<<%%) m.content"
                ).format(index=sql.Literal(index), operator_schema=sql.Identifier(extension_schema))
                for index in range(len(trigram_tokens))
            )
            async with connection.cursor(row_factory=tuple_row) as cursor:
                await cursor.execute(
                    "SELECT pg_catalog.set_config('pg_trgm.strict_word_similarity_threshold', %s, true)",
                    (str(TRIGRAM_STRICT_WORD_SIMILARITY_FLOOR),),
                )
                await cursor.execute(
                    sql.SQL(
                        "SELECT m.id FROM {table} AS m WHERE {where} AND ({candidate_predicate}) "
                        "ORDER BY {best_word_similarity} DESC, {similarity_values} DESC, m.id LIMIT %(depth)s"
                    ).format(
                        table=table,
                        where=where,
                        candidate_predicate=candidate_predicate,
                        best_word_similarity=best_word_similarity,
                        similarity_values=similarity_values,
                    ),
                    {
                        **compiled.parameters,
                        **read_parameters,
                        **{f"trigram_{index}": token for index, token in enumerate(trigram_tokens)},
                        "depth": depth,
                    },
                )
                arms.append(ArmRanking("trigram", tuple(str(row[0]) for row in await cursor.fetchall())))

    fused = fuse(arms, limit=limit)
    return Recall(
        ordered=tuple(version_id for version_id, _ in fused),
        scored=fused,
        arms=tuple(arms),
        candidates=candidates,
    )


__all__ = [
    "ARM_DEPTH_FACTOR",
    "EMBEDDING_SLOTS",
    "MIN_ARM_DEPTH",
    "RANKING_ARMS",
    "RRF_CONSTANT",
    "TRIGRAM_SIMILARITY_FLOOR",
    "TRIGRAM_STRICT_WORD_SIMILARITY_FLOOR",
    "SLOT_TYPES",
    "ArmName",
    "ArmRanking",
    "arm_depth",
    "Recall",
    "RecallError",
    "RecallQuery",
    "JUDGE_CANDIDATES",
    "JUDGE_RELEVANCE_FLOOR",
    "RelevanceJudge",
    "fuse",
    "hybrid_recall",
    "slot_for_dimension",
    "trigram_token",
    "vector_literal",
]
