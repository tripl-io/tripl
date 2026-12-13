"""BigQuery project and dataset ids reject a trailing newline.

``$`` matches before a final ``\\n``, so an anchored ``match`` would let
``"ds\\n"`` through into the interpolated catalog query.
"""

from __future__ import annotations

import pytest

from tripl.core.adapters.bigquery import BigQueryAdapter


def _adapter(project: str, dataset: str | None) -> BigQueryAdapter:
    adapter = object.__new__(BigQueryAdapter)
    adapter._project = project
    adapter._dataset = dataset
    adapter._dataset_allowlist = None
    return adapter


def test_valid_ids_are_accepted() -> None:
    assert _adapter("my-proj-1", "wh_1")._schema_datasets() == ["wh_1"]


@pytest.mark.parametrize("dataset", ["wh\n", "wh\n\n", "a b"])
def test_dataset_with_trailing_newline_is_rejected(dataset: str) -> None:
    with pytest.raises(ValueError, match="Invalid BigQuery dataset id"):
        _adapter("proj", dataset)._schema_datasets()


def test_project_with_trailing_newline_is_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid BigQuery project id"):
        _adapter("proj\n", "wh")._schema_datasets()


def test_allowlisted_dataset_with_trailing_newline_is_rejected() -> None:
    adapter = _adapter("proj", "wh")
    adapter._dataset_allowlist = ("ok", "bad\n")
    with pytest.raises(ValueError, match="Invalid BigQuery dataset id"):
        adapter._schema_datasets()
