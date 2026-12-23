import heapq
import itertools
import threading
from typing import Callable


class JobQueue:
    """Runs submitted callables on a pool of worker threads.

    Higher `priority` runs first; equal priorities run in submission order.
    `on_progress(completed)` is called after each job, e.g. to update a progress bar.
    """

    def __init__(self, workers: int = 4, on_progress: Callable[[int], None] | None = None):
        self.workers = workers
        self.on_progress = on_progress or (lambda completed: None)
        self.completed = 0
        self.results: list = []
        self._jobs: list = []
        self._order = itertools.count()
        self._lock = threading.Lock()

    def submit(self, fn: Callable[[], object], priority: int = 0) -> None:
        with self._lock:
            heapq.heappush(self._jobs, (-priority, next(self._order), fn))

    def _next_job(self):
        with self._lock:
            return heapq.heappop(self._jobs)[2] if self._jobs else None

    def _worker(self) -> None:
        while (job := self._next_job()) is not None:
            result = job()
            with self._lock:
                self.results.append(result)
                self.completed += 1
                done = self.completed
            self.on_progress(done)

    def run(self) -> list:
        """Run every submitted job and wait for all of them to finish."""
        threads = [threading.Thread(target=self._worker) for _ in range(self.workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return self.results
