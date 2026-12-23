import time

from jobqueue import JobQueue


def test_completed_exact_with_slow_progress():
    q = JobQueue(workers=8, on_progress=lambda n: time.sleep(0.001))
    for _ in range(200):
        q.submit(lambda: None)
    q.run()
    assert q.completed == 200


def test_priorities():
    order = []
    q = JobQueue(workers=1)
    q.submit(lambda: order.append("a"))
    q.submit(lambda: order.append("b"), priority=2)
    q.run()
    assert order == ["b", "a"]
