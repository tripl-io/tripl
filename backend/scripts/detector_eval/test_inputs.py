import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from .inputs import nab, verdicts

SCOPE = {"scope_type": "event", "scope_ref": "x", "scan_config_id": "scan-a"}
ROW = {**SCOPE, "bucket": "2026-01-01T07:00:00Z", "verdict": "real_issue", "actual_value": None}
SERIES = {
    **SCOPE,
    "start": "2026-01-01T00:00:00Z",
    "interval_seconds": 3600,
    "count": list(range(9)),
}


class InputTests(TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.export = self.root / "export.json"
        self.history = self.root / "history.json"
        self.export.write_text(json.dumps({"total": 1, "truncated": False, "items": [ROW]}))
        self.history.write_text(json.dumps([SERIES]))

    def test_verdicts_join_by_scan_and_utc_without_using_detector_columns(self) -> None:
        extra = {**ROW, "bucket": "2026-01-01T10:00:00+02:00", "verdict": "tracking_bug"}
        self.export.write_text(json.dumps({"total": 2, "truncated": False, "items": [ROW, extra]}))
        self.history.write_text(
            json.dumps([{**SERIES, "scan_config_id": "scan-b"}, {**SERIES, "fractional": True}])
        )
        (case,) = verdicts(self.export, self.history)
        self.assertEqual(case.start, datetime(2026, 1, 1, tzinfo=UTC))
        self.assertEqual(case.seconds, 3600)
        self.assertEqual(case.labels, {7: "real_issue", 8: "tracking_bug"})
        self.assertEqual(case.values, tuple(range(9)))
        self.assertTrue(case.fractional)

    def test_reject_incomplete_or_ambiguous_labels(self) -> None:
        bad_rows: list[dict[str, object]] = [
            {"bucket": "2026-01-01T06:00:00Z"},
            {"bucket": "2026-01-01T07:00:01Z"},
            {"bucket": "2026-01-01T09:00:00Z"},
            {"bucket": "2026-01-01T07:00:00"},
            {"scan_config_id": None},
            {"verdict": "not_a_verdict"},
        ]
        documents: list[dict[str, object]] = [
            {"truncated": True},
            {"total": 2},
            {"total": 2, "items": [ROW, ROW]},
            {"total": 0, "items": []},
            {"items": [None]},
            *(dict[str, object](items=[{**ROW, **change}]) for change in bad_rows),
        ]
        for overrides in documents:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                doc = {"total": 1, "truncated": False, "items": [ROW], **overrides}
                self.export.write_text(json.dumps(doc))
                verdicts(self.export, self.history)

    def test_reject_invalid_history(self) -> None:
        changes: list[dict[str, object]] = [
            {"count": [1] * 8 + [float("nan")]},
            {"count": [False] * 9},
            {"start": "2026-01-01"},
            {"interval_seconds": 0},
            {"fractional": "no"},
        ]
        for data in [[SERIES, SERIES], [], *([{**SERIES, **change}] for change in changes)]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.history.write_text(json.dumps(data))
                verdicts(self.export, self.history)

    def test_nab_subset_includes_negative_examples(self) -> None:
        (self.root / "labels").mkdir()
        (self.root / "data/sample").mkdir(parents=True)
        csv = self.root / "data/sample/file.csv"
        times = [f"2014-04-01 {i:02}:00:00" for i in range(9)]
        csv.write_text("timestamp,value\n" + "".join(f"{t},-0.25\n" for t in times))
        labels = self.root / "labels/combined_labels.json"
        labels.write_text(json.dumps({"sample/file.csv": [times[8]], "other.csv": []}))
        (case,), _, _ = nab(self.root, "dev", 3600)
        self.assertEqual(case.labels, {7: "normal", 8: "anomaly"})
        self.assertEqual(case.seconds, 3600)
        self.assertTrue(case.fractional)
        for annotations in [{}, {"sample/file.csv": ["2014-04-01 00:11:00"]}]:
            with self.subTest(annotations=annotations), self.assertRaises(ValueError):
                labels.write_text(json.dumps(annotations))
                nab(self.root, "dev", 3600)
        labels.write_text(json.dumps({"sample/file.csv": []}))
        csv.write_text(csv.read_text().replace("08:00:00", "09:00:00"))
        with self.assertRaisesRegex(ValueError, "irregular"):
            nab(self.root, "dev", 3600)

    def test_nab_split_and_explicit_exclusions(self) -> None:
        (self.root / "labels").mkdir()
        data = self.root / "data"
        (data / "realKnownCause").mkdir(parents=True)
        names = ["realKnownCause/nyc_taxi.csv", "clean.csv", "early.csv"]
        times = [f"2014-04-01 {i:02}:00:00" for i in range(10)]
        for name in names:
            (data / name).write_text("timestamp,value\n" + "".join(f"{t},1\n" for t in times))
        (self.root / "labels/combined_labels.json").write_text(
            json.dumps({names[0]: [times[8]], names[1]: [], names[2]: [times[1]]})
        )
        dev, skipped, used = nab(self.root, "dev", 3600)
        self.assertEqual(used, ["clean.csv"])
        self.assertEqual(list(skipped), ["early.csv"])
        self.assertTrue(dev[0].fractional)
        held, skipped, used = nab(self.root, "holdout", 3600)
        self.assertEqual(used, [names[0]])
        self.assertFalse(skipped)
        self.assertFalse(held[0].fractional)
