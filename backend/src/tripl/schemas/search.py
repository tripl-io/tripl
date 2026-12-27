from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

from tripl.models.variable_value import VariableValueKind

SearchEntityType = Literal[
    "event",
    "event_type",
    "field",
    "meta_field",
    "variable",
    "relation",
    "tag",
    "metric",
    "fact_table",
    # Project-scoped configuration, indexed exactly the way metrics and fact
    # tables already are: they carry project_id and no branch_id, so every
    # branch's index holds a copy.
    "scan_config",
    "alert_rule",
    # Docs catalog notes (project and organization): unbranched, copied into each branch index.
    "doc",
]


class SearchEventVariableValue(BaseModel):
    """The values a scan sampled from the column behind a property of an event hit."""

    id: uuid.UUID
    variable_id: uuid.UUID
    variable_name: str
    field_definition_id: uuid.UUID
    field_name: str
    field_display_name: str
    source_column: str
    value_kind: VariableValueKind
    observed_count: int = Field(
        description=(
            "Distinct values counted in source_column. May include values from other events."
        ),
    )
    values: list[str] = Field(
        default=[],
        description=(
            "Values sampled from source_column. May include values this event never sent."
        ),
    )


class SearchVariant(BaseModel):
    """Slim member of a ``SearchVariantGroup`` (enough to render and link)."""

    id: uuid.UUID
    entity_id: uuid.UUID
    event_id: uuid.UUID | None = None
    title: str
    # The value this member substituted for the group's placeholder.
    value: str
    route_path: str
    score: float
    confidence: float = 0.0


# Grouped by ``search_service.group_event_variants``.
class SearchVariantGroup(BaseModel):
    """Event hits of one event type folded under their top-ranked member.

    Groups events whose names differ only in one naming-rule placeholder value.
    """

    # Stable for the same group across two searches: the event type plus the
    # name with the varying placeholder left in, e.g.
    # ``<type id>:event_name=Home Screen View | screen={screen}``.
    key: str
    # The name with the varying value replaced by ``{placeholder}``.
    pattern: str
    placeholder: str
    # Every member INCLUDING the representative the group is attached to, so
    # ``count - 1 == len(variants)``. Members are folded from the retrieval
    # window only: when the response is ``truncated`` the count is a lower
    # bound, since more variants may rank past the window.
    count: int = Field(ge=2)
    # The other members, best-ranked first.
    variants: list[SearchVariant]


class SearchResult(BaseModel):
    id: uuid.UUID
    entity_type: SearchEntityType
    entity_id: uuid.UUID
    parent_event_id: uuid.UUID | None = None
    event_id: uuid.UUID | None = None
    name: str | None = None
    implemented: bool | None = None
    variable_values: list[SearchEventVariableValue] = []
    title: str
    subtitle: str = ""
    description: str = ""
    snippet: str = ""
    route_path: str
    score: float
    # Absolute certainty in ``[0, 1]`` (not normalized to the top hit), computed
    # by ``search_query.finalize_results`` from the score ladder and any
    # semantic cosine similarity.
    confidence: float = 0.0
    highlights: list[str] = []

    # True when the semantic leg surfaced a row missing from the lexical
    # candidate window (narrower than ``SearchResponse.semantic_used``). Weak
    # keyword hits displaced from the lexical window can still set this True.
    # Do not couple this to ``_semantic_cosine``: hybrid hits keep cosine for
    # confidence while reporting ``semantic_used=False``.
    semantic_used: bool = False
    # Set on the representative of a folded variant group when
    # ``group_variants=true``; ``None`` otherwise.
    variant_group: SearchVariantGroup | None = None

    # Private semantic cosine in ``[0, 1]`` (not serialized). Kept separate from
    # ``score`` (which scales vector-only hits by 2.5 for ranking) so
    # ``finalize_results`` can score semantic confidence on the same 0..1 scale.
    _semantic_cosine: float | None = PrivateAttr(default=None)

    @property
    def semantic_cosine(self) -> float | None:
        """The semantic leg's cosine for this result, or ``None``."""
        return self._semantic_cosine

    def record_semantic_cosine(self, cosine: float) -> None:
        """Remember the semantic leg's cosine, clamped into [0, 1]."""
        self._semantic_cosine = max(0.0, min(1.0, cosine))

    # Private flag (not serialized) recording whether the lexical ladder matched
    # title or keywords by identity (Postgres boost >= 4.0, SQLite >= 7.2).
    # Defaults to False so semantic-only hits stay under the non-identity cap
    # in ``finalize_results``.
    _identity_match: bool = PrivateAttr(default=False)

    @property
    def identity_match(self) -> bool:
        """Whether the lexical leg matched this document's identity, not its text."""
        return self._identity_match

    def record_identity_match(self, *, identity: bool) -> None:
        """Remember whether the lexical ladder placed this result on an identity tier."""
        self._identity_match = identity


class SearchResponse(BaseModel):
    items: list[SearchResult]
    # Hits returned in this response, not a catalog-wide count (no offset
    # paging; fused kNN tails make a global count meaningless). With
    # ``group_variants=true``, counts rows after folding.
    total: int
    # True when ranked hits exist that this response does not carry: cut by
    # ``limit``, or seen by the one extra row fetched past the candidate window.
    # A full page alone does not set it. Under semantic search it is usually
    # True, so judge the tail by ``confidence`` there.
    truncated: bool = False
    # Whether the semantic leg RAN. Deliberately wider than the per-hit
    # ``SearchResult.semantic_used``; the two disagreeing on one response is the
    # normal case.
    semantic_used: bool = False


class SearchReindexResponse(BaseModel):
    documents_indexed: int = Field(ge=0)
    embeddings_scheduled: bool = False
