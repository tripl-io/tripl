"""Every ``@override`` in the warehouse adapters overrides a method that exists."""

import importlib
import inspect
import pkgutil

import pytest

from tripl.core import adapters

_MODULES = sorted(module.name for module in pkgutil.iter_modules(adapters.__path__))


def _dangling_overrides(cls: type) -> list[str]:
    dangling = []
    for name, member in vars(cls).items():
        function = (
            member.fget if isinstance(member, property) else getattr(member, "__func__", member)
        )
        if getattr(function, "__override__", False) and not any(
            name in vars(base) for base in cls.__mro__[1:]
        ):
            dangling.append(f"{cls.__qualname__}.{name}")
    return dangling


@pytest.mark.parametrize("module_name", _MODULES)
def test_override_markers_have_a_base_definition(module_name: str) -> None:
    module = importlib.import_module(f"{adapters.__name__}.{module_name}")
    classes = [
        cls
        for _, cls in inspect.getmembers(module, inspect.isclass)
        if cls.__module__ == module.__name__
    ]

    assert [name for cls in classes for name in _dangling_overrides(cls)] == []
