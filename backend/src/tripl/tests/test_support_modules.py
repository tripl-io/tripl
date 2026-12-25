"""Test modules share helpers through a support module (``_name.py``), never through each other.

Ruff's ``banned-api`` takes exact names, not ``test_*``, so the rule is a test.
"""

import ast
from pathlib import Path

import pytest

_TESTS = Path(__file__).parent
_PACKAGE = "tripl.tests"

_ALLOWED = {
    # The credentialed BigQuery run repeats this module's own assertions.
    f"{_PACKAGE}.conformance.test_pipeline_conformance",
    # The Enterprise suite imports these from here.
    f"{_PACKAGE}.test_google_sign_in._landed",
    f"{_PACKAGE}.test_google_sign_in._sign_in",
    f"{_PACKAGE}.test_google_sign_in._user",
    f"{_PACKAGE}.test_google_sign_in.google",
    f"{_PACKAGE}.test_rbac.iter_api_routes",
}


def _imported_from_test_modules(source: str, package: str = _PACKAGE) -> set[str]:
    """Every dotted name ``source`` imports from a test module, or a test module itself."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parents = package.split(".")
            base = parents[: len(parents) - node.level + 1] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return {
        name
        for name in names
        if name.startswith(f"{_PACKAGE}.")
        and any(part.startswith("test_") for part in name.split(".")[2:])
    }


def test_no_test_module_is_imported() -> None:
    offenders = {
        f"{path.relative_to(_TESTS)}: {name}"
        for path in sorted(_TESTS.rglob("*.py"))
        for name in _imported_from_test_modules(
            path.read_text(encoding="utf-8"),
            ".".join([_PACKAGE, *path.relative_to(_TESTS).parent.parts]),
        )
        - _ALLOWED
    }
    assert not offenders, "Move the shared helper to a support module (_name.py)."


@pytest.mark.parametrize(
    ("source", "package", "found"),
    [
        ("from tripl.tests.test_x import _seed", _PACKAGE, "tripl.tests.test_x._seed"),
        ("import tripl.tests.test_x", _PACKAGE, "tripl.tests.test_x"),
        ("import tripl.tests.test_x as x", _PACKAGE, "tripl.tests.test_x"),
        ("from tripl.tests import test_x", _PACKAGE, "tripl.tests.test_x"),
        ("from . import test_x", _PACKAGE, "tripl.tests.test_x"),
        ("from .test_x import _seed", _PACKAGE, "tripl.tests.test_x._seed"),
        (
            "from ..test_x import _seed",
            f"{_PACKAGE}.conformance",
            "tripl.tests.test_x._seed",
        ),
        (
            "def f():\n    from tripl.tests.conformance.test_x import _seed",
            _PACKAGE,
            "tripl.tests.conformance.test_x._seed",
        ),
    ],
)
def test_every_import_form_is_seen(source: str, package: str, found: str) -> None:
    assert _imported_from_test_modules(source, package) == {found}


@pytest.mark.parametrize(
    "source",
    [
        "from tripl.tests._people import People",
        "from tripl.tests.conftest import TestSessionLocal",
        "from tripl.models.data_source import test_status",
    ],
)
def test_other_imports_are_left_alone(source: str) -> None:
    assert _imported_from_test_modules(source) == set()
