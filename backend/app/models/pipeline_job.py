from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey, func
from ..database import Base


class PipelineJob(Base):
    """Persistent message-queue record for PA pipeline execution."""
    __tablename__ = "pipeline_jobs"

    id = Column(Integer, primary_key=True, index=True)
    request_id = Column(Integer, ForeignKey("pa_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(30), default="queued", nullable=False, index=True)  # queued | running | completed | failed
    priority = Column(Integer, default=0, nullable=False)
    retry_count = Column(Integer, default=0, nullable=False)
    max_retries = Column(Integer, default=3, nullable=False)
    worker_id = Column(String(64), nullable=True)
    last_error = Column(Text, nullable=True)
    next_run_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
