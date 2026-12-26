from __future__ import annotations

from tripl.semver import (
    compare_versions,
    is_prerelease,
    order_versions,
    parse_version,
)


def test_parse_version_returns_semver_key() -> None:
    parsed = parse_version("v2.10.0-rc.1+sha.abc")

    assert parsed.is_semver is True
    assert parsed.numeric_release == (2, 10, 0)
    assert parsed.prerelease == ((True, 0, "rc"), (False, 1, ""))


def test_parse_version_falls_back_for_invalid_semver() -> None:
    parsed = parse_version("1.02.0")

    assert parsed.is_semver is False
    assert parsed.numeric_release == (1, 2, 0)


def test_order_versions_uses_numeric_semver_components() -> None:
    versions = ["2.10.0", "1.99.0", "2.9.0", "2.10.0-alpha.1"]

    assert order_versions(versions) == ["1.99.0", "2.9.0", "2.10.0-alpha.1", "2.10.0"]


def test_order_versions_uses_prerelease_precedence() -> None:
    versions = [
        "1.0.0",
        "1.0.0-rc.1",
        "1.0.0-beta.11",
        "1.0.0-beta.2",
        "1.0.0-beta",
        "1.0.0-alpha.beta",
        "1.0.0-alpha.1",
        "1.0.0-alpha",
    ]

    assert order_versions(versions) == [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
    ]


def test_build_metadata_does_not_change_semver_precedence() -> None:
    assert compare_versions("1.0.0+build.1", "1.0.0+build.2") == 0
    assert compare_versions("1.0.0-alpha+build.1", "1.0.0") == -1
    assert order_versions(["1.0.0+build.2", "1.0.0+build.1"]) == [
        "1.0.0+build.1",
        "1.0.0+build.2",
    ]


def test_mixed_invalid_versions_use_deterministic_lexical_fallback() -> None:
    versions = ["beta", "2.0", "1.0.0", "2.0.0", "alpha", "v1.2.0"]

    # A dotted-numeric "2.0" now ranks numerically, tied with "2.0.0" and
    # placed just below it; free text still sorts lowest.
    assert order_versions(versions) == ["alpha", "beta", "1.0.0", "v1.2.0", "2.0", "2.0.0"]
    assert compare_versions("alpha", "beta") == -1
    assert compare_versions("1.0.0", "beta") == 1


def test_invalid_prerelease_numeric_identifier_uses_fallback() -> None:
    assert parse_version("1.0.0-alpha.01").is_semver is False
    assert order_versions(["1.0.0-alpha.01", "1.0.0-alpha.1"]) == [
        "1.0.0-alpha.01",
        "1.0.0-alpha.1",
    ]


def test_order_versions_keeps_build_variants_together_above_their_prerelease() -> None:
    assert order_versions(["1.9.0", "2.0.0+build.2", "2.0.0-rc.1", "2.0.0+build.1"]) == [
        "1.9.0",
        "2.0.0-rc.1",
        "2.0.0+build.1",
        "2.0.0+build.2",
    ]


# Every kind of version string, lowest first; the strings of one row have equal
# precedence and are listed in tie-break order.
_ASCENDING = [
    ["", " "],
    ["1.0.0-alpha.01"],
    ["beta"],
    ["0", "0.0.0"],
    ["1.0.0-1"],
    ["1.0.0-2"],
    ["1.0.0-10"],
    ["1.0.0-alpha"],
    ["1.0.0-alpha.1", "1.0.0-alpha.1+b"],
    ["1.0.0-alpha.beta"],
    ["1", "1.0", "1.0.0.0", "1.0.0", "1.0.0+b", "v1.0.0"],
    ["1.02.0", "1.2.0"],
    ["1.2.3"],
    ["1.2.3.4"],
    ["15.7.4"],
    ["v15.8", "15.8.0"],
    ["15.10"],
]


def test_comparison_and_order_agree_over_every_kind_of_version() -> None:
    ranked = [(rank, version) for rank, row in enumerate(_ASCENDING) for version in row]

    for left_rank, left in ranked:
        for right_rank, right in ranked:
            expected = (left_rank > right_rank) - (left_rank < right_rank)
            assert compare_versions(left, right) == expected, (left, right)
    in_order = [version for _rank, version in ranked]
    assert order_versions(reversed(in_order)) == in_order
    assert order_versions(in_order, reverse=True) == in_order[::-1]


def test_only_a_semver_with_a_prerelease_tag_is_a_prerelease() -> None:
    tagged = {v for row in _ASCENDING for v in row if is_prerelease(v)}

    assert tagged == {
        "1.0.0-1",
        "1.0.0-2",
        "1.0.0-10",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.1+b",
        "1.0.0-alpha.beta",
    }
