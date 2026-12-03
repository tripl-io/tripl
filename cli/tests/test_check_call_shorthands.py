"""``name_arg`` / ``properties_arg`` given as a label: a shorthand, not an ``args`` map.

Without ``args`` every label maps to the field of its name; a shorthand label
maps one more argument and leaves that default for the others. Fixtures are
synthetic.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tripl_cli.check import yamlish
from tripl_cli.check.config import CheckConfig, parse
from tripl_cli.check.scan import scan

SOURCE = 'Tracker.log(category: "auth", action: "login", info: ["k": "v"])\n'


def _config(root: Path, call: str) -> CheckConfig:
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "a.swift").write_text(SOURCE, encoding="utf-8")
    text = f"""
        project: demo
        sources: ["src/**"]
        event_types:
          se:
            calls: [{call}]
    """
    return parse(yamlish.loads(textwrap.dedent(text)), path=None, base=root)


def _sent(config: CheckConfig) -> list[tuple[dict[str, object], object]]:
    return [(dict(item.fields), item.properties) for item in scan(config).items]


@pytest.mark.parametrize(
    "call",
    [
        "{function: Tracker.log, properties_arg: info}",
        "{function: Tracker.log, properties_arg: info, name_arg: event}",
    ],
)
def test_a_label_shorthand_keeps_the_default_mapping_of_other_labels(
    tmp_path: Path, call: str
) -> None:
    [(fields, properties)] = _sent(_config(tmp_path, call))
    assert fields == {"category": "auth", "action": "login"}
    assert properties is not None


def test_explicit_args_still_read_only_the_labels_they_list(tmp_path: Path) -> None:
    config = _config(
        tmp_path, "{function: Tracker.log, args: {category: category}, properties_arg: info}"
    )
    [(fields, properties)] = _sent(config)
    assert fields == {"category": "auth"}
    assert properties is not None
