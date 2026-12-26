"""``id_chunks.chunked`` is the one slicer; it hands a list back as lists."""

from __future__ import annotations

from tripl.core.id_chunks import IN_CHUNK_SIZE, chunked


def test_chunked_slices_keep_the_input_type() -> None:
    # The sizes are pinned in ``test_prelaunch_services_api``; this is the type.
    assert all(isinstance(chunk, list) for chunk in chunked(list(range(IN_CHUNK_SIZE + 1))))
    assert list(chunked((1, 2, 3), 2)) == [(1, 2), (3,)]
