"""The invitation email and the invite screens say the same thing about tripl.

The invitee reads the email, then the invite page, and often first the text a
colleague pasted from the invite dialog. The backend copy lives in
``services/invitation_email.py``, the frontend one in
``frontend/src/lib/firstContact.ts``. If they drift, the person who never chose
tripl gets two different answers to "what is this for me".
"""

from __future__ import annotations

from pathlib import Path

from tripl.services.invitation_email import INVITED_FACTS, NOTHING_TO_SET_UP, WHAT_TRIPL_IS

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
