"""Background workers of the edge: daemon threads that run a task on an interval."""
import logging
import threading
from typing import Callable

logger = logging.getLogger(__name__)


class PeriodicWorker:
    """Runs ``task`` every ``interval_s`` seconds until stopped.

    ``task`` returns the seconds to wait before its next run, or ``None`` for
    the regular interval; this lets the outbox publisher back off while the
    backend is unreachable. An exception in ``task`` is logged and never kills
    the thread.
    """

    def __init__(self, name: str, interval_s: float, task: Callable[[], float | None],
                 run_immediately: bool = True):
        self.name = name
        self.interval_s = interval_s
        self.task = task
        self.run_immediately = run_immediately
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout)

    def wake(self) -> None:
        """Run the task now instead of waiting for the end of the interval."""
        self._wake.set()

    def _run(self) -> None:
        if not self.run_immediately:
            self._wake.wait(self.interval_s)
            self._wake.clear()
        while not self._stop.is_set():
            delay = self.interval_s
            try:
                requested = self.task()
                if requested is not None:
                    delay = requested
            except Exception:  # noqa: BLE001 - a background task must survive any failure
                logger.exception("Worker %s failed; it runs again in %.1fs", self.name, delay)
            self._wake.wait(delay)
            self._wake.clear()
