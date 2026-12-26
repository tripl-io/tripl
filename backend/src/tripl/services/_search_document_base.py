"""Shared search-document model and text helpers."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from tripl.schemas.search import SearchEntityType


def _clean(value: object | None) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _join(parts: Sequence[object | None]) -> str:
    values = [_clean(part) for part in parts]
    return " ".join(value for value in values if value)


#: What glues an identifier together in this product: ``screen_spot``,
#: ``page_data.extra.spot_id``, ``properties.session_key``.
_IDENTIFIER_SEPARATORS = re.compile(r"[._]+")


def _spaced_identifiers(values: Sequence[object | None]) -> str:
    """Space-separated aliases for the snake_case / dotted names in ``values``.

    INDEX-TIME HALF OF THE SPACED-ALIAS FIX
    ---------------------------------------
    Entities are named ``screen_spot`` and people type ``screen spot``. The
    tsvector already survives that (the text-search parser splits on ``_``), but
    the ranking's boost ladder does not: its tiers are ``LIKE``/regex
    comparisons against the STORED text, so ``lower(title) = 'screen spot'``,
    ``LIKE 'screen spot%'`` and ``LIKE '%screen spot%'`` all miss a title that is
    spelled ``screen_spot``. Measured: ``q='screen spot'`` ranked the
    ``screen_spot`` event 5th at 4.545.

    So each identifier is ALSO indexed in its spaced form. Together with the
    query-time half (``_search_query.token_boundary_regex`` folds a spaced query
    into the underscored form) the two spellings reach each other from either
    side. Three properties are load-bearing:

    * only the ALIAS is added, once per distinct identifier and only when it
      actually differs — this is not a second copy of the document text, which
      would feed the very term-frequency inflation the normalization fix targets;
    * it is applied to ``keywords`` and never to a tag document, whose
      ``keywords`` is exactly ``tag.name`` and is compared for EQUALITY by the
      4.0 tier — appending anything there would silently delete that tier;
    * every call site passes an entity's NAME — never a value. Check that when
      adding one. What ``keywords`` means for the 3.5/3.25 tiers is an entity's
      IDENTITY, and this function's whole job is to make the segments of an
      identity reachable; a value spelled into the same column would take the
      same tiers without being anything anyone named.

    "IDENTITY" AND NOT "CURATED", DELIBERATELY
    -------------------------------------------------------
    A variable that the scanner auto-detected is still passed through here by
    ``_variable_document`` — ``variable.name`` is derived from the source column,
    so ``${property.spot_id}`` gains the alias ``property spot id`` and
    ``q='spot'`` can reach it at the 3.5 tier on a name nobody typed. That is
    intended, and calling it "curated" would be a lie this docstring is not going
    to tell: the entity exists, that IS what it is called, and the ranking's
    complaint behind that fix was never about names — it was about one document
    repeating a harvested VALUE more often than the entity named after it. The
    event named ``spot`` still wins ``q='spot'`` on the 5.0 exact-title tier,
    which is above anything an alias can buy.

    Dots are folded in the same pass (``page_data.extra.spot_id`` ->
    ``page data extra spot id``) because the text-search parser classifies a
    dotted name as a single host-like token and indexes it WHOLE — unlike the
    underscore, which it splits — so without the alias a search for ``spot_id``
    cannot reach the variable literally called ``page_data.extra.spot_id``.
    """
    aliases: list[str] = []
    seen: set[str] = set()
    for value in values:
        cleaned = _clean(value)
        if not cleaned:
            continue
        spaced = _IDENTIFIER_SEPARATORS.sub(" ", cleaned).strip()
        if not spaced or spaced == cleaned or spaced in seen:
            continue
        seen.add(spaced)
        aliases.append(spaced)
    return " ".join(aliases)


# Cap on the text embedded per document. The embedding model accepts 8191
# tokens; 6000 characters stays safely under that even for Cyrillic-heavy
# content (low chars-per-token). The 16k per-text cap in embedding_service
# remains as a backstop.
EMBED_TEXT_MAX_CHARS = 6000

# SearchDocument.title and .subtitle are VARCHAR(500) in PostgreSQL. Keep
# generated labels within that limit before hashing or embedding them.
SEARCH_LABEL_MAX_CHARS = 500


def embed_text_for(*, title: str, subtitle: str, keywords: str, body: str) -> str:
    """Build the text that gets embedded for one search document.

    Single source of truth for the embed-text recipe — the worker task and the
    demo embedding fixture pipeline both call this, so the two can never drift.
    Keywords come BEFORE the potentially huge body so that truncation drops
    the low-signal text first, and the joined text is capped at
    ``EMBED_TEXT_MAX_CHARS`` characters.
    """
    joined = "\n".join([title, subtitle, keywords, body]).strip()
    return joined[:EMBED_TEXT_MAX_CHARS]


@dataclass(frozen=True)
class BuiltDocument:
    entity_type: SearchEntityType
    entity_id: uuid.UUID
    parent_event_id: uuid.UUID | None
    title: str
    subtitle: str
    body: str
    keywords: str
    # ORG-LESS on purpose: ``/p/{slug}/...`` (critique #21, F20 PR8). It is part
    # of ``content_hash``, so writing the organization into it would change every
    # stored hash and re-embed the whole corpus. ``search_service`` completes it
    # to ``/o/{org}/p/{slug}/...`` when it serves a result.
    route_path: str
    description: str = ""
    archived: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", self.title[:SEARCH_LABEL_MAX_CHARS])
        object.__setattr__(self, "subtitle", self.subtitle[:SEARCH_LABEL_MAX_CHARS])

    @property
    def content_hash(self) -> str:
        content = "\n".join(
            [
                self.entity_type,
                str(self.entity_id),
                self.title,
                self.subtitle,
                self.description,
                self.body,
                self.keywords,
                self.route_path,
                str(self.archived),
            ]
        )
        return hashlib.sha256(content.encode("utf-8")).hexdigest()
