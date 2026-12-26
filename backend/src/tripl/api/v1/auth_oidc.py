"""Sign in through the instance's OpenID Connect provider (``OIDC_*``).

``start`` and the provider's ``callback`` (``_instance_login_routes``).
"""

from __future__ import annotations

from tripl.api.v1._instance_login_routes import build_router
from tripl.services.accounts import instance_login

STATE_COOKIE = "tripl_oidc_state"

router = build_router(
    prefix="/auth/oidc",
    state_cookie=STATE_COOKIE,
    provider=instance_login.oidc_provider,
    start_description="Send the browser to the instance's OpenID Connect provider.",
    callback_description=(
        "The provider's redirect back: signed in and into the app, or back to sign-in."
    ),
)
