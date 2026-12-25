"""The request path as the application's own routes spell it.

Under ``uvicorn --root-path /tripl`` the ASGI ``path`` starts with the prefix,
so a check anchored at ``/api/`` has to strip it first.
"""

from __future__ import annotations

from starlette.types import Scope


def root_prefix(scope: Scope) -> str:
    """The ``root_path`` prefix that ``scope["path"]`` carries, or ``""``."""
    root_path = str(scope.get("root_path") or "")
    return root_path if str(scope.get("path") or "").startswith(root_path) else ""


def app_path(scope: Scope) -> str:
    """The routed path without any ``root_path`` prefix."""
    return str(scope.get("path") or "")[len(root_prefix(scope)) :]
