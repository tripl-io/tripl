"""The demo recipe's version and seed, and the context its builders share.

``DemoContext`` carries the identity (``project_id``/``branch_id``/``slug``),
the clock (``now``), the determinism ``seed`` and the stable semantic references
(name -> id maps) later builders and pipeline steps read instead of threading
ORM objects between modules.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

# Bumped to "5": the demo reads a real warehouse. The plan comes from the shared
# roster (157 events instead of 18) and every observation from tripl's scan and
# metrics replay, so a recipe-4 demo is a different product: it gets the Reset
# banner. This string is also what ``search_embeddings._parse_fixture`` matches
# the precomputed vector bundle against, so the bundle must be regenerated for
# the same recipe (``scripts/generate_demo_search_embeddings.py``); until it
# is, demos fall back to lexical search.
DEMO_RECIPE_VERSION = "5"

# Default scenario seed: the few authored timestamps (the "created" stagger)
# derive from it. The warehouse does not: it runs on the global clock.
DEMO_SEED = 20240711


@dataclass
class DemoContext:
    """Mutable seeding context shared across builders and pipeline steps.

    Identity + clock + seed are set up front by ``demo_service``. The ``*_ids``
    maps are populated by earlier builders and consumed by later ones, keyed by
    *stable semantic labels* (never random uuids).
    """

    project_id: uuid.UUID
    branch_id: uuid.UUID
    slug: str
    now: datetime
    seed: int = DEMO_SEED
    # The demo creator is the only real user in the seed; ``None`` when unknown
    # (e.g. a direct builder test). Builders that reference a real user skip
    # rather than invent one when this is ``None``.
    created_by: uuid.UUID | None = None

    # Stable semantic references, populated as builders run.
    event_type_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    # Field key is "<event_type_name>.<field_name>", e.g. "screen_view.platform".
    field_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    meta_field_ids: dict[str, uuid.UUID] = field(default_factory=dict)
    event_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # event name -> id
    variable_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # var name -> id
    metric_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # metric name -> id
    rule_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # alert rule name -> id

    data_source_id: uuid.UUID | None = None
    scan_config_id: uuid.UUID | None = None
    fact_table_id: uuid.UUID | None = None
