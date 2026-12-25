"""The base of the refusals a service names."""

from __future__ import annotations

from fastapi import HTTPException


class DomainError(HTTPException):
    """A named refusal that carries its own HTTP answer, so no route translates it.

    A subclass sets ``status_code`` and ``detail``; an error whose text depends
    on the case passes its own ``detail`` when raised. Callers that are not
    routes catch the class and never see the status.
    """

    status_code: int
    detail: str = ""

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(self.status_code, self.detail if detail is None else detail)

    def __str__(self) -> str:
        return self.detail
