"""The error body every API route answers with, as the OpenAPI document shows it."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorResponse(BaseModel):
    """Standard API error envelope (``{"detail": ...}``).

    ``detail`` is a string, a list of 422 field errors, or a structured object
    for conflicts and import errors. Organization gate refusals may add keys
    (such as ``sso_start``), and 500 responses add ``request_id``.
    """

    model_config = ConfigDict(extra="allow")

    detail: str | list[Any] | dict[str, Any]
    request_id: str | None = Field(
        default=None, description="On a 500: the id the server logged it under."
    )


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


#: What any route behind ``get_current_user`` may answer besides its own codes.
AUTH_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: _error("No session or API key, or the API key is invalid, expired or revoked."),
    403: _error("Signed in, but this account or API key may not do this."),
}

#: :data:`AUTH_ERROR_RESPONSES`, plus the 404 a ``/projects/{slug}`` route answers
#: for a project that does not exist or that the caller is not a member of.
PROJECT_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    **AUTH_ERROR_RESPONSES,
    404: _error("No such project (or the caller is not a member of it), or no such object in it."),
}
