"""The invitation email and the invite screens say the same thing about tripl.

The invitee reads the email, then the invite page, and often first the text a
colleague pasted from the invite dialog. The backend copy lives in
``services/accounts/invitation_email.py``, the frontend one in
``frontend/src/lib/firstContact.ts``. If they drift, the person who never chose
tripl gets two different answers to "what is this for me".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from tripl.services.accounts import invitation_email
from tripl.services.accounts.invitation_email import INVITED_FACTS, NOTHING_TO_SET_UP, WHAT_TRIPL_IS

_FIRST_CONTACT_TS = Path(__file__).resolve().parents[4] / "frontend/src/lib/firstContact.ts"


def _ts_source() -> str:
    return _FIRST_CONTACT_TS.read_text(encoding="utf-8")


def test_the_frontend_says_what_tripl_is_in_the_emails_words() -> None:
    source = _ts_source()

    assert f'"{WHAT_TRIPL_IS}"' in source
    assert f"'{NOTHING_TO_SET_UP}'" in source


def test_the_three_facts_match_in_order() -> None:
    source = _ts_source()

    positions = []
    for title, text in INVITED_FACTS:
        assert f"title: '{title}'" in source, title
        assert f"'{text}'" in source, title
        positions.append(source.index(f"title: '{title}'"))
    assert positions == sorted(positions)


def _mail(role: str) -> invitation_email.InvitationMail:
    return invitation_email.InvitationMail(
        recipient="new@example.com",
        organization_name="Acme",
        link="https://tripl.example.com/invite/x",
        email_config=cast(Any, None),  # build() never reads it
        inviter_name="Ann",
        role=role,
    )


def test_a_member_is_told_there_is_nothing_to_set_up() -> None:
    _, body = invitation_email.build(_mail("member"))

    assert f"{WHAT_TRIPL_IS} {NOTHING_TO_SET_UP}" in body
    for title, _text in INVITED_FACTS:
        assert f"{title}: " in body


def test_an_admin_or_owner_is_invited_to_run_tripl_not_to_use_it() -> None:
    for role in ("admin", "owner"):
        _, body = invitation_email.build(_mail(role))

        assert WHAT_TRIPL_IS in body
        assert NOTHING_TO_SET_UP not in body
        assert all(title not in body for title, _text in INVITED_FACTS)


def test_no_fact_claims_an_incident_closes_by_itself() -> None:
    # An untouched incident stays open (alerting.md, the Inbox caption).
    for _title, text in INVITED_FACTS:
        assert "on its own" not in text
