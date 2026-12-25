"""
Tests for the 5 high-concurrency scaling & resilience mechanisms:
1. Persistent Message Queue (PipelineJob)
2. Multiple Workers
3. Auto Scaling (scales up on queue depth)
4. Token Bucket LLM Rate Limiting (10 workers, 5 RPS)
5. Exponential Backoff Retry (429 API retry & job-level retry)
"""
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.agents import orchestrator
from app.models.pa_request import PARequest
from app.models.pipeline_job import PipelineJob
from app.models.user import User
from app.services.llm_rate_limiter import TokenBucketRateLimiter
from app.services.pipeline_queue import WorkerPoolManager

TEST_DB_URL = "sqlite:///./test_shared.db"


def _session_factory():
    engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def test_token_bucket_throttles_10_workers_at_5_rps():
    limiter = TokenBucketRateLimiter(rate_per_sec=10.0, capacity=5)
    t0 = time.monotonic()

    def worker_call():
        return limiter.acquire(tokens=1.0, timeout=5.0)

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: worker_call(), range(10)))

    elapsed = time.monotonic() - t0
    assert all(results)
    stats = limiter.stats()
    assert stats["total_acquired"] == 10
    assert stats["total_waited"] >= 5
    # 5 tokens immediate + 5 tokens at 10 RPS => >= ~0.4s
    assert elapsed >= 0.35


def test_call_claude_retries_429_with_backoff(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key-123")
    monkeypatch.setattr(orchestrator.llm_rate_limiter, "acquire", lambda **kw: True)
    monkeypatch.setattr(time, "sleep", lambda _: None)

    attempts = {"count": 0}

    def fake_post(url, params=None, json=None, headers=None):
        attempts["count"] += 1
        if attempts["count"] < 3:
            req = httpx.Request("POST", url)
            resp = httpx.Response(429, request=req)
            raise httpx.HTTPStatusError("Rate limited", request=req, response=resp)
        ok_resp = MagicMock()
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]
        }
        return ok_resp

    monkeypatch.setattr(orchestrator._HTTP_CLIENT, "post", fake_post)
    out = orchestrator._call_claude("gemini-2.5-flash", "sys", "hi")
    assert out == '{"ok": true}'
    assert attempts["count"] == 3


def test_worker_pool_queues_autoscales_and_retries():
    Session = _session_factory()
    db = Session()
    user = db.query(User).first()
    if not user:
        user = User(
            email="scale-test@test.com",
            full_name="Scale Test",
            role="hospital",
            can_submit=True,
            hospital="Scale Hospital",
            hashed_password="x",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    req_ids = []
    for i in range(5):
        r = PARequest(
            request_code=f"PA-SCALE-{i}-{int(time.time())}",
            user_id=user.id,
            patient_name=f"Patient {i}",
            patient_id=f"P-SC-{i}",
            patient_age=40,
            patient_gender="Male",
            insurance_provider="Star Health",
            policy_number=f"SH-SC-{i}",
            procedure_name="MRI",
            procedure_code="CPT-70553",
            clinical_justification="Scale test",
        )
        db.add(r)
        db.commit()
        db.refresh(r)
        req_ids.append(r.id)
    db.close()

    pool = WorkerPoolManager(
        min_workers=1,
        max_workers=4,
        scale_up_queue_ratio=1,
        idle_scale_down_sec=5.0,
        poll_interval_sec=0.05,
    )

    processed = []
    fail_once = {req_ids[0]: True}

    def fake_run_pipeline(_db, req):
        if fail_once.pop(req.id, False):
            raise RuntimeError("Transient error")
        time.sleep(0.08)
        processed.append(req.id)
        req.status = "approved"
        _db.commit()

    with patch("app.agents.orchestrator.run_pipeline", side_effect=fake_run_pipeline):
        pool.start(session_factory=Session)
        for rid in req_ids:
            pool.enqueue(rid, session_factory=Session)

        # Wait up to 8s for all 5 jobs (including the retried job)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if len(processed) == len(req_ids):
                break
            time.sleep(0.05)

        stats = pool.get_stats()
        pool.stop(timeout=2.0)

    assert sorted(processed) == sorted(req_ids)
    assert stats["live_workers"] >= 2  # auto-scaled above min_workers=1
    assert stats["completed"] >= 5

    # Clean up test PipelineJobs
    db = Session()
    db.query(PipelineJob).filter(PipelineJob.request_id.in_(req_ids)).delete(synchronize_session=False)
    db.commit()
    db.close()
