"""One serial consumer per database. Session locks release on process exit."""

import logging
import threading
import time

from clinical_trial_patient_matching.infrastructure.environment import load_environment
from clinical_trial_patient_matching.infrastructure.review_store import ReviewStore
from clinical_trial_patient_matching.workers.screening_jobs import (
    CoordinatorStore,
    run_job,
)


def consume(service, execute=run_job):
    with service.store.connection() as lock:
        lock.autocommit = True
        if not lock.execute("SELECT pg_try_advisory_lock(817402) AS won").fetchone()[
            "won"
        ]:
            return False
        job = lock.execute("""
            SELECT job_id,attempts FROM screening.coordinator_jobs
            WHERE status IN ('queued','running')
            ORDER BY created_at,job_id LIMIT 1
        """).fetchone()
        if not job:
            return False
        key = job["job_id"]
        if not lock.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,3)) AS won", (key,)
        ).fetchone()["won"]:
            return False
        lock.execute("SELECT pg_advisory_unlock(hashtextextended(%s,3))", (key,))
        if job["attempts"] >= 2:
            lock.execute(
                """UPDATE screening.coordinator_jobs SET status='failed',
            message='Interrupted twice. Retry manually.',updated_at=now()
            WHERE job_id=%s AND status IN ('queued','running')""",
                (key,),
            )
            return True
        lock.execute(
            """UPDATE screening.coordinator_jobs SET attempts=attempts+1,
            heartbeat=now() WHERE job_id=%s""",
            (key,),
        )
        stop = threading.Event()

        def pulse():
            while not stop.wait(15):
                lock.execute(
                    "UPDATE screening.coordinator_jobs "
                    "SET heartbeat=now() WHERE job_id=%s",
                    (key,),
                )

        thread = threading.Thread(target=pulse, daemon=True)
        thread.start()
        try:
            execute(service, key)
        finally:
            stop.set()
            thread.join()
        return True


def serve(store):
    service = CoordinatorStore(store)
    service.setup()
    while True:
        try:
            if consume(service):
                continue
        except Exception as exc:
            logging.error("Screening worker failure: %s", type(exc).__name__)
        time.sleep(2)


if __name__ == "__main__":
    load_environment()
    serve(ReviewStore())
