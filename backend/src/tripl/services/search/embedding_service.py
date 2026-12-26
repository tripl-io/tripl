from __future__ import annotations

import hashlib
import json
import logging
import math
from typing import Any, cast
from urllib.parse import urlparse

from tripl.config import settings
from tripl.core import safe_http
from tripl.services.settings.app_settings_ai import AiConfig

logger = logging.getLogger(__name__)

#: Default only. The endpoint actually used is the config's
#: ``search_embedding_base_url`` — see :func:`embeddings_url`.
OPENAI_EMBEDDINGS_BASE_URL = "https://api.openai.com/v1"

#: Sample text embedded by the save-time dimension probe.
_PROBE_TEXT = "tripl embedding dimension check"

#: How much of the endpoint's answer is read: room for a large batch of
#: 1536-dimension vectors written out as JSON text.
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024


def embedding_provenance(config: AiConfig) -> str:
    """Return a stable identity for the embedding space, sized for a 128-char DB column.

    Includes the config's endpoint URL, provider, model, and vector width so vectors
    from different endpoints are never compared. Inheriting the operator's endpoint
    produces the same hash as the operator config and avoids re-embedding.
    """
    source = "\n".join(
        (
            config.search_embedding_base_url.rstrip("/"),
            config.search_embedding_provider,
            config.search_embedding_model,
            str(settings.search_embedding_dimensions),
        )
    )
    return "sha256:" + hashlib.sha256(source.encode("utf-8")).hexdigest()


def sanitize_embedding(values: list[float]) -> list[float]:
    """Accept only finite vectors that fit the fixed database column."""
    try:
        sanitized = [float(value) for value in values]
    except TypeError, ValueError:
        return []
    if len(sanitized) != settings.search_embedding_dimensions:
        return []
    if any(not math.isfinite(value) for value in sanitized):
        return []
    return sanitized


def embeddings_url(config: AiConfig | None = None) -> str:
    """Return the embeddings endpoint URL for ``config`` or the operator default.

    Reads ``settings.search_embedding_base_url`` at call time when ``config`` is
    ``None`` so runtime changes and tests take effect. Appends ``/embeddings`` to
    a base URL to match ``llm_service``.
    """
    base = (
        settings.search_embedding_base_url if config is None else config.search_embedding_base_url
    )
    return base.rstrip("/") + "/embeddings"


def _host_allowed(cfg: AiConfig) -> bool:
    """Return whether ``cfg``'s embedding endpoint is allowed.

    When ``embedding_host_guard`` is set (an organization-supplied endpoint),
    require ``https`` with a hostname because ``safe_http.send`` pins DNS and
    speaks TLS only.
    """
    if not cfg.embedding_host_guard:
        return True
    parsed = urlparse(cfg.search_embedding_base_url)
    if parsed.scheme != "https" or not parsed.hostname:
        logger.warning("Embedding request refused: the organization's endpoint is not an https URL")
        return False
    return True


def can_embed(config: AiConfig) -> bool:
    """Whether ``config`` could embed anything at all (on, a supported provider, a key).

    No request is made: this is what :func:`embed_texts` checks before its HTTP call.
    """
    return (
        config.search_embeddings_enabled
        and config.search_embedding_provider == "openai"
        and bool(config.search_embedding_api_key)
    )


def embed_query(text: str, *, config: AiConfig, timeout: float = 30) -> list[float]:
    embeddings = embed_texts([text], config=config, timeout=timeout)
    return embeddings[0] if embeddings else []


def probe_embedding_dimensions(config: AiConfig, *, timeout: float = 15) -> str | None:
    """Embed one short text and return ``None`` if the vector fits the index column.

    Verifies the vector width matches ``Settings.search_embedding_dimensions`` and
    contains only finite floats. Returns an error reason on failure. Blocking
    HTTP call: async callers must run this in a thread.
    """
    if config.search_embedding_provider != "openai":
        return (
            f"Unsupported search embedding provider {config.search_embedding_provider!r}; "
            "only 'openai' (any OpenAI-compatible endpoint) is supported."
        )
    if not config.search_embedding_api_key:
        return "Search embeddings need an API key for this endpoint."
    vectors = embed_texts([_PROBE_TEXT], config=config, timeout=timeout)
    if not vectors or not vectors[0]:
        return "The embedding endpoint returned no vector: check the base URL, model and API key."
    width = len(vectors[0])
    expected = settings.search_embedding_dimensions
    if width != expected:
        return (
            f"The embedding model returned {width}-dimension vectors; "
            f"tripl stores {expected}-dimension vectors."
        )
    if not sanitize_embedding(vectors[0]):
        return "The embedding model returned a vector tripl cannot store."
    return None


def embed_texts(texts: list[str], *, config: AiConfig, timeout: float = 30) -> list[list[float]]:
    cfg = config
    if not cfg.search_embeddings_enabled:
        return []
    if cfg.search_embedding_provider != "openai":
        logger.warning(
            "Unsupported search embedding provider: %s",
            cfg.search_embedding_provider,
        )
        return []
    api_key = cfg.search_embedding_api_key
    if not api_key:
        logger.warning("Search embeddings enabled but no API key is configured")
        return []

    payload: dict[str, object] = {
        "model": cfg.search_embedding_model,
        "input": [text[:16_000] for text in texts],
    }
    # The column is vector(1536); Settings rejects any other width at startup.
    if settings.search_embedding_dimensions > 0:
        payload["dimensions"] = settings.search_embedding_dimensions

    if not _host_allowed(cfg):
        return []

    url = embeddings_url(cfg)
    parsed_url = urlparse(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        # A malformed endpoint (a stored blank base URL gives "/embeddings")
        # would raise ValueError out of ``Request``; no caller expects that.
        logger.warning("Search embedding endpoint is not an http(s) URL")
        return []
    request_body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        answer = safe_http.send(
            "POST",
            url,
            headers,
            request_body,
            field="Search embedding base URL",
            timeout=timeout,
            max_response_bytes=_MAX_RESPONSE_BYTES,
            # The operator's own endpoint may be private, on a hosted instance too.
            pinned=cfg.embedding_host_guard,
        )
    except safe_http.PrivateHostError:
        logger.warning("Embedding request refused: the organization's host is not public")
        return []
    except OSError, ValueError:
        logger.exception("Search embedding request failed")
        return []
    if not 200 <= answer.status < 300:
        logger.error("Search embedding request failed with HTTP %s", answer.status)
        return []
    if len(answer.body) > _MAX_RESPONSE_BYTES:
        logger.error("Search embedding response is larger than %s bytes", _MAX_RESPONSE_BYTES)
        return []

    # Pass raw bytes to ``json.loads`` inside the guard so non-UTF-8, non-JSON,
    # non-object, or bad-element responses degrade to [] as callers expect.
    # Key vectors by each item's ``index`` rather than append order: providers
    # do not promise ordering, and skipping an invalid item must not shift
    # later vectors onto the wrong input text.
    try:
        parsed = cast(dict[str, Any], json.loads(answer.body))
        data = parsed.get("data")
        if not isinstance(data, list):
            return []
        by_index: dict[int, list[float]] = {}
        for position, item in enumerate(data):
            if not isinstance(item, dict):
                continue
            raw_embedding = item.get("embedding")
            if not isinstance(raw_embedding, list):
                continue
            index = item.get("index")
            # ``bool`` is an ``int`` subclass, so a JSON ``true`` would key slot
            # 1. A provider that omits ``index`` entirely falls back to array
            # position, which is safe now only because a skipped entry leaves its
            # OWN slot empty rather than pulling the rest of the array forward.
            if not isinstance(index, int) or isinstance(index, bool):
                index = position
            by_index[index] = [float(value) for value in raw_embedding]
    except AttributeError, TypeError, ValueError:
        logger.exception("Search embedding response could not be parsed")
        return []

    # Nothing usable anywhere is a REQUEST-level failure, not one per document:
    # the worker retries an empty list but marks a gapped one failed, and "the
    # gateway answered with no vectors" is not evidence about any one document.
    if not by_index:
        return []
    return [by_index.get(position, []) for position in range(len(texts))]
