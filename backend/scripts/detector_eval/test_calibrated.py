from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from .alternatives import predict
from .budget import Config, evaluate, private
from .calibrated import MODELS, calibrate, detect, residuals
from .episodes import score_episodes
from .hourly import write_json
from .test_alternatives import sample


class BudgetTests(TestCase):
    def test_fixed_references_and_prefix(self) -> None:
        case = sample([float(90 + i % 24) for i in range(190)] + [300.0, 0.0, 0.0, 50.0, 50.0])
        ps = list(residuals(case, 0))
        expected = predict(case, 0)
        for k in MODELS:
            if k != "hybrid":
                self.assertEqual(detect(ps, k, 4), expected[k])
            prefix = sample(list(case.values[:-3]))
            self.assertEqual(detect(ps, k, 4)[:-3], detect(list(residuals(prefix, 0)), k, 4))

    def test_outage_policy(self) -> None:
        case = sample([10.0] * 170 + [0.0, 0.0, 0.0])
        for fractional, mec, hit in [(False, 0, True), (True, 0, False), (False, 50, False)]:
            ps = list(residuals(replace(case, fractional=fractional), mec))
            self.assertEqual(detect(ps, "hybrid", 1000), [False, False, False, hit, False])

    def test_caps_and_guardrails(self) -> None:
        case = sample([100.0] * 170 + [500.0, 100.0])
        ps = list(residuals(case, 0))
        for cap, t in enumerate(calibrate([case], [ps], "rolling_z", [0, 1])):
            assert t is not None
            self.assertEqual(score_episodes([case], detect(ps, "rolling_z", t))[0]["fp"], cap)
        with self.assertRaises(ValueError):
            detect(ps, "unknown", 1)
        with self.assertRaises(ValueError):
            calibrate([case], [], "hybrid", [1])
        with self.assertRaises(ValueError):
            list(residuals(replace(case, seconds=60), 0))

    def test_public_and_private(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            case = sample([100.0] * 200)
            hits = [False] * 32
            entry = {
                "included": ["a"],
                "models": {"all": {"candidate": {"incidents": score_episodes([case], hits)[0]}}},
            }
            write_json(root / "complete.json", dict(dev=entry, holdout=entry))
            config: Config = {}
            with patch("scripts.detector_eval.budget.nab", return_value=([case], [], ["a"])):
                for split in ("dev", "holdout"):
                    write_json(root / f"{split}-0.json", dict(hits=hits))
                    if split == "holdout":
                        frozen = config.copy()
                    result = evaluate(root, root, split, config)
                    self.assertIn("one/hybrid", result)
                self.assertEqual(config, frozen)
            (root / "compact").mkdir()
            write_json(
                root / "compact/a.json", dict(start=case.start.isoformat(), count=case.values)
            )
            write_json(root / "m50-0.json", dict(start_index=168, hours=30, first_seen=[170, 171]))
            r = private(root, root, ["a"], 50, config)
            self.assertEqual(r["tripl"]["episodes"], 1)
            self.assertEqual(r["one/hybrid"]["outage"], 1)
