"""Keyless semantic search for demo projects via precomputed ``.npz`` fixtures.

Generated offline with ``scripts/generate_demo_search_embeddings.py`` so demos
need no API key at runtime. Documents are keyed by ``sha256(embed_text)`` rather
than ``content_hash`` (which includes per-install demo slugs and entity IDs).

Because live demo scans rewrite searchable text, a derived JSON sidecar maps a
content-independent identity key (``entity_type \\x1f title \\x1f subtitle``,
with variable subtitles omitted) to the embed-text key so scanned documents keep
their vectors without re-embedding.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tripl.config import settings
from tripl.models.search_document import SearchDocument
from tripl.services.demo.demo_status import DEMO_RECIPE_VERSION
from tripl.services.search.search_document_base import embed_text_for

logger = logging.getLogger(__name__)

DEFAULT_FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "search_embeddings_v5.npz"

# Module attribute (not inlined) so tests can monkeypatch the location.
_FIXTURE_PATH = DEFAULT_FIXTURE_PATH

# Sidecar mapping identity keys to embed-text keys for the same fixture so the
# content-independent fallback needs no re-embedding.
IDENTITY_SIDECAR_SUFFIX = ".identity.json"

# Field separator for the identity key. A unit separator can never occur in a
# title/subtitle, so the joined key is unambiguous.
_IDENTITY_SEP = "\x1f"

# Entity types whose search-document subtitle a scan rewrites, so it cannot be
# part of their identity (see :func:`identity_key`).
_SUBTITLE_INFERRED_BY_SCAN = frozenset({"variable"})


def normalize_demo_query(query: str) -> str:
    """Canonical form for canned-query lookup: casefold + collapsed whitespace."""
    return re.sub(r"\s+", " ", query.casefold()).strip()


def embed_text_key(embed_text: str) -> str:
    """Install-stable fixture key for one document's embed text."""
    return hashlib.sha256(embed_text.encode("utf-8")).hexdigest()


def identity_sidecar_path(fixture_path: Path) -> Path:
    """Location of the identity sidecar for a given fixture archive."""
    return fixture_path.with_suffix(fixture_path.suffix + IDENTITY_SIDECAR_SUFFIX)


def identity_key(entity_type: str, title: str, subtitle: str) -> str:
    """Return the content-independent fallback key for a search document.

    Omits variable subtitles (inferred types) because scan type inference can
    flip across samples and orphan vectors; variable titles (``${name}``) are
    unique per branch, and exact embed-text lookup still includes the type.
    """
    if entity_type in _SUBTITLE_INFERRED_BY_SCAN:
        subtitle = ""
    return _IDENTITY_SEP.join((entity_type, title, subtitle or ""))


@dataclass(frozen=True)
class DemoEmbeddingFixture:
    """Parsed fixture: vectors keyed by embed-text sha256 / normalized query.

    ``identity_vectors`` holds the same vectors under their content-independent
    identity key (see :func:`identity_key`); it is empty when the sidecar is
    missing, which simply disables the fallback.
    """

    model: str
    dimensions: int
    doc_vectors: dict[str, list[float]]
    query_vectors: dict[str, list[float]]
    identity_vectors: dict[str, list[float]] = field(default_factory=dict)

    def vector_for(self, *, embed_key: str, identity: str) -> list[float] | None:
        """The document's vector: exact embed text first, identity as fallback."""
        vector = self.doc_vectors.get(embed_key)
        if vector is not None:
            return vector
        return self.identity_vectors.get(identity)


def load_demo_embedding_fixture() -> DemoEmbeddingFixture | None:
    """Parse-once fixture reader; ``None`` when absent or unusable.

    A missing or stale fixture is an expected state (fresh checkout, recipe
    bump, changed dimensions), so every rejection is a single INFO log — never
    an error — and the demo simply stays lexical-only.
    """
    return _parse_fixture(_FIXTURE_PATH)


@lru_cache(maxsize=8)
def _parse_fixture(path: Path) -> DemoEmbeddingFixture | None:
    if not path.is_file():
        logger.info(
            "Demo search-embedding fixture missing at %s; demo semantic search stays lexical",
            path,
        )
        return None
    try:
        with np.load(path, allow_pickle=False) as data:
            manifest_raw = data["manifest"].item()
            manifest = json.loads(str(manifest_raw))
            doc_vectors = np.asarray(data["doc_vectors"], dtype=np.float32)
            query_vectors = np.asarray(data["query_vectors"], dtype=np.float32)
        recipe_version = str(manifest.get("recipe_version", ""))
        model = str(manifest.get("model", ""))
        dimensions = int(manifest.get("dimensions", 0))
        doc_keys = manifest.get("doc_keys")
        query_keys = manifest.get("query_keys")
    except (
        OSError,
        EOFError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        # np.load raises these (direct Exception subclasses, so they need
        # listing) on archives that carry the zip magic but are truncated or
        # corrupted — e.g. an interrupted generator run or a partial deploy.
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        logger.info("Demo search-embedding fixture at %s is unreadable (%s); ignoring", path, exc)
        return None
    if recipe_version != DEMO_RECIPE_VERSION:
        logger.info(
            "Demo search-embedding fixture at %s targets recipe %r (current %r); ignoring",
            path,
            recipe_version,
            DEMO_RECIPE_VERSION,
        )
        return None
    if dimensions != settings.search_embedding_dimensions:
        logger.info(
            "Demo search-embedding fixture at %s has %d dimensions (configured %d); ignoring",
            path,
            dimensions,
            settings.search_embedding_dimensions,
        )
        return None
    if (
        not isinstance(doc_keys, list)
        or not isinstance(query_keys, list)
        or doc_vectors.shape != (len(doc_keys), dimensions)
        or query_vectors.shape != (len(query_keys), dimensions)
    ):
        logger.info(
            "Demo search-embedding fixture at %s has inconsistent keys/vector shapes; ignoring",
            path,
        )
        return None

    resolved_docs = {
        str(key): [float(value) for value in row]
        for key, row in zip(doc_keys, doc_vectors, strict=True)
    }
    return DemoEmbeddingFixture(
        model=model,
        dimensions=dimensions,
        doc_vectors=resolved_docs,
        query_vectors={
            str(key): [float(value) for value in row]
            for key, row in zip(query_keys, query_vectors, strict=True)
        },
        identity_vectors=_load_identity_vectors(path, resolved_docs),
    )


def _load_identity_vectors(
    path: Path, doc_vectors: dict[str, list[float]]
) -> dict[str, list[float]]:
    """Resolve the identity-to-embed-text sidecar into vectors.

    Missing, unreadable, or stale entries are skipped with at most one INFO log
    so search degrades cleanly to exact embed-text matching.
    """
    sidecar = identity_sidecar_path(path)
    if not sidecar.is_file():
        return {}
    try:
        mapping = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.info("Demo embedding identity sidecar at %s is unreadable (%s); ignoring", path, exc)
        return {}
    if not isinstance(mapping, dict):
        logger.info("Demo embedding identity sidecar at %s is not an object; ignoring", sidecar)
        return {}
    resolved: dict[str, list[float]] = {}
    for key, embed_key in mapping.items():
        vector = doc_vectors.get(str(embed_key))
        if vector is not None:
            resolved[str(key)] = vector
    return resolved


def demo_query_embedding(query: str) -> list[float] | None:
    """Canned vector for a demo search query, or ``None`` on a fixture miss."""
    fixture = load_demo_embedding_fixture()
    if fixture is None:
        return None
    vector = fixture.query_vectors.get(normalize_demo_query(query))
    return list(vector) if vector is not None else None


async def apply_demo_embedding_fixture(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    branch_id: uuid.UUID,
) -> int:
    """Stamp fixture vectors onto this branch's search documents; return count.

    PostgreSQL-only (caller checks dialect and ``project.is_demo``). Idempotent:
    skips ``ready`` and unmatched rows. Does not commit; caller owns the
    transaction.
    """
    fixture = load_demo_embedding_fixture()
    if fixture is None:
        return 0

    rows = (
        await session.execute(
            select(
                SearchDocument.id,
                SearchDocument.entity_type,
                SearchDocument.title,
                SearchDocument.subtitle,
                SearchDocument.keywords,
                SearchDocument.body,
                SearchDocument.embedding_status,
            ).where(
                SearchDocument.project_id == project_id,
                SearchDocument.branch_id == branch_id,
            )
        )
    ).all()

    applied = 0
    for row in rows:
        if row.embedding_status == "ready":
            continue
        embedding = fixture.vector_for(
            embed_key=embed_text_key(
                embed_text_for(
                    title=row.title,
                    subtitle=row.subtitle,
                    keywords=row.keywords,
                    body=row.body,
                )
            ),
            identity=identity_key(row.entity_type, row.title, row.subtitle),
        )
        if embedding is None:
            continue
        vector = "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"
        await session.execute(
            text(
                """
                UPDATE search_documents
                SET embedding = CAST(:embedding AS vector),
                    embedding_status = 'ready',
                    embedding_model = :embedding_model,
                    updated_at = now()
                WHERE id = :document_id
                """
            ),
            {
                "embedding": vector,
                "embedding_model": fixture.model,
                "document_id": row.id,
            },
        )
        applied += 1
    return applied
