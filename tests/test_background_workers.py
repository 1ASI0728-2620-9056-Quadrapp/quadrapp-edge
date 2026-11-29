"""The background workers keep their interval whatever their task returns."""
import threading
import time
import unittest

from app import at_regular_interval
from shared.infrastructure.workers import PeriodicWorker


class BackgroundWorkersTest(unittest.TestCase):

    def runs_of(self, result, interval_s: float, seconds: float) -> int:
        runs = []

        def task():
            runs.append(threading.current_thread())
            return result

        worker = PeriodicWorker("test", interval_s, at_regular_interval(task))
        worker.start()
        time.sleep(seconds)
        worker.stop()
        return len(runs)

    def test_a_task_that_returns_an_object_keeps_running(self):
        self.assertGreaterEqual(self.runs_of(object(), 0.05, 0.6), 3)

    def test_a_task_that_returns_zero_does_not_spin(self):
        self.assertEqual(self.runs_of(0, 30, 0.3), 1)


if __name__ == "__main__":
    unittest.main()
