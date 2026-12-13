"""Matching regular expressions that users wrote, or that are built from their text.

A pattern someone saved (a field's ``contract_regex``, a property schema's
``pattern``, a scan's prerelease pattern or event-group condition) or one built
from text they wrote (an ``event_name_format`` or a plan identity read back
slot by slot) is matched here, never with ``re`` directly. ``re`` backtracks
without bound — ``^(a|aa)+$`` against sixty ``a`` and a ``!`` runs for hours —
and holds the GIL while it does, so one such pattern stalls a whole API process
or Celery worker. The ``regex`` package, in its default VERSION0 mode, reads the
syntax ``re`` reads and takes a per-match ``timeout``.

:func:`compile_pattern` asks ``re`` first, so the patterns a save accepts are
exactly the ones it accepted before: ``regex`` also reads syntax ``re`` rejects
(``\\p{L}``, ``[\\d-z]``), and admitting it would widen what the warehouse
dialects then have to refuse (``schemas/field_definition``).

A pattern both read can still match differently, because ``regex`` takes its
character classes from the Unicode properties where ``re`` uses ``str``
predicates:

- ``\\w`` (and ``\\b`` next to the characters concerned): ``regex`` counts
  combining marks (U+0300-U+036F and the like, so a decomposed ``café``) as word
  characters and does not count superscript digits and vulgar fractions
  (``²``, ``½``); ``re`` does the opposite. About 5,000 code points differ.
- ``\\s``: the separators U+001C-U+001F are whitespace to ``re`` only.
- ``\\d``: a few recent decimal digits (U+11DE0-U+11DE9) are digits to
  ``regex`` only.
- Case-insensitive ranges: ``(?i)[a-z]`` matches the dotless ``ı`` in ``re``
  only.
- POSIX classes: ``[[:alpha:]]`` is a character class to ``regex``, as it is to
  RE2 and PostgreSQL, where ``re`` reads a set of the characters ``[:alph``
  followed by a literal ``]``.

The warehouses differ from both (RE2's ``\\w`` is ASCII only); these are the
places where Python evaluation itself moved.

Pure: no database, no network.
"""

from __future__ import annotations

import functools
import math
import re
import time
from typing import Final

import regex

#: The longest one match may run. An ordinary pattern over a 2000-character
#: value finishes in microseconds; a pattern that needs this long is
#: backtracking, and more time rarely ends it.
MATCH_TIMEOUT_SECONDS: Final = 0.1

#: The most time a :class:`PatternGuard` spends on one pattern across all the
#: values of its loop. A pattern that stays just under the per-match timeout
#: would otherwise cost that much for every value.
PATTERN_BUDGET_SECONDS: Final = 2.0

# The ``re`` flags ``regex`` gives the same number. The others do not line up:
# ``re.ASCII`` is 256, which ``regex`` reads as VERSION1.
_SHARED_FLAGS: Final = re.IGNORECASE | re.MULTILINE | re.DOTALL | re.VERBOSE | re.UNICODE


class PatternError(ValueError):
    """A pattern ``re`` or ``regex`` will not compile; the message is the library's."""


@functools.lru_cache(maxsize=2048)
def compile_pattern(pattern: str, flags: int = 0) -> regex.Pattern[str]:
    """``pattern`` compiled for the matchers below; raises :class:`PatternError`.

    ``flags`` are ``re`` flags, limited to the ones ``regex`` numbers the same
    way; an inline ``(?a)`` in the pattern itself is read alike by both.
    """
    if flags & ~_SHARED_FLAGS:
        msg = f"unsupported regex flags: {flags:#x}"
        raise ValueError(msg)
    try:
        re.compile(pattern, flags)
    except re.error as exc:
        raise PatternError(str(exc)) from None
    try:
        return regex.compile(pattern, flags)
    except regex.error as exc:
        raise PatternError(str(exc)) from None


def search(pattern: regex.Pattern[str], text: str) -> regex.Match[str] | None:
    """``pattern.search(text)``, raising ``TimeoutError`` past the match timeout."""
    return pattern.search(text, timeout=MATCH_TIMEOUT_SECONDS)


def fullmatch(pattern: regex.Pattern[str], text: str) -> regex.Match[str] | None:
    """``pattern.fullmatch(text)``, raising ``TimeoutError`` past the match timeout."""
    return pattern.fullmatch(text, timeout=MATCH_TIMEOUT_SECONDS)


class PatternGuard:
    """Matches with patterns over many values, and gives a pattern up when it is too slow.

    A pattern that timed out on one value tends to time out on the next one of
    the same shape, so a loop over thousands of values would pay the timeout
    thousands of times. Once a pattern has timed out, or has spent
    ``budget_seconds`` in total, the guard answers for it without running it
    (:meth:`search` with ``None``, :meth:`fullmatch` with no match). Once all
    patterns together have spent ``total_budget_seconds``, it answers so for
    every pattern: a loop whose patterns each stay under their own budget can
    still be made to run one new pattern after another. One guard belongs to one
    loop (one request, one expectation, one scan pass): the state it keeps is
    that loop's.
    """

    def __init__(
        self,
        budget_seconds: float = PATTERN_BUDGET_SECONDS,
        *,
        total_budget_seconds: float = math.inf,
    ) -> None:
        self._budget = budget_seconds
        self._total_budget = total_budget_seconds
        self._spent: dict[tuple[str, int], float] = {}
        self._total = 0.0
        self._timed_out: set[tuple[str, int]] = set()

    def gave_up(self, pattern: regex.Pattern[str]) -> bool:
        key = (pattern.pattern, pattern.flags)
        return (
            self._total >= self._total_budget
            or key in self._timed_out
            or self._spent.get(key, 0.0) >= self._budget
        )

    def search(self, pattern: regex.Pattern[str], text: str) -> bool | None:
        """Whether ``pattern`` occurs in ``text``; ``None`` when it could not be decided."""
        decided, found = self._run(pattern, text, full=False)
        return (found is not None) if decided else None

    def fullmatch(self, pattern: regex.Pattern[str], text: str) -> regex.Match[str] | None:
        """``pattern`` over all of ``text``; ``None`` also when it could not be decided."""
        return self._run(pattern, text, full=True)[1]

    def _run(
        self, pattern: regex.Pattern[str], text: str, *, full: bool
    ) -> tuple[bool, regex.Match[str] | None]:
        if self.gave_up(pattern):
            return False, None
        key = (pattern.pattern, pattern.flags)
        spent = self._spent.get(key, 0.0)
        # Both remainders are positive here: a pattern or a loop that used its
        # budget up is given up on above.
        timeout = min(MATCH_TIMEOUT_SECONDS, self._budget - spent, self._total_budget - self._total)
        started = time.perf_counter()
        try:
            if full:
                found = pattern.fullmatch(text, timeout=timeout)
            else:
                found = pattern.search(text, timeout=timeout)
        except TimeoutError:
            self._total += time.perf_counter() - started
            self._timed_out.add(key)
            return False, None
        elapsed = time.perf_counter() - started
        self._total += elapsed
        self._spent[key] = spent + elapsed
        return True, found
