from unittest import TestCase
from unittest.mock import patch

from .confirmation import Evidence, decide, observe, paired, summarize
from .independent import H, synthetic


class ConfirmationTests(TestCase):
    def test_strong_bypasses_and_moderate_waits_once(self) -> None:
        for sign in (-1, 1):
            moderate = Evidence(sign, sign)
            self.assertEqual(decide(0, 0, Evidence(sign, sign, True)), (sign, 0))
            self.assertEqual(decide(0, 0, moderate), (0, sign))
            self.assertEqual(decide(sign, sign, Evidence(support=sign)), (sign, 0))
            self.assertEqual(decide(sign, 0, Evidence(support=sign)), (0, 0))
            self.assertEqual(decide(sign, 0, moderate), (sign, 0))

    def test_expiry_and_reversal(self) -> None:
        self.assertEqual(decide(1, 1, Evidence()), (0, 0))
        self.assertEqual(decide(1, 1, Evidence(-1, -1)), (0, -1))
        self.assertEqual(decide(1, 1, Evidence(-1, -1, True)), (-1, 0))

    def test_phase_prefix_and_strong_outage(self) -> None:
        task = synthetic("noisy", 4500)
        xs = task[2][:H] + (0.0,)
        head = observe(task, xs, H, False)
        self.assertEqual(head, Evidence(-1, -1, True))
        self.assertEqual(head, observe(task, xs + (99999.0,) * 3, H, False))

    def test_delayed_response_is_not_backdated(self) -> None:
        task = synthetic("noisy", 4501)

        def fake(task: object, xs: tuple[float, ...], i: int, full: bool) -> Evidence:
            if i < H or xs[H] == original:
                return Evidence()
            return Evidence(-1, -1) if i == H else Evidence(support=-1)

        original = task[2][H]
        with patch("scripts.detector_eval.confirmation.observe", side_effect=fake):
            r = paired(task, True)
        self.assertEqual(r["partial"], {"original": [0], "confirmed": [1]})
        self.assertEqual(r["drop"]["confirmed"], [])
        s = summarize([r])
        self.assertEqual(s["partial"]["delayed"], 1)
        self.assertEqual(s["drop"]["lost"], 1)
