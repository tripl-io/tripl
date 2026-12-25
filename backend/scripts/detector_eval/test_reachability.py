import ast
from importlib import import_module
from pathlib import Path
from unittest import TestCase

PACKAGE = Path(__file__).parent
# The release gate and the diagnostics run by hand.
ENTRY_POINTS = ("__main__", "sensitivity", "confirmation", "notification_faults")


def imported(name: str) -> set[str]:
    tree = ast.parse((PACKAGE / f"{name}.py").read_text())
    return {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
    }


class ReachabilityTests(TestCase):
    def test_every_module_serves_an_entry_point(self) -> None:
        seen: set[str] = set()
        todo = list(ENTRY_POINTS)
        while todo:
            name = todo.pop()
            if name not in seen:
                seen.add(name)
                todo.extend(imported(name))
        modules = {p.stem for p in PACKAGE.glob("*.py") if not p.stem.startswith("test_")}
        self.assertEqual(modules - seen - {"__init__"}, set())

    def test_entry_points_import(self) -> None:
        for name in ENTRY_POINTS[1:]:
            with self.subTest(name=name):
                import_module(f"scripts.detector_eval.{name}")
