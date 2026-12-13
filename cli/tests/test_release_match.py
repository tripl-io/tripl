import pytest

from tripl_cli.release_match import same_release


@pytest.mark.parametrize(
    ("left", "right"),
    [("6.21", "6.21.0"), ("v6.21.0", "6.21.0"), (" 6.21.0+456 ", "6.21"), ("Beta", "beta")],
)
def test_same_release(left: str, right: str) -> None:
    assert same_release(left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [("6.21", "6.21.1"), ("6.21.0-beta.1", "6.21.0"), ("6.9.0", "6.10.0"), ("beta", "6.21.0")],
)
def test_different_release(left: str, right: str) -> None:
    assert not same_release(left, right)
