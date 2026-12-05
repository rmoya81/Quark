from jobqueue import JobQueue


def test_runs_all_jobs():
    q = JobQueue(workers=2)
    for i in range(10):
        q.submit(lambda i=i: i * i)
    assert sorted(q.run()) == [i * i for i in range(10)]


def test_single_worker_counts():
    q = JobQueue(workers=1)
    for _ in range(5):
        q.submit(lambda: None)
    q.run()
    assert q.completed == 5
