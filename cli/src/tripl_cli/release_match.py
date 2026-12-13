"""Whether two app version strings name the same release.

A small stand-in for the server's SemVer matching, enough for ``6.21`` to equal
``6.21.0`` and ``v6.21.0``, and ``6.21.0+456`` to equal ``6.21.0``. A prerelease
tag still tells versions apart. Text that is not a dotted number compares as
trimmed, case-insensitive text.
"""

from __future__ import annotations

import re

_DOTTED = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def _key(version: str) -> tuple[tuple[int, ...], str] | str:
    text = version.strip()
    match = _DOTTED.match(text)
    if match is None:
        return text.lower()
    numbers = [int(part) for part in match.group(1).split(".")]
    while len(numbers) > 3 and numbers[-1] == 0:
        numbers.pop()
    numbers += [0] * (3 - len(numbers))
    return tuple(numbers), (match.group(2) or "").lower()


def same_release(left: str, right: str) -> bool:
    return _key(left) == _key(right)
