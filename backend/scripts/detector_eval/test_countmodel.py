import random
from unittest import TestCase

import numpy as np

from .countmodel import dispersion, expected, scores, starts


def poisson(rng: random.Random, mean: float) -> float:
    return float(max(0, round(rng.gauss(mean, mean**0.5))))


class CountModelTests(TestCase):
    def setUp(self) -> None:
        rng = random.Random(7)
        self.xs = [poisson(rng, 50.0) for _ in range(900)]

    def test_poisson_scores_stay_small(self) -> None:
        out = scores(self.xs, 700, 900)
        self.assertLess(max(abs(s) for s in out), 4.5)
        self.assertEqual(sum(starts([0.0, *out], 5.0)), 0)

    def test_dispersion_near_zero_on_poisson(self) -> None:
        mu = expected(self.xs)
        alpha = dispersion(np.asarray(self.xs), mu, 800)
        self.assertIsNotNone(alpha)
        self.assertLess(alpha or 1.0, 0.02)

    def test_six_hour_zero_run_scores_large(self) -> None:
        xs = [*self.xs[:800], *([0.0] * 6), *self.xs[806:]]
        out = scores(xs, 799, 812)
        self.assertLess(out[6], -10.0)
        self.assertEqual(sum(starts(out, 5.0)), 1)

    def test_expected_uses_only_the_past(self) -> None:
        changed = [*self.xs[:800], 9999.0, *self.xs[801:]]
        self.assertEqual(expected(self.xs)[800], expected(changed)[800])
        self.assertTrue(np.isnan(expected(self.xs)[0]))

    def test_open_episode_does_not_realert(self) -> None:
        self.assertEqual(
            starts([0.0, 1.0, 6.0, 7.0, 2.0, 6.0], 5.0), [False, True, False, False, True]
        )
        self.assertEqual(starts([6.0, 7.0, 2.0], 5.0), [False, False])
