"""SemVer-aware helpers for app version ordering."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# Per the SemVer spec, a numeric prerelease identifier has no leading zero.
_PRERELEASE_IDENTIFIER = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER_RE = re.compile(
    r"^[vV]?"
    r"(?P<release>(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2})"
    rf"(?:-(?P<prerelease>{_PRERELEASE_IDENTIFIER}(?:\.{_PRERELEASE_IDENTIFIER})*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"$"
)
# A version that is not strict SemVer but is still a plain dotted number —
# ``15.8``, ``15.10``, ``1.2.3.4``, ``1.02.0``. Compared numerically segment by
# segment rather than as text.
_DOTTED_NUMERIC_RE = re.compile(r"^[vV]?\d+(?:\.\d+)*$")

# How many latest releases (by SemVer order) to retain as explicit series in
# app-version breakdowns; older releases roll up into the shared "Other" bucket.
# Retention is applied at READ time over the full requested window so the kept
# set stays stable regardless of how collection was chunked.
DEFAULT_APP_VERSION_KEEP_RELEASES = 5
# Bound project configuration so accidental or hostile inputs cannot request an
# impractically large number of chart series or overflow the database integer.
MAX_APP_VERSION_KEEP_RELEASES = 100
# Display label for releases outside the retained window.
APP_VERSION_OTHER_LABEL = "Other"


type _PrereleaseIdentifier = tuple[bool, int, str]


@dataclass(frozen=True)
class ParsedVersion:
    is_semver: bool
    # Numeric release segments of a SemVer or a plain dotted number (``"15.8"``
    # -> ``(15, 8)``); ``None`` for free text.
    numeric_release: tuple[int, ...] | None
    # ``(is_text, number, text)`` per identifier, which orders as SemVer does:
    # numbers below text, a prefix below the longer list.
    prerelease: tuple[_PrereleaseIdentifier, ...] = ()


def parse_version(version: str) -> ParsedVersion:
    """Parse a version string as SemVer, a dotted number or free text."""
    normalized = version.strip()
    match = _SEMVER_RE.fullmatch(normalized)
    if match is not None:
        return ParsedVersion(
            is_semver=True,
            numeric_release=_segments(match["release"]),
            prerelease=tuple(
                (False, int(part), "") if part.isdigit() else (True, 0, part)
                for part in (match["prerelease"] or "").split(".")
                if part
            ),
        )
    if _DOTTED_NUMERIC_RE.fullmatch(normalized) is not None:
        return ParsedVersion(is_semver=False, numeric_release=_segments(normalized.lstrip("vV")))
    return ParsedVersion(is_semver=False, numeric_release=None)


def compare_versions(left: str, right: str) -> int:
    """Compare two version strings.

    Returns -1 when ``left < right``, 1 when ``left > right``, and 0 when both
    values have the same precedence or the same lexical fallback value.

    Numbered versions — SemVer, and dotted numbers that are not strict SemVer
    (``15.8``, ``15.10``, ``1.2.3.4``) — compare by their numeric segments, a
    missing segment reading as ``0``: ``15.9 < 15.10`` and ``15.7.4 < 15.8``.
    A SemVer prerelease sorts below the bare release it precedes. Free-text
    versions (``beta``) compare as text and sort below every numbered one.
    """
    left_key, right_key = _precedence(left), _precedence(right)
    return (left_key > right_key) - (left_key < right_key)


def order_versions(versions: Iterable[str], *, reverse: bool = False) -> list[str]:
    """Return versions ordered by precedence, ties broken deterministically."""
    return sorted(
        versions,
        key=lambda version: (
            _precedence(version),
            parse_version(version).is_semver,
            version.strip(),
            version,
        ),
        reverse=reverse,
    )


def is_prerelease(version: str) -> bool:
    """True when ``version`` parses as SemVer with a non-empty prerelease tag.

    A prerelease build (e.g. ``"3.0.0-beta.1"`` / ``"2.1.0-rc.2"``) is a
    dev/tester artifact that must never be treated as the latest/active release.
    Non-SemVer strings have no prerelease component and so are never prereleases.
    """
    return bool(parse_version(version).prerelease)


def _segments(release: str) -> tuple[int, ...]:
    return tuple(int(part) for part in release.split("."))


def _precedence(
    version: str,
) -> tuple[bool, tuple[int, ...], bool, tuple[_PrereleaseIdentifier, ...], str]:
    parsed = parse_version(version)
    if parsed.numeric_release is None:
        return (False, (), False, (), version.strip())
    release = parsed.numeric_release
    while release and release[-1] == 0:
        release = release[:-1]
    return (True, release, not parsed.prerelease, parsed.prerelease, "")
