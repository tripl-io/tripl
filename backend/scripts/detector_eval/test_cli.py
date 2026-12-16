import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from . import __main__ as cli


class CommandTests(TestCase):
    def test_require_valid_source(self) -> None:
        for args in [[], ["--history", "x"], ["--verdicts", "x"], ["--nab", "x", "--budget", "0"]]:
            with self.assertRaises(ValueError):
                cli.evaluate(["--base", "HEAD", *args])

    def test_report_and_replay_identity(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            replay = root / "11111111_vs_22222222_mec50"
            replay.mkdir()
            (replay / "data.json").write_text(
                json.dumps(dict(id="private_name", N=30, first_end=25, scans=[]))
            )
            (root / "data").mkdir()
            (root / "labels").mkdir()
            (root / "labels/combined_labels.json").write_text('{"a.csv":["2026-03-04 08:00:00"]}')
            (root / "data/a.csv").write_text(
                "timestamp,value\n" + "".join(f"2026-03-04 0{i}:00:00,10\n" for i in range(9))
            )
            args = ["--base", "old", "--candidate", "new", "--replay", str(replay), "--nab", tmp]
            with (
                patch.object(cli, "commit", side_effect=["2" * 40, "1" * 40]),
                patch.object(cli, "predict", side_effect=[[True, False], [False, True]]),
            ):
                report = cli.evaluate(args)
            self.assertNotIn("private_name", json.dumps(report))
            self.assertEqual(report["nab"]["delta"]["recall"], 1)
            self.assertEqual(report["replay"]["mec50"]["buckets"], 6)
            with patch.object(cli, "commit", return_value="3" * 40), self.assertRaises(ValueError):
                cli.evaluate(args)

    def test_public_cohort(self) -> None:
        from datetime import UTC, datetime

        from .cases import Case
        from .public import benchmark

        case = Case(
            datetime(2025, 1, 1, tzinfo=UTC),
            3600,
            (1.0,) * 10,
            {7: "normal", 8: "anomaly", 9: "normal"},
        )
        report = benchmark([case], [False, False, False], [False, True, True])
        self.assertEqual(report["all"]["candidate"]["incidents"]["tp"], 1)
        self.assertEqual(report["counts"]["delta"]["recall"], 1)
        self.assertIn("seasonal_mad", report["all"])
        self.assertNotIn("continuous", report)
