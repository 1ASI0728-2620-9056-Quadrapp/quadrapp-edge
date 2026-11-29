import unittest
from datetime import datetime, timedelta, timezone

from parking_sensing.domain.entities import SensorFeed, SensorReading
from parking_sensing.domain.errors import InvalidReadingError
from parking_sensing.domain.services import SpaceDetectionPolicy
from parking_sensing.domain.value_objects import ForwardReason, PassDirection, ReadingKind, SensorState

T0 = datetime(2026, 11, 26, 13, 0, 0, tzinfo=timezone.utc)
CONFIRM = timedelta(seconds=6)
REFRESH = timedelta(seconds=120)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


class SensorFeedTest(unittest.TestCase):

    def evaluate(self, feed, state, seconds):
        return feed.evaluate_space(state, at(seconds), CONFIRM, REFRESH)

    def test_change_then_confirmation_then_suppression(self):
        feed = SensorFeed("s1")
        self.assertEqual(self.evaluate(feed, SensorState.OCCUPIED, 0), ForwardReason.STATE_CHANGE)
        self.assertEqual(self.evaluate(feed, SensorState.OCCUPIED, 2), ForwardReason.UNCHANGED)
        self.assertEqual(self.evaluate(feed, SensorState.OCCUPIED, 6), ForwardReason.CONFIRMATION)
        self.assertEqual(self.evaluate(feed, SensorState.OCCUPIED, 8), ForwardReason.UNCHANGED)

    def test_refresh_after_interval(self):
        feed = SensorFeed("s1")
        self.evaluate(feed, SensorState.FREE, 0)
        self.evaluate(feed, SensorState.FREE, 6)
        self.assertEqual(self.evaluate(feed, SensorState.FREE, 125), ForwardReason.UNCHANGED)
        self.assertEqual(self.evaluate(feed, SensorState.FREE, 126), ForwardReason.REFRESH)

    def test_brief_change_is_forwarded_back(self):
        feed = SensorFeed("s1")
        self.evaluate(feed, SensorState.FREE, 0)
        self.evaluate(feed, SensorState.FREE, 6)
        self.assertEqual(self.evaluate(feed, SensorState.OCCUPIED, 10), ForwardReason.STATE_CHANGE)
        self.assertEqual(self.evaluate(feed, SensorState.FREE, 11), ForwardReason.STATE_CHANGE)
        self.assertFalse(feed.confirmed)

    def test_stamp_is_strictly_increasing(self):
        feed = SensorFeed("s1")
        first = feed.stamp(at(0))
        second = feed.stamp(at(0))
        third = feed.stamp(at(-5))  # clock went back
        self.assertLess(first, second)
        self.assertLess(second, third)


class SpaceDetectionPolicyTest(unittest.TestCase):

    def setUp(self):
        self.policy = SpaceDetectionPolicy(occupied_distance_cm=100, hysteresis_cm=10)

    def test_threshold_and_hysteresis(self):
        self.assertIs(self.policy.classify(100, None), SensorState.OCCUPIED)
        self.assertIs(self.policy.classify(105, None), SensorState.FREE)
        self.assertIs(self.policy.classify(105, SensorState.OCCUPIED), SensorState.OCCUPIED)
        self.assertIs(self.policy.classify(111, SensorState.OCCUPIED), SensorState.FREE)

    def test_out_of_range_is_rejected(self):
        for value in (0, 1.5, 401, "50", True):
            with self.subTest(value=value), self.assertRaises(InvalidReadingError):
                self.policy.classify(value, None)


class SensorReadingTest(unittest.TestCase):

    def test_rules_of_the_backend_contract(self):
        with self.assertRaises(InvalidReadingError):
            SensorReading("s1", ReadingKind.SPACE, T0)
        with self.assertRaises(InvalidReadingError):
            SensorReading("s1", ReadingKind.PASS, T0, state=SensorState.FREE, direction=PassDirection.IN)
        with self.assertRaises(InvalidReadingError):
            SensorReading("s1", ReadingKind.HEARTBEAT, T0, battery=101)
        with self.assertRaises(InvalidReadingError):
            SensorReading("x" * 81, ReadingKind.HEARTBEAT, T0)
        with self.assertRaises(InvalidReadingError):
            SensorReading("s1", ReadingKind.HEARTBEAT, datetime(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
