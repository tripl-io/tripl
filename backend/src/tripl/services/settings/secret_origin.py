"""Origin checks preventing stored write-only secrets from moving to a new host.

Edit forms treat a blank secret as "keep the stored value", which would let an
editor redirect a stored secret (API token, webhook header, password) to an
attacker-controlled host without knowing it. Saves and draft tests that change
the endpoint origin must re-supply the secret.

Comparison uses normalized origin (scheme, host without trailing dot, non-default
port), so path changes or redundant default ports do not require re-entry.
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
