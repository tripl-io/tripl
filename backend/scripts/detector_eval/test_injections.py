from unittest import TestCase

from .injections import perturb


class InjectTests(TestCase):
    def test_change_only_event(self) -> None:
        xs = (120.0,) * 10
        self.assertEqual(perturb(xs, 2, 3, 0.0), (120.0, 120.0, 0.0, 0.0, 0.0) + (120.0,) * 5)
        self.assertEqual(perturb(xs, 8, 2, 1.5), xs[:8] + (180.0, 180.0))

    def test_paired_challenge(self) -> None:
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from .injections import challenge

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compact").mkdir()
            (root / "compact/a.json").write_text(
                json.dumps({"start": "2026-01-01T00:00:00Z", "count": [100] * 240})
            )
            result = challenge(root, ["a"], 50)
            self.assertEqual(result["outage"]["holt_winters"]["new_first"], 1)
            self.assertEqual(result["spike_x3"]["cusum"]["new_during"], 1)

    def test_settling_and_late_anchor(self) -> None:
        from unittest.mock import patch

        from .stress import visible

        with patch(
            "scripts.detector_eval.stress._scan",
            side_effect=[({99}, set(), {}), ({100}, set(), {}), ({100}, {101}, {})],
        ) as f:
            self.assertEqual(visible(None, [], None, 100, 3), [False, True, True])
            self.assertEqual([x.args[-1] for x in f.call_args_list], [103, 104, 105])
