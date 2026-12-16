from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .cases import Case
from .hourly import burden, write_json
from .public import benchmark
from .rescore import public, read, replay
from .stress import one


class RescoreTests(TestCase):
    def test_public_rebuild(self) -> None:
        cases = [
            Case(
                datetime(2026, 1, 1, tzinfo=UTC),
                3600,
                (1.0,) * 10,
                {7: "normal", 8: "anomaly", 9: "normal"},
                m,
            )
            for m in (False, True)
        ]
        hits = [False] * 6
        with (
            TemporaryDirectory() as tmp,
            patch("scripts.detector_eval.rescore.nab", return_value=(cases, {}, ["x", "y"])),
        ):
            root = Path(tmp)
            for i in range(2):
                write_json(root / f"dev-{i}.json", dict(hits=hits[:3], trends=hits[:3]))
            report = dict(included=["x", "y"], models=benchmark(cases, hits, hits, hits))
            result = public(root, root, "dev", report)
            self.assertEqual(result["models"]["all"]["cusum"]["incidents"]["support"], 2)
            with self.assertRaises(ValueError):
                public(root, root, "dev", dict(included=[]))

    def test_replay_and_stress(self) -> None:
        from types import SimpleNamespace

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compact").mkdir()
            path = root / "compact/a.json"
            write_json(path, dict(count=[100] * 250, start="2025-01-01T00:00:00Z"))
            row = dict(
                hours=4,
                start_index=244,
                heads=dict(tripl=[], seasonal_mad=[], weekly_mad=[]),
                first_seen=[],
                trend_seen=[],
                flips=0,
                alert_then_fold=0,
            )
            write_json(root / "m50-0.json", row)
            self.assertEqual(replay(root, root, ["a"], 50, burden([row]))["cusum"]["hours"], 0)
            with self.assertRaises(ValueError):
                replay(root, root, ["a"], 50, {})
            detector = SimpleNamespace(
                SeriesPoint=lambda t, x: x, AnomalyDetectionSettings=lambda *a: a
            )
            with (
                patch("scripts.detector_eval.stress.import_module", return_value=detector),
                patch("scripts.detector_eval.stress._scan", return_value=(set(), set(), {})),
            ):
                one(path, 82, 50, root / "result.json")
                self.assertEqual(read(root / "result.json")["spike_x3"]["holt_winters"], [0])
