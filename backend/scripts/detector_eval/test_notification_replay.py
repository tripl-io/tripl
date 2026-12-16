from unittest import TestCase

from tripl.alert_confirmation import IMMEDIATE, NEXT_HOUR, UNCONFIRMED

from .notification_faults import compare
from .notification_replay import counts


class NotificationReplayTests(TestCase):
    def test_delayed_clock_and_replacement(self) -> None:
        c = counts({0: NEXT_HOUR, 24: IMMEDIATE, 25: IMMEDIATE})
        self.assertEqual((c["before24"], c["after24"], c["common24"]), (2, 2, 0))
        self.assertEqual((c["runs"], c["later_runs"], c["lost_runs"]), (2, 1, 0))

    def test_final_unconfirmed_hour_is_censored(self) -> None:
        c = counts({11: UNCONFIRMED}, last=11)
        self.assertEqual((c["lost_runs"], c["pending_runs"], c["eligible"]), (0, 1, 0))

    def test_adjacent_hits_and_isolated_hits(self) -> None:
        c = counts({0: UNCONFIRMED, 1: IMMEDIATE, 4: UNCONFIRMED, 6: UNCONFIRMED, 7: UNCONFIRMED})
        self.assertEqual((c["runs"], c["lost_multi"], c["lost_single"]), (3, 1, 1))
        self.assertEqual(c["eligible"], 1)

    def test_late_is_lost_during_fault(self) -> None:
        c = compare(({0}, {1}), ({0, 2}, {1, 3}), 3)
        self.assertEqual((c["before"], c["after"], c["lost"], c["late"]), (1, 0, 1, 1))

    def test_background_drop_is_not_credit_for_both_policies(self) -> None:
        c = compare(({0}, set()), ({0}, {1}), 3)
        self.assertEqual((c["before"], c["after"], c["gain"]), (0, 1, 1))
