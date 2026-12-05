import threading
import time

from jobqueue import JobQueue


def test_completed_is_exact_under_contention():
    # A slow progress callback widens any read-modify-write window on `completed`.
    for _ in range(3):
        q = JobQueue(workers=8, on_progress=lambda n: time.sleep(0.0005))
        for _ in range(400):
            q.submit(lambda: None)
        q.run()
        assert q.completed == 400


def test_priority_order_single_worker():
    order = []
    q = JobQueue(workers=1)
    q.submit(lambda: order.append("low-1"))
    q.submit(lambda: order.append("high"), priority=5)
    q.submit(lambda: order.append("low-2"))
    q.submit(lambda: order.append("mid"), priority=1)
    q.submit(lambda: order.append("high-2"), priority=5)
    q.run()
    assert order == ["high", "high-2", "mid", "low-1", "low-2"]


def test_default_priority_is_fifo():
    order = []
    q = JobQueue(workers=1)
    for i in range(20):
        q.submit(lambda i=i: order.append(i))
    q.run()
    assert order == list(range(20))


def test_results_complete_with_many_workers():
    q = JobQueue(workers=6)
    for i in range(300):
        q.submit(lambda i=i: i)
    assert sorted(q.run()) == list(range(300))
    assert q.completed == 300
