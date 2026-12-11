"""Thin async HTTP client for the tripl REST API (`/api/v1`).

Maps tripl's auth/validation failures to typed exceptions the caller can render
however it needs. Pure pass-through otherwise — no re-modeling of API responses.

Shared by two distributions: the ``tripl`` CLI it ships in, and ``tripl-mcp``,
which imports it from here rather than carrying a copy. Nothing
consumer-specific belongs in this module — no MCP vocabulary, no CLI flag names,
no ``print``. Errors carry structure (``status_code``, ``base_url``) and each
consumer words its own guidance around them.
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from tripl_cli import __version__
from tripl_cli.errors import TriplAPIError, TriplConnectionError, TriplRequestError

API_PREFIX = "/api/v1"
DEFAULT_TIMEOUT_SECONDS = 30.0
# What this distribution calls itself on the wire. The backend does not read
# User-Agent, but it is the only thing an operator reading access logs has to
# tell CLI traffic from agent traffic — so it is a PARAMETER, not a constant,
# and tripl-mcp passes its own.
DEFAULT_USER_AGENT = f"tripl/{__version__}"
# The only methods a redirect is followed for. httpx, like a browser, re-sends a
# POST as a GET after a 301, and any other method as a GET after a 302 or 303.
# Every write route here has a GET sibling on the same path, so a followed
# redirect turned a write into a read that answered 200 and was reported as
# saved. A write that meets a redirect fails instead (see ``TriplClient.request``).
REDIRECT_SAFE_METHODS = frozenset({"GET", "HEAD"})


# What one part of a request path may hold: the characters of a slug or an id
# (RFC 3986 unreserved). The builders format ids an agent or a flag supplied into
# path templates as they are, so anything else would change the request: "/"
# and dot-segments retarget it (httpx collapses "E/../../branches/B" to
# ".../branches/B"), "?" and "#" start a query or fragment, "%" smuggles any of
# those past this check, and a control character makes httpx raise InvalidURL,
# which no caller maps.
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]*")


def check_path(path: str) -> None:
    """Refuse ``path`` when a part of it is not a plain slug or id. Raises TriplRequestError."""
    for segment in path.split("/"):
        if segment in {".", ".."} or not _PATH_SEGMENT.fullmatch(segment):
            raise TriplRequestError(
                f"Refused to send {path!r}: the part {segment!r} is not a plain id or slug "
                "(letters, digits, '-', '_', '.' and '~' only). Check the id passed in."
            )


def create_http_client(
    base_url: str,
    api_key: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    user_agent: str = DEFAULT_USER_AGENT,
) -> httpx.AsyncClient:
    """Create one configured transport client.

    The caller may own one client for a whole session (a CLI command that fires
    many requests, an MCP server lifespan) or let ``TriplClient`` create one per
    request. Redirects are NOT followed at the pool level: ``TriplClient`` decides
    per request, by method.
    """
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/") + API_PREFIX,
        headers={
            "Authorization": f"Bearer {api_key}",
            "User-Agent": user_agent,
        },
        timeout=timeout,
    )


def _detail_of(response: httpx.Response) -> Any:
    """Best-effort extraction of FastAPI's ``detail`` from an error body."""
    try:
        body = response.json()
    except (json.JSONDecodeError, ValueError):
        return response.text[:500]
    if isinstance(body, dict) and "detail" in body:
        return body["detail"]
    return body


# The most of an API error's detail that goes into the error's text. tripl-mcp
# hands that text to an agent as the tool's answer; ``TriplAPIError.detail``
# keeps the whole of it for a caller that wants more.
MAX_DETAIL_CHARS = 2000


# An echoed ``input`` up to this long stays: a bad id or value is worth seeing.
MAX_ECHOED_INPUT_CHARS = 200


def _short_enough(value: Any) -> bool:
    try:
        return len(json.dumps(value, ensure_ascii=False)) <= MAX_ECHOED_INPUT_CHARS
    except (TypeError, ValueError):
        return False


def _without_echoed_input(detail: Any) -> Any:
    """``detail`` without a long FastAPI ``input`` on each validation error.

    A 422 echoes the failing value, and for a body-level failure (an explicit
    null in a PATCH) that is the whole request body: the caller's own payload
    back, which can be megabytes. A short value (a malformed id) stays, since it
    shows what was wrong; a long one goes, as ``loc`` and ``msg`` say enough.
    """
    if not isinstance(detail, list):
        return detail
    return [
        {key: value for key, value in item.items() if key != "input" or _short_enough(value)}
        if isinstance(item, dict)
        else item
        for item in detail
    ]


def _as_text(detail: Any) -> str:
    text = (
        detail
        if isinstance(detail, str)
        else json.dumps(_without_echoed_input(detail), ensure_ascii=False)
    )
    if len(text) <= MAX_DETAIL_CHARS:
        return text
    return f"{text[:MAX_DETAIL_CHARS]}... ({len(text) - MAX_DETAIL_CHARS} characters cut)"


def raise_for_status(response: httpx.Response) -> None:
    """Translate tripl API error responses into ``TriplAPIError``."""
    status = response.status_code
    if status < 400:
        return
    detail = _detail_of(response)
    if status == 401:
        # No "check TRIPL_API_KEY" here, unlike the pre-extraction version: stdio
        # tripl-mcp reads that env var, streamable-http tripl-mcp forwards a
        # per-request Bearer header, and the CLI also takes --api-key. Only the
        # consumer knows which applies, so only the consumer names it.
        raise TriplAPIError(
            status,
            detail,
            f"Invalid or expired API key (401). API detail: {_as_text(detail)}",
        )
    if status == 403:
        raise TriplAPIError(
            status,
            detail,
            "Forbidden (403): the API key lacks the required scope (tk_r_ keys "
            "cannot write), is scoped to a different project, or the backing user "
            f"role is insufficient. API detail: {_as_text(detail)}",
        )
    if status == 404:
        raise TriplAPIError(status, detail, f"Not found (404): {_as_text(detail)}")
    if status in (409, 422):
        # Carry the API's JSON detail verbatim so the caller sees the API's own
        # validation output instead of a paraphrase of it.
        raise TriplAPIError(
            status, detail, f"tripl API rejected the request ({status}): {_as_text(detail)}"
        )
    raise TriplAPIError(status, detail, f"tripl API error ({status}): {_as_text(detail)}")


class TriplClient:
    """REST wrapper that can borrow a caller-owned HTTP connection pool."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self._root_url = base_url.rstrip("/")
        self._base_url = self._root_url + API_PREFIX
        self._api_key = api_key
        self._timeout = timeout
        self._http_client = http_client
        self._user_agent = user_agent
        # The status of the last response this client received, or None before
        # the first. Only `tripl annotate` reads it: the annotation route answers
        # 201 for a new row and 200 for a de-duplicated one, with the same body
        # shape, so the code is the whole difference. Every other caller keeps
        # reading the body alone.
        self.last_status_code: int | None = None

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any],
        json_body: Any | None,
        timeout: float | None = None,
    ) -> httpx.Response:
        follow = method.upper() in REDIRECT_SAFE_METHODS
        if self._http_client is not None:
            return await self._http_client.request(
                method,
                path,
                params=params,
                json=json_body,
                follow_redirects=follow,
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
            )
        async with create_http_client(
            base_url=self._root_url,
            api_key=self._api_key,
            timeout=self._timeout if timeout is None else timeout,
            # Drift trap: this is the SECOND place a transport gets built (the
            # first being the caller's own create_http_client). tripl-mcp's
            # streamable-http mode always lands here with http_client=None, so
            # not forwarding the UA would make half its traffic report the CLI's
            # default in the operator's access logs.
            user_agent=self._user_agent,
        ) as client:
            return await client.request(
                method, path, params=params, json=json_body, follow_redirects=follow
            )

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        timeout: float | None = None,
    ) -> Any:
        """One call. ``timeout`` replaces the pool's per-request timeout for this call alone."""
        check_path(path)
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            response = await self._send(
                method, path, params=clean_params, json_body=json_body, timeout=timeout
            )
        except httpx.HTTPError as exc:
            raise TriplConnectionError(self._base_url, exc) from exc
        self.last_status_code = response.status_code
        if 300 <= response.status_code < 400:
            # Before raise_for_status, which passes anything under 400, and before
            # the empty-body branch below, which would turn a bodiless 301 into
            # {"status": "ok"}. Only a write gets here with a Location: a GET has
            # already followed it. No env var or flag is named, for the reason
            # written on the 401 branch of raise_for_status.
            location = response.headers.get("location") or "(no Location header)"
            raise TriplAPIError(
                response.status_code,
                None,
                f"{self._root_url} redirected {method.upper()} {path} to {location} "
                f"({response.status_code}). tripl follows redirects for reads only: "
                "most redirects re-send a write as a GET, which would lose it without "
                "an error. Point the base URL at the address it redirects to, usually "
                "its https:// form.",
            )
        raise_for_status(response)
        if response.status_code == 204 or not response.content:
            return {"status": "ok"}
        try:
            return response.json()
        except ValueError as exc:
            # A 2xx whose body is not JSON. Reachable in the field: an SSO gateway
            # or captive portal that intercepts the request answers 200 with an
            # HTML login page. json.JSONDecodeError subclasses ValueError, NOT
            # httpx.HTTPError, so without this it escapes every consumer's error
            # handling — `tripl doctor` died with a traceback instead of emitting
            # the report it promises always to emit, and tripl-mcp would have
            # surfaced it as an unhandled tool crash.
            raise TriplAPIError(
                response.status_code,
                None,
                f"tripl API returned {response.status_code} but the body is not JSON "
                f"({exc}). Is {self._base_url} really a tripl instance, or is a proxy "
                "or login page answering for it?",
            ) from exc

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def post(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        return await self.request("POST", path, params=params, json_body=json_body)

    async def patch(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
    ) -> Any:
        return await self.request("PATCH", path, params=params, json_body=json_body)
