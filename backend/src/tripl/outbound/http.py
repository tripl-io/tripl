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
from tripl.outbound import safe_http


def _safe_url_for_error(url: str) -> str:
    """Scheme and host only — the rest of a destination URL is often the secret.

    This used to mask the Telegram bot token with a Telegram-shaped regex, which
    left every other channel untouched: a failed Slack delivery put the full
    incoming-webhook URL into ``alert_deliveries.error_message``, which the API
    returns and the UI renders. That URL IS the credential — anyone who can read
    it can post to the channel. Generic webhooks and tracker URLs
    carry tokens in the path or query just as often.

    The status code and the response body already carry the diagnostic value;
    the host is enough to say which destination failed.
    """
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "the destination URL"
    return f"{parsed.scheme}://{parsed.netloc}"


def reject_private_target(url: str, *, field: str) -> None:
    """Re-validate the destination host immediately before the outbound request.

    Config-time validation can be bypassed by DNS rebinding (a hostname that
    resolved to a public IP at save time later resolving to 169.254.169.254 /
    RFC1918), so we re-check the resolved host here to defend the send path.
    On its own that is check-then-connect: the connection resolves the name
    again. Where outbound hosts must be public, the request itself connects to
    the address it vetted (see the outbound rules below).
    """
    hostname = urlparse(url).hostname
    if hostname:
        reject_private_host(hostname, field=field)


# The outbound rules every request below shares, in one place
# (:func:`_request_json`):
#
# * HTTPS only, redirect hops included. Every URL these channels are configured
#   with is https already (the destination validators and the fixed Telegram,
#   Linear and PagerDuty endpoints), so refusing http costs nothing and keeps
#   TLS as the defence against DNS rebinding on every hop: a rebound private
#   address cannot present a certificate for the name. An https -> http hop
#   used to be followed, which turned a public destination's 302 into a
#   plain-HTTP request to whatever address the next lookup returned.
# * When outbound hosts must be public (``Settings.public_hosts_only``:
#   OUTBOUND_PUBLIC_HOSTS_ONLY, always on a hosted instance), the request goes
#   through ``safe_http.send_pinned``: the name is resolved once, every address
#   vetted, and the connection made to the vetted one, so what was checked is
#   what is reached. No redirect is followed there: a 3xx is a failure.
#   Otherwise urllib sends it (keeping an operator's proxy settings) and a hop
#   to a public https host is followed, its target checked first.
# * Bounded reads: an answer is read up to :data:`_MAX_RESPONSE_BYTES`, an
#   error body up to :data:`_MAX_ERROR_BODY_BYTES`, and the error message
#   carries at most :data:`_MAX_DETAIL_CHARS` of it. That message is stored on
#   the delivery, written to the audit log and shown to the editor who pressed
#   Test, so it must not be a way to read a receiver's whole answer back.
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
    """Run the SSRF guard on every redirect hop, not just the configured URL.

    ``reject_private_target`` only ever sees the URL an operator saved, while
    urllib's default opener follows a 3xx to any host with no second check. A
    public destination answering ``302 -> 169.254.169.254`` therefore reached
    the metadata endpoint anyway, and a non-2xx final hop put that response
    body into the delivery error the API returns.

    Raising the guard's own ValueError instead of returning ``None`` (which
    urllib turns into an opaque HTTP 302 error) keeps the reason in the message
    the operator reads.

    The hop is still followed when the target is a public https URL, so
    credentials must be dropped when the origin changes: urllib copies every
    header except the content ones onto the new request, which handed the
    operator's Jira basic auth and webhook secret to whatever public host
    answered the 302.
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
    """:func:`post_json`, plus the HTTP status of the 2xx answer.

    For the one channel whose contract names a specific success code: the
    PagerDuty Events API answers an accepted event with 202, and anything else
    — a 200 from a proxy that swallowed the request included — is not an
    event PagerDuty has queued. Every non-2xx still raises, exactly as above.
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
