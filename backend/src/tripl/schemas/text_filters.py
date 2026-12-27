"""Sanitize free-text query filters at the request boundary.

PostgreSQL ``text`` cannot store U+0000, so an unsanitized filter bound into
``ILIKE`` raises ``CharacterNotInRepertoireError`` (HTTP 500) in asyncpg.
Declaring parameters as ``FreeTextFilter`` enforces sanitization once at entry.

Stripping U+0000 widens substring filters (unlike ``/search``), but stored
``text``/``varchar`` columns cannot contain NUL, so stripping returns what the
caller meant instead of a 500 or an always-empty result. Only U+0000 is
stripped; every other character is preserved.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator

NUL = "\x00"


def strip_nul_bytes(value: Any) -> Any:
    """Drop U+0000 from strings; pass non-strings through for Pydantic type errors.

    Not lossless for substring filters (see module docstring for why stripping
    is still preferred).
    """
    return value.replace(NUL, "") if isinstance(value, str) else value


# Declare a free-text query filter as ``FreeTextFilter | None = None``.
FreeTextFilter = Annotated[str, BeforeValidator(strip_nul_bytes)]
