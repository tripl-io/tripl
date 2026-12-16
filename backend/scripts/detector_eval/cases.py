from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class Case:
    start: datetime
    seconds: int
    values: tuple[float, ...]
    labels: dict[int, str]
    fractional: bool = False
    close_delay: dict[int, float] = field(default_factory=dict)
