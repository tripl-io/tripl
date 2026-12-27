"""Search querying, ranking, and result shaping.

Contains the Postgres (lexical + semantic) and SQLite search paths, result
merging/boosting, event-hit enrichment, and response-shaping helpers.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import cast

from sqlalchemy import Uuid, bindparam, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.models.event import Event
from tripl.models.field_definition import FieldDefinition
from tripl.models.search_document import SearchDocument
from tripl.models.variable import Variable
from tripl.models.variable_value import VariableValue
from tripl.schemas.search import (
    SearchEntityType,
    SearchEventVariableValue,
    SearchResult,
)
from tripl.schemas.text_filters import strip_nul_bytes
from tripl.services.demo.search_embeddings import demo_query_embedding, load_demo_embedding_fixture
from tripl.services.search.embedding_service import (
    embed_query,
    embedding_provenance,
    sanitize_embedding,
)
from tripl.services.search.search_document_base import _clean
from tripl.services.settings import app_settings_service

logger = logging.getLogger(__name__)

# Minimum cosine similarity for a semantic hit to enter ``merge_results``.
# Vector kNN returns rows for any query, so this floor drops unrelated ones.
# Calibrated for the default embedding model: typo rescues score about 0.45 and
# up, unrelated text below 0.25. Recheck it when the model changes.
_SEMANTIC_MIN_COSINE = 0.35

# Absolute score denominator for confidence (5.0 exact title + 2.0 perfect
# trigram). Using a fixed denominator keeps weak queries from scoring 1.0.
# Non-identity hits are still capped at ``_PARTIAL_CONFIDENCE_CEILING`` in
# :func:`finalize_results` even if additive terms push their score past 7.0.
_FULL_CONFIDENCE_SCORE = 7.0

# Ranking weight for semantic cosine similarity (max 2.5, placing pure vector
# hits near a body-token match). :func:`finalize_results` reads raw cosine for
# confidence instead of dividing this weighted score by ``_FULL_CONFIDENCE_SCORE``.
_SEMANTIC_SCORE_WEIGHT = 2.5

# The lowest boost-ladder tier that counts as "this document IS what was typed".
# The ladder's top two rungs are equality tests — 5.0 for
# ``lower(title) = lower(query)`` and 4.0 for ``lower(keywords) = lower(query)``
# — and every rung below them (3.5 word-boundary, 3.25 stemmed, 3.0 body token
# or title prefix, 2.25/1.5 substring) says only that the query APPEARS
# somewhere, which is partial evidence.
_IDENTITY_BOOST_MIN = 4.0

# Maximum confidence for non-identity hits, regardless of lexical score or
# semantic cosine. Matches SQLite's strongest partial tier (5.6 / 7.0 = 0.80)
# so both dialects enforce the same bound. Applied in :func:`finalize_results`
# after sorting. Ranking order is unaffected.
_PARTIAL_CONFIDENCE_CEILING = 0.80


def sanitize_query(query: str) -> str:
    """Strip NUL bytes and outer whitespace from a search query.

    PostgreSQL ``text`` rejects U+0000 inside ``asyncpg``. Stripping is lossless
    because indexed text cannot contain NUL either, and all other characters
    remain intact. NUL-only input collapses to ``""``.
    """
    cleaned: str = strip_nul_bytes(query)
    return cleaned.strip()


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold()).strip()


def _normalized_spans(value: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalize text while retaining each character's raw source span."""
    normalized: list[str] = []
    spans: list[tuple[int, int]] = []
    whitespace_start: int | None = None
    for index, char in enumerate(value):
        if char.isspace():
            if normalized and whitespace_start is None:
                whitespace_start = index
            continue
        if whitespace_start is not None:
            normalized.append(" ")
            spans.append((whitespace_start, index))
            whitespace_start = None
        for folded in char.casefold():
            normalized.append(folded)
            spans.append((index, index + 1))
    return "".join(normalized), spans


def _tokens(query: str) -> list[str]:
    return [token for token in re.split(r"\s+", _normalize(query)) if token]


def _safe_limit(limit: int) -> int:
    return max(1, min(limit, 10000))


def _doc_filter_params(exclude_doc_ids: Sequence[uuid.UUID]) -> dict[str, object]:
    """Return bind parameters to exclude docs hidden from the caller.

    Applied inside each query before ``LIMIT`` so hidden notes never consume a
    candidate slot or affect ``truncated``. Uses a placeholder UUID when empty
    because an expanding bindparam cannot expand an empty list.
    """
    ids = list(exclude_doc_ids)
    return {
        "filter_doc_ids": bool(ids),
        "exclude_doc_ids": ids or [uuid.UUID(int=0)],
    }


def _is_postgres(session: AsyncSession) -> bool:
    # Every session comes from a sessionmaker bound to an engine.
    assert session.bind is not None
    return session.bind.dialect.name == "postgresql"


async def postgres_search(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    query: str,
    entity_types: list[SearchEntityType] | None,
    include_archived: bool,
    limit: int,
    project_is_demo: bool = False,
    semantic: bool = True,
    exclude_doc_ids: Sequence[uuid.UUID] = (),
) -> tuple[list[SearchResult], bool]:
    semantic_used = False
    semantic_results: list[SearchResult] = []
    # Resolve the project organization's embedding provider and provenance.
    ai_config = await app_settings_service.get_search_embedding_config(
        session, project_id=project_id
    )

    # ``semantic=False`` skips both live embedding and the demo fixture.
    # Otherwise fetch the query vector from the live provider, falling back to
    # the precomputed fixture only on demo projects when no live vector returns.
    embedding: list[float] | None = None
    is_semantic_eligible = semantic and len(query) >= 3
    lexical = postgres_lexical_search(
        session,
        project_id=project_id,
        branch_id=branch_id,
        query=query,
        entity_types=entity_types,
        include_archived=include_archived,
        limit=limit,
        exclude_doc_ids=exclude_doc_ids,
    )
    # Overlap the blocking HTTP embed thread (touches no session state) with
    # the lexical SQL query. Await ``lexical`` directly so SQL errors surface
    # without waiting on a stalled provider. Cancel and drain ``embed_leg`` on
    # failure so asyncio does not log an unretrieved exception. Embed failures
    # degrade to lexical-only (or the demo fixture).
    if is_semantic_eligible and ai_config.search_embeddings_enabled:
        embed_leg = asyncio.ensure_future(
            asyncio.to_thread(embed_query, query, config=ai_config, timeout=3)
        )
        try:
            lexical_results = await lexical
        except BaseException:
            embed_leg.cancel()
            with contextlib.suppress(BaseException):
                await embed_leg
            raise
        try:
            embedding = await embed_leg
        except Exception:
            logger.warning("Search embedding leg failed; continuing without it", exc_info=True)
    else:
        lexical_results = await lexical
    fixture_vector = False
    if is_semantic_eligible and not embedding and project_is_demo:
        embedding = demo_query_embedding(query)
        fixture_vector = embedding is not None

    if embedding:
        embedding = sanitize_embedding(embedding)

    if embedding:
        # Canned demo queries must only compare with the fixture's own vectors;
        # live queries must only compare with rows from the current provider.
        fixture = load_demo_embedding_fixture() if fixture_vector else None
        model = fixture.model if fixture is not None else embedding_provenance(ai_config)
        semantic_used = True
        semantic_results = await postgres_semantic_search(
            session,
            project_id=project_id,
            branch_id=branch_id,
            embedding=embedding,
            embedding_model=model,
            entity_types=entity_types,
            include_archived=include_archived,
            limit=limit,
            exclude_doc_ids=exclude_doc_ids,
        )

    merged = merge_results(lexical_results, semantic_results, limit)
    return merged, semantic_used


#: Query-side tsquery: stemmed ``tripl_search`` OR-ed (``||``) with surface
#: ``tripl_search_surface``. Pairs with ``search_service.TEXT_VECTOR_EXPRESSION``
#: so two word forms match whenever ``{stem, surface}`` sets intersect.
#: Imported directly by ``tests/relevance/test_stemming_invariants.py``.
TEXT_QUERY_EXPRESSION = """
    websearch_to_tsquery('tripl_search', :query)
    || websearch_to_tsquery('tripl_search_surface', :query)
"""


#: Flat bonus for a document that matches all query terms in one tsquery leg.
#: 1.0 equals what a title with trigram similarity 0.5 earns, so it narrows the
#: lead of partial titles but does not guarantee the order. A larger value also
#: raises the confidence of weak matches. Never scale it by rank (repetition would
#: inflate it) or make it a ladder tier (it would replace the boost, not add to
#: it). The SQL ``ELSE 0.0`` also handles NULL ``text_vector``.
COVERAGE_BONUS = 1.0


#: First-match-wins boost ladder, exported so
#: ``tests/relevance/test_keyword_tier_premise.py`` tests the shipped SQL.
#: Requires ``q.tsq`` from :data:`TEXT_QUERY_EXPRESSION` and bind parameters
#: ``:query``, ``:has_token_regex``, ``:token_regex``, ``:prefix``, and
#: ``:contains``. Tiers 3.5 and 3.25 rely on ``keywords`` holding identity and
#: binding text only (no observed values), and 3.25 never reads ``body``.
BOOST_LADDER_EXPRESSION = """
                CASE
                    WHEN lower(d.title) = lower(:query) THEN 5.0
                    WHEN lower(d.keywords) = lower(:query) THEN 4.0
                    -- 3.5 READS THE SAME COLUMN AS 3.25 AND RESTS ON THE SAME
                    -- PREMISE: `keywords` is identity text, not the
                    -- stream of values a user's app emitted. When that stopped
                    -- being true for events, BOTH tiers paid for text nobody
                    -- wrote -- so the two move together or not at all, and the
                    -- docstring's 3.25 bullet is the statement of record for
                    -- both.
                    WHEN :has_token_regex AND d.keywords ~* :token_regex THEN 3.5
                    -- The stemmed tier. Every other tier compares
                    -- literal characters, so a plural query can only ever reach
                    -- the ladder through a document that spells the plural --
                    -- which is the harvested value, not the entity. See the
                    -- docstring: this fires only on title/keywords, never body.
                    -- DERIVED FROM THE `q` CTE ABOVE, NOT A SECOND CONSTRUCTION
                    -- SITE: it consumes `q.tsq` and only builds the DOCUMENT
                    -- side. That document side has to carry the same two legs
                    -- as the stored text_vector or the tier would
                    -- answer a two-leg query with a one-leg document and fire
                    -- for a strictly narrower set than it retrieves.
                    WHEN (
                        to_tsvector('tripl_search', concat_ws(' ', d.title, d.keywords))
                        || to_tsvector(
                            'tripl_search_surface', concat_ws(' ', d.title, d.keywords)
                        )
                    ) @@ q.tsq THEN 3.25
                    WHEN :has_token_regex AND d.body ~* :token_regex THEN 3.0
                    WHEN lower(d.title) LIKE lower(:prefix) THEN 3.0
                    WHEN lower(d.body) LIKE lower(:contains) THEN 2.25
                    WHEN lower(d.keywords) LIKE lower(:contains) THEN 1.5
                    ELSE 0.0
                END"""


async def postgres_lexical_search(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    query: str,
    entity_types: list[SearchEntityType] | None,
    include_archived: bool,
    limit: int,
    exclude_doc_ids: Sequence[uuid.UUID] = (),
) -> list[SearchResult]:
    """Rank one branch's documents on PostgreSQL: lexical, trigram, boost, coverage.

    Orders by ``score DESC, title ASC``. Constraints:
    - ``ts_rank_cd`` uses flag ``32`` (``rank / (rank + 1)``) to cap the lexical
      leg at 4.0. Flag ``2`` collapses scores on multi-context documents.
    - ``q`` builds ``TEXT_QUERY_EXPRESSION`` once (stemmed ``||`` surface). Each
      leg ANDs its own terms, so a query whose terms need different legs does not
      match the tsquery, and ``-word`` can still return documents with another
      form of the word.
    - The 3.25 tier evaluates both tsvectors over ``title`` and ``keywords``
      only (never ``body``) after WHERE filtering. Tiers 3.5 and 3.25 both
      require ``keywords`` to hold no observed values. Plural queries depend on
      the 0.25 margin over the 3.0 body tier.
    - ``boost`` is projected for identity confidence. PostgreSQL ranking is
      tested only by ``tests/relevance/``.
    """
    token_regex = token_boundary_regex(query)
    has_token_regex = bool(token_regex)
    statement = text(
        f"""
        WITH q AS (
            -- THE ONE TSQUERY CONSTRUCTION SITE. The expression
            -- itself lives in TEXT_QUERY_EXPRESSION above so the invariant test
            -- can assert the SHIPPED string instead of a copy of it; the stem
            -- leg is what the stemmers give, and the surface leg is what lets a
            -- query reach a document stranded on an over-stem (`экран` -> `экра`,
            -- a lexeme no inflected form produces). Both legs are also indexed
            -- into every document's text_vector, so the two sides meet.
            SELECT ({TEXT_QUERY_EXPRESSION}) AS tsq
        ),
        ranked AS (
            SELECT
                d.id,
                d.entity_type,
                d.entity_id,
                d.parent_event_id,
                d.title,
                d.subtitle,
                d.description,
                d.body,
                d.keywords,
                d.route_path,
                -- Normalization 32 == rank/(rank+1): bounded, so raw term
                -- frequency can no longer outweigh the boost ladder
                -- (see the docstring for why not 2).
                COALESCE(ts_rank_cd(d.text_vector, q.tsq, 32), 0.0) AS lexical_score,
                GREATEST(
                    similarity(d.title, :query),
                    similarity(d.subtitle, :query),
                    similarity(d.keywords, :query),
                    similarity(d.body, :query) * 0.5
                ) AS fuzzy_score,
                {BOOST_LADDER_EXPRESSION} AS boost,
                -- COVERAGE, NOT SHAPE. `@@` is the "answered every
                -- term" predicate, because websearch_to_tsquery ANDs within each
                -- leg -- so this is what stops a short almost-exact title from
                -- beating a document that matched the WHOLE query. Additive and
                -- outside the CASE on purpose: the ladder is first-match-wins and
                -- says WHERE the query appears, this says HOW MUCH was answered.
                -- The same predicate is already in the WHERE below, so this row
                -- has been through it once already. See COVERAGE_BONUS for why
                -- 1.0, for what that bound rests on, and for the NULL vector.
                CASE
                    WHEN d.text_vector @@ q.tsq THEN {COVERAGE_BONUS}
                    ELSE 0.0
                END AS coverage_score
            FROM search_documents d
            CROSS JOIN q
            WHERE d.project_id = :project_id
              AND d.branch_id = :branch_id
              AND (:include_archived OR d.archived IS FALSE)
              AND (:filter_entity_types IS FALSE OR d.entity_type IN :entity_types)
              AND (
                :filter_doc_ids IS FALSE
                OR NOT (d.entity_type = 'doc' AND d.entity_id IN :exclude_doc_ids)
              )
              AND (
                d.text_vector @@ q.tsq
                OR d.title % :query
                OR d.subtitle % :query
                OR d.keywords % :query
                OR lower(concat_ws(' ', d.title, d.subtitle, d.body, d.keywords))
                   LIKE lower(:contains)
              )
        )
        SELECT
            id,
            entity_type,
            entity_id,
            parent_event_id,
            title,
            subtitle,
            description,
            body,
            keywords,
            route_path,
            -- Projected as well as summed: the ladder tier is the
            -- only term in this sum that says WHETHER the document is the thing
            -- named, and confidence needs that separately from the total. See
            -- :data:`_IDENTITY_BOOST_MIN`.
            boost,
            (
                (lexical_score * 4.0)
                + (fuzzy_score * 2.0)
                + boost
                + coverage_score
            ) AS score
        FROM ranked
        ORDER BY score DESC, title ASC
        LIMIT :limit
        """  # no user input is interpolated; the operand is a module constant
    )
    filter_entity_types = bool(entity_types)
    statement = statement.bindparams(
        bindparam("entity_types", expanding=True),
        bindparam("exclude_doc_ids", expanding=True, type_=Uuid()),
    )
    params: dict[str, object] = {
        **_doc_filter_params(exclude_doc_ids),
        "project_id": project_id,
        "branch_id": branch_id,
        "query": query,
        "prefix": f"{query}%",
        "contains": f"%{query}%",
        "token_regex": token_regex,
        "has_token_regex": has_token_regex,
        "include_archived": include_archived,
        "filter_entity_types": filter_entity_types,
        # An expanding bindparam cannot expand an empty list, so feed a single
        # placeholder when no type filter is active — the boolean flag above
        # short-circuits the IN clause, so the placeholder is never compared.
        "entity_types": list(entity_types) if entity_types else [""],
        "limit": limit,
    }
    rows = (await session.execute(statement, params)).mappings().all()
    return [row_to_result(row, query, semantic_used=False) for row in rows]


async def postgres_semantic_search(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    embedding: list[float],
    embedding_model: str,
    entity_types: list[SearchEntityType] | None,
    include_archived: bool,
    limit: int,
    exclude_doc_ids: Sequence[uuid.UUID] = (),
) -> list[SearchResult]:
    """Return nearest ready documents by cosine similarity above ``_SEMANTIC_MIN_COSINE``.

    The floor is needed because a nearest-neighbour scan returns rows for any
    query, even one that matches nothing. Returns raw cosine in ``score`` so
    :func:`merge_results` can record it before applying ``_SEMANTIC_SCORE_WEIGHT``.
    """
    vector = "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"
    statement = text(
        """
        SELECT
            d.id,
            d.entity_type,
            d.entity_id,
            d.parent_event_id,
            d.title,
            d.subtitle,
            d.description,
            d.body,
            d.keywords,
            d.route_path,
            (1.0 - (d.embedding <=> CAST(:embedding AS vector))) AS score
        FROM search_documents d
        WHERE d.project_id = :project_id
          AND d.branch_id = :branch_id
          AND (:include_archived OR d.archived IS FALSE)
          AND d.embedding IS NOT NULL
          AND d.embedding_status = 'ready'
          AND d.embedding_model = :embedding_model
          AND (:filter_entity_types IS FALSE OR d.entity_type IN :entity_types)
          AND (
            :filter_doc_ids IS FALSE
            OR NOT (d.entity_type = 'doc' AND d.entity_id IN :exclude_doc_ids)
          )
          -- A nearest neighbour is not automatically a match.
          AND (1.0 - (d.embedding <=> CAST(:embedding AS vector))) >= :min_cosine
        ORDER BY d.embedding <=> CAST(:embedding AS vector)
        LIMIT :limit
        """
    )
    filter_entity_types = bool(entity_types)
    statement = statement.bindparams(
        bindparam("entity_types", expanding=True),
        bindparam("exclude_doc_ids", expanding=True, type_=Uuid()),
    )
    params: dict[str, object] = {
        **_doc_filter_params(exclude_doc_ids),
        "project_id": project_id,
        "branch_id": branch_id,
        "embedding": vector,
        "embedding_model": embedding_model,
        "min_cosine": _SEMANTIC_MIN_COSINE,
        "include_archived": include_archived,
        "filter_entity_types": filter_entity_types,
        # See postgres_lexical_search: a placeholder list keeps the expanding
        # bindparam valid; the boolean flag short-circuits the IN clause.
        "entity_types": list(entity_types) if entity_types else [""],
        "limit": limit,
    }
    rows = (await session.execute(statement, params)).mappings().all()
    return [row_to_result(row, "", semantic_used=True) for row in rows]


async def sqlite_search(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
    query: str,
    entity_types: list[SearchEntityType] | None,
    include_archived: bool,
    limit: int,
    exclude_doc_ids: Sequence[uuid.UUID] = (),
) -> list[SearchResult]:
    statement = select(SearchDocument).where(
        SearchDocument.project_id == project_id,
        SearchDocument.branch_id == branch_id,
    )
    if entity_types:
        statement = statement.where(SearchDocument.entity_type.in_(entity_types))
    if exclude_doc_ids:
        statement = statement.where(
            or_(
                SearchDocument.entity_type != "doc",
                SearchDocument.entity_id.not_in(list(exclude_doc_ids)),
            )
        )
    if not include_archived:
        statement = statement.where(SearchDocument.archived.is_(False))
    rows = list((await session.execute(statement)).scalars().all())
    scored: list[tuple[float, SearchDocument]] = []
    query_norm = _normalize(query)
    query_tokens = _tokens(query)
    for row in rows:
        haystack = _normalize(_join_str([row.title, row.subtitle, row.body, row.keywords]))
        score = fallback_score(query_norm, query_tokens, haystack, row)
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1].title))
    return [
        document_to_result(row, score, query, semantic_used=False) for score, row in scored[:limit]
    ]


def _join_str(parts: list[str | None]) -> str:
    return " ".join(p for p in parts if p)


# SQLite fallback tier ladder on the same absolute scale as PostgreSQL scores
# so :func:`finalize_results` applies ``_FULL_CONFIDENCE_SCORE`` identically.
# Only the two exact tiers may sit at or above 7.0. Partial tiers stay at or
# below 5.6, which is confidence 0.80 (``_PARTIAL_CONFIDENCE_CEILING``).
_SQLITE_EXACT_TITLE = 8.0
_SQLITE_EXACT_KEYWORDS = 7.2
_SQLITE_TITLE_PREFIX = 5.6
_SQLITE_KEYWORD_TOKEN = 5.44
_SQLITE_BODY_TOKEN = 5.2
_SQLITE_TITLE_OR_KEYWORD_SUBSTRING = 4.8
_SQLITE_HAYSTACK_SUBSTRING = 3.2
_SQLITE_ALL_TOKENS = 2.4
_SQLITE_FUZZY_WEIGHT = 1.6
_SQLITE_FUZZY_MIN_RATIO = 0.55


def fallback_score(
    query_norm: str,
    query_tokens: list[str],
    haystack: str,
    document: SearchDocument,
) -> float:
    """Score one document on SQLite: return the first matching tier, never a sum.

    SQLite does not test PostgreSQL ranking order (use ``tests/relevance/``):
    - Shared with PostgreSQL: only an exact ``title`` or ``keywords`` match may
      be reported above confidence 0.80, ``keywords`` omits harvested values, and
      :func:`identifier_form` folds spaced queries on word-boundary tiers only.
    - PostgreSQL-only: Snowball stemming, the 3.25 tier, surface lexemes,
      ``ts_rank_cd``, trigram similarity, and ``COVERAGE_BONUS``.
    """
    if not query_norm:
        return 0.0
    title = _normalize(document.title)
    keywords = _normalize(document.keywords)
    if title == query_norm:
        return _SQLITE_EXACT_TITLE
    if keywords == query_norm:
        return _SQLITE_EXACT_KEYWORDS
    # Fold spaces to underscores only for word-boundary tiers, never the exact
    # identity tiers above, matching PostgreSQL's ``lower(title) = lower(:query)``.
    identifier_query = identifier_form(query_norm)
    if title.startswith(query_norm):
        return _SQLITE_TITLE_PREFIX
    if _matches_token(document.keywords, query_norm, identifier_query):
        return _SQLITE_KEYWORD_TOKEN
    if _matches_token(document.body, query_norm, identifier_query):
        return _SQLITE_BODY_TOKEN
    if query_norm in title or query_norm in keywords:
        return _SQLITE_TITLE_OR_KEYWORD_SUBSTRING
    if query_norm in haystack:
        return _SQLITE_HAYSTACK_SUBSTRING
    if query_tokens and all(token in haystack for token in query_tokens):
        return _SQLITE_ALL_TOKENS
    similarity = SequenceMatcher(None, query_norm, title or haystack[:200]).ratio()
    return similarity * _SQLITE_FUZZY_WEIGHT if similarity >= _SQLITE_FUZZY_MIN_RATIO else 0.0


def _matches_token(source: str | None, query_norm: str, identifier_query: str | None) -> bool:
    """Whether ``source`` carries the query as a whole word, spaced or underscored.

    The SQLite half of the spaced-alias query-time fold: ``q='screen spot'`` has to
    reach a document whose text spells ``screen_spot``, the same way
    ``token_boundary_regex`` lets it on Postgres.
    """
    if _contains_exact_token(source or "", query_norm):
        return True
    return identifier_query is not None and _contains_exact_token(source or "", identifier_query)


def token_boundary_regex(query: str) -> str | None:
    """Build a PostgreSQL ``\\m...\\M`` word-boundary regex for ``query``, or ``None``.

    Folds whitespace to ``_`` via :func:`identifier_form` (Unicode ``\\w``) so
    spaced and non-ASCII queries reach snake_case identifiers (``_`` is a word
    char under ``\\m``/``\\M``). Pairs with ``_spaced_identifiers``.
    """
    identifier_query = identifier_form(query)
    if identifier_query is None:
        return None
    return rf"\m{re.escape(identifier_query)}\M"


def identifier_form(query: str) -> str | None:
    """Return ``query`` casefolded with whitespace as ``_``, or ``None``.

    Shared by :func:`token_boundary_regex` and :func:`fallback_score` so both
    dialects agree on which queries are identifier-shaped.
    """
    normalized_query = _normalize(query)
    identifier_query = re.sub(r"\s+", "_", normalized_query)
    if not re.fullmatch(r"\w+", identifier_query, flags=re.UNICODE):
        return None
    return identifier_query


def _contains_exact_token(source: str, query_norm: str) -> bool:
    if not source or not query_norm:
        return False
    return re.search(rf"(^|[^\w]){re.escape(query_norm)}([^\w]|$)", _normalize(source)) is not None


def merge_results(
    lexical_results: list[SearchResult],
    semantic_results: list[SearchResult],
    limit: int,
) -> list[SearchResult]:
    """Merge lexical and semantic hits into up to ``limit`` ranked rows.

    Stores raw cosine before applying ``_SEMANTIC_SCORE_WEIGHT`` for
    :func:`finalize_results`. Hybrid hits sum scores with ``semantic_used=False``
    (``True`` means the lexical window missed the row, not zero keyword match).
    """
    merged: dict[uuid.UUID, SearchResult] = {item.id: item for item in lexical_results}
    for item in semantic_results:
        existing = merged.get(item.id)
        cosine = max(0.0, item.score)
        semantic_score = cosine * _SEMANTIC_SCORE_WEIGHT
        if existing is None:
            item.score = semantic_score
            # Redundant with ``row_to_result(..., semantic_used=True)``, and kept
            # explicit: this branch IS the rule, so the rule is legible where a
            # future reader looks for it.
            item.semantic_used = True
            item.record_semantic_cosine(cosine)
            merged[item.id] = item
            continue
        existing.score += semantic_score
        # No ``existing.semantic_used = True`` here — see the docstring. The
        # cosine below is still recorded, so a hybrid row keeps the stronger of
        # its two certainties; confidence and provenance are
        # different questions and this row can honestly answer 0.9 to the first
        # and "the keyword leg" to the second.
        existing.record_semantic_cosine(cosine)
    return sorted(merged.values(), key=lambda item: (-item.score, item.title))[:limit]


def finalize_results(items: list[SearchResult], limit: int) -> list[SearchResult]:
    """Sort by ``(-score, title)``, trim to ``limit``, and stamp ``confidence``.

    Uses ``max(score / _FULL_CONFIDENCE_SCORE, semantic_cosine)`` clamped to
    ``[0, 1]`` on an absolute scale, so vector-only hits use raw cosine.
    Caps non-identity hits at ``_PARTIAL_CONFIDENCE_CEILING`` without reordering.
    """
    ranked = sorted(items, key=lambda item: (-item.score, item.title))
    trimmed = ranked[:limit]
    for item in trimmed:
        score_confidence = min(1.0, max(0.0, item.score) / _FULL_CONFIDENCE_SCORE)
        semantic_confidence = item.semantic_cosine or 0.0
        confidence = max(score_confidence, semantic_confidence)
        if not item.identity_match:
            confidence = min(confidence, _PARTIAL_CONFIDENCE_CEILING)
        item.confidence = round(confidence, 4)
    return trimmed


async def enrich_event_hits(
    session: AsyncSession,
    items: list[SearchResult],
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> None:
    event_ids: set[uuid.UUID] = set()
    for item in items:
        if item.parent_event_id is not None:
            event_ids.add(item.parent_event_id)
    if not event_ids:
        return

    rows = (
        await session.execute(
            select(Event.id, Event.name, Event.status).where(
                Event.project_id == project_id,
                Event.branch_id == branch_id,
                Event.id.in_(event_ids),
            )
        )
    ).all()
    events_by_id: dict[uuid.UUID, tuple[str, str]] = {
        event_id: (name, status) for event_id, name, status in rows
    }

    variable_rows = (
        await session.execute(
            select(
                VariableValue.id,
                VariableValue.event_id,
                VariableValue.variable_id,
                Variable.name,
                VariableValue.field_definition_id,
                FieldDefinition.name,
                FieldDefinition.display_name,
                VariableValue.source_column,
                VariableValue.value_kind,
                VariableValue.observed_count,
                VariableValue.values,
            )
            .join(Variable, VariableValue.variable_id == Variable.id)
            .join(FieldDefinition, VariableValue.field_definition_id == FieldDefinition.id)
            .where(
                VariableValue.project_id == project_id,
                VariableValue.branch_id == branch_id,
                VariableValue.event_id.in_(event_ids),
                FieldDefinition.sensitivity == "none",
            )
            .order_by(
                VariableValue.event_id.asc(),
                FieldDefinition.order.asc(),
                FieldDefinition.name.asc(),
                Variable.name.asc(),
            )
        )
    ).all()
    variable_values_by_event: dict[uuid.UUID, list[SearchEventVariableValue]] = {}
    for (
        context_id,
        event_id,
        variable_id,
        variable_name,
        field_definition_id,
        field_name,
        field_display_name,
        source_column,
        value_kind,
        observed_count,
        values,
    ) in variable_rows:
        variable_values_by_event.setdefault(event_id, []).append(
            SearchEventVariableValue(
                id=context_id,
                variable_id=variable_id,
                variable_name=variable_name,
                field_definition_id=field_definition_id,
                field_name=field_name,
                field_display_name=field_display_name,
                source_column=source_column,
                value_kind=value_kind,
                observed_count=observed_count,
                values=list(values or []),
            )
        )

    for item in items:
        if item.parent_event_id is None:
            continue
        event_state = events_by_id.get(item.parent_event_id)
        if event_state is None:
            continue
        name, status = event_state
        item.event_id = item.parent_event_id
        item.name = name
        item.implemented = status in ("implemented", "live")
        item.variable_values = variable_values_by_event.get(item.parent_event_id, [])


def row_to_result(row: object, query: str, *, semantic_used: bool) -> SearchResult:
    mapping = cast(Mapping[str, object], row)
    score_raw = mapping["score"]
    score = float(str(score_raw)) if score_raw is not None else 0.0
    # Shared by both Postgres legs, and only the LEXICAL one projects a ladder
    # tier — the semantic SELECT has no `boost` column because it never runs the
    # ladder. Absent therefore means "no identity evidence", which is the honest
    # reading for a vector-only hit; its certainty comes from its cosine instead.
    boost_raw = mapping.get("boost")
    boost = float(str(boost_raw)) if boost_raw is not None else 0.0
    result = SearchResult(
        id=uuid.UUID(str(mapping["id"])),
        entity_type=cast(SearchEntityType, str(mapping["entity_type"])),
        entity_id=uuid.UUID(str(mapping["entity_id"])),
        parent_event_id=uuid.UUID(str(mapping["parent_event_id"]))
        if mapping["parent_event_id"] is not None
        else None,
        title=str(mapping["title"]),
        subtitle=str(mapping["subtitle"] or ""),
        description=str(mapping.get("description") or ""),
        snippet=snippet(str(mapping["body"] or ""), query),
        route_path=str(mapping["route_path"]),
        score=score,
        highlights=highlights(str(mapping["title"]), str(mapping["body"] or ""), query),
        semantic_used=semantic_used,
    )
    result.record_identity_match(identity=boost >= _IDENTITY_BOOST_MIN)
    return result


def document_to_result(
    document: SearchDocument,
    score: float,
    query: str,
    *,
    semantic_used: bool,
) -> SearchResult:
    result = SearchResult(
        id=document.id,
        entity_type=cast(SearchEntityType, document.entity_type),
        entity_id=document.entity_id,
        parent_event_id=document.parent_event_id,
        title=document.title,
        subtitle=document.subtitle,
        description=document.description or "",
        snippet=snippet(document.body, query),
        route_path=document.route_path,
        score=score,
        highlights=highlights(document.title, document.body, query),
        semantic_used=semantic_used,
    )
    # On this dialect the tier IS the score (``fallback_score`` returns one tier
    # value per document and never sums evidence), so the identity question is
    # answered by comparing against the lower of the two equality tiers. The
    # ceiling this feeds is already what SQLite produces unaided — see
    # :data:`_PARTIAL_CONFIDENCE_CEILING` — so nothing here changes; recording it
    # is what lets ONE rule in ``finalize_results`` cover both dialects.
    result.record_identity_match(identity=score >= _SQLITE_EXACT_KEYWORDS)
    return result


def snippet(body: str, query: str, *, length: int = 180) -> str:
    text_body = _clean(body)
    if not text_body:
        return ""
    query_norm = _normalize(query)
    body_norm, spans = _normalized_spans(text_body)
    idx = body_norm.find(query_norm) if query_norm else -1
    if idx < 0:
        return text_body[:length]
    start = max(0, spans[idx][0] - 60)
    end = min(len(text_body), start + length)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text_body) else ""
    return f"{prefix}{text_body[start:end]}{suffix}"


def highlights(title: str, body: str, query: str) -> list[str]:
    result: list[str] = []
    for token in _tokens(query)[:4]:
        for source in (title, body):
            source_norm, spans = _normalized_spans(source)
            idx = source_norm.find(token)
            if idx >= 0:
                start = max(0, spans[idx][0] - 20)
                end = spans[idx + len(token) - 1][1] + 40
                result.append(source[start:end].strip())
                break
    return result
