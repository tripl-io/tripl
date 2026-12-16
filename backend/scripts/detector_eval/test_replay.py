import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .replay import summarize


def row(bucket: int, kept: int | None = None) -> list[object]:
    return [bucket, "u", 200, 80, 12, kept, None]


class ReplayTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str = "sample", /, **fields: object) -> None:
        series = {"id": name, "first_end": 40, "N": 43, "scans": [], **fields}
        (self.root / f"{name}.json").write_text(json.dumps(series))

    def test_sparse_scans_and_head_window(self) -> None:
        self.write("quiet")
        self.write(
            scans=[
                # Bucket 36's head preceded the replay. Ignore its later disappearance.
                {"end": 40, "b": [row(36, 1), row(37, 1)], "m": [36], "f": []},
                {"end": 41, "b": [row(37, 1)], "m": [38], "f": [36]},
                # A skipped probe at 42 makes both rows disappear.
                {"end": 43, "b": [row(39), row(40)], "m": [40], "f": [37]},
            ]
        )
        self.assertEqual(
            summarize(self.root),
            {
                "series": 2,
                "buckets": 8,
                "candidate_head": 2,
                "baseline_head": 2,
                "new_head": 1,
                "lost_head": 1,
                "candidate_flips": 1,
                "baseline_flips": 1,
                "new_flips": 1,
                "lost_flips": 1,
                "alert_then_fold": 1,
            },
        )

    def test_disappearing_twice_counts_once_and_folding_must_follow_kept(self) -> None:
        self.write(
            scans=[
                {"end": 40, "b": [row(37)], "m": [37], "f": []},
                {"end": 41, "b": [], "m": [], "f": [37]},
                {"end": 42, "b": [row(37, 1)], "m": [], "f": []},
            ]
        )
        result = summarize(self.root)
        self.assertEqual(result["candidate_flips"], 1)
        self.assertEqual(result["new_flips"], 0)
        self.assertEqual(result["alert_then_fold"], 0)

    def test_expiring_from_window_is_not_a_flip(self) -> None:
        self.write(N=71, scans=[{"end": 67, "b": [row(37)], "m": [37], "f": []}])
        self.assertEqual(summarize(self.root)["candidate_flips"], 0)

    def test_reject_empty_duplicate_and_screening(self) -> None:
        with self.assertRaises(ValueError):
            summarize(self.root)
        self.write()
        self.write("other", id="sample")
        with self.assertRaises(ValueError):
            summarize(self.root)
        self.root = self.root / "run_s24"
        self.root.mkdir()
        self.write()
        with self.assertRaisesRegex(ValueError, "stride"):
            summarize(self.root)

    def test_reject_invalid_data(self) -> None:
        scan = {"end": 40, "b": [], "m": [], "f": []}
        cases: list[dict[str, object]] = [
            {"N": 39},
            {"stride": 24},
            {"scans": [scan, scan]},
            {"scans": [{}]},
            {"scans": [{**scan, "end": 44}]},
            {"scans": [{**scan, "b": [[37]]}]},
            {"scans": [{**scan, "b": [row(37, 3)]}]},
            {"scans": [{**scan, "m": [38]}]},
            {"scans": [{**scan, "f": ["37"]}]},
            {"scans": [{**scan, "m": None}]},
            {"scans": None},
        ]
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.write(**fields)
                summarize(self.root)
