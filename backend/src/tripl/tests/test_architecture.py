"""Import rules between the layers of ``tripl``, read with ``ast`` from the source.

Today's violations are listed in ``_architecture_allowlist.py``. The lists only
shrink: a violation missing from them fails, and so does an entry that no longer
matches the source.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import NamedTuple

import pytest

from tripl.tests._architecture_allowlist import (
    CYCLE_MEMBERS,
    DEFERRED_VIOLATIONS,
    TOP_LEVEL_VIOLATIONS,
)

# Which first-level modules and packages of ``tripl`` make up each layer.
LAYER_UNITS = {
    "base": "__init__ alerting_validation config db_config json_paths semver",
    "models": "models",
    "core": "core",
    "infra": (
        "api_docs auth_utils cache crypto database extensions logging_config "
        "middleware observability realtime storage tenancy"
    ),
    "domain": (
        "alert_channel_fields alert_confirmation alert_templates alert_timeline alerting_matching "
        "alerting_property_drift anomaly_context event_monitoring metric_grid "
        "metric_monitoring"
    ),
    "schemas": "schemas",
    "outbound": "outbound",
    "services": "services",
    "api": "api",
    "worker": "worker",
    "entrypoint": "admin_cli main migrate",
}

_SHARED = "base models core infra domain schemas outbound"
ALLOWED = {
    "base": "base",
    "models": "base models",
    "core": "base models core",
    "infra": "base models core infra",
    "domain": "base models core domain",
    "schemas": "base models core domain schemas",
    "outbound": "base models core infra domain outbound",
    "services": f"{_SHARED} services",
    "api": f"{_SHARED} services api",
    "worker": f"{_SHARED} services worker",
    "entrypoint": f"{_SHARED} services api worker entrypoint",
}

_LAYER_OF = {unit: layer for layer, units in LAYER_UNITS.items() for unit in units.split()}


class Import(NamedTuple):
    source: str
    target: str
    deferred: bool


def _is_type_checking(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    name = test.attr if isinstance(test, ast.Attribute) else getattr(test, "id", None)
    return name == "TYPE_CHECKING"


def _walk(node: ast.AST, deferred: bool = False) -> Iterator[tuple[ast.stmt, bool]]:
    """Import statements that run, flagged when they sit inside a function."""
    if isinstance(node, ast.Import | ast.ImportFrom):
        yield node, deferred
        return
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        deferred = True
    children = node.orelse if _is_type_checking(node) else ast.iter_child_nodes(node)
    for child in children:
        yield from _walk(child, deferred)


def read_imports(package_dir: Path) -> tuple[set[str], set[Import]]:
    """Every module of the package outside ``tests``, and the imports between them."""
    files: dict[str, Path] = {}
    for path in package_dir.rglob("*.py"):
        parts = path.relative_to(package_dir).with_suffix("").parts
        if parts[0] == "tests":
            continue
        if parts[-1] == "__init__":
            parts = parts[:-1]
        files[".".join((package_dir.name, *parts))] = path

    imports: set[Import] = set()
    for module, path in files.items():
        package = module.split(".")
        if path.name != "__init__.py":
            package = package[:-1]
        for node, deferred in _walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            else:
                assert isinstance(node, ast.ImportFrom)
                base = node.module or ""
                if node.level:
                    parent = package[: len(package) - node.level + 1]
                    base = ".".join([*parent, *([base] if base else [])])
                targets = [
                    f"{base}.{alias.name}" if f"{base}.{alias.name}" in files else base
                    for alias in node.names
                ]
            imports.update(
                Import(module, target, deferred)
                for target in targets
                if target in files and target != module
            )
    return set(files), imports


def layer_of(module: str) -> str:
    parts = module.split(".")
    return _LAYER_OF[parts[1] if len(parts) > 1 else "__init__"]


def layer_violations(imports: set[Import]) -> tuple[set[str], set[str]]:
    """``"source -> target"`` pairs against ``ALLOWED``: (top level, deferred only)."""
    top: set[str] = set()
    deferred: set[str] = set()
    for item in imports:
        if layer_of(item.target) not in ALLOWED[layer_of(item.source)].split():
            (deferred if item.deferred else top).add(f"{item.source} -> {item.target}")
    return top, deferred - top


def cycle_members(imports: set[Import]) -> set[str]:
    """Modules in a strongly connected component larger than one."""
    graph: dict[str, set[str]] = {}
    for item in imports:
        graph.setdefault(item.source, set()).add(item.target)
        graph.setdefault(item.target, set())

    # Tarjan, iterative: the import chain is deeper than the recursion limit allows for.
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    members: set[str] = set()
    for root in graph:
        if root in index:
            continue
        work: list[tuple[str, Iterator[str]]] = []

        def visit(node: str, work: list[tuple[str, Iterator[str]]] = work) -> None:
            index[node] = low[node] = len(index)
            stack.append(node)
            on_stack.add(node)
            work.append((node, iter(graph[node])))

        visit(root)
        while work:
            node, targets = work[-1]
            for target in targets:
                if target not in index:
                    visit(target)
                    break
                if target in on_stack:
                    low[node] = min(low[node], index[target])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    component = [stack.pop()]
                    while component[-1] != node:
                        component.append(stack.pop())
                    on_stack.difference_update(component)
                    if len(component) > 1:
                        members.update(component)
    return members


@pytest.fixture(scope="module")
def source_tree() -> tuple[set[str], set[Import]]:
    return read_imports(Path(__file__).resolve().parents[1])


def _assert_matches(found: set[str], allowed: frozenset[str], what: str) -> None:
    new = sorted(found - allowed)
    stale = sorted(allowed - found)
    assert not new, f"new {what} (fix the import, do not list it): {new}"
    assert not stale, f"fixed {what} still listed (delete from the allow-list): {stale}"


def test_every_first_level_module_has_a_layer(source_tree: tuple[set[str], set[Import]]) -> None:
    units = {(module.split(".") + ["__init__"])[1] for module in source_tree[0]}
    assert units == set(_LAYER_OF)
    assert set(ALLOWED) == set(LAYER_UNITS)


def test_layer_table(source_tree: tuple[set[str], set[Import]]) -> None:
    top, deferred = layer_violations(source_tree[1])
    _assert_matches(top, TOP_LEVEL_VIOLATIONS, "module-level layer violations")
    _assert_matches(deferred, DEFERRED_VIOLATIONS, "function-level layer violations")


def test_no_import_time_cycles(source_tree: tuple[set[str], set[Import]]) -> None:
    top_level = {item for item in source_tree[1] if not item.deferred}
    assert sorted(cycle_members(top_level)) == []


def test_no_new_cycles_through_function_level_imports(
    source_tree: tuple[set[str], set[Import]],
) -> None:
    _assert_matches(cycle_members(source_tree[1]), CYCLE_MEMBERS, "modules in an import cycle")


def _write_package(root: Path, files: Mapping[str, str]) -> Path:
    for name, source in files.items():
        path = root / "tripl" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return root / "tripl"


@pytest.mark.parametrize(
    ("source", "target", "deferred"),
    [
        ("import tripl.worker.queue", "tripl.worker.queue", False),
        ("from tripl.worker import queue", "tripl.worker.queue", False),
        ("from tripl.worker.queue import send", "tripl.worker.queue", False),
        ("from ..worker import queue", "tripl.worker.queue", False),
        ("from ..worker.queue import send", "tripl.worker.queue", False),
        ("class A:\n    from tripl.worker import queue", "tripl.worker.queue", False),
        ("try:\n    import tripl.worker.queue\nexcept ImportError:\n    pass",
         "tripl.worker.queue", False),
        ("def f():\n    from tripl.worker import queue", "tripl.worker.queue", True),
        ("async def f():\n    if True:\n        import tripl.worker.queue",
         "tripl.worker.queue", True),
    ],
)  # fmt: skip
def test_every_import_form_is_read(
    tmp_path: Path, source: str, target: str, deferred: bool
) -> None:
    package = _write_package(
        tmp_path, {"core/a.py": source, "worker/__init__.py": "", "worker/queue.py": ""}
    )
    assert read_imports(package)[1] == {Import("tripl.core.a", target, deferred)}


@pytest.mark.parametrize(
    "source",
    [
        '"""Never write ``from tripl.worker import queue`` here."""',
        "# import tripl.worker.queue",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from tripl.worker import queue",
        "import typing\nif typing.TYPE_CHECKING:\n    import tripl.worker.queue",
    ],
)
def test_prose_and_type_only_imports_are_ignored(tmp_path: Path, source: str) -> None:
    package = _write_package(tmp_path, {"core/a.py": source, "worker/queue.py": ""})
    assert read_imports(package)[1] == set()


@pytest.mark.parametrize(
    ("source", "target"),
    [(source, target) for source in LAYER_UNITS for target in LAYER_UNITS],
)
def test_layer_table_is_applied_to_every_pair(source: str, target: str) -> None:
    pair = Import(
        f"tripl.{LAYER_UNITS[source].split()[-1]}.a",
        f"tripl.{LAYER_UNITS[target].split()[-1]}.b",
        False,
    )
    assert bool(layer_violations({pair})[0]) == (target not in ALLOWED[source].split())


@pytest.mark.parametrize(
    ("edges", "expected"),
    [
        ("ab bc", ""),
        ("ab ac bd cd", ""),
        ("ab ba", "ab"),
        ("ab bc ca cd", "abc"),
        ("ab ba cd dc bc", "abcd"),
        ("ab bc cd db", "bcd"),
    ],
)
def test_cycle_members(edges: str, expected: str) -> None:
    imports = {Import(source, target, False) for source, target in edges.split()}
    assert cycle_members(imports) == set(expected)
