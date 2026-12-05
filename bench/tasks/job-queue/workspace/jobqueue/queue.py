import threading
from collections import deque
from typing import Callable


class JobQueue:
    """Runs submitted callables on a pool of worker threads.

    `on_progress(completed)` is called after each job, e.g. to update a progress bar.
    """

    def __init__(self, workers: int = 4, on_progress: Callable[[int], None] | None = None):
        self.workers = workers
        self.on_progress = on_progress or (lambda completed: None)
        self.completed = 0
        self.results: list = []
        self._jobs: deque = deque()
        self._lock = threading.Lock()

    def submit(self, fn: Callable[[], object]) -> None:
        with self._lock:
            self._jobs.append(fn)

    def _next_job(self):
        with self._lock:
            if not self._jobs:
                return None
            return self._jobs.popleft()

    def _worker(self) -> None:
        while True:
            job = self._next_job()
            if job is None:
                return
            result = job()
            with self._lock:
                self.results.append(result)
            done = self.completed
            self.on_progress(done + 1)
            self.completed = done + 1

    def run(self) -> list:
        """Run every submitted job and wait for all of them to finish."""
        threads = [threading.Thread(target=self._worker) for _ in range(self.workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return self.results
