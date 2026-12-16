from datetime import UTC, datetime
from unittest import TestCase

from .alternatives import predict, tally
from .cases import Case


def sample(xs: list[float]) -> Case:
    return Case(
        datetime(2026, 1, 1, tzinfo=UTC),
        3600,
        tuple(xs),
        dict.fromkeys(range(168, len(xs)), "normal"),
    )


class AlternativeTests(TestCase):
    def test_constant_and_shock(self) -> None:
        xs = [100.0] * 200 + [10000.0]
        for k, a in predict(sample(xs), 0).items():
            self.assertEqual(a, [False] * 32 + [True], k)
            self.assertEqual(predict(sample(xs + [0.0, 100000.0]), 0)[k][:-2], a)

    def test_gate(self) -> None:
        for a in predict(sample([10.0] * 180 + [1000.0]), 50).values():
            self.assertFalse(any(a))

    def test_repeated_shift(self) -> None:
        r = predict(sample([100.0] * 180 + [130.0] * 8), 0)
        self.assertTrue(any(r["cusum"]))
        self.assertTrue(any(r["ewma"]))

    def test_tally(self) -> None:
        self.assertEqual(tally([True, True, False, True]), 2)

    def test_future_suffix_and_daily_cycle(self) -> None:
        xs = [float(100 + 100 * (i % 24)) for i in range(240)]
        for k, r in predict(sample(xs), 0).items():
            if k != "rolling_z":
                self.assertFalse(any(r), k)
        prefix = predict(sample(xs[:190]), 0)
        changed = predict(sample(xs[:190] + [1e9] * 50), 0)
        for k, h in prefix.items():
            self.assertEqual(changed[k][: len(h)], h)

    def test_wrong_grid(self) -> None:
        with self.assertRaises(ValueError):
            predict(Case(datetime(2026, 1, 1, tzinfo=UTC), 900, (1.0,) * 10, {9: "normal"}), 0)
