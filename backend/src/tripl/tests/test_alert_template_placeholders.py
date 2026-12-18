"""Unknown `${name}` placeholders in a rule's templates are rejected by name."""

from __future__ import annotations

import pytest

from tripl.alert_templates import validate_template_configuration


def test_unknown_message_placeholder_is_named() -> None:
    with pytest.raises(ValueError) as exc:
        validate_template_configuration(
            destination_type="slack",
            message_format="plain",
            message_template="${rule_nme} fired",
            items_template=None,
        )
    assert str(exc.value) == "Unknown placeholders in the message template: ${rule_nme}"


def test_unknown_item_placeholder_is_named() -> None:
    with pytest.raises(ValueError) as exc:
        validate_template_configuration(
            destination_type="slack",
            message_format="plain",
            message_template=None,
            items_template="${nope}",
        )
    assert str(exc.value) == "Unknown placeholders in the item template: ${nope}"
