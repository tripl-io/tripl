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
    """Return deduplicated space-separated aliases for snake_case and dotted names.

    Both separators need an alias: the boost ladder compares stored text and its
    regex treats ``_`` as a word character, while tsvector keeps dotted names
    whole. Pairs with ``search_query.token_boundary_regex``. Pass entity names,
    never observed values. Never append to tag ``keywords`` (exact 4.0 tier).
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
    """Build the text embedded for one search document, capped at ``EMBED_TEXT_MAX_CHARS``.

    Shared by the worker task and the demo fixture pipeline so both stay in sync.
    ``keywords`` precedes ``body`` so truncation drops low-signal body text first.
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
    # Org-less ``/p/{slug}/...`` on purpose: ``route_path`` is part of
    # ``content_hash``, so adding the org slug would change every stored hash
    # and re-embed the corpus. ``search_service`` qualifies it at read time.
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
