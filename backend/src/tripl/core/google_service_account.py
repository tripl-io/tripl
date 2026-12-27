"""Google service-account key pinning for tenant-supplied credentials."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: The only OAuth token endpoint an organization's service account is exchanged
#: at. google-auth POSTs a signed JWT to the key file's ``token_uri`` on every
#: token refresh, so a value taken from an organization's JSON would let a
#: tenant point the server at any host (an internal one included).
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
#: The only universe an organization's bucket may live in: another one moves
#: every storage and token request to ``*.{universe_domain}``.
GOOGLE_UNIVERSE_DOMAIN = "googleapis.com"


class UnsafeServiceAccount(ValueError):
    """A service-account key names a universe other than Google's public one."""


def pinned_service_account_info(info: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of a service-account key pinned to Google's public endpoints.

    Overwrites ``token_uri`` with :data:`GOOGLE_TOKEN_URI` and raises
    :class:`UnsafeServiceAccount` for any other ``universe_domain``. Applied on
    save and when building a driver so stored keys cannot reach another host.
    """
    universe = info.get("universe_domain")
    if universe not in (None, "", GOOGLE_UNIVERSE_DOMAIN):
        raise UnsafeServiceAccount(
            f"service-account universe_domain must be {GOOGLE_UNIVERSE_DOMAIN!r}"
        )
    pinned = {key: value for key, value in info.items() if key != "universe_domain"}
    pinned["token_uri"] = GOOGLE_TOKEN_URI
    return pinned
