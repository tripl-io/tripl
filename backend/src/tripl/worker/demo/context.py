"""The demo recipe's seed and shared seeding context.

``DemoContext`` carries identity (``project_id``, ``branch_id``, ``slug``),
clock (``now``), determinism ``seed``, and name-to-id maps shared across
builders and pipeline steps.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

# Default scenario seed: the few authored timestamps (the "created" stagger)
# derive from it. The warehouse does not: it runs on the global clock.
DEMO_SEED = 20240711


@dataclass
class DemoContext:
    """Mutable seeding context shared across builders and pipeline steps.

    Identity + clock + seed are set up front by ``worker.demo.provision``. The
    ``*_ids`` maps are populated by earlier builders and consumed by later ones,
    keyed by *stable semantic labels* (never random uuids).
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
    event_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # event name to id
    variable_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # variable name to id
    metric_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # metric name to id
    rule_ids: dict[str, uuid.UUID] = field(default_factory=dict)  # alert rule name to id

    data_source_id: uuid.UUID | None = None
    scan_config_id: uuid.UUID | None = None
    fact_table_id: uuid.UUID | None = None
