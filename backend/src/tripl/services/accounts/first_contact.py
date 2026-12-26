"""The one sentence that says what tripl is, for someone who did not choose it.

Used where a person meets tripl without having set it up: the invitation
email (:mod:`invitation_email`) and the notice that someone added them to a
project (:mod:`project_member_service`). The frontend copy is
``frontend/src/lib/firstContact.ts``; ``test_first_contact_mirror`` keeps the
two equal.
"""

from __future__ import annotations

WHAT_TRIPL_IS = (
    "tripl checks your team's tracking plan against the events that arrive in the "
    "warehouse and posts to your channel when something breaks."
)
