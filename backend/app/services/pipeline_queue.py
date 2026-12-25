"""
InsurCare AI — Persistent Message Queue & Auto-Scaling Worker Pool
===================================================================
Implements:
1. Message Queue: Persistent `pipeline_jobs` table so incoming claims are safely
   stored instead of dropped when workers are busy or on restart.
2. Multiple Workers: Concurrent worker threads processing different claims.
3. Auto Scaling: Dynamically spawns additional workers up to `max_workers` when
   queue depth grows, and scales down idle workers back to `min_workers`.
4. Retry Mechanism: Re-queues failed jobs with exponential backoff delay instead
   of losing them.
"""

from __future__ import annotations
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import sessionmaker

from ..config import settings
from ..database import SessionLocal
from ..models.pa_request import PARequest
from ..models.pipeline_job import PipelineJob

logger = logging.getLogger(__name__)


class WorkerPoolManager:
    """Persistent DB-backed message queue with dynamic worker auto-scaling."""

    def __init__(
        self,
        min_workers: int | None = None,
        max_workers: int | None = None,
        scale_up_queue_ratio: int | None = None,
        idle_scale_down_sec: float = 30.0,
        poll_interval_sec: float = 0.5,
    ):
        self.min_workers = max(1, min_workers or settings.PIPELINE_MIN_WORKERS)
        self.max_workers = max(self.min_workers, max_workers or settings.PIPELINE_MAX_WORKERS)
        self.scale_up_queue_ratio = max(1, scale_up_queue_ratio or settings.PIPELINE_SCALE_UP_QUEUE_RATIO)
        self.idle_scale_down_sec = idle_scale_down_sec
        self.poll_interval_sec = poll_interval_sec

        self._lock = threading.Lock()
        self._wakeup = threading.Event()
        self._stop = threading.Event()
        self._workers: dict[str, threading.Thread] = {}
        self._active_workers: set[str] = set()
        self._started = False
        self._session_factory = SessionLocal

    def start(self, session_factory=None) -> None:
        with self._lock:
            if session_factory is not None:
                self._session_factory = session_factory
            if self._started:
                return
            self._stop.clear()
            self._started = True
            self._recover_stale_jobs()
            for _ in range(self.min_workers):
                self._spawn_worker_locked()
            logger.info(
                "Pipeline WorkerPool started (min=%d, max=%d)",
                self.min_workers,
                self.max_workers,
            )

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            if not self._started:
                return
            self._stop.set()
            self._wakeup.set()
            threads = list(self._workers.values())
            self._started = False

        for t in threads:
            t.join(timeout=timeout)
        with self._lock:
            self._workers.clear()
            self._active_workers.clear()

    def _recover_stale_jobs(self) -> None:
        """Re-queue any jobs left in 'running' state from an unexpected process crash."""
        db = self._session_factory()
        try:
            stale = db.query(PipelineJob).filter(PipelineJob.status == "running").all()
            for job in stale:
                job.status = "queued"
                job.worker_id = None
            if stale:
                db.commit()
                logger.info("Recovered %d stale pipeline job(s) back to queue", len(stale))
        except Exception:
            db.rollback()
        finally:
            db.close()

    def enqueue(self, request_id: int, priority: int = 0, session_factory=None) -> PipelineJob:
        """Safely persist a claim job into the message queue and wake/scale workers."""
        factory = session_factory or self._session_factory
        db = factory()
        try:
            existing = (
                db.query(PipelineJob)
                .filter(
                    PipelineJob.request_id == request_id,
                    PipelineJob.status.in_(("queued", "running")),
                )
                .first()
            )
            if existing:
                return existing

            job = PipelineJob(
                request_id=request_id,
                status="queued",
                priority=priority,
                max_retries=settings.PIPELINE_JOB_MAX_RETRIES,
                next_run_at=datetime.now(timezone.utc),
            )
            db.add(job)
            db.commit()
            db.refresh(job)
            queued_count = db.query(PipelineJob).filter(PipelineJob.status == "queued").count()
        finally:
            db.close()

        self._maybe_scale_up(queued_count)
        self._wakeup.set()
        return job

    def _spawn_worker_locked(self) -> str:
        wid = f"worker-{uuid.uuid4().hex[:6]}"
        t = threading.Thread(target=self._worker_loop, args=(wid,), daemon=True, name=wid)
        self._workers[wid] = t
        t.start()
        return wid

    def _maybe_scale_up(self, queued_count: int) -> None:
        with self._lock:
            if not self._started:
                return
            live = len(self._workers)
            active = max(1, len(self._active_workers))
            if queued_count > active * self.scale_up_queue_ratio and live < self.max_workers:
                needed = min(
                    self.max_workers - live,
                    max(1, (queued_count // self.scale_up_queue_ratio) - live + 1),
                )
                for _ in range(needed):
                    self._spawn_worker_locked()
                logger.info(
                    "Auto-scaled UP pipeline workers: %d -> %d (queued=%d)",
                    live,
                    len(self._workers),
                    queued_count,
                )

    def _claim_next_job(self, worker_id: str) -> int | None:
        """Atomically claim the highest-priority ready job from the queue."""
        db = self._session_factory()
        try:
            now = datetime.now(timezone.utc)
            job = (
                db.query(PipelineJob)
                .filter(
                    PipelineJob.status == "queued",
                    PipelineJob.next_run_at <= now,
                )
                .order_by(PipelineJob.priority.desc(), PipelineJob.created_at.asc(), PipelineJob.id.asc())
                .first()
            )
            if not job:
                return None

            updated = (
                db.query(PipelineJob)
                .filter(PipelineJob.id == job.id, PipelineJob.status == "queued")
                .update(
                    {
                        "status": "running",
                        "worker_id": worker_id,
                        "started_at": now,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            if updated == 1:
                return job.id
            return None
        except Exception:
            db.rollback()
            return None
        finally:
            db.close()

    def _execute_job(self, job_id: int, worker_id: str) -> None:
        from ..agents.orchestrator import run_pipeline

        db = self._session_factory()
        try:
            job = db.get(PipelineJob, job_id)
            if not job:
                return
            req = db.get(PARequest, job.request_id)
            if not req:
                job.status = "failed"
                job.last_error = "PARequest not found"
                job.completed_at = datetime.now(timezone.utc)
                db.commit()
                return

            run_pipeline(db, req)

            job.status = "completed"
            job.completed_at = datetime.now(timezone.utc)
            job.last_error = None
            db.commit()
        except Exception as e:
            db.rollback()
            logger.warning("Worker %s failed job %d: %s", worker_id, job_id, e)
            try:
                job = db.get(PipelineJob, job_id)
                if job:
                    job.retry_count += 1
                    job.last_error = str(e)[:500]
                    job.worker_id = None
                    if job.retry_count <= job.max_retries:
                        delay_sec = min(60, 2 ** job.retry_count)
                        job.status = "queued"
                        job.next_run_at = datetime.now(timezone.utc) + timedelta(seconds=delay_sec)
                    else:
                        job.status = "failed"
                        job.completed_at = datetime.now(timezone.utc)
                    db.commit()
            except Exception:
                db.rollback()
        finally:
            db.close()

    def _worker_loop(self, worker_id: str) -> None:
        last_work_ts = time.monotonic()
        while not self._stop.is_set():
            job_id = self._claim_next_job(worker_id)
            if job_id is not None:
                with self._lock:
                    self._active_workers.add(worker_id)
                try:
                    self._execute_job(job_id, worker_id)
                finally:
                    with self._lock:
                        self._active_workers.discard(worker_id)
                last_work_ts = time.monotonic()
                continue

            # Scale down extra idle workers above min_workers
            if time.monotonic() - last_work_ts > self.idle_scale_down_sec:
                with self._lock:
                    if len(self._workers) > self.min_workers:
                        self._workers.pop(worker_id, None)
                        logger.info(
                            "Auto-scaled DOWN idle worker %s (live=%d)",
                            worker_id,
                            len(self._workers),
                        )
                        return

            self._wakeup.wait(timeout=self.poll_interval_sec)
            self._wakeup.clear()

    def get_stats(self) -> dict:
        db = self._session_factory()
        try:
            queued = db.query(PipelineJob).filter(PipelineJob.status == "queued").count()
            running = db.query(PipelineJob).filter(PipelineJob.status == "running").count()
            completed = db.query(PipelineJob).filter(PipelineJob.status == "completed").count()
            failed = db.query(PipelineJob).filter(PipelineJob.status == "failed").count()
        except Exception:
            queued = running = completed = failed = 0
        finally:
            db.close()

        with self._lock:
            return {
                "started": self._started,
                "live_workers": len(self._workers),
                "active_workers": len(self._active_workers),
                "min_workers": self.min_workers,
                "max_workers": self.max_workers,
                "queued": queued,
                "running": running,
                "completed": completed,
                "failed": failed,
            }


pipeline_pool = WorkerPoolManager()


def enqueue_claim(request_id: int, priority: int = 0, session_factory=None) -> PipelineJob:
    """Enqueue a PA request for asynchronous multi-worker processing."""
    if not pipeline_pool._started:
        pipeline_pool.start(session_factory=session_factory)
    return pipeline_pool.enqueue(request_id=request_id, priority=priority, session_factory=session_factory)
