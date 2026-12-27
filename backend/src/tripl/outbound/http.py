"""JSON requests to channels and trackers, under one set of outbound rules.

Every channel and tracker client calls :func:`post_json`,
:func:`post_json_with_status` or :func:`get_json` through this module, so a
test replaces the transport in one place.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.client import HTTPMessage
from typing import IO, cast
from urllib.parse import urlparse

from tripl import __version__
from tripl.alerting_validation import reject_private_host
from tripl.config import settings
from tripl.core import safe_http


def _safe_url_for_error(url: str) -> str:
    """Return scheme and host only so secrets in path or query never leak.

    Webhook, Telegram, and tracker URLs often embed credentials in the path or
    query, and error messages are stored in ``alert_deliveries.error_message``
    and returned by the API.
    """
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "the destination URL"
    return f"{parsed.scheme}://{parsed.netloc}"


def reject_private_target(url: str, *, field: str) -> None:
    """Re-validate the destination host immediately before an outbound request.

    Guards against DNS rebinding to private IPs (169.254.169.254 / RFC1918)
    after save time. Alone this is check-then-connect; under
    ``Settings.public_hosts_only`` the request dials the vetted IP directly.
    """
    hostname = urlparse(url).hostname
    if hostname:
        reject_private_host(hostname, field=field)


# Outbound rules shared by :func:`_request_json`:
# - HTTPS only, on every redirect hop too. A name rebound to a private address
#   fails TLS, because that address has no certificate for the name.
# - Under ``Settings.public_hosts_only``, ``safe_http.send_pinned`` resolves
#   once, vets every address and dials the vetted one. A 3xx is a failure.
# - Otherwise urllib sends the request and honours proxy settings. It follows a
#   redirect only to an https host that passes the private-address check.
# - Reads and error details are bounded. Errors are stored and shown to the
#   editor who pressed Test, so they must not expose a receiver's whole answer.
_TIMEOUT_SECONDS = 10
#: The whole request on the pinned path, name lookup and body read included.
_DEADLINE_SECONDS = 30
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_ERROR_BODY_BYTES = 64 * 1024
_MAX_DETAIL_CHARS = 500
_USER_AGENT = f"tripl/{__version__}"

# Everything this module sends beyond ``Accept`` and ``User-Agent`` is a
# credential: the Jira / Linear ``Authorization`` header, and the operator's
# configured webhook secret header — whose *name* is operator-chosen, so no
# denylist can enumerate it. Hence an allowlist: a header is forwarded across an
# origin change only if it is named here.
_CROSS_ORIGIN_SAFE_HEADERS = frozenset({"accept", "user-agent"})


def _origin(url: str) -> tuple[str | None, int]:
    """Host and port of an https URL, the only scheme this module sends to."""
    parsed = urlparse(url)
    return parsed.hostname, parsed.port or 443


class _ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce HTTPS, SSRF checks, and credential stripping on every redirect hop.

    Without this, urllib follows 3xx to private hosts (e.g. 169.254.169.254)
    and forwards Jira auth or webhook secrets across origins. Raises
    ``ValueError`` instead of returning ``None`` so the operator sees the reason.
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urlparse(newurl)
        # urllib's own scheme check here also permits http://, ftp:// and
        # scheme-relative targets; see the outbound rules above.
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Redirect target must be an https URL")
        reject_private_host(parsed.hostname, field="Redirect target")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None or _origin(req.full_url) == _origin(newurl):
            return redirected
        redirected.headers = {
            name: value
            for name, value in redirected.headers.items()
            if name.lower() in _CROSS_ORIGIN_SAFE_HEADERS
        }
        return redirected


# Deliberately not installed with install_opener: that would swap the redirect
# policy for every other urllib caller in the process. The redirect-chain limit
# stays urllib's default (HTTPRedirectHandler.max_redirections).
_REDIRECT_SAFE_OPENER = urllib.request.build_opener(_ValidatingRedirectHandler)


def _error_message(url: str, code: int, raw: bytes, *, detail: str | None = None) -> str:
    """``HTTP <code> from <scheme://host>: <detail>``, the detail bounded.

    The detail is the body, or Telegram's ``description`` when the body is its
    JSON error. Callers match on it (Telegram's "message is too long").
    """
    if detail is None:
        text = raw[:_MAX_ERROR_BODY_BYTES].decode("utf-8", errors="replace").strip()
        detail = text
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                description = parsed.get("description")
                if isinstance(description, str) and description.strip():
                    detail = description.strip()
    if len(detail) > _MAX_DETAIL_CHARS:
        detail = detail[: _MAX_DETAIL_CHARS - 3].rstrip() + "..."
    message = f"HTTP {code} from {_safe_url_for_error(url)}"
    return f"{message}: {detail}" if detail else message


def _open_with_urllib(request: urllib.request.Request) -> tuple[int, bytes]:
    """Self-hosted: urllib, following a public https redirect (see above)."""
    try:
        with _REDIRECT_SAFE_OPENER.open(request, timeout=_TIMEOUT_SECONDS) as response:
            return int(response.status), response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(_MAX_ERROR_BODY_BYTES)
        except Exception:  # noqa: BLE001
            raw = b""
        raise ValueError(_error_message(request.full_url, exc.code, raw)) from exc


def _open_pinned(request: urllib.request.Request) -> tuple[int, bytes]:
    """Public hosts only: one lookup, the vetted address, no redirect (see above)."""
    url = request.full_url
    answer = safe_http.send_pinned(
        request.get_method(),
        url,
        dict(request.header_items()),
        cast(bytes | None, request.data),
        field="Destination URL",
        timeout=_TIMEOUT_SECONDS,
        max_response_bytes=_MAX_RESPONSE_BYTES,
        deadline=_DEADLINE_SECONDS,
    )
    if 200 <= answer.status < 300:
        return answer.status, answer.body
    redirect = 300 <= answer.status < 400
    # Raised from an HTTPError like the urllib path's, so a caller reading the
    # cause chain (the Test dialog's HTTP status, the ticket retry policy) sees
    # the same thing whichever path sent it.
    cause = urllib.error.HTTPError(url, answer.status, "", HTTPMessage(), None)
    message = _error_message(
        url,
        answer.status,
        answer.body,
        detail="redirects are not followed on this instance" if redirect else None,
    )
    raise ValueError(message) from cause


def _request_json(
    method: str,
    url: str,
    body: dict[str, object] | None,
    headers: dict[str, str] | None,
) -> tuple[int, dict[str, object] | None]:
    """Send one request; the 2xx status and its JSON object answer, if it has one.

    Every non-2xx raises ``ValueError("HTTP <code> from <scheme://host>: ...")``
    from a ``urllib.error.HTTPError``. An answer over :data:`_MAX_RESPONSE_BYTES`
    counts as one with no JSON object.
    """
    if urlparse(url).scheme != "https":
        raise ValueError("Destination URL must be an https URL")
    request_headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    data = None
    if body is not None:
        request_headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    opener = _open_pinned if settings.public_hosts_only else _open_with_urllib
    status, raw = opener(request)
    if not raw or len(raw) > _MAX_RESPONSE_BYTES:
        return status, None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return status, None
    return status, parsed if isinstance(parsed, dict) else None


def post_json(
    url: str,
    body: dict[str, object],
    headers: dict[str, str] | None = None,
) -> dict[str, object] | None:
    """POST JSON and return a JSON object response when one is available."""
    return _request_json("POST", url, body, headers)[1]


def post_json_with_status(
    url: str,
    body: dict[str, object],
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, object] | None]:
    """:func:`post_json`, plus the 2xx HTTP status code.

    Needed by PagerDuty Events API, which accepts events only with 202 (a 200
    from an intercepting proxy means the event was not queued). Non-2xx raises.
    """
    return _request_json("POST", url, body, headers)


def get_json(
    url: str,
    headers: dict[str, str] | None = None,
) -> dict[str, object] | None:
    """GET a URL and return a JSON object response when one is available.

    The read-side twin of :func:`post_json`. Used to poll a tracker for issue
    status."""
    return _request_json("GET", url, None, headers)[1]
