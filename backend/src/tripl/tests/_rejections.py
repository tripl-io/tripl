"""Why the API refused a request, so a test can tell one 422 from another."""

from httpx import Response


def rejection(resp: Response) -> str:
    """The reasons of a 422: ``field: message`` per validation error, or the service's text."""
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    if isinstance(detail, str):
        return detail
    return "\n".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in detail
    )
