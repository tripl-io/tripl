"""Whether a project's event series are scored — decided in ONE place.

The switch is the project's ``ProjectAnomalySettings`` row, not the scan
config: detection has to be on and the events scope ticked. A project with no
row reads as off. Which events a run scores then follows from the scans that
collect them.

Pure leaf (models only, no service or worker imports) so the async request path
and the sync worker import the same rule and cannot drift, like
``tripl.metric_monitoring``.
"""

from __future__ import annotations

from tripl.models.project_anomaly_settings import ProjectAnomalySettings


def events_are_scored(settings: ProjectAnomalySettings | None) -> bool:
    return settings is not None and settings.anomaly_detection_enabled and settings.detect_events
