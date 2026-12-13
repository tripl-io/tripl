"""Where a stored credential is sent, so it is never sent anywhere else.

A write-only secret — a Jira API token, a webhook's secret header, a warehouse
password — was entrusted to one endpoint. Every edit form reads a blank secret
as "keep the one on file", which is right while the endpoint stays put and
wrong the moment it moves: whoever may edit the endpoint would then have the
stored secret delivered to a host of their choosing without ever knowing it.
So a save, or a draft test, that moves a secret's endpoint has to carry the
secret again, exactly as anyone pointing a new destination there would have to
know it.

Only the ORIGIN is compared — scheme, host and port, the way the network sees
them. Another path on the same host reaches the same recipient, and
``https://Acme.atlassian.net.:443/`` is ``https://acme.atlassian.net``, so
neither asks for the secret again.
"""

from __future__ import annotations

from urllib.parse import urlparse

from fastapi import HTTPException

_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_host(host: str) -> str:
    """``host`` as DNS reads it: case-insensitive, the root's trailing dot dropped."""
    return host.strip().lower().rstrip(".")


def url_origin(url: str | None) -> str | None:
    """``scheme://host[:port]`` of ``url``, normalized; None when it has neither.

    The port is left out when it is the scheme's default, so an explicit
    ``:443`` on an https URL names the same origin as none at all.
    """
    if not url:
        return None
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        return None
    scheme = parsed.scheme.lower()
    try:
        port_number = parsed.port
    except ValueError:
        # An out-of-range port: the netloc as typed still names the target.
        return f"{scheme}://{parsed.netloc.rsplit('@', 1)[-1].lower()}"
    host = normalize_host(parsed.hostname or "")
    if ":" in host:
        # ``hostname`` strips an IPv6 literal's brackets; put them back so the
        # port cannot be read as part of the address.
        host = f"[{host}]"
    port = "" if port_number in (None, _DEFAULT_PORTS.get(scheme)) else f":{port_number}"
    return f"{scheme}://{host}{port}"


def secret_would_move(
    *,
    secret_stored: bool,
    secret_given: bool,
    stored_origin: object,
    new_origin: object,
) -> bool:
    """Whether keeping the stored secret would send it to a new origin.

    False when nothing is stored, when the request carries its own secret (or
    clears it — then nothing is kept to send), or when the origin is unchanged.
    """
    return secret_stored and not secret_given and stored_origin != new_origin


def require_secret_for_new_origin(
    *,
    secret_stored: bool,
    secret_given: bool,
    stored_origin: object,
    new_origin: object,
    detail: str,
) -> None:
    """422 with ``detail`` when a save would move a stored secret to a new origin.

    Refused rather than quietly cleared or quietly kept: clearing would leave a
    destination that silently stops authenticating, and keeping is the leak.
    """
    if secret_would_move(
        secret_stored=secret_stored,
        secret_given=secret_given,
        stored_origin=stored_origin,
        new_origin=new_origin,
    ):
        raise HTTPException(status_code=422, detail=detail)
