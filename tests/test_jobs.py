"""Persistent job queue: dedupe, retries, restart recovery and the worker loop."""

from wardrobe_intel.jobs import JobQueue, JobWorker


def test_enqueue_is_idempotent_while_pending(tmp_path):
    queue = JobQueue(tmp_path)
    first = queue.enqueue("analyze", "a" * 64)
    assert queue.enqueue("analyze", "a" * 64) == first
    assert queue.enqueue("reanalyze", "a" * 64) != first
    assert queue.counts()["pending"] == 2
    assert queue.pending_for("a" * 64)["id"] == first
    queue.close()


def test_claim_finish_and_retries(tmp_path):
    queue = JobQueue(tmp_path, max_attempts=2)
    job_id = queue.enqueue("analyze", "k" * 64)
    job = queue.claim()
    assert job["status"] == "running" and job["attempts"] == 1
    assert queue.claim() is None
    queue.finish(job_id, "boom")
    retry = queue.get(job_id)
    assert retry["status"] == "pending" and retry["error"] == "boom"
    job = queue.claim()
    assert job["attempts"] == 2
    queue.finish(job_id, "boom again")
    failed = queue.get(job_id)
    assert failed["status"] == "failed" and failed["finished_at"]
    queue.retry(job_id)
    again = queue.get(job_id)
    assert again["status"] == "pending" and again["attempts"] == 0 and again["error"] is None
    queue.close()


def test_interrupted_job_is_requeued_on_open(tmp_path):
    queue = JobQueue(tmp_path)
    queue.enqueue("analyze", "k" * 64)
    queue.claim()
    queue.close()

    reopened = JobQueue(tmp_path)
    job = reopened.list()[0]
    assert job["status"] == "pending" and job["attempts"] == 1
    assert "interrupted" in job["error"]
    reopened.close()


def test_worker_processes_jobs_and_records_failures(tmp_path):
    queue = JobQueue(tmp_path, max_attempts=1)
    seen = []

    def analyze(kind, key):
        if key == "bad":
            raise ValueError("model exploded")
        seen.append((kind, key))

    worker = JobWorker(queue, tmp_path, analyze=analyze, interval=0.01)
    good = queue.enqueue("analyze", "good")
    bad = queue.enqueue("analyze", "bad")
    assert worker.run_once() is True
    assert worker.run_once() is True
    assert worker.run_once() is False
    assert queue.get(good)["status"] == "done"
    assert queue.get(bad)["status"] == "failed"
    assert "model exploded" in queue.get(bad)["error"]
    assert seen == [("analyze", "good")]
    queue.close()


def test_queue_drains_fifty_jobs(tmp_path):
    queue = JobQueue(tmp_path)
    handled = []
    worker = JobWorker(queue, tmp_path, analyze=lambda kind, key: handled.append(key))
    for index in range(50):
        queue.enqueue("analyze", f"item-{index:02d}")
    while worker.run_once():
        pass
    assert len(handled) == 50
    assert queue.counts() == {"pending": 0, "running": 0, "done": 50, "failed": 0}
    queue.close()
